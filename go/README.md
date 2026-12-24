# botd for Go

A Go client for [botd](https://github.com/odonckers/botd)'s wire protocol. Connect to botd on this machine or another, keep live views of its sessions, bots and tasks, and send commands. Go 1.24 or newer.

```sh
go get github.com/odonckers/botlib/go/botd@latest
```

```go
client, err := botd.Connect(ctx, botd.Options{}) // the default host in botd's config.toml
if err != nil {
	return err
}
defer client.Close()

shell := client.Shell()
for {
	changed := shell.Changed()
	if now := shell.Get(); now.Sync == botd.Live {
		for _, t := range now.Value.Threads {
			fmt.Println(t.Status, t.Title)
		}
	}
	<-changed
}
```

[`examples/`](./examples) has a session watcher and a program that starts a session and prints the reply as it streams.

The package is `github.com/odonckers/botlib/go/botd`. Frame types are in `github.com/odonckers/botlib/go/protocol`. Everything is safe for concurrent use.

## Connecting

`botd.Connect` reads `[hosts]` from botd's `config.toml` (`$XDG_CONFIG_HOME/botd/config.toml`) and tries the host's routes in order. With empty options it uses the host marked `default`, else `local`, which is this machine's socket.

```go
botd.Connect(ctx, botd.Options{Host: "nas"}) // [hosts.nas] in config.toml
botd.Connect(ctx, botd.Options{Routes: []botd.Route{botd.BridgeRoute("ssh", "nas", "bot", "bridge")}})
botd.Connect(ctx, botd.Options{Routes: []botd.Route{botd.SocketRoute("/run/user/1000/botd/server.sock")}})
```

A bridge route runs a command and uses its standard input and output as the connection, so botd on another machine is reachable over SSH or Tailscale SSH. TCP routes are skipped until botd listens on TCP.

The client starts nothing you did not ask for. To start botd when a socket route finds none, pass the command: `botd.Options{Autostart: []string{"botd"}}`.

Once connected, the client stays connected: it sends heartbeats, reconnects with capped, jittered backoff, and resubscribes every open view. `client.Status()` says where it stands, and `client.StatusChanged()` closes when that changes.

## Views

`client.Shell()` follows projects, sessions, bots, tasks and the decision queue. `client.Thread(id)` follows one thread: its latest turns, every event after, and the text still streaming, as a `ThreadState`.

`view.Get()` returns a `Snapshot`: the `Value` (nil until the first snapshot), the `Sync` state (`Syncing`, `Live`, `Stale` or `Failed`) and the `Sequence` folded in. A stale view keeps its last value during a disconnect. If the route, server name, role or log changes on reconnect, or the client cannot recognize the role, the client clears the cached value and sequence before reporting a connected status and requests a fresh snapshot. A failed subscription also clears both. A reconnect refused with `forbidden` or `unauthenticated` clears all open views before reporting the disconnect. `view.Changed()` returns a channel that closes on the next change. `view.Until(ctx, ready)` waits for a condition, and `view.Reached(ctx, answer.Through)` waits until a command's effect is in the view. `view.Close()` ends the subscription.

A view folds each event into the snapshot it started from. When an event does not follow the last one, the server asks for a resync, or an inbox or decision event arrives, the view takes a fresh snapshot. Values are never changed in place, so a value you hold stays as it was.

## Requests and commands

```go
info, err := client.Request(ctx, protocol.RequestBody{Method: "describe_server"})

command, _ := json.Marshal(map[string]any{
	"type": "send_message", "turn": botd.NewCommandID(), "item": botd.NewCommandID(),
	"message": map[string]any{"text": "Run the tests."},
})
answer, err := client.Command(ctx, protocol.RequestBody{
	Method: "thread_command", Thread: thread, Command: command,
}, botd.CommandOptions{})
```

`Request` sends any request and returns its answer. `Command` does the same for a request that carries a command id: it mints a version 7 id, and when the connection drops before the answer it sends the command again under the same id, so botd runs it once. Retries stop after 30 seconds or if the route, server name, role or log changes. An unrecognized role or an authentication or permission refusal on reconnect also stops retries. New commands fail with `not_connected` after a refusal until a connection succeeds. The returned `*botd.Error` has code `outcome_unknown` and the original `CommandID`. Check the outcome on the original server before retrying there with `botd.CommandOptions{ID: ...}`.

Every failure from botd or the connection is an `*botd.Error` with a `Code`: the protocol's error codes, and `unreachable`, `not_connected`, `outcome_unknown` and `closed` from the client. `botd.IsCode(err, "forbidden")` checks one.

## Types

`protocol` is generated from botd's JSON Schema at the commit in [`../protocol/SOURCE`](../protocol/SOURCE). JSON Schema's tagged unions have no Go equivalent, so a union is one struct with every variant's fields, and its tag (`Type`, `Kind` or `Method`) says which variant it is. A field two variants spell with different types is a `json.RawMessage`. `go generate ./...` regenerates it.

## Integration tests

Run `BOTD_BIN=/path/to/botd go test -race -count=1 ./...` with PostgreSQL 16 or newer on PATH as a non-root user. The tests start a disposable daemon and use recorded Claude turns. Set `BOT_BIN=/path/to/bot` as well when testing the older split binaries.
