"""The client against a stand-in server: what it does when the link drops, goes silent, or
comes back to another log."""

import asyncio
import os
import re
import sys
from pathlib import Path

import pytest

import botd
from botd import BotdError

EMPTY = {"projects": [], "threads": [], "decisions": [], "bots": [], "tasks": [], "agent_decisions": []}
BRIDGE = str(Path(__file__).parent / "fixtures" / "bridge.py")


def project(id: str, title: str) -> dict:
    return {"id": id, "title": title, "root": f"/p/{title}", "created_at": 0}


def socket(fake) -> list[dict]:
    return [{"kind": "socket", "path": fake.path}]


def serve_shell(fake, shell, sequence) -> None:
    """Answers subscribes with a snapshot of `shell()` at `sequence()`."""

    def on_frame(conn, frame):
        if frame["type"] != "request":
            return
        body = frame["body"]
        if body["method"] == "subscribe":
            conn.send({"type": "response", "id": frame["id"], "body": {"kind": "subscribed", "resumed": False}})
            snapshot = {"kind": "shell", **shell()}
            conn.send(
                {"type": "snapshot", "subscription": body["subscription"], "sequence": sequence(), "body": snapshot}
            )
        elif body["method"] == "unsubscribe":
            conn.send({"type": "response", "id": frame["id"], "body": {"kind": "unsubscribed"}})

    fake.on_frame = on_frame


async def wait_connected(client) -> None:
    while client.status.state != "connected":
        await asyncio.sleep(0.01)


async def test_worker_replies_match_action_and_assignment(fake):
    ids = {"parent": "p", "task": "t", "command": "c"}
    text = "summary"

    def on_frame(conn, frame):
        if frame["type"] == "request":
            if frame["body"]["method"] == "review_peer_worker":
                result = {**ids, "kind": "peer_worker_review", "action": "present", "review": "show", "summary": "work"}
            elif frame["body"].get("review") == "show":
                result = {**ids, "kind": "peer_worker_presented"}
            else:
                result = {**ids, "kind": "peer_worker_result", "start": "s", "release": "r", "text": text}
            conn.send({"type": "response", "id": frame["id"], "body": result})

    fake.on_frame = on_frame
    client = await botd.connect(routes=socket(fake))
    call = {**ids, "method": "confirm_peer_worker", "action": "receive", "review": "v"}
    try:
        preview = {**ids, "method": "review_peer_worker", "action": "present"}
        review = await client.request(preview)
        shown = await client.request({**call, "action": "present", "review": review["review"]})
        assert shown["kind"] == "peer_worker_presented"
        with pytest.raises(BotdError):
            await client.request({**preview, "action": "receive"})
        assert (await client.request(call))["kind"] == "peer_worker_result"
        for change in ({"action": "present"}, {"task": "different"}):
            with pytest.raises(BotdError) as exc:
                await client.request({**call, **change})
            assert exc.value.code == "unexpected"
        for text in ("\x1b[2J", "é" * 8193, "  "):
            with pytest.raises(BotdError) as exc:
                await client.request(call)
            assert exc.value.code == "unexpected"
        with pytest.raises(ValueError):
            await client.command(call)
    finally:
        client.close()


async def test_a_command_whose_answer_was_lost_is_sent_again_under_the_same_id(fake):
    ids = []

    def on_frame(conn, frame):
        if frame["type"] != "request" or frame["body"]["method"] != "thread_command":
            return
        ids.append(frame["body"]["command_id"])
        if len(ids) == 1:
            return conn.drop()
        body = {"kind": "outcome", "result": "accepted", "events": 1, "through": 7}
        conn.send({"type": "response", "id": frame["id"], "body": body})

    fake.on_frame = on_frame
    client = await botd.connect(routes=socket(fake))
    command = {"type": "set_archived", "archived": True}
    outcome = await client.command({"method": "thread_command", "thread": "t", "command": command})
    assert outcome["result"] == "accepted"
    assert len(ids) == 2 and ids[0] == ids[1]
    assert re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-7", ids[0])
    client.close()


async def test_a_command_that_cannot_be_delivered_in_time_reports_its_id(fake):
    fake.on_frame = lambda conn, frame: conn.drop()
    client = await botd.connect(routes=socket(fake))
    cid = "0193a000-0000-7000-8000-000000000001"
    with pytest.raises(BotdError) as error:
        await client.command({"method": "capture", "text": "x"}, id=cid, retry_for=0.3)
    assert error.value.code == "outcome_unknown" and error.value.command_id == cid
    client.close()


