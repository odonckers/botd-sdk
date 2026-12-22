"""Runs the client against a real botd server and its CLI.

    BOTD_BIN=/path/to/botd uv run pytest tests/test_botd.py

For the split binaries at the pinned protocol revision, also set BOT_BIN=/path/to/bot.

Skipped when BOTD_BIN is unset. The server runs in a temporary home, with ../testing/claude
standing in for Claude Code: it replays recorded turns, so each turn streams text, runs
commands and edits files for nothing. botd runs its own PostgreSQL, so it needs PostgreSQL 16
or newer installed and refuses to run as root.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

import botd
from botd import command_id

BOTD = os.environ.get("BOTD_BIN")
BOT = os.environ.get("BOT_BIN")
HERE = Path(__file__).resolve().parent
STANDIN = HERE.parent.parent / "testing" / "claude"

pytestmark = pytest.mark.skipif(not BOTD, reason="BOTD_BIN is not set")


class Server:
    def __init__(self) -> None:
        if not os.access(STANDIN / "claude", os.X_OK):
            raise RuntimeError("The test Claude executable must be available before starting botd")
        self.home = Path(tempfile.mkdtemp(prefix="botd-sdk-py-"))
        for d in ("config", "data", "state", "cache", "run"):
            (self.home / d).mkdir(mode=0o700)
        self.env = {
            "PATH": f"{STANDIN}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_DATA_HOME": str(self.home / "data"),
            "XDG_STATE_HOME": str(self.home / "state"),
            "XDG_CACHE_HOME": str(self.home / "cache"),
            "XDG_RUNTIME_DIR": str(self.home / "run"),
        }
        self.socket = str(self.home / "run" / "botd" / "server.sock")
        self.process: subprocess.Popen | None = None
        # A config.toml with a bridge host, the way `bot host add --ssh` writes one.
        bridge = [sys.executable, str(HERE / "fixtures" / "bridge.py"), self.socket]
        (self.home / "config" / "botd").mkdir()
        self.config = self.home / "config" / "botd" / "config.toml"
        self.config.write_text(f'[hosts.far]\nroutes = [{{ kind = "bridge", command = {json.dumps(bridge)} }}]\n')

    def start(self) -> None:
        usage = subprocess.run([BOTD, "--help"], check=False, env=self.env, capture_output=True, text=True, timeout=10)
        unified = any(line.lstrip().startswith("serve ") for line in usage.stdout.splitlines())
        self.cli = BOTD if unified else BOT
        args = [BOTD, "serve"] if unified else [BOTD]
        self.process = subprocess.Popen(args, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        for _ in range(300):
            if self.process.poll() is not None:
                raise RuntimeError(f"botd exited with status {self.process.returncode} before opening its socket")
            if os.path.exists(self.socket):
                return
            time.sleep(0.1)
        raise RuntimeError("botd did not open its socket")

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait()


@pytest.fixture(scope="module")
def server():
    s = Server()
    try:
        s.start()
        yield s
    finally:
        s.stop()
        shutil.rmtree(s.home, ignore_errors=True)


async def local(server) -> botd.Client:
    return await botd.connect(routes=[{"kind": "socket", "path": server.socket}], name="botd-sdk test")


async def new_project(client, server, name) -> str:
    root = server.home / name
    root.mkdir()
    project = command_id()
    command = {"type": "create", "root": str(root), "title": name}
    outcome = await client.command({"method": "project_command", "project": project, "command": command})
    assert outcome["result"] == "accepted"
    return project


async def create_thread(client, project, title, thread=None, **overrides) -> str:
    info = await client.request({"method": "describe_server"})
    defaults = info["defaults"]
    thread = thread or command_id()
    command = {
        "type": "create",
        "project": project,
        "title": title,
        "profile": defaults.get("profile") or info["profiles"][0]["profile"],
        "model": defaults["model"],
        "permission_mode": defaults["permission_mode"],
        **overrides,
    }
    outcome = await client.command({"method": "thread_command", "thread": thread, "command": command})
    assert outcome["result"] == "accepted"
    return thread


def message(thread, turn, text) -> dict:
    command = {"type": "send_message", "turn": turn, "item": command_id(), "message": {"text": text}}
    return {"method": "thread_command", "thread": thread, "command": command}


async def send(client, thread, text) -> str:
    turn = command_id()
    outcome = await client.command(message(thread, turn, text))
    assert outcome["result"] == "accepted"
    return turn


def settled(turn):
    def check(state) -> bool:
        turns = (state.thread or {}).get("turns", [])
        return any(t["id"] == turn and t["state"]["phase"] == "settled" for t in turns)

    return check


def normal(value):
    """Drops what a snapshot and a fold may spell differently but mean the same: absent, null
    and empty values, and output, which a snapshot leaves out and events carry."""
    if isinstance(value, list):
        return [normal(v) for v in value]
    if isinstance(value, dict):
        return {k: normal(v) for k, v in value.items() if v not in (None, []) and k != "output"}
    return value


async def test_a_client_on_the_local_socket_is_an_operator(server):
    client = await local(server)
    assert client.hello["protocol"] == 1 and client.hello["role"] == "operator"
    assert (await client.request({"method": "describe_server"}))["kind"] == "server"
    client.close()


async def test_a_host_from_config_toml_reaches_botd_over_a_bridge(server):
    async with await botd.connect(host="far", config=str(server.config)) as client:
        assert client.hello["role"] == "operator"
        assert "bridge.py" in client.status.route


async def test_a_thread_view_folded_from_events_matches_a_fresh_snapshot(server):
    client = await local(server)
    project = await new_project(client, server, "fold")
    thread = command_id()
    # Follow the thread from before it exists, so every event folds in.
    view = client.thread(thread)
    await view.until(lambda t: t.thread is None, live=True)
    await create_thread(client, project, "Fold", thread)
    turn = await send(client, thread, "fix the test")
    folded = await view.until(settled(turn))
    kinds = [i["content"]["harness"]["kind"] if "harness" in i["content"] else "user" for i in folded.thread["items"]]
    assert "command" in kinds and "file_change" in kinds
    assert folded.thread["turns"][0].get("usage")
    fresh = await client.thread(thread).until(settled(turn))
    assert folded.stream["version"] == fresh.stream["version"]
    assert normal(folded.stream) == normal(fresh.stream)
    client.close()


async def test_an_approval_opens_on_the_view_and_answering_it_settles_the_turn(server):
    client = await local(server)
    project = await new_project(client, server, "approval")
    thread = command_id()
    view = client.thread(thread)
    await view.until(lambda t: True, live=True)
    await create_thread(client, project, "Approve", thread, permission_mode="approval_required")
    turn = await send(client, thread, "approval: clean up")
    waiting = await view.until(lambda t: any(not r.get("resolution") for r in (t.thread or {}).get("requests", [])))
    request = next(r for r in waiting.thread["requests"] if not r.get("resolution"))
    assert request["details"]["kind"] == "approval"
    answer = {"kind": "choose", "option": request["details"]["options"][0]["id"]}
    command = {"type": "answer_request", "request": request["id"], "answer": answer}
    answered = await client.command({"method": "thread_command", "thread": thread, "command": command})
    assert answered["result"] == "accepted"
    folded = await view.until(settled(turn))
    assert all(r.get("resolution") for r in folded.thread["requests"])
    fresh = await client.thread(thread).until(settled(turn))
    assert normal(folded.stream) == normal(fresh.stream)
    client.close()


async def test_two_clients_see_each_others_sessions_live(server):
    watcher, driver = await local(server), await local(server)
    shell = watcher.shell()
    await shell.until(lambda s: True, live=True)
    project = await new_project(driver, server, "live")
    thread = await create_thread(driver, project, "From Python")
    seen = await shell.until(lambda s: any(t["id"] == thread for t in s["threads"]))
    assert next(t for t in seen["threads"] if t["id"] == thread)["title"] == "From Python"
    watcher.close()
    driver.close()


async def test_a_session_started_by_the_bot_cli_shows_up_in_the_shell_view(server):
    if not server.cli:
        pytest.skip("BOT_BIN is not set for the split CLI")
    client = await local(server)
    shell = client.shell()
    root = server.home / "cli-project"
    root.mkdir()
    args = [server.cli, "new", "--project", str(root), "--title", "From the CLI", "hello"]
    run = await asyncio.to_thread(subprocess.run, args, env=server.env, capture_output=True, text=True, check=True)
    out = run.stdout
    id = out.split()[-1]
    seen = await shell.until(lambda s: any(t["id"] == id for t in s["threads"]))
    assert next(t for t in seen["threads"] if t["id"] == id)["title"] == "From the CLI"
    client.close()


async def test_a_command_sent_twice_under_one_id_runs_once(server):
    client = await local(server)
    root = server.home / "twice"
    root.mkdir()
    body = {
        "method": "project_command",
        "project": command_id(),
        "command": {"type": "create", "root": str(root), "title": "twice"},
    }
    cid = command_id()
    assert await client.command(body, id=cid) == await client.command(body, id=cid)
    client.close()


async def test_views_go_stale_when_botd_stops_and_come_back_live(server):
    client = await local(server)
    project = await new_project(client, server, "restart")
    thread = await create_thread(client, project, "Restart")
    turn = command_id()
    cid = command_id()
    body = message(thread, turn, "hello")
    original = await client.command(body, id=cid)
    assert original["result"] == "accepted"
    shell = client.shell()
    transcript = client.thread(thread)
    await transcript.until(settled(turn))
    await shell.until(lambda s: True, live=True)
    await asyncio.to_thread(server.stop)
    while shell.sync != "stale":
        await asyncio.sleep(0.02)
    assert transcript.sync == "stale"
    assert transcript.value.thread, "a stale view stays readable"
    await asyncio.to_thread(server.start)
    await shell.until(lambda s: any(t["id"] == thread for t in s["threads"]), live=True)
    assert await client.command(body, id=cid) == original
    turn2 = await send(client, thread, "again")
    after = await transcript.until(settled(turn2))
    assert [t["id"] for t in after.thread["turns"]] == [turn, turn2]
    fresh = await client.thread(thread).until(settled(turn2))
    assert normal(after.stream) == normal(fresh.stream)
    client.close()


async def test_resolve_chief_from_the_live_shell(server):
    client = await local(server)
    try:
        shell = client.shell()
        now = await shell.until(
            lambda s: any(b["name"] == "chief" and b.get("standing_thread") for b in s.get("bots", [])), live=True
        )
        hello = client.hello
        rows = botd.session_contacts(hello["server"], now, shell.sync, hello["role"])
        match = next(row for row in rows if row.address == "chief@" + hello["server"])
        assert match.key is None
        expected = next(b for b in now["bots"] if b["name"] == "chief")
        assert match.bot == expected["id"]
        assert match.standing_thread
        opened = await client.thread(match.standing_thread).until(lambda _: True, live=True)
        assert opened.thread["id"] == expected["standing_thread"]
    finally:
        client.close()
