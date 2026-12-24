"""Drive a native consumer and a Rust bridge in a disposable botd home."""

import asyncio
import os
import shutil
import sys

from botd import (
    FrameReader,
    apply_delta,
    apply_thread_record,
    command_id,
    encode_frame,
    thread_from_snapshot,
)
from replay import process, step
from tests.test_botd import Server, create_thread, local, new_project, settled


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


async def check_inventory(ref, project, executable, route, env, chief):
    info = await ref.request({"method": "describe_server"})
    defaults = info["defaults"]
    thread = command_id()
    title = 'Session "Hudson" 🌄'
    with process([executable, "test-route", "--inventory"]) as probe:
        with process(route, env) as bridge:
            write(bridge, step(probe, "open"))
            before = pump(probe, bridge, lambda s: s["live"])
            assert any(
                b["id"] == chief["id"]
                and b["standing_thread"] == chief["standing_thread"]
                for b in before["bots"]
            )
            assert not step(probe, "reopen", epoch=before["epoch"], thread=thread)[
                "wire"
            ]
            request = step(
                probe,
                "create",
                epoch=before["epoch"],
                command=command_id(),
                thread=thread,
                project=project,
                title=title,
                model=defaults["model"]["model"],
                profile=defaults.get("profile") or info["profiles"][0]["profile"],
            )
            assert request["wire"]
            write(bridge, request)
            created = pump(
                probe,
                bridge,
                lambda s: (
                    s["result"] == "accepted"
                    and any(t["id"] == thread for t in s["threads"])
                ),
            )
            (row,) = [t for t in created["threads"] if t["id"] == thread]
            assert (
                row["title"] == title and row["project"] == project and not row["bot"]
            )
            actual = await ref.thread(thread).until(
                lambda t: t.thread is not None, live=True
            )
            assert (
                actual.thread["title"] == title and actual.thread["project"] == project
            )
            assert not step(probe, "reopen", epoch=before["epoch"], thread=thread)[
                "wire"
            ]
            opened = step(probe, "reopen", epoch=created["epoch"], thread=thread)
            assert opened["wire"]
        with process(route, env) as fresh:
            write(fresh, opened)
            view = pump(probe, fresh, lambda s: s["live"])
            assert (
                view["exists"]
                and view["thread"] == thread
                and view["log"] == before["log"]
            )
            write(fresh, step(probe, "output", epoch=view["epoch"], item=command_id()))
            missing = pump(probe, fresh, lambda s: s["output_state"] != "pending")
            assert missing["output_state"] == "absent" and missing["output"] is None
        print(
            "PASS inventory, create, stale selection, pinned reopen and absent output"
        )


async def check_stream(ref, project, executable, route, env):
    thread = await create_thread(ref, project, "Streaming")
    with process([executable, thread]) as probe, process(route, env) as bridge:
        write(bridge, step(probe, "open"))
        ready = pump(probe, bridge, lambda s: s["live"])
        view = await ref.thread(thread).until(lambda t: t.thread is not None, live=True)
        reference = thread_from_snapshot(view.stream)
        turn = command_id()
        write(
            bridge,
            step(
                probe,
                "send",
                epoch=ready["epoch"],
                command=command_id(),
                turn=turn,
                item=command_id(),
                text="fix the test",
            ),
        )
        reader = FrameReader()
        streamed = False
        while True:
            data = bridge.stdout.read1(65536)
            assert data
            for frame in reader.push(data):
                state = step(probe, "feed", data=encode_frame(frame).hex())
                assert not state["error"]
                write(bridge, state)
                if frame["type"] == "delta":
                    reference = apply_delta(reference, frame["delta"])
                    streamed = True
                elif frame["type"] == "event":
                    reference = apply_thread_record(reference, frame["body"])
                    assert reference is not None
                assert [
                    (x["turn"], x["id"], x["kind"], x["text"])
                    for x in state["streaming"]
                ] == [(x.turn, x.item, x.channel, x.text) for x in reference.streaming]
                if settled(turn)(reference):
                    assert streamed and not state["streaming"]
                    assert state["version"] == reference.stream["version"]
                    assert any(
                        i["kind"] == "command" and i["status"] for i in state["items"]
                    )
                    item = next(
                        i["id"] for i in state["items"] if i["kind"] == "command"
                    )
                    expected = await ref.request(
                        {"method": "item_output", "thread": thread, "item": item}
                    )
                    write(
                        bridge, step(probe, "output", epoch=state["epoch"], item=item)
                    )
                    read = pump(probe, bridge, lambda s: s["output_state"] != "pending")
                    assert (
                        read["output_state"] == "ready"
                        and read["output"] == expected["result"]
                    )
                    print(
                        "PASS real streaming, tool progress and settlement agree with Python"
                    )
                    return


