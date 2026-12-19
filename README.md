# botd-sdk

Packages for building on [botd](https://github.com/odonckers/botd)'s open protocols: a client for front ends, and later a memory server, in TypeScript, Python, Go and Swift.

It also holds [Bitloop for Swift](./bitloop): botd's agent loop, bound to Swift, so an iPhone or Mac app can chat with a model provider such as Mistral or Fireworks AI directly.

botd is a daemon that runs bots and sessions on top of coding agents. Anyone can write a front end for it from the [wire protocol](https://github.com/odonckers/botd/tree/main/docs/specs/wire) alone. These packages do the parts every front end repeats: framing, the hello, command ids, heartbeats, reconnecting, and folding a snapshot and its events into a view that stays right.

| Language   | Client                                     | Status        |
| ---------- | ------------------------------------------ | ------------- |
| TypeScript | [`@botd/client`](./typescript)             | Ready to try  |
| Python     | [`botd`](./python)                         | Ready to try  |
| Go         | [`github.com/odonckers/botd-sdk/go`](./go) | Ready to try  |
| Swift      | [`BotdClient`](#swift), a SwiftPM product  | Ready to try  |
| Rust       | `botd-client`, in botd itself              | Used by `bot` |

Nothing is published to a registry yet.

## What every client does

- **Connects by route.** It reads `[hosts]` from botd's `config.toml`, as `bot` does, so it reaches the same daemons: the local socket, or a bridge command such as `ssh nas bot bridge`, which reaches botd on another machine over SSH or Tailscale SSH. The Swift client is the exception: a phone has no `config.toml`, so it pairs with botd over TCP and TLS instead.
- **Types every frame**, generated from botd's JSON Schema at the commit in [`protocol/SOURCE`](./protocol/SOURCE).
- **Keeps live views** of the shell (projects, sessions, bots, tasks, decisions) and of one thread. A view stays readable while the connection is down and says it is stale.
- **Sends commands once.** Each command gets a version 7 id. One whose answer was lost is sent again under the same id, and botd runs it once.
- **Starts nothing you did not ask for.** One connection, no background process. A bridge route runs the command you wrote. Starting botd when none answers is an option, off by default.
- **Reads only the wire.** Never botd's files, database or harnesses.

## Layout

- `protocol/`: botd's wire protocol schema, copied from the botd commit in `protocol/SOURCE`. Every language generates its types from it.
- `testing/claude/`: a stand-in Claude Code that replays recorded turns, so each package's tests run real turns through a real botd.
- `typescript/`, `python/`, `go/`, `swift/`: one folder per language. The Swift client's `Package.swift` sits at the root.
- `bitloop/`: Bitloop's bindings, a Rust crate with UniFFI, and the Swift package whose `Package.swift` sits at the root.

## Swift

`BotdClient` lets an iPhone or Mac app reach botd on another machine, such as a NAS on the same tailnet, over [TCP and TLS](https://github.com/odonckers/botd/blob/main/docs/specs/wire/tcp.md). The server must listen on TCP first: set `[server] listen`, such as `["100.64.0.12:7443"]`, and restart it. Then `bot pair` on the server shows a QR code of a `botd-pair://` URI, which the app reads once:

```swift
import BotdClient

// Once: pair from the scanned code. The app keeps the credentials, which
// are Codable, with the token in the Keychain. The package stores nothing.
let credentials = try await Client.pair(PairingURI(scanned), deviceName: "Owen's iPhone")

// Every launch: connect with them. The client reconnects on its own.
let client = try await Client.connect(credentials)

// The shell: bots, projects, threads, tasks and the decision queue.
let shell = await client.shell()
let now = try await shell.until { _, state in state.sync == .live }
for bot in now.bots ?? [] { print(bot.name) }

// Talk to a bot on its standing thread, and stream the reply.
guard let thread = now.bots?.first(where: { $0.name == "chief" })?.standingThread else { return }
let view = await client.thread(thread)
let sent = try await client.sendMessage("What is left in the budget this month?", to: thread)
for await state in view.updates {
    guard let value = state.value else { continue }
    print(value.streaming.filter { $0.turn == sent.turn }.map(\.text).joined())
    if case .settled = value.stream.thread?.turns.first(where: { $0.id == sent.turn })?.state { break }
}
```

- **Pairing** checks the server's certificate against the fingerprint in the URI before it sends anything, proves the device knows the code without sending it, and checks that the server knew the code too. Every later connection accepts only the pinned certificate.
- **Views.** `shell()` and `thread(_:)` return a `LiveView`, readable now with `state` and followed with `updates`, an `AsyncSequence` that skips to the latest state when the reader is slow. A view keeps its value while the connection is down, with `sync` of `stale`.
- **Requests.** `request(_:)` sends any request of the protocol, and `command(id:retryFor:_:)` any command, under a version 7 command id that a lost answer retries. `describeServer()`, `sendMessage(_:to:)`, `answerDecision(_:in:with:)` and `listDevices()` cover the common ones. Every type of the protocol is in `Wire`, generated from `protocol/`.
- **Errors.** A `BotdError` carries the protocol's code. `certificateChanged` and `unauthenticated` set `needsPairing`: the certificate is not the pinned one, or the device was revoked. The client stops reconnecting then, and the app asks the person to pair again. `statusUpdates()` follows the connection.
- **Roles.** A device paired with an observer code reads and subscribes, and every write is refused with `forbidden`. Pair a child's tablet that way.

It needs iOS 15 or macOS 12, and links nothing but Apple's frameworks. On Linux it builds with [swift-crypto](https://github.com/apple/swift-crypto) and has no TCP transport.

## Releases

One version covers every package. The Release workflow (`.github/workflows/release.yml`), run by hand from main and approved by the maintainer, commits the version and `CHANGELOG.md`, tags `vX.Y.Z` and `go/vX.Y.Z`, and publishes `@botd/client` to npm and `botd` to PyPI with trusted publishing.

## License

[MIT](./LICENSE).
