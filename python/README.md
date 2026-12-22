# botd

A Python client for [botd](https://github.com/odonckers/botd)'s wire protocol. Connect to botd on this machine or another, keep live views of its sessions, bots and tasks, and send commands. Python 3.11 or newer, with nothing else to install.

```python
import asyncio
import botd


async def main():
    async with await botd.connect() as client:  # the default host in botd's config.toml
        async for view in client.shell():
            for thread in (view.value or {}).get("threads", []):
                print(thread["status"], thread["title"])


asyncio.run(main())
```

[`examples/`](./examples) has a session watcher and a script that starts a session and prints the reply as it streams.

The client is built on `asyncio`. Frames are plain dicts, typed as `TypedDict`s in `botd.types` for your editor.

## Connecting

`botd.connect()` reads `[hosts]` from botd's `config.toml` (`$XDG_CONFIG_HOME/botd/config.toml`) and tries the host's routes in order. With no arguments it uses the host marked `default`, else `local`, which is this machine's socket.

```python
await botd.connect(host="nas")  # [hosts.nas] in config.toml
await botd.connect(routes=[{"kind": "bridge", "command": ["ssh", "nas", "botd", "bridge"]}])
await botd.connect(routes=[{"kind": "socket", "path": "/run/user/1000/botd/server.sock"}])
```

Use `async with await botd.connect(...)` to wait up to one second for the active bridge to exit during shutdown. A `bridge` route runs a command and uses its standard input and output as the connection, so botd on another machine is reachable over SSH or Tailscale SSH. The general client skips TCP routes. Paired guests use the explicit TLS API below.

For older split binaries use `bot bridge` and start the daemon with bare `botd`. The client starts nothing you did not ask for. To start botd when a socket route finds none, pass the command: `botd.connect(autostart=["botd", "serve"])`.

Once connected, the client stays connected: it answers heartbeats, reconnects with capped, jittered backoff, and resubscribes every open view. `client.status` and `client.on_status()` say where it stands.

## Views

`client.shell()` follows projects, sessions, bots, tasks and the decision queue. `client.thread(id)` follows one thread: its latest turns, every event after, and the text still streaming, as a `ThreadState`.

A `View` has a `value`, a `sync` state (`syncing`, `live`, `stale` or `failed`) and the `sequence` it has folded. A stale view keeps its last value during a disconnect. If the route, server name, log or role changes on reconnect, the client clears the value and cursor before reporting a connected status and requests a fresh snapshot. A pending command stops retrying across that change and returns its original id with `outcome_unknown`. A refused subscription also clears both, even when the role is unchanged. Read it with `async for view in client.shell()`, `view.on_change(fn)`, or `await view.until(lambda value: ...)`. `await view.reached(outcome["through"])` waits until a command's effect is in the view. `view.close()` ends the subscription.

A view folds each event into the snapshot it started from. When an event does not follow the last one, the server asks for a resync, or an inbox or decision event arrives, the view takes a fresh snapshot.

## Requests and commands

```python
info = await client.request({"method": "describe_server"})
outcome = await client.command(
    {
        "method": "thread_command",
        "thread": thread,
        "command": {
            "type": "send_message",
            "turn": botd.command_id(),
            "item": botd.command_id(),
            "message": {"text": "Run the tests."},
        },
    }
)
```

`request` sends any request and returns its answer. `command` does the same for a request that carries a command id: it mints a version 7 id, and when the connection drops before the answer it sends the command again under the same id, so botd runs it once. After 30 seconds it raises a `BotdError` whose `code` is `outcome_unknown` and whose `command_id` is the id to send it again under: `client.command(body, id=...)`.

Every failure is a `BotdError` with a `code`: the protocol's error codes, and `unreachable`, `not_connected`, `outcome_unknown` and `closed` from the client.

## Types

`botd.types` is generated from botd's JSON Schema at the commit in [`../protocol/SOURCE`](../protocol/SOURCE). `python scripts/protocol.py` regenerates it.

## Integration tests

With PostgreSQL 16 or newer installed, run `BOTD_BIN=/path/to/botd uv run pytest tests/test_botd.py` as a non-root user. The fixture starts `botd serve` in a temporary home and runs `botd new` against its local socket. For the split binaries at the pinned protocol revision, also set `BOT_BIN=/path/to/bot`. The tests use the [recorded Claude turns](../testing/claude/README.md) and check that replaying a command after restart preserves the original result and thread history.

## Reviewed guest proposals

For a daemon supporting guest proposals, supply the server name, address, certificate fingerprint and token from the same trusted pairing. Keep the token in secure storage. The operator supplies an unused command UUID and the permitted bot UUID. This optional wire extension is separate from the generated base protocol.

```python
guest = botd.Guest("nas", host, port, fingerprint=fingerprint, token=token)
contacts = await guest.contact_directory()
await guest.propose_task(command, bot_uuid, prompt)
# After the owner separately approves inference and disclosure
answer = await guest.read_proposal_answer(command, bot_uuid)
```

Each call uses one fresh TLS 1.3 connection to the pinned daemon. There is no automatic retry, alternate route or background job. A receipt acknowledges submission only. A refusal to read can mean the answer is still private. If submission returns `outcome_unknown` or is cancelled, reconcile with the owner. Only retry explicitly with the same credential, server, command, bot and exact text. Treat answers as untrusted text. This interface cannot run tools or approve work.
