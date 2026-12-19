# botd-sdk

Packages for building on [botd](https://github.com/odonckers/botd)'s open protocols: a client for front ends, and later a memory server, in TypeScript, Python and Go.

It also holds [Bitloop for Swift](./bitloop): botd's agent loop, bound to Swift, so an iPhone or Mac app can chat with a model provider such as Mistral or Fireworks AI directly.

botd is a daemon that runs bots and sessions on top of coding agents. Anyone can write a front end for it from the [wire protocol](https://github.com/odonckers/botd/tree/main/docs/specs/wire) alone. These packages do the parts every front end repeats: framing, the hello, command ids, heartbeats, reconnecting, and folding a snapshot and its events into a view that stays right.

| Language   | Client                                     | Status        |
| ---------- | ------------------------------------------ | ------------- |
| TypeScript | [`@botd/client`](./typescript)             | Ready to try  |
| Python     | [`botd`](./python)                         | Ready to try  |
| Go         | [`github.com/odonckers/botd-sdk/go`](./go) | Ready to try  |
| Rust       | `botd-client`, in botd itself              | Used by `bot` |

Nothing is published to a registry yet.

## What every client does

- **Connects by route.** It reads `[hosts]` from botd's `config.toml`, as `bot` does, so it reaches the same daemons: the local socket, or a bridge command such as `ssh nas bot bridge`, which reaches botd on another machine over SSH or Tailscale SSH.
- **Types every frame**, generated from botd's JSON Schema at the commit in [`protocol/SOURCE`](./protocol/SOURCE).
- **Keeps live views** of the shell (projects, sessions, bots, tasks, decisions) and of one thread. A view stays readable while the connection is down and says it is stale.
- **Sends commands once.** Each command gets a version 7 id. One whose answer was lost is sent again under the same id, and botd runs it once.
- **Starts nothing you did not ask for.** One connection, no background process. A bridge route runs the command you wrote. Starting botd when none answers is an option, off by default.
- **Reads only the wire.** Never botd's files, database or harnesses.

## Layout

- `protocol/`: botd's wire protocol schema, copied from the botd commit in `protocol/SOURCE`. Every language generates its types from it.
- `testing/claude/`: a stand-in Claude Code that replays recorded turns, so each package's tests run real turns through a real botd.
- `typescript/`, `python/`, `go/`: one folder per language.
- `bitloop/`: Bitloop's bindings, a Rust crate with UniFFI, and the Swift package whose `Package.swift` sits at the root.

## Releases

One version covers every package. The Release workflow (`.github/workflows/release.yml`), run by hand from main and approved by the maintainer, commits the version and `CHANGELOG.md`, tags `vX.Y.Z` and `go/vX.Y.Z`, and publishes `@botd/client` to npm and `botd` to PyPI with trusted publishing.

## License

[MIT](./LICENSE).
