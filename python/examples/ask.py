"""Starts a session in a folder, sends it a message, and prints the reply as it streams.

python examples/ask.py <folder> <message>
"""

import asyncio
import os
import sys

import botd
from botd import command_id


async def main(folder: str, text: str) -> None:
    async with await botd.connect(name="ask example") as client:
        project, root = command_id(), os.path.abspath(folder)
        create = {"type": "create", "root": root, "title": root}
        await client.command({"method": "project_command", "project": project, "command": create})

        defaults = (await client.request({"method": "describe_server"}))["defaults"]
        thread = command_id()
        create = {
            "type": "create",
            "project": project,
            "title": text[:60],
            "profile": defaults["profile"],
            "model": defaults["model"],
            "permission_mode": defaults["permission_mode"],
        }
        await client.command({"method": "thread_command", "thread": thread, "command": create})
        turn = command_id()
        message = {"type": "send_message", "turn": turn, "item": command_id(), "message": {"text": text}}
        await client.command({"method": "thread_command", "thread": thread, "command": message})

        printed = 0
        async for view in client.thread(thread):
            state = view.value
            if state is None or state.thread is None:
                continue
            said = [
                i["content"]["harness"]["text"]
                for i in state.thread["items"]
                if i["turn"] == turn and i["content"].get("harness", {}).get("kind") == "assistant_message"
            ]
            said += [s.text for s in state.streaming if s.turn == turn and s.channel == "assistant_text"]
            reply = "\n\n".join(said)
            print(reply[printed:], end="", flush=True)
            printed = len(reply)
            if any(t["id"] == turn and t["state"]["phase"] == "settled" for t in state.thread["turns"]):
                break
        print()


asyncio.run(main(*(sys.argv[1:3] + [".", "Say hello."][len(sys.argv[1:3]) :])))
