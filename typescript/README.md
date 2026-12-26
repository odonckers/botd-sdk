# @botd/client

Build the TypeScript client and read a [Wire v1](https://botd.sh/specs/wire/) frame without a daemon. From the root of a [botlib checkout](https://github.com/odonckers/botlib), use Node 22.6+ and npm in a POSIX shell. The package exports its compiled module from `dist/`. This prints `Wire v1 hello OK`.

```sh
cd typescript
npm ci
npm run build
node --input-type=module <<'JS'
import assert from "node:assert/strict";
import { encodeFrame, FrameReader, PROTOCOL } from "@botd/client";

const hello = { type: "hello", protocol: PROTOCOL, client: "example" };
assert.deepEqual(new FrameReader().push(encodeFrame(hello)), [hello]);
console.log("Wire v1 hello OK");
JS
```

In another npm project, run `npm install /absolute/path/to/botlib/typescript` after the build. Use the same imports in an ES module.

## Watch sessions

With a [running daemon](https://botd.sh/commands/) and a trusted default host, run `node --experimental-strip-types examples/sessions.ts` from `typescript/`. It prints the server and role, then live session lists separated by `--`. Stop with Ctrl-C. [ask.ts](./examples/ask.ts) starts a session and streams a reply.

In your app, close the client when you finish watching.

```ts
import { connect } from "@botd/client";

const client = await connect();
try {
  for await (const view of client.shell()) {
    if (view.sync === "failed") throw new Error(view.error);
    if (view.sync !== "live" || !view.value) continue;
    for (const thread of view.value.threads) console.log(thread.status, thread.title);
  }
} finally {
  client.close();
}
```

## Connecting

Choose one route from trusted configuration. A bridge runs the configured command with your permissions.

`connect()` reads `[hosts]` from [botd configuration](https://botd.sh/configuration/) (`$XDG_CONFIG_HOME/botd/config.toml`) and tries the host's routes in order. With no options it uses the host marked `default`, else `local`, which is this machine's socket.

```ts
await connect({ host: "nas" }); // [hosts.nas] in config.toml
await connect({ routes: [{ kind: "bridge", command: ["ssh", "nas", "botd", "bridge"] }] });
await connect({ routes: [{ kind: "socket", path: "/run/user/1000/botd/server.sock" }] });
```

Bridge routes carry Wire over stdin and stdout. The TypeScript client skips `tcp` routes because it lacks paired TLS support.

Autostart is off by default. To start a local daemon when its socket is unavailable, use `connect({ autostart: ["botd", "serve"] })`.

After a successful connection, the client answers heartbeats, reconnects with capped, jittered backoff, and resubscribes every open view. `client.status` and `client.onStatus()` say where it stands.

## Views

`client.shell()` follows projects, sessions, bots, tasks and the decision queue. `client.thread(id)` follows one thread: its latest turns, every event after, and the text still streaming.

A `View` has a `value`, a `sync` state and the `sequence` it has folded:

| `sync`    | Meaning                                                        |
| --------- | -------------------------------------------------------------- |
| `syncing` | Waiting for a snapshot. `value` is the last one known, if any. |
| `live`    | Following the server.                                          |
| `stale`   | The connection dropped. `value` is what was last known.        |
| `failed`  | The server refused the subscription. `error` says why.         |

On reconnect, a change of route, server name, log or role clears the value and cursor before the client reports a connected status. The view then requests a fresh snapshot. A refused subscription clears both fields even if the role stayed the same.

Read it with `for await (const view of client.shell())`, `view.onChange(fn)`, or `await view.until((value) => ...)`. `view.reached(outcome.through)` waits until a command's effect is in the view. `view.close()` ends the subscription.

A thread view applies events in version order. An unknown event kind at the next version advances the thread version without requesting a snapshot. A version gap or a server request to resync triggers a fresh snapshot.

For an existing thread, the client also requests a fresh snapshot for inbox changes (`inbox_queued`, `inbox_dropped`, or `turn_queued` with `carries`) and decisions (`decision_raised`, `decision_answered`, or `decision_withdrawn`).

## Requests and commands

In an ES module with a connected `client`, use an operator connection and a thread ID from its live view for the send below. See [authority and recovery](../README.md#what-every-client-does) before retrying a write.

```ts
import { commandId } from "@botd/client";

const info = await client.request({ method: "describe_server" }); // typed: ServerInfo
const outcome = await client.command({
  method: "thread_command",
  thread,
  command: { type: "send_message", turn: commandId(), item: commandId(), message: { text: "Run the tests." } },
});
```

`request` sends any request and resolves with its typed answer. `command` does the same for a request that carries a command id: it mints a version 7 id, and when the connection drops before the answer it retries under the same id only while the route, server name, log and role stay the same. A change to any of them or a 30-second timeout raises `BotdError` with code `outcome_unknown` and the original `commandId`. Check the outcome on the original server before retrying. Presence reports and notifier registrations are never replayed automatically.

Protocol errors use a `BotdError` with a `code`: the protocol's error codes, and `unreachable`, `not_connected`, `outcome_unknown` and `closed` from the client.

## Types

Every frame is typed from the [Wire schemas](../protocol/) at the commit in [`../protocol/SOURCE`](../protocol/SOURCE). `npm run protocol` regenerates `src/types.ts`.

## Integration tests

Use the executable built at [SOURCE](../protocol/SOURCE).

With PostgreSQL 16 or newer available, run `BOTD_BIN=/path/to/botd npm test` as a non-root user. The fixture starts `botd serve` in a temporary home and uses the [recorded Claude turns](../testing/claude/README.md). For split binaries, also set `BOT_BIN=/path/to/bot`.