async def test_a_command_answered_unavailable_waits_before_it_is_sent_again(fake):
    sent = []

    def on_frame(conn, frame):
        if frame["type"] != "request":
            return
        sent.append(frame)
        if len(sent) < 4:
            return conn.send({"type": "error", "id": frame["id"], "code": "unavailable", "message": "Not yet."})
        conn.send(
            {"type": "response", "id": frame["id"], "body": {"kind": "capture_stored", "capture": "c", "bot": "b"}}
        )

    fake.on_frame = on_frame
    client = await botd.connect(routes=socket(fake))
    answer = await client.command({"method": "capture", "text": "x"})
    assert answer["capture"] == "c"
    assert len(sent) == 4
    client.close()


async def test_a_server_that_never_answers_a_command_gives_up_after_retry_for(fake):
    client = await botd.connect(routes=socket(fake))
    with pytest.raises(BotdError) as error:
        await client.command({"method": "capture", "text": "x"}, retry_for=0.2)
    assert error.value.code == "outcome_unknown" and error.value.command_id
    client.close()


async def test_a_refusal_is_an_error_with_the_protocols_code(fake):
    fake.on_frame = lambda conn, frame: conn.send(
        {"type": "error", "id": frame["id"], "code": "forbidden", "message": "No."}
    )
    client = await botd.connect(routes=socket(fake))
    with pytest.raises(BotdError) as error:
        await client.request({"method": "describe_server"})
    assert error.value.code == "forbidden"
    client.close()


async def test_a_view_goes_stale_when_the_link_drops_then_live_again(fake):
    state = {"shell": {**EMPTY, "projects": [project("01", "one")]}, "seq": 3}
    serve_shell(fake, lambda: state["shell"], lambda: state["seq"])
    client = await botd.connect(routes=socket(fake))
    view = client.shell()
    await view.until(lambda s: len(s["projects"]) == 1)
    assert view.sync == "live"
    syncs = []
    view.on_change(lambda v: syncs.append(v.sync))
    state["shell"] = {**EMPTY, "projects": [project("01", "one"), project("02", "two")]}
    state["seq"] = 5
    fake.conns[0].drop()
    await view.until(lambda s: len(s["projects"]) == 2, live=True)
    assert "stale" in syncs
    assert view.sequence == 5
    client.close()


async def test_an_event_that_skips_one_takes_the_view_again_from_a_snapshot(fake):
    snapshots = []

    def on_frame(conn, frame):
        if frame["type"] != "request" or frame["body"]["method"] != "subscribe":
            return
        snapshots.append(frame)
        sub = frame["body"]["subscription"]
        conn.send({"type": "response", "id": frame["id"], "body": {"kind": "subscribed", "resumed": False}})
        conn.send({"type": "snapshot", "subscription": sub, "sequence": 10, "body": {"kind": "shell", **EMPTY}})
        if len(snapshots) == 1:
            event = {"kind": "shell", "changes": []}
            conn.send({"type": "event", "subscription": sub, "sequence": 12, "previous": 11, "body": event})

    fake.on_frame = on_frame
    client = await botd.connect(routes=socket(fake))
    view = client.shell()
    await view.until(lambda _: len(snapshots) == 2)
    assert view.sequence == 10
    client.close()


async def test_events_fold_into_the_view_in_order(fake):
    def on_frame(conn, frame):
        if frame["type"] != "request" or frame["body"]["method"] != "subscribe":
            return
        sub = frame["body"]["subscription"]
        conn.send({"type": "response", "id": frame["id"], "body": {"kind": "subscribed", "resumed": False}})
        conn.send({"type": "snapshot", "subscription": sub, "sequence": None, "body": {"kind": "shell", **EMPTY}})
        changes = [
            [{"kind": "project_upserted", "project": project("02", "b")}],
            [{"kind": "project_upserted", "project": project("01", "a")}],
            [{"kind": "something_new"}],
        ]
        for seq, change in enumerate(changes, start=1):
            event = {
                "type": "event",
                "subscription": sub,
                "sequence": seq,
                "body": {"kind": "shell", "changes": change},
            }
            if seq > 1:
                event["previous"] = seq - 1
            conn.send(event)

    fake.on_frame = on_frame
    client = await botd.connect(routes=socket(fake))
    shell = await client.shell().reached(3)
    assert [p["title"] for p in shell["projects"]] == ["a", "b"]
    client.close()


