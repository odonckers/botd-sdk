# Blood Wire client

Blood 0.0.22, package `botlib`, repository subdirectory `blood`. No capabilities or external packages. Pin a reviewed commit with `Dep { name: "botlib", source: .Git { url: "https://github.com/odonckers/botlib.git", rev: "<commit>", path: "blood" } }`. Run `blood pkg lock`. Namespaces are fully qualified.

The public SDK frames [Wire v1](../protocol/) on a byte stream. `botlib.Reader.new().read(chunk)` decodes envelopes. Keep a reader per connection, check `failed` after reads and `complete()` at EOF. `botlib.hello()`, `attach`, `credit`, `detach`, `heartbeat`, `send_message`, `cancel` and `answer` produce big-endian length-prefixed UTF-8 JSON. This subset does not implement pairing or authenticate hosts.

## Shared thread client

Have the application open a trusted bridge route (currently `botd bridge`). Keep stdout binary and stderr separate. The shared client below handles framing itself.

```blood
let c = botlib.client.open(thread)
let first = c.start()
let next = c.feed(chunk)
```

Write each nonempty result's `.view_of()` fully in order, starting with the hello before reading any bytes. Send `botlib.heartbeat()` after `c.host.heartbeat_ms` idle milliseconds once connected. Close on three missed beats, `c.closed`, EOF or write failure. Call `c.lost()`, discard outstanding reads and start again on a new bridge. A gap triggers a fresh subscription. Reconnect always requests a full snapshot.

Render `c.items`, `c.streaming`, `c.turns`, `c.contact` and `c.pending` as untrusted data. Only act when `c.live` and `c.inflight.is_empty()`. Capture `c.epoch` with the displayed action. Supply distinct fresh UUIDv7 strings for command, turn and item on send.

- `c.send(epoch, command, turn, item, text)` queues a message.
- `c.answer(epoch, command, id, option)` takes a pending ID and offered option ID. An empty option list is read-only.
- `c.cancel(epoch, command, turn)` requests cancellation or interruption based on the observed phase.

Empty action output means no write. Only botd commits decisions, grants authority, persists history and schedules work. Wait for the daemon's events. Check `c.error`, `c.result` and `c.unknown` (last uncertain command ID). Reconcile uncertain outcomes on the original daemon before taking another action. No automatic command replay.

## Verify

From the repository root with Blood 0.0.22 and Clang 16 or newer, run:

```sh
blood check
blood test --engine vm
blood lint
blood build probe.main --dev -o ./wire-probe
export BOTD_BIN=/absolute/path/to/botd
(cd python && uv sync --locked && PYTHONPATH=. uv run python ../testing/blood/live.py ../wire-probe)
```

Use an executable built at [SOURCE](../protocol/SOURCE), PostgreSQL 16+ on PATH and a non-root account. The native test driver uses a disposable Rust daemon and the repository's synthetic Claude harness. It compares pending approval and settled state with the Python SDK. The driver protocol is test-only.

## Transition and rollback

The Rust bridge is temporary. Qualify its Blood replacement independently for byte-stream parity, route isolation, cancellation, heartbeat timeouts and disconnects. Keep credential storage, certificate pinning, pairing, TLS and database authentication in trusted Rust until each replacement passes security and interoperability review. The daemon must independently qualify persistence, authorization, scheduling and recovery. To roll back, remove this dependency and use the existing client and daemon. No storage migration is involved.
