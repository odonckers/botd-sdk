"""Drive Blood directly against an isolated botd and compare with Python."""

import asyncio
import shutil
import sys

from botd import command_id
from direct import poll
from replay import process, step
from tests.test_botd import Server, create_thread, local, new_project, settled


async def manage(ref, args, project, chief):
    info = await ref.request({"method": "describe_server"})
    defaults = info["defaults"]
    thread = command_id()
    fields = {
        "title": "Hudson Highlands",
        "model": defaults["model"]["model"],
        "profile": defaults.get("profile") or info["profiles"][0]["profile"],
    }
    with process([*args, "local", "--inventory"]) as probe:
        step(probe, "open")
        before = poll(probe, lambda s: s["live"])
        assert any(row["id"] == chief["id"] for row in before["bots"])
        assert not step(
            probe,
            "create",
            epoch=before["epoch"],
            command=command_id(),
            thread=command_id(),
            project=command_id(),
            **fields,
        )["wire"]
        # A competing client wins before the next socket poll.
        taken = await create_thread(ref, project, "Already here")
        assert step(
            probe,
            "create",
            epoch=before["epoch"],
            command=command_id(),
            thread=taken,
            project=project,
            **fields,
        )["wire"]
        refused = poll(probe, lambda s: bool(s["error"]))
        assert refused["live"] and refused["error"] == "already_exists", refused
        original = await ref.thread(taken).until(lambda t: t.thread is not None, live=True)
        assert original.thread["title"] == "Already here"
        assert step(
            probe,
            "create",
            epoch=refused["epoch"],
            command=command_id(),
            thread=thread,
            project=project,
            **fields,
        )["wire"]
        created = poll(
            probe,
            lambda s: (
                s["result"] == "accepted"
                and any(t["id"] == thread for t in s["threads"])
            ),
        )
        step(probe, "reopen", epoch=created["epoch"], thread=thread)
        ready = poll(probe, lambda s: s["live"] and s["exists"])
        assert ready["thread"] == thread and ready["log"] == before["log"]
        turn = command_id()
        assert step(
            probe,
            "send",
            epoch=ready["epoch"],
            command=command_id(),
            turn=turn,
            item=command_id(),
            text="fix the test",
        )["wire"]
        done = poll(
            probe, lambda s: s["turns"] and s["turns"][-1]["phase"] == "settled"
        )
        item = next(i["id"] for i in done["items"] if i["kind"] == "command")
        expected = await ref.request(
            {"method": "item_output", "thread": thread, "item": item}
        )
        assert step(probe, "output", epoch=done["epoch"], item=item)["wire"]
        read = poll(probe, lambda s: s["output_state"] != "pending")
        assert read["output_state"] == "ready" and read["output"] == expected["result"]
        assert not step(probe, "lost")["output_state"]
        step(probe, "open")
        restored = poll(probe, lambda s: s["live"])
        assert restored["thread"] == thread and restored["items"] == done["items"]
        print(
            "PASS direct inventory, unknown project, concurrent create, create, reopen, item output and reconnect"
        )


async def run(server, executable):
    ref = await local(server)
    args = [executable, "--local", server.socket]
    try:
        with process([*args, "local", "chief"]) as probe:
            step(probe, "open")
            ready = poll(probe, lambda s: s["live"])
            shell = await ref.shell().until(lambda s: bool(s.get("bots")), live=True)
            (chief,) = [bot for bot in shell["bots"] if bot["name"] == "chief"]
            assert (
                ready["thread"] == chief["standing_thread"]
                and ready["bot"] == chief["id"]
            )
            assert ready["log"] == ref.hello["log_id"]
            print("PASS direct operator hello and standing thread")

        project = await new_project(ref, server, "direct")
        await manage(ref, args, project, chief)
        thread = await create_thread(
            ref, project, "Direct", permission_mode="approval_required"
        )
        view = ref.thread(thread)
        turn, command = command_id(), command_id()
        with process([*args, thread]) as probe:
            step(probe, "open")
            ready = poll(probe, lambda s: s["live"])
            assert step(
                probe,
                "send",
                epoch=ready["epoch"],
                command=command,
                turn=turn,
                item=command_id(),
                text="approval: hold",
            )["wire"]
            # Do not read the response. Python independently observes this command's turn.
            actual = await view.until(
                lambda t: any(not r.get("resolution") for r in t.thread["requests"]),
                live=True,
            )
            assert actual.thread["turns"][0]["id"] == turn
            lost = step(probe, "lost")
            assert not lost["live"] and lost["unknown"] == command
            step(probe, "open")
            resumed = poll(probe, lambda s: s["live"])
            assert (
                resumed["log"] == ref.hello["log_id"] and resumed["unknown"] == command
            )
            assert len(resumed["turns"]) == 1 and resumed["turns"][0]["id"] == turn
            assert not step(
                probe,
                "send",
                epoch=resumed["epoch"],
                command=command_id(),
                turn=command_id(),
                item=command_id(),
                text="duplicate",
            )["wire"]
            state = step(probe, "reconciled", epoch=resumed["epoch"], command=command)
            assert not state["unknown"]
            request = state["pending"][0]
            assert request["id"] == actual.thread["requests"][0]["id"]
            choice = {
                "command": command_id(),
                "id": request["id"],
                "option": request["options"][0]["id"],
            }
            assert not step(probe, "answer", epoch=ready["epoch"], **choice)["wire"]
            assert step(probe, "answer", epoch=state["epoch"], **choice)["wire"]
            final = poll(
                probe,
                lambda s: (
                    s["result"] == "accepted" and s["turns"][-1]["phase"] == "settled"
                ),
            )
            reference = await view.until(settled(turn), live=True)
            assert (
                not final["pending"] and final["version"] == reference.stream["version"]
            )
            assert [i["id"] for i in final["items"]] == [
                i["id"] for i in reference.thread["items"]
            ]
            print(
                "PASS direct lost reply, blocked replay, reconciliation, approval and settlement"
            )
            server.stop()
            disconnected = poll(probe, lambda s: not s["live"])
            assert disconnected["epoch"] > final["epoch"]
            server.start()
            step(probe, "open")
            restored = poll(probe, lambda s: s["live"])
            for key in (
                "log",
                "thread",
                "items",
                "turns",
                "version",
                "pending",
                "resolved",
            ):
                assert restored[key] == final[key], key
            print("PASS daemon shutdown, restart and identical fresh snapshot")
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
