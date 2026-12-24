"""Drive a native consumer and a Rust bridge in a disposable botd home."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager

from botd import FrameReader, command_id, encode_frame
from tests.test_botd import Server, create_thread, local, new_project, settled


@contextmanager
def process(argv, env=None):
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


def step(probe, op, **fields):
    probe.stdin.write(json.dumps(dict(op=op, **fields)).encode() + b"\n")
    probe.stdin.flush()
    return json.loads(probe.stdout.readline())


def write(bridge, state):
    bridge.stdin.write(bytes.fromhex(state["wire"]))
    bridge.stdin.flush()


def pump(probe, bridge, until):
    while True:
        data = bridge.stdout.read1(65536)
        assert data, "bridge closed"
        state = step(probe, "feed", data=data.hex())
        assert not state["error"], state
        write(bridge, state)
        if until(state):
            return state


async def run(server, executable):
    ref = await local(server)
    try:
        route = [os.environ["BOTD_BIN"], "bridge"]
        with process([executable, "test-route", "chief"]) as resolver, process(route, server.env) as link:
            write(link, step(resolver, "open"))
            state = pump(resolver, link, lambda s: s["live"])
            shell = await ref.shell().until(lambda s: bool(s.get("bots")), live=True)
            chief, = [bot for bot in shell["bots"] if bot["name"] == "chief"]
            assert state["bot"] == chief["id"] and state["thread"] == chief["standing_thread"]
            assert state["log"] == ref.hello["log_id"]
            project = await new_project(ref, server, "blood")
            reader = FrameReader()
            while True:
                data = link.stdout.read1(65536)
                assert data
                state = step(resolver, "feed", data=data.hex())
                assert state["live"] and not state["error"]
                if any(f["type"] == "event" and f["subscription"] == 1 for f in reader.push(data)):
                    break
            assert not step(resolver, "lost")["bot"]
            print("PASS operator resolution, real management event, clear on disconnect")
        thread = await create_thread(ref, project, "Blood", permission_mode="approval_required")
        with process([executable, thread]) as probe, process(route, server.env) as bridge:
            hello = step(probe, "open")
            assert bytes.fromhex(hello["wire"]) == encode_frame(
                {"type": "hello", "protocol": 1, "client": "botlib-blood 0.1.0"}
            )
            write(bridge, hello)
            ready = pump(probe, bridge, lambda s: s["live"])
            turn = command_id()
            sent = step(probe, "send", epoch=ready["epoch"], command=command_id(), turn=turn,
                        item=command_id(), text="approval: clean up")
            assert sent["wire"]
            write(bridge, sent)
            waiting = pump(probe, bridge, lambda s: s["pending"] and s["result"] == "accepted")
            request = waiting["pending"][0]
            view = ref.thread(thread)
            actual = await view.until(lambda t: any(not r.get("resolution") for r in t.thread["requests"]), live=True)
            original = next(r for r in actual.thread["requests"] if not r.get("resolution"))
            assert request["id"] == original["id"]
            assert request["options"][0]["id"] == original["details"]["options"][0]["id"]
            choice = dict(id=request["id"], option=request["options"][0]["id"])
            assert not step(probe, "answer", epoch=ready["epoch"], command=command_id(), **choice)["wire"]
            answer = step(probe, "answer", epoch=waiting["epoch"], command=command_id(), **choice)
            assert answer["wire"]
            write(bridge, answer)
            final = pump(probe, bridge, lambda s: s["turns"][-1]["phase"] == "settled" and s["result"] == "accepted")
            reference = await view.until(settled(turn), live=True)
            assert not final["pending"]
            assert final["version"] == reference.stream["version"]
            assert [i["id"] for i in final["items"]] == [i["id"] for i in reference.thread["items"]]
            print("PASS hello, subscribe, send, pending approval, stale refusal, answer, settled")
            step(probe, "lost")
            with process(route, server.env) as fresh:
                write(fresh, step(probe, "open"))
                restored = pump(probe, fresh, lambda s: s["live"])
                for key in ("items", "turns", "pending", "version"):
                    assert restored[key] == final[key], key
                print("PASS reconnect snapshot agrees with folded state")
    finally:
        ref.close()


if __name__ == "__main__":
    server = Server()
    try:
        server.start()
        asyncio.run(asyncio.wait_for(run(server, sys.argv[1]), timeout=45))
    finally:
        server.stop()
        shutil.rmtree(server.home, ignore_errors=True)
