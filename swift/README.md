# BotdClient for Swift

Run `swift test --filter FramingTests` from the repository root with Swift 5.9+ and `BOTD_BIN` unset. The tests check split and oversized [Wire](https://botd.sh/specs/wire/) frames without a daemon.

In Xcode, add the repository root as a local [Swift package](../Package.swift) and link `BotdClient`. The separate [Bitloop](../bitloop/) framework is optional.

## Connect

For a trusted local daemon on macOS, use `let client = try await Client.connect(socketPath: path)`. Supply an absolute Unix socket path shorter than 104 UTF-8 bytes. The client sends no device token and uses the role returned by the daemon. Local contacts have no paired fingerprint. Reconnects use the same socket path.

`BotdClient` lets an iPhone or Mac app reach botd on another machine, such as a NAS on the same tailnet, over [TCP and TLS](https://botd.sh/specs/wire/tcp/). First set `[server] listen`, such as `["100.64.0.12:7443"]`, and restart it. Then `botd pair` on the server shows a QR code of a `botd-pair://` URI, which the app reads once.

In an async throwing app function, use the scanned URI string for initial pairing. Send only on an explicit operator action. Close the connection with `await client.close()` when done.

```swift
import BotdClient

// Pair from the scanned code. The app keeps the credentials, which
// are Codable, with the token in the Keychain. The package stores nothing.
let credentials = try await Client.pair(PairingURI(scanned), deviceName: "Example phone")

// On each launch, connect with them. The client reconnects on its own.
let client = try await Client.connect(credentials)

// A paired shell may omit management inventory.
let shell = await client.shell()
let now = try await shell.until { _, state in state.sync == .live }
for project in now.projects { print(project.title) }

// Talk to a bot on its standing thread, and stream the reply.
guard let server = await client.hello?.server,
      case .available(let rows) = try await client.contactDirectory(address: "chief@" + server),
      let chief = rows.first else { return }
let view = try await client.subscribeContact(chief)
defer { view.close() }
_ = try await view.until { _, state in state.sync == .live }
let thread = try await client.contactThread(chief)
let sent = try await client.sendMessage("What does EADDRINUSE mean?", to: thread)
for await state in view.updates {
    if state.sync == .failed {
        throw BotdError(.closed, state.error ?? "Thread subscription failed")
    }
    guard state.sync == .live, let value = state.value else { continue }
    print(value.streaming.filter { $0.turn == sent.turn }.map(\.text).joined())
    if case .settled = value.stream.thread?.turns.first(where: { $0.id == sent.turn })?.state { break }
}
```

`until` throws if the subscription fails. In `updates`, handle `.failed` before reading the value. A refusal clears the value and cursor, so waiting for another live update can leave the loop stuck. Skip `.stale` and `.syncing` while the client reconnects.

To check a refusal after reconnect, run this from the repository root. The fake server revokes access. The test passes when the view reports `.failed` with `Access revoked` and clears both fields.

```sh
env -u BOTD_BIN swift test --filter ReconnectTests.testRefusedSubscriptionClearsTheValueAndCursor
```

- **Pairing** with a fingerprint in the URI checks the server's certificate against that fingerprint before it sends anything, proves the device knows the code without sending it, and checks that the server knew the code too. Every later connection accepts only the pinned certificate.
- **Views.** `shell()` and `thread(_:)` return a `LiveView`, readable now with `state` and followed with `updates`, an `AsyncSequence` that skips to the latest state when the reader is slow. A stale view may retain its last value. On disconnect, `managementShell()` clears its inventory.
- **Requests.** `command(id:retryFor:_:)` can retry eligible commands with the same UUIDv7. It rejects `review_peer_worker` and `confirm_peer_worker`. Send each with a single `request(_:)` and stop if the outcome is uncertain. `describeServer()`, `sendMessage(_:to:)`, `answerDecision(_:in:with:)` and `listDevices()` cover the common ones. Every type of the protocol is in `Wire`, generated from the [schemas](../protocol/).
- **Errors.** A `BotdError` carries the protocol's code. `certificateChanged` and `unauthenticated` set `needsPairing` when the certificate changes or the device is revoked. The client stops reconnecting then, and the app asks the person to pair again. `statusUpdates()` follows the connection.
- **Roles.** A device paired with an observer code reads and subscribes, and every write is refused with `forbidden`.

Use iOS 15+ or macOS 12+. On Linux the framing and fake-server tests build with [swift-crypto](https://github.com/apple/swift-crypto) without Apple Network.framework. The public socket and paired connection methods require that framework.
