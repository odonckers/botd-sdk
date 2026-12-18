"""Prints botd's sessions, then again each time one changes.

python examples/sessions.py [host]
"""

import asyncio
import sys

import botd


async def main() -> None:
    async with await botd.connect(host=(sys.argv[1:] or [None])[0], name="sessions example") as client:
        print(f"connected to {client.hello['server']} as {client.hello['role']}")
        async for view in client.shell():
            if view.sync != "live" or view.value is None:
                continue
            for thread in view.value["threads"]:
                print(f"{thread['status']:<8} {thread['title']}")
            print("--")


asyncio.run(main())
