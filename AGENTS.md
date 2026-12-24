# botlib

Follow [odonckers/conventions](https://github.com/odonckers/conventions) for the rules every odonckers repository shares. This file adds only this project's own.

Client packages for [botd](https://github.com/odonckers/botd)'s wire protocol, one folder per language. The Rust client, `botd-client`, lives in botd and is the reference: these packages keep its behavior and its names, in each language's own style.

`swift/` holds the Swift client, the SwiftPM product `BotdClient`, for an iPhone or Mac app that reaches botd over TCP and TLS after pairing. Its targets share nothing with Bitloop's, so either can move to another repository alone.

`bitloop/` holds the bindings of Bitloop, botd's agent loop, for other languages: a Rust crate, `bitloop-ffi`, exported with UniFFI, and the Swift package `Bitloop`, whose `Package.swift` is at the root. The loop itself is the `botd-loop` crate from [Bitloop](https://github.com/odonckers/bitloop), pinned by version in `bitloop/Cargo.toml`. The bindings wrap it and add no behavior of their own.

## SDK boundary

Keep the public SDKs usable without sibling sources. Test through `typescript/src/index.ts`, `python/src/botd/__init__.py`, `go/botd` and `go/protocol`, and the root Swift product `BotdClient`. Preserve package and wire IDs, Rust fallbacks and trusted credential and TLS handling.

Run the [Wire v1 example](./README.md#try-wire-v1-from-source) and package checks with `BOTD_BIN` unset first. Use `npm ci` and `uv sync --locked` in their respective packages. Schema checks use the checked-in JSON. For integration, set `BOTD_BIN` to the absolute path of the Rust executable built at `protocol/SOURCE`.

## Rules

- Only the wire protocol, or only a model provider. A client package reads no botd file, database or config beyond `[hosts]`, and never shells out to `bot`. The Swift client reads no file at all: the app hands it the credentials pairing returned, and keeps them itself. If it needs something the protocol lacks, that goes into botd's spec first. Bitloop's bindings reach only the provider's `base_url`: no botd file, no daemon, no command, and no tool but the ones the app hands them. A change to the loop goes into Bitloop's `botd-loop` crate first.
- No process of its own. A package opens one connection. It runs a bridge command only when a route names one, and starts botd only when the caller passes an autostart command.
- Types are generated from `protocol/`. To follow botd, copy the schema from a botd commit with `npm run protocol -- --sync <commit>` in `typescript/`, then regenerate every language (`uv run python scripts/protocol.py` in `python/`, `go generate ./...` in `go/`, `python3 swift/scripts/protocol.py` from the root), and commit `protocol/` with the generated files.
- A view folds the events it models exactly. Inbox and decision events take a fresh snapshot instead, and an event kind newer than the package only takes its version, as the protocol says.
- Every package's tests run against a real botd built from `protocol/SOURCE`, with `testing/claude/` first on its `PATH`. A thread view folded from events must equal a fresh snapshot. Bitloop's tests talk to a local fake model server instead, since the bindings never reach botd.

## Commands

TypeScript, in `typescript/`:

- `npm test`: unit and protocol tests. With `BOTD_BIN` set to the combined botd executable, also runs against a real server in a temporary home. botd runs its own PostgreSQL 16 or newer, and refuses to run as root.
- `npm run typecheck`, `npm run build`, `npm run format`.
- `npm run protocol -- --check`: fails when the generated types are stale.

Python, in `python/`, with [uv](https://docs.astral.sh/uv/):

- `uv run pytest`: unit and protocol tests, and with `BOTD_BIN` set, the tests against a real server.
- `uv run ruff check`, `uv run ruff format`, `uv build`.
- `uv run python scripts/protocol.py --check`: fails when the generated types are stale.

Go, in `go/`:

- `go test -race ./...`: unit and protocol tests, and with `BOTD_BIN` set, the tests against a real server.
- `go vet ./...`, `gofmt -l .`, `go build ./...`.
- `go run ./internal/protocolgen -schema ../protocol -out protocol/types.go -check`: fails when the generated types are stale.

Swift, from the root, on macOS for the TCP and TLS transport (Network.framework). On Linux the package builds with swift-crypto and runs every test but those over TCP:

- `swift test`: unit tests and tests against a fake server. With `BOTD_BIN` set, also runs against a real server in a temporary home under `/tmp`, over its socket and, on macOS, paired over TCP. botd runs its own PostgreSQL 16 or newer, and refuses to run as root.
- `python3 swift/scripts/protocol.py --check`: fails when `swift/Sources/BotdClient/Wire.swift` is stale.

Bitloop, in `bitloop/`:

- `cargo test`: the agent against a local fake OpenAI-compatible server.
- `cargo fmt --check`, `cargo clippy --all-targets --features bindgen -- -D warnings`.
- `scripts/swift-bindings.sh`: generates the Swift bindings into `build/swift`, on Linux or macOS.
- On macOS, from the root: `bitloop/scripts/build-xcframework.sh`, then `swift test`.
