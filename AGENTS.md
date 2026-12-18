# botd-sdk

Follow [odonckers/conventions](https://github.com/odonckers/conventions) for the rules every odonckers repository shares. This file adds only this project's own.

Client packages for [botd](https://github.com/odonckers/botd)'s wire protocol, one folder per language. The Rust client, `botd-client`, lives in botd and is the reference: these packages keep its behavior and its names, in each language's own style.

## Rules

- Only the wire protocol. No reading botd's files, database or config beyond `[hosts]`, and no shelling out to `bot`. If a package needs something the protocol lacks, it goes into botd's spec first.
- No process of its own. A package opens one connection. It runs a bridge command only when a route names one, and starts botd only when the caller passes an autostart command.
- Types are generated from `protocol/`. To follow botd, copy the schema from a botd commit with `npm run protocol -- --sync <commit>` in `typescript/`, then regenerate every language (`uv run python scripts/protocol.py` in `python/`, `go generate ./...` in `go/`), and commit `protocol/` with the generated files.
- A view folds the events it models exactly. Inbox and decision events take a fresh snapshot instead, and an event kind newer than the package only takes its version, as the protocol says.
- Every package's tests run against a real botd built from `protocol/SOURCE`, with `testing/claude/` first on its `PATH`. A thread view folded from events must equal a fresh snapshot.

## Commands

TypeScript, in `typescript/`:

- `npm test`: unit and protocol tests. With `BOTD_BIN` and `BOT_BIN` set to botd's binaries, also runs against a real server in a temporary home. botd runs its own PostgreSQL 16 or newer, and refuses to run as root.
- `npm run typecheck`, `npm run build`, `npm run format`.
- `npm run protocol -- --check`: fails when the generated types are stale.

Python, in `python/`, with [uv](https://docs.astral.sh/uv/):

- `uv run pytest`: unit and protocol tests, and with `BOTD_BIN` and `BOT_BIN` set, the tests against a real server.
- `uv run ruff check`, `uv run ruff format`, `uv build`.
- `uv run python scripts/protocol.py --check`: fails when the generated types are stale.

Go, in `go/`:

- `go test -race ./...`: unit and protocol tests, and with `BOTD_BIN` and `BOT_BIN` set, the tests against a real server.
- `go vet ./...`, `gofmt -l .`, `go build ./...`.
- `go run ./internal/protocolgen -schema ../protocol -out protocol/types.go -check`: fails when the generated types are stale.