async def check_loss_and_cancel(ref, project, executable, route, env):
    thread = await create_thread(
        ref, project, "Transport", permission_mode="approval_required"
    )
    running, queued, command = command_id(), command_id(), command_id()
    with process([executable, thread]) as probe:
        with process(route, env) as bridge:
            write(bridge, step(probe, "open"))
            ready = pump(probe, bridge, lambda s: s["live"])
            submitted = step(
                probe,
                "send",
                epoch=ready["epoch"],
                command=command,
                turn=running,
                item=command_id(),
                text="approval: hold",
            )
            write(bridge, submitted)
            # Observe the commit independently, without delivering the reply to Blood.
            view = ref.thread(thread)
            await view.until(
                lambda t: any(not r.get("resolution") for r in t.thread["requests"]),
                live=True,
            )
        lost = step(probe, "lost")
        assert lost["unknown"] == command and lost["result"] == "outcome_unknown"
        with process(route, env) as fresh:
            write(fresh, step(probe, "open"))
            resumed = pump(probe, fresh, lambda s: s["live"])
            assert len(resumed["turns"]) == 1 and len(resumed["pending"]) == 1
            assert resumed["unknown"] == command
            assert not step(
                probe,
                "send",
                epoch=resumed["epoch"],
                command=command,
                turn=running,
                item=command_id(),
                text="duplicate",
            )["wire"]
            # Python observed this exact turn on the original daemon before disconnect.
            assert (
                resumed["turns"][0]["id"] == running
                and resumed["log"] == ref.hello["log_id"]
            )
            resumed = step(probe, "reconciled", epoch=resumed["epoch"], command=command)
            assert not resumed["unknown"]
            write(
                fresh,
                step(
                    probe,
                    "send",
                    epoch=resumed["epoch"],
                    command=command_id(),
                    turn=queued,
                    item=command_id(),
                    text="queued",
                ),
            )
            state = pump(
                probe,
                fresh,
                lambda s: len(s["turns"]) == 2 and s["result"] == "accepted",
            )
            assert state["turns"][-1]["phase"] == "queued"
            for turn, kind, phase in [
                (queued, "cancel_queued_turn", "cancelled"),
                (running, "interrupt", "settled"),
            ]:
                action = step(
                    probe,
                    "cancel",
                    epoch=state["epoch"],
                    command=command_id(),
                    turn=turn,
                )
                (request,) = FrameReader().push(bytes.fromhex(action["wire"]))
                assert request["body"]["command"]["type"] == kind
                write(fresh, action)
                state = pump(
                    probe,
                    fresh,
                    lambda s, turn=turn, phase=phase: (
                        s["result"] == "accepted"
                        and any(
                            t["id"] == turn and t["phase"] == phase for t in s["turns"]
                        )
                    ),
                )
            actual = await view.until(settled(running), live=True)
            assert actual.thread["turns"][-1]["state"]["phase"] == "cancelled"
            assert not state["pending"]
            print(
                "PASS lost reply after real commit, reconnect, queued cancellation and running interrupt"
            )