async def test_a_server_that_goes_silent_is_left_and_the_client_reconnects(fake):
    fake.heartbeat_ms = 50
    client = await botd.connect(routes=socket(fake))
    fake.silent = True
    fake.conns[0].writer.transport.pause_reading()
    await fake.connections(2)
    await wait_connected(client)
    client.close()


async def test_a_view_of_another_log_is_dropped(fake):
    serve_shell(fake, lambda: {**EMPTY, "projects": [project("01", "old")]}, lambda: 4)
    client = await botd.connect(routes=socket(fake))
    view = client.shell()
    await view.until(lambda s: len(s["projects"]) == 1)
    values = []
    view.on_change(lambda v: values.append(v.value))
    fake.log_id = "0190a000-0000-7000-8000-000000000099"
    serve_shell(fake, lambda: EMPTY, lambda: None)
    fake.conns[0].drop()
    await view.until(lambda s: len(s["projects"]) == 0, live=True)
    assert None in values
    client.close()


async def test_an_answer_to_a_replaced_subscribe_does_not_mark_the_view_live(fake):
    stream = {"id": "t", "version": 0}
    subs = []
    fake.high_water = 9

    def on_frame(conn, frame):
        if frame["type"] != "request" or frame["body"]["method"] != "subscribe":
            return
        subs.append(frame)
        sub = frame["body"]["subscription"]
        if frame["body"].get("after") is not None:
            # As botd does when it cannot replay: a resync, then an answer that says resumed.
            conn.send({"type": "resync", "subscription": sub, "reason": "behind"})
            conn.send({"type": "response", "id": frame["id"], "body": {"kind": "subscribed", "resumed": True}})
            return
        conn.send({"type": "response", "id": frame["id"], "body": {"kind": "subscribed", "resumed": False}})
        sequence = 5 if len(subs) == 1 else 9
        snapshot = {
            "type": "snapshot",
            "subscription": sub,
            "sequence": sequence,
            "body": {"kind": "thread", "stream": stream},
        }
        asyncio.get_running_loop().call_later(0 if len(subs) == 1 else 0.2, conn.send, snapshot)

    fake.on_frame = on_frame
    client = await botd.connect(routes=socket(fake))
    view = client.thread("t")
    await view.reached(5)
    fake.conns[0].drop()
    await view.until(lambda _: len(fake.conns) == 2, live=True)
    assert view.sequence == 9
    client.close()


async def test_a_bridge_route_uses_a_commands_standard_input_and_output(fake, tmp_path):
    pid_file = tmp_path / "bridge.pid"
    command = [sys.executable, BRIDGE, fake.path, str(pid_file)]
    async with await botd.connect(routes=[{"kind": "bridge", "command": command}]) as client:
        assert client.hello["server"] == "fake"
        assert "bridge.py" in client.status.route
        pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_a_bridge_that_fails_says_why():
    with pytest.raises(BotdError) as error:
        await botd.connect(routes=[{"kind": "bridge", "command": ["sh", "-c", "echo no route to host >&2; exit 255"]}])
    assert error.value.code == "unreachable" and "no route to host" in error.value.message


async def test_routes_are_tried_in_order_and_nothing_answering_is_unreachable(fake):
    missing = {"kind": "socket", "path": f"{fake.dir}/nothing.sock"}
    client = await botd.connect(routes=[missing, {"kind": "tcp", "address": "example:7443"}, *socket(fake)])
    assert client.hello["server"] == "fake"
    client.close()
    with pytest.raises(BotdError) as error:
        await botd.connect(routes=[missing])
    assert error.value.code == "unreachable"


async def test_a_server_that_refuses_the_hello_is_not_retried_on_another_route(fake):
    path = f"{fake.dir}/refuse.sock"

    async def refuse(reader, writer):
        data = b'{"type":"error","code":"version_mismatch","message":"Update botd."}'
        writer.write(len(data).to_bytes(4, "big") + data)
        await writer.drain()
        writer.close()

    server = await asyncio.start_unix_server(refuse, path)
    with pytest.raises(BotdError) as error:
        await botd.connect(routes=[{"kind": "socket", "path": path}, *socket(fake)])
    assert error.value.code == "version_mismatch"
    server.close()


