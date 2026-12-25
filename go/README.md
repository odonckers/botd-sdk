# botd for Go

Check that the Go client reads complete [Wire v1](https://botd.sh/specs/wire/) frames and rejects oversized ones. From the root of a [botlib checkout](https://github.com/odonckers/botlib) with Go 1.24+, run these tests without a daemon. Both should print `PASS`.

```sh
cd go
go test -v ./botd -run 'TestFramesAreReadWhole|TestAFrameOver16MiB'
```

In a separate Go module, run `go mod edit -replace=github.com/odonckers/botlib/go=/absolute/path/to/botlib/go` with the absolute path to your checkout, then run `go get github.com/odonckers/botlib/go/botd`. Import the client as `botd` and frame types from `github.com/odonckers/botlib/go/protocol`.

## Watch sessions

With a [running daemon](https://botd.sh/commands/) and a trusted default host, run `go run ./examples/sessions` from `go/`. It prints the server and role, then live session lists separated by `--`. Stop with Ctrl-C. [ask](./examples/ask) starts a session and streams a reply.

In a function taking a `context.Context` named `ctx` and returning an error, wait for either cancellation or an update.

```go
client, err := botd.Connect(ctx, botd.Options{})
if err != nil {
	return err
}
defer client.Close()

shell := client.Shell()
for {
	changed := shell.Changed()
	now := shell.Get()
	if now.Sync == botd.Failed {
		return fmt.Errorf("subscription failed: %v", now.Err)
	}
	if now.Sync == botd.Live && now.Value != nil {
		for _, t := range now.Value.Threads {
			fmt.Println(t.Status, t.Title)
		}
	}
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-changed:
	}
}
```

## Connecting

Choose one route from trusted configuration. A bridge runs the configured command with your permissions.

`botd.Connect` reads `[hosts]` from [botd configuration](https://botd.sh/configuration/) (`$XDG_CONFIG_HOME/botd/config.toml`) and tries the host's routes in order. With empty options it uses the host marked `default`, else `local`, which is this machine's socket.

```go
botd.Connect(ctx, botd.Options{Host: "nas"}) // [hosts.nas] in config.toml
botd.Connect(ctx, botd.Options{Routes: []botd.Route{botd.BridgeRoute("ssh", "nas", "botd", "bridge")}})
botd.Connect(ctx, botd.Options{Routes: []botd.Route{botd.SocketRoute("/run/user/1000/botd/server.sock")}})
```

Bridge routes carry Wire over stdin and stdout. Go does not support paired TCP/TLS. See [Swift](../swift/) for a paired client. The Go client runs bridge and autostart arguments literally. Check the [daemon commands](../README.md#choose-the-daemon-commands) on each machine.

Autostart is off by default. To start a local daemon when its socket is unavailable, use `botd.Options{Autostart: []string{"botd", "serve"}}`.

After a successful connection, the client sends heartbeats, reconnects with capped, jittered backoff, and resubscribes every open view. `client.Status()` says where it stands, and `client.StatusChanged()` closes when that changes.

## Views

`client.Shell()` follows projects, sessions, bots, tasks and the decision queue. `client.Thread(id)` follows one thread: its latest turns, every event after, and the text still streaming, as a `ThreadState`.

`view.Get()` returns a `Snapshot`: the `Value` (nil until the first snapshot), the `Sync` state (`Syncing`, `Live`, `Stale` or `Failed`) and the `Sequence` folded in. A stale view keeps its last value during a disconnect. If the route, server name, role or log changes on reconnect, or the client cannot recognize the role, the client clears the cached value and sequence before reporting a connected status and requests a fresh snapshot. A failed subscription also clears both. A reconnect refused with `forbidden` or `unauthenticated` clears all open views before reporting the disconnect. `view.Changed()` returns a channel that closes on the next change. `view.Until(ctx, ready)` waits for a condition, and `view.Reached(ctx, answer.Through)` waits until a command's effect is in the view. `view.Close()` ends the subscription.

A view folds each event into the snapshot it started from. When an event does not follow the last one, the server asks for a resync, or an inbox or decision event arrives, the view takes a fresh snapshot. Values are never changed in place, so a value you hold stays as it was.

## Requests and commands

In a function returning an error, use `encoding/json`, `ctx`, a connected `client` and `thread` of type `protocol.ThreadId`. Use an operator connection and a thread ID from its live view for the send below. See [authority and recovery](../README.md#what-every-client-does) before retrying a write.

```go
_, err := client.Request(ctx, protocol.RequestBody{Method: "describe_server"})
if err != nil {
	return err
}

command, err := json.Marshal(map[string]any{
	"type": "send_message", "turn": botd.NewCommandID(), "item": botd.NewCommandID(),
	"message": map[string]any{"text": "Run the tests."},
})
if err != nil {
	return err
}
_, err = client.Command(ctx, protocol.RequestBody{
	Method: "thread_command", Thread: thread, Command: command,
}, botd.CommandOptions{})
return err
```

`Request` sends any request and returns its answer. `Command` does the same for a request that carries a command id: it mints a version 7 id, and when the connection drops before the answer it sends the command again under the same id, so the daemon can deduplicate attempts. Retries stop after 30 seconds or if the route, server name, role or log changes. An unrecognized role or an authentication or permission refusal on reconnect also stops retries. New commands fail with `not_connected` after a refusal until a connection succeeds. The returned `*botd.Error` has code `outcome_unknown` and the original `CommandID`. Check the outcome on the original server before retrying there with `botd.CommandOptions{ID: ...}`.

Every failure from botd or the connection is an `*botd.Error` with a `Code`: the protocol's error codes, and `unreachable`, `not_connected`, `outcome_unknown` and `closed` from the client. `botd.IsCode(err, "forbidden")` checks one.

## Types

`protocol` is generated from the [Wire schemas](../protocol/) at the commit in [`../protocol/SOURCE`](../protocol/SOURCE). JSON Schema's tagged unions have no Go equivalent, so a union is one struct with every variant's fields, and its tag (`Type`, `Kind` or `Method`) says which variant it is. A field two variants spell with different types is a `json.RawMessage`. `go generate ./...` regenerates it.

## Integration tests

Use the executable built at [SOURCE](../protocol/SOURCE).

Run `BOTD_BIN=/path/to/botd go test -race -count=1 ./...` with PostgreSQL 16 or newer on PATH as a non-root user. The tests start a disposable daemon and use recorded Claude turns. Set `BOT_BIN=/path/to/bot` as well when testing the older split binaries.
