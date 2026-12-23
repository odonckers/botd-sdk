# @botd/client

A TypeScript client for [botd](https://github.com/odonckers/botd)'s wire protocol. Connect to botd on this machine or another, keep live views of its sessions, bots and tasks, and send commands. Node 22.6 or newer.

```ts
import { connect } from "@botd/client";

const client = await connect(); // the default host in botd's config.toml

for await (const view of client.shell()) {
  for (const thread of view.value?.threads ?? []) console.log(thread.status, thread.title);
}
```

[`examples/`](./examples) has a session watcher and a script that starts a session and prints the reply as it streams.

## Connecting

`connect()` reads `[hosts]` from botd's `config.toml` (`$XDG_CONFIG_HOME/botd/config.toml`) and tries the host's routes in order. With no options it uses the host marked `default`, else `local`, which is this machine's socket.

```ts
await connect({ host: "nas" }); // [hosts.nas] in config.toml
await connect({ routes: [{ kind: "bridge", command: ["ssh", "nas", "botd", "bridge"] }] });
await connect({ routes: [{ kind: "socket", path: "/run/user/1000/botd/server.sock" }] });
```

A `bridge` route runs a command and uses its standard input and output as the connection, so botd on another machine is reachable over SSH or Tailscale SSH. The TypeScript client skips `tcp` routes because it lacks paired TLS support.

The client starts nothing you did not ask for. To start botd when a socket route finds none, pass the command: `connect({ autostart: ["botd", "serve"] })`.

Once connected, the client stays connected: it answers heartbeats, reconnects with capped, jittered backoff, and resubscribes every open view. `client.status` and `client.onStatus()` say where it stands.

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

A view folds each event into the snapshot it started from. When an event does not follow the last one, the server asks for a resync, or the event is one the package does not fold itself, the view takes a fresh snapshot.

## Requests and commands

```ts
const info = await client.request({ method: "describe_server" }); // typed: ServerInfo
const outcome = await client.command({
  method: "thread_command",
  thread,
  command: { type: "send_message", turn: commandId(), item: commandId(), message: { text: "Run the tests." } },
});
```

`request` sends any request and resolves with its typed answer. `command` does the same for a request that carries a command id: it mints a version 7 id, and when the connection drops before the answer it retries under the same id only while the route, server name, log and role stay the same. A change to any of them or a 30-second timeout raises `BotdError` with code `outcome_unknown` and the original `commandId`. Check the outcome on the original server before retrying. Presence reports and notifier registrations are never replayed automatically.

Every failure is a `BotdError` with a `code`: the protocol's error codes, and `unreachable`, `not_connected`, `outcome_unknown` and `closed` from the client.

## Types

Every frame is typed from botd's JSON Schema at the commit in [`../protocol/SOURCE`](../protocol/SOURCE). `npm run protocol` regenerates `src/types.ts`.

## Integration tests

With PostgreSQL 16 or newer available, run `BOTD_BIN=/path/to/botd npm test` as a non-root user. The fixture starts `botd serve` in a temporary home and uses the [recorded Claude turns](../testing/claude/README.md). For split binaries at the pinned protocol revision, also set `BOT_BIN=/path/to/bot`.
