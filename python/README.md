# botd

Check that you can import the Python client and read a [Wire v1](https://botd.sh/specs/wire/) frame. From the root of a [botlib checkout](https://github.com/odonckers/botlib), use Python 3.11+ and [uv](https://docs.astral.sh/uv/) in a POSIX shell. This installs the local package in `.venv` and prints `Wire v1 hello OK` without contacting a daemon.

```sh
cd python
uv sync --locked
.venv/bin/python - <<'PY'
import botd

hello = {"type": "hello", "protocol": botd.PROTOCOL, "client": "example"}
assert botd.FrameReader().push(botd.encode_frame(hello)) == [hello]
print("Wire v1 hello OK")
PY
```

For a separate project, run `uv venv` in its empty directory, then `uv pip install /absolute/path/to/botlib/python`. Use `.venv/bin/python` there to import `botd`.

## Count live threads

Complete the [package setup](#botd) and stay in `python/`. Start a [local daemon](https://botd.sh/commands/) in another terminal under the same user. This read-only watcher uses the default Unix socket directly. It counts the threads visible to this connection, including idle threads. For example, a shell with one standing thread prints `Live threads: 1`. Stop with Ctrl-C.

```sh
.venv/bin/python -u - <<'PY'
import asyncio
import botd

async def main():
    async with await botd.connect(routes=[{"kind": "socket"}]) as client:
        async for view in client.shell():
            if view.sync == "failed":
                raise SystemExit(f"Subscription refused: {view.error}")
            if view.sync != "live" or view.value is None:
                print(f"Count unavailable ({view.sync})")
                continue
            print("Live threads:", len(view.value["threads"]))

try:
    asyncio.run(main())
except botd.BotdError as error:
    raise SystemExit(error.code)
except KeyboardInterrupt:
    pass
PY
```

If the first connection reports `unreachable`, check the daemon and socket path and run the watcher again. After a disconnect, `stale` hides the cached count until the subscription is live again. A refusal ends the watcher. Check the role before subscribing again.

Use [sessions.py](./examples/sessions.py) for titles and [ask.py](./examples/ask.py) to start a session and stream a reply. Frames are dictionaries typed in `botd.types`.

## Connecting

Choose one route from trusted configuration. A bridge runs the configured command with your permissions.

`botd.connect()` reads `[hosts]` from [botd configuration](https://botd.sh/configuration/) (`$XDG_CONFIG_HOME/botd/config.toml`) and tries the host's routes in order. With no arguments it uses the host marked `default`, else `local`, which is this machine's socket.

```python
await botd.connect(host="nas")  # [hosts.nas] in config.toml
await botd.connect(routes=[{"kind": "bridge", "command": ["ssh", "nas", "botd", "bridge"]}])
await botd.connect(routes=[{"kind": "socket", "path": "/run/user/1000/botd/server.sock"}])
```

Use `async with await botd.connect(...)` to wait up to one second for the active bridge to exit during shutdown. Bridge routes carry Wire over stdin and stdout. The general client skips TCP routes. Paired guests use the explicit TLS API below.

Autostart is off by default. To start a local daemon when its socket is unavailable, use `botd.connect(autostart=["botd", "serve"])`.

After a successful connection, the client answers heartbeats, reconnects with capped, jittered backoff, and resubscribes every open view. `client.status` and `client.on_status()` say where it stands.

## Views

`client.shell()` follows projects, sessions, bots, tasks and the decision queue. `client.thread(id)` follows one thread: its latest turns, every event after, and the text still streaming, as a `ThreadState`.

A `View` has a `value`, a `sync` state (`syncing`, `live`, `stale` or `failed`) and the `sequence` it has folded. A stale view keeps its last value during a disconnect. If the route, server name, log or role changes on reconnect, the client clears the value and cursor before reporting a connected status and requests a fresh snapshot. A pending command stops retrying across that change and returns its original id with `outcome_unknown`. A refused subscription also clears both, even when the role is unchanged. Read it with `async for view in client.shell()`, `view.on_change(fn)`, or `await view.until(lambda value: True, live=True)`. `await view.reached(outcome["through"])` waits until a command's effect is in the view. `view.close()` ends the subscription.

A view folds each event into the snapshot it started from. When an event does not follow the last one, the server asks for a resync, or an inbox or decision event arrives, the view takes a fresh snapshot.

## Requests and commands

Use an operator connection and a thread ID from its live view for the send below. See [authority and recovery](../README.md#what-every-client-does) before retrying a write.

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

`request` sends any request and returns its answer. `command` does the same for a request that carries a command id: it mints a version 7 id, and when the connection drops before the answer it sends the command again under the same id, so the daemon can deduplicate attempts. If the default 30-second retry window expires, it raises a `BotdError` whose `code` is `outcome_unknown` and whose `command_id` is the original ID. Verify the outcome on the original daemon before considering `client.command(body, id=...)`.

Protocol errors use a `BotdError` with a `code`: the protocol's error codes, and `unreachable`, `not_connected`, `outcome_unknown` and `closed` from the client.

## Types

`botd.types` is generated from the [Wire schemas](../protocol/) at the commit in [`../protocol/SOURCE`](../protocol/SOURCE). `uv run python scripts/protocol.py` regenerates it.

## Integration tests

Use the executable built at [SOURCE](../protocol/SOURCE).

With PostgreSQL 16 or newer installed, run `BOTD_BIN=/path/to/botd uv run pytest tests/test_botd.py` as a non-root user. The fixture starts `botd serve` in a temporary home and runs `botd new` against its local socket. For split binaries, also set `BOT_BIN=/path/to/bot`. The tests use the [recorded Claude turns](../testing/claude/README.md) and check that replaying a command after restart preserves the original result and thread history.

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
