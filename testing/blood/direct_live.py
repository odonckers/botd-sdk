"""Drive Blood directly against an isolated botd and compare with Python."""

import asyncio
import shutil
import sys

from botd import command_id
from direct import poll
from replay import process, step
from tests.test_botd import Server, create_thread, local, new_project, settled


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
            for key in ("log", "thread", "items", "turns", "version", "pending"):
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