async def test_an_autostart_command_that_cannot_run_is_unreachable(fake):
    with pytest.raises(BotdError) as error:
        await botd.connect(
            routes=[{"kind": "socket", "path": f"{fake.dir}/none.sock"}], autostart=[f"{fake.dir}/no-botd"]
        )
    assert error.value.code == "unreachable" and "Cannot run" in error.value.message


@pytest.mark.parametrize("role", ["operator", "observer"])
async def test_reconnecting_thread_only_resumes_with_the_same_role(fake, role):
    fake.high_water = 7
    subscriptions = []

    def on_frame(conn, frame):
        if frame["type"] != "request" or frame["body"]["method"] != "subscribe":
            return
        body = frame["body"]
        subscriptions.append(body)
        resumed = "after" in body
        conn.send({"type": "response", "id": frame["id"], "body": {"kind": "subscribed", "resumed": resumed}})
        if not resumed:
            conn.send(
                {
                    "type": "snapshot",
                    "subscription": body["subscription"],
                    "sequence": 7,
                    "body": {"kind": "thread", "stream": {"id": "t", "version": 1}},
                }
            )

    fake.on_frame = on_frame
    async with await botd.connect(routes=socket(fake)) as client, asyncio.timeout(3):
        view = client.thread("t")
        await view.reached(7)
        at_connect = []
        client.on_status(lambda status: at_connect.append(view.value) if status.state == "connected" else None)
        fake.role = role
        fake.conns[0].drop()
        await view.until(lambda _: len(subscriptions) == 2, live=True)
        if role == "observer":
            assert at_connect == [None]
            assert "after" not in subscriptions[1]
        else:
            assert at_connect[0] is not None
            assert subscriptions[1]["after"] == 7


async def test_refused_resubscription_clears_cached_data_even_if_role_is_unchanged(fake):
    fake.high_water = 4
    serve_shell(fake, lambda: {**EMPTY, "projects": [project("01", "private")]}, lambda: 4)
    async with await botd.connect(routes=socket(fake)) as client, asyncio.timeout(3):
        view = client.shell()
        await view.reached(4)
        fake.on_frame = lambda conn, frame: conn.send(
            {"type": "error", "id": frame["id"], "code": "forbidden", "message": "Access revoked."}
        )
        fake.conns[0].drop()
        with pytest.raises(RuntimeError, match="Access revoked"):
            await view.until(lambda _: False)
        assert view.value is None
        assert view.sequence is None
        with pytest.raises(RuntimeError, match="Access revoked"):
            await view.until(lambda _: True)


@pytest.mark.parametrize(("attribute", "new_value"), [("name", "other"), ("role", "observer")])
async def test_no_command_replay_on_changed_authority(fake, attribute, new_value):
    deliveries = []

    def on_frame(conn, frame):
        if frame["type"] != "request":
            return
        deliveries.append(frame["body"]["command_id"])
        if len(deliveries) == 1:
            setattr(fake, attribute, new_value)
            conn.drop()
        else:
            conn.send({"type": "response", "id": frame["id"], "body": {"kind": "capture_stored"}})

    fake.on_frame = on_frame
    async with await botd.connect(routes=socket(fake)) as client:
        cid = botd.command_id()
        with pytest.raises(BotdError) as error:
            await client.command({"method": "capture", "text": "once"}, id=cid, retry_for=2)
        assert error.value.code == "outcome_unknown" and error.value.command_id == cid
        assert deliveries == [cid]


async def test_no_retry_after_route_failover_even_with_matching_hello(fake):
    from .fake import FakeServer

    backup = await FakeServer().start()
    try:
        fake.on_frame = lambda conn, frame: asyncio.create_task(fake.stop())
        async with await botd.connect(routes=socket(fake) + socket(backup)) as client:
            with pytest.raises(BotdError) as error:
                await client.command({"method": "capture", "text": "once"}, retry_for=2)
            assert error.value.code == "outcome_unknown"
            assert len(backup.conns) == 1
            assert not backup.conns[0].frames
    finally:
        await backup.stop()


async def test_refused_hello_purges_stale_state_before_status_notification(fake):
    serve_shell(fake, lambda: EMPTY, lambda: 7)
    async with await botd.connect(routes=socket(fake)) as client, asyncio.timeout(3):
        view = client.shell()
        await view.reached(7)
        denied = asyncio.Event()
        client.on_status(lambda s: denied.set() if s.state == "disconnected" and s.reason == "denied" else None)
        fake.refuse_hello = True
        fake.conns[0].drop()
        await denied.wait()
        assert view.value is None and view.sequence is None