async def run(server, executable):
    ref = await local(server)
    try:
        route = [os.environ["BOTD_BIN"], "bridge"]
        with (
            process([executable, "test-route", "chief"]) as resolver,
            process(route, server.env) as link,
        ):
            write(link, step(resolver, "open"))
            state = pump(resolver, link, lambda s: s["live"])
            shell = await ref.shell().until(lambda s: bool(s.get("bots")), live=True)
            (chief,) = [bot for bot in shell["bots"] if bot["name"] == "chief"]
            assert (
                state["bot"] == chief["id"]
                and state["thread"] == chief["standing_thread"]
            )
            assert state["log"] == ref.hello["log_id"]
            project = await new_project(ref, server, "blood")
            reader = FrameReader()
            while True:
                data = link.stdout.read1(65536)
                assert data
                state = step(resolver, "feed", data=data.hex())
                assert state["live"] and not state["error"]
                if any(
                    f["type"] == "event" and f["subscription"] == 1
                    for f in reader.push(data)
                ):
                    break
            assert not step(resolver, "lost")["bot"]
            print(
                "PASS operator resolution, real management event, clear on disconnect"
            )
        await check_inventory(ref, project, executable, route, server.env, chief)
        thread = command_id()
        with process([executable, thread]) as before, process(route, server.env) as raw:
            write(raw, step(before, "open"))
            empty = pump(before, raw, lambda s: s["live"])
            assert empty["version"] == 0 and not empty["exists"]
            assert not step(
                before,
                "send",
                epoch=empty["epoch"],
                command=command_id(),
                turn=command_id(),
                item=command_id(),
                text="early",
            )["wire"]
            await create_thread(
                ref, project, "Blood", thread, permission_mode="approval_required"
            )
            created = pump(before, raw, lambda s: s["live"] and s["exists"])
            assert created["version"] > 0
            print(
                "PASS empty stream before creation, disabled send and fresh snapshot after creation"
            )
        with (
            process([executable, thread]) as probe,
            process(route, server.env) as bridge,
        ):
            hello = step(probe, "open")
            assert bytes.fromhex(hello["wire"]) == encode_frame(
                {"type": "hello", "protocol": 1, "client": "botlib-blood 0.1.0"}
            )
            write(bridge, hello)
            ready = pump(probe, bridge, lambda s: s["live"])
            turn = command_id()
            sent = step(
                probe,
                "send",
                epoch=ready["epoch"],
                command=command_id(),
                turn=turn,
                item=command_id(),
                text="approval: clean up",
            )
            assert sent["wire"]
            write(bridge, sent)
            waiting = pump(
                probe, bridge, lambda s: s["pending"] and s["result"] == "accepted"
            )
            request = waiting["pending"][0]
            view = ref.thread(thread)
            actual = await view.until(
                lambda t: any(not r.get("resolution") for r in t.thread["requests"]),
                live=True,
            )
            original = next(
                r for r in actual.thread["requests"] if not r.get("resolution")
            )
            assert request["id"] == original["id"]
            assert (
                request["options"][0]["id"] == original["details"]["options"][0]["id"]
            )
            choice = {"id": request["id"], "option": request["options"][0]["id"]}
            assert not step(
                probe, "answer", epoch=ready["epoch"], command=command_id(), **choice
            )["wire"]
            answer = step(
                probe, "answer", epoch=waiting["epoch"], command=command_id(), **choice
            )
            assert answer["wire"]
            write(bridge, answer)
            final = pump(
                probe,
                bridge,
                lambda s: (
                    s["turns"][-1]["phase"] == "settled" and s["result"] == "accepted"
                ),
            )
            reference = await view.until(settled(turn), live=True)
            assert not final["pending"]
            assert any(
                r["id"] == choice["id"] and r["option"] == choice["option"]
                for r in final["resolved"]
            )
            assert final["version"] == reference.stream["version"]
            assert [i["id"] for i in final["items"]] == [
                i["id"] for i in reference.thread["items"]
            ]
            print(
                "PASS hello, subscribe, send, pending approval, stale refusal, answer, settled"
            )
            step(probe, "lost")
            with process(route, server.env) as fresh:
                write(fresh, step(probe, "open"))
                restored = pump(probe, fresh, lambda s: s["live"])
                for key in ("items", "turns", "pending", "resolved", "version"):
                    assert restored[key] == final[key], key
                print("PASS reconnect snapshot agrees with folded state")
        await check_stream(ref, project, executable, route, server.env)
        await check_loss_and_cancel(ref, project, executable, route, server.env)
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
