# botlib

Build a client for [botd](https://botd.sh/) over [Wire v1](https://botd.sh/specs/wire/). Clients send requests and follow snapshots and events. Only botd schedules work, grants access, commits decisions and stores durable history.

## Build with Blood

The public SDK, shared client and SSH opener are opt-in source previews. Use Blood 0.0.22. No botd checkout is required.

| Task | Start here |
| --- | --- |
| Read and write Wire frames | The [Blood SDK](./blood) provides `botlib.Reader`, `botlib.hello()` and thread requests. It implements a subset of Wire v1. |
| Connect locally | [Open a Unix socket](./blood#local-socket-on-linux-and-macos) and follow one selection across reconnects. |
| Follow a thread | The [shared client](./blood#shared-thread-client) tracks streaming text, turns and pending decisions. It requests a fresh snapshot after a thread gap or reconnect. |
| Reach another machine | [Build `botlib-route`](./route) on macOS or Linux. It opens one configured SSH bridge with strict host key checking. |

Use `botlib.client.open(thread)` for a known thread ID. To look up a bot by name over SSH, start with a trusted host alias such as `nas`.

1. Launch `botlib-route` by absolute path with `--host nas`. Connect stdin and stdout to the client. Keep stderr separate.
2. Call [`botlib.client.resolve("nas", "chief")`](./blood#resolve-a-standing-thread) to find the standing thread for `chief`. Resolution requires an operator connection.
3. Wait for a live thread before enabling input. The app manages deadlines and reconnects.

If a reply is lost, the shared client blocks writes. Verify the outcome on the original daemon before [reconciling the command](./blood#shared-thread-client).

The remote bridge still runs in Rust. Keep the existing trusted paths for credentials, pairing and TLS.

## Choose another SDK

| Language | Package and guide |
| --- | --- |
| TypeScript | [`@botd/client`](./typescript) |
| Python | [`botd`](./python) |
| Go | [`github.com/odonckers/botlib/go`](./go) |
| Swift | [`BotdClient`](#swift) |
| Rust | `botd-client` in [botd](https://github.com/odonckers/botd) |

The TypeScript, Python, Go and Swift SDKs work from source without a sibling checkout. See the [client guide](https://botd.sh/libraries/) for setup. When migrating Go imports, update them together and run `go mod tidy`. A repository redirect cannot change a Go module path.

## Try Wire v1 from source

[SOURCE](./protocol/SOURCE) pins the [client frame](./protocol/client-frame.json) and [server frame](./protocol/server-frame.json) schemas. Each frame starts with a four-byte big-endian JSON byte count, followed by at most 16 MiB of UTF-8 JSON. The client sends `hello` first with `protocol` set to `1`. Check support for optional methods separately.

From the repository root, round-trip a synthetic hello through the public Python package with Python 3.11 or newer. This needs no daemon, credentials or other checkout.

```sh
PYTHONPATH=python/src python3 - <<'PYTHON'
import botd

hello = {"type": "hello", "protocol": botd.PROTOCOL, "client": "example 1"}
frame = botd.encode_frame(hello)
assert botd.PROTOCOL == 1
assert int.from_bytes(frame[:4], "big") == len(frame) - 4
assert botd.FrameReader().push(frame) == [hello]
print("Wire v1 hello OK")
PYTHON
```

For a live connection, use `await connect()` from `@botd/client`, Python's `await botd.connect()`, Go's `botd.Connect(ctx, botd.Options{})` or [Swift's `Client.connect`](#swift). Use `shell()` (`Shell()` in Go) to follow the daemon's inventory.

### Choose the daemon commands

Run `botd --help` on the target machine. Both Rust builds can report 0.2.0.

| Rust build | Foreground daemon | Bridge route | Terminal |
| --- | --- | --- | --- |
| [Published v0.2.0](https://github.com/odonckers/botd/blob/v0.2.0/docs/install.md) | `botd` | `bot bridge` | `bot` |
| [Source at the schema pin](https://github.com/odonckers/botd/tree/93398e1c0d42227c0376ebdfb051d7c9227c9602) with `serve` in help | `botd serve` | `botd bridge` | Standalone `botui` (Rust fallback) |

The pairing example below uses the source CLI. Check the available commands even when the version matches. For SSH, configure the bridge command supported by the remote machine. The opener refuses missing or ambiguous routes.

### Client responsibilities

Apps own rendering and input. [Pulse](https://github.com/odonckers/pulse) is the terminal client. Oxi is planned for iOS and desktop. Clients submit answers and wait for botd's events. A stale view may retain its last value. Wait for a live snapshot after a reset.

## What every client does

<details>
<summary>Connection, view and retry rules for TypeScript, Python, Go and Swift</summary>

- **Connects by route.** TypeScript, Python and Go read `[hosts]` from botd's `config.toml`. They use a local socket or a configured bridge such as `ssh nas botd bridge`. The Swift client takes an explicit local socket path or paired TLS credentials from the app.
- **Types every frame**, generated from botd's JSON Schema at the commit in [`protocol/SOURCE`](./protocol/SOURCE).
- **Keeps live views** of the shell (projects, sessions, bots, tasks, decisions) and of one thread.
- **Distinguishes requests from commands.** Use `request` (`Request` in Go) for one attempt. The retrying `command` helper (`Command` in Go) reuses a UUIDv7 so botd can deduplicate attempts. On `outcome_unknown`, check the original daemon before retrying with the same ID.
- **Starts nothing you did not ask for.** One connection, no background process. A bridge route runs the command you wrote. Starting botd when none answers is an option, off by default.
- **Reads daemon state over Wire.** Host configuration selects a route. No database or harness access is needed.

</details>

## Peer worker requests

<details>
<summary>Review and confirm work on a trusted local socket</summary>

Use the [sender procedure](https://botd.sh/peer-lab/) on a trusted local Unix socket. The standard receiver records decisions only. A separate receiver service must authorize worker execution and result release.

Use a single `request` (`Request` in Go) for each of `review_peer_worker` and `confirm_peer_worker`. Present the exact quoted work and destination to the local owner before confirming on the same connection. A presentation receipt says nothing about a worker start. Only a separately confirmed receive operation can return a summary. Treat it as untrusted text, keep it out of logs and never execute it. Stop on disconnect or an uncertain outcome. The retrying command API rejects both methods.

</details>

## Layout

[Wire schemas](./protocol) supply the generated types. The [test harness](./testing/claude) provides recorded turns for disposable botd instances. The [Swift package](./Package.swift) defines `BotdClient`. Its optional [Bitloop bindings](./bitloop) use the published `botd-loop` crate to call a model provider directly.

## Swift

<details>
<summary>Connect over a local socket or pair an iPhone or Mac over TLS</summary>

For a trusted local daemon on macOS, use `let client = try await Client.connect(socketPath: path)`. Supply an absolute Unix socket path shorter than 104 UTF-8 bytes. The client sends no device token and uses the role returned by the daemon. Local contacts have no paired fingerprint. Reconnects use the same socket path.

`BotdClient` lets an iPhone or Mac app reach botd on another machine, such as a NAS on the same tailnet, over [TCP and TLS](https://github.com/odonckers/botd/blob/main/docs/specs/wire/tcp.md). First set `[server] listen`, such as `["100.64.0.12:7443"]`, and restart it. Then `botd pair` on the server shows a QR code of a `botd-pair://` URI, which the app reads once.

```swift
import BotdClient

// Pair from the scanned code. The app keeps the credentials, which
// are Codable, with the token in the Keychain. The package stores nothing.
let credentials = try await Client.pair(PairingURI(scanned), deviceName: "Owen's iPhone")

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
_ = try await view.until { _, state in state.sync == .live }
let thread = try await client.contactThread(chief)
let sent = try await client.sendMessage("What is left in the budget this month?", to: thread)
for await state in view.updates {
    guard let value = state.value else { continue }
    print(value.streaming.filter { $0.turn == sent.turn }.map(\.text).joined())
    if case .settled = value.stream.thread?.turns.first(where: { $0.id == sent.turn })?.state { break }
}
```

- **Pairing** checks the server's certificate against the fingerprint in the URI before it sends anything, proves the device knows the code without sending it, and checks that the server knew the code too. Every later connection accepts only the pinned certificate.
- **Views.** `shell()` and `thread(_:)` return a `LiveView`, readable now with `state` and followed with `updates`, an `AsyncSequence` that skips to the latest state when the reader is slow. A stale view may retain its last value. On disconnect, `managementShell()` clears its inventory.
- **Requests.** `command(id:retryFor:_:)` can retry eligible commands with the same UUIDv7. It rejects `review_peer_worker` and `confirm_peer_worker`. Send each with a single `request(_:)` and stop if the outcome is uncertain. `describeServer()`, `sendMessage(_:to:)`, `answerDecision(_:in:with:)` and `listDevices()` cover the common ones. Every type of the protocol is in `Wire`, generated from `protocol/`.
- **Errors.** A `BotdError` carries the protocol's code. `certificateChanged` and `unauthenticated` set `needsPairing` when the certificate changes or the device is revoked. The client stops reconnecting then, and the app asks the person to pair again. `statusUpdates()` follows the connection.
- **Roles.** A device paired with an observer code reads and subscribes, and every write is refused with `forbidden`. Pair a child's tablet that way.

It needs iOS 15 or macOS 12, and links nothing but Apple's frameworks. On Linux it builds with [swift-crypto](https://github.com/apple/swift-crypto) and has no TCP transport.

</details>

## Authenticated bot directory

<details>
<summary>List public bots, look up an exact address and verify the send target</summary>

The directory requests depend on [botd #122](https://github.com/odonckers/botd/pull/122). [#124](https://github.com/odonckers/botd/pull/124) adds optional avatar identifiers. The current [Wire v1 schema](./protocol/client-frame.json) includes directory and settings requests. Ordinary SDK use does not require server support for either feature.

Call the directory on an authenticated client with no address for the public list. Search only those rows. An exact `name@server` lookup may also return a private bot. The server part comes from the authenticated hello. Public listing is opt-in. A private bot stays out of search. Neither an address nor an avatar grants access.

| SDK | Public list | Exact lookup | Unsupported | Open for reading | Recheck before sending |
| --- | --- | --- | --- | --- | --- |
| Swift | `contactDirectory()` | `contactDirectory(address: address)` | `.unsupported` | `subscribeContact(row)` | `contactThread(row)` |
| TypeScript | `contactDirectory()` | `contactDirectory(address)` | `undefined` | `subscribeContact(row)` | `contactThread(row)` |
| Python | `contact_directory()` | `contact_directory(address)` | `None` | `subscribe_contact(row)` | `contact_thread(row)` |
| Go | `ContactDirectory(ctx, nil)` | `ContactDirectory(ctx, &address)` | `IsCode(err, "unknown_method")` | `SubscribeContact(ctx, row)` | `ContactThread(ctx, row)` |

A supported empty list is a successful answer. On unsupported, show the directory as unavailable. Never substitute the management shell, remembered addresses, or recent chats. Propagate refusals. Refresh on picker open, disconnect and configuration changes. An observer may read. Only an operator can request a send target. Both operations resolve the exact address again and require the same live session, bot ID, role and existing standing thread. The daemon still authorizes every command.

```swift
switch try await client.contactDirectory(address: address) {
case .unsupported:
    return // Show directory unavailable.
case .available(let rows):
    guard let row = rows.first, row.key == savedKey, row.standingThread != nil else { return }
    let view = try await client.subscribeContact(row)
    _ = try await view.until { _, state in state.sync == .live }
    // Before a user-initiated send, call client.contactThread(row) again.
}
```

On paired Swift TCP connections the [v1 contact key](./testing/contacts/saved.schema.json) contains only the verified lowercase certificate fingerprint and bot UUID. Keep the exact address separately to refresh the selection. Require a new choice if the key changes. Never persist device credentials in a contact. A socket or bridge list is transient. TypeScript, Python and Go skip TCP. Keep views on a single trusted daemon, close them on loss and discard old rows. A returned thread ID is only valid on that client.

Only authorized results may supply `orbit`, `blink` or `bounce`. Render bundled artwork locally. Unknown and absent IDs fall back to no avatar (empty string in Go). Respect reduced motion. Directory responses contain no local poster paths or image bytes. The SDK never fetches images. Neither PR enforces an internal-only bot policy. Do not infer one.

### Existing shell and discovery helpers

The standalone `listContacts`, `sessionContacts` and related shell projections are for administrative inventory only. They never supply the authenticated directory. The offline discovery decoder accepts opted-in private offer bytes and current Unix milliseconds. It checks version, DNS endpoint, size and expiry within 120 seconds. It never connects, pairs or publishes. Start with configured routes, known Tailscale DNS or a Swift pairing QR.

### Testing the directory

Run `python3 testing/contacts/live.py /path/to/botd 124` with PostgreSQL 16 or newer on PATH and the SDK toolchains installed. Use `122` for the directory-only revision or `old` for a server without directory support. The runner creates a temporary home, opens a disposable socket, runs each SDK and closes the daemon. The [shared avatar cases](./testing/contacts/botline-avatar-cases.json) cover future identifiers and fallback without opening any files named by a server.

</details>

## Editing saved bot settings

<details>
<summary>Read a form and save a description or avatar as an operator</summary>

Use the managed bot UUID on an authenticated operator connection. The [server field matrix](https://github.com/odonckers/botd/blob/b664d0f0b01cfd4b30acb4fc3c8cd35df73c803c/docs/specs/wire/bot-editor.md) describes all 21 keys. This helper exposes only the description ([#127](https://github.com/odonckers/botd/pull/127)) and the optional built-in animation control ([#128](https://github.com/odonckers/botd/pull/128)). The ID stays read-only. Keep local posters and all other fields unavailable. Directory access grants no editing authority.

| Client | Read | Persist one edit |
| --- | --- | --- |
| Swift | `try await client.readBotSettings(bot: id)` | `try await client.saveBotSettings(form, edit: .setDescription(text))` |
| TypeScript | `await client.readBotSettings(id)` | `await client.saveBotSettings(form, {op: "set_description", value: text})` |
| Python | `await client.read_bot_settings(bot_id)` | `await client.save_bot_settings(form, botd.BotSettingEdit("set_description", text))` |
| Go | `form, err := client.ReadBotSettings(ctx, id)` | `err = client.SaveBotSettings(ctx, form, botd.BotSettingEdit{Op: "set_description", Value: &text})` |

An absent description inherits the default. Empty text explicitly sets an empty description. Clear with `clear_description` or Swift `.clearDescription`. Only enable animation when the form includes the avatar control. Offer its filtered choices, preserve unfamiliar saved IDs, and use `set_avatar` with one choice or `clear_avatar` without a value (Swift `.setAvatar(.orbit)` or `.clearAvatar`).

[Server #132](https://github.com/odonckers/botd/pull/132) can commit both fields under one revision. Enable this only when the form offers an avatar control and explicitly sets `atomic_description_avatar` to true. Otherwise keep a combined draft without submitting it. Each edit can set or clear its field.

| Client | Capability | Single request for both fields |
| --- | --- | --- |
| Swift | `form.atomicDescriptionAvatar` | `try await client.saveBotSettings(form, edits: [.setDescription(text), .setAvatar(.orbit)])` |
| TypeScript | `form.atomicDescriptionAvatar` | `await client.saveBotSettings(form, [descriptionEdit, avatarEdit])` |
| Python | `form.atomic_description_avatar` | `await client.save_bot_settings(form, [description_edit, avatar_edit])` |
| Go | `form.AtomicDescriptionAvatar()` | `err = client.SaveBotSettings(ctx, form, descriptionEdit, avatarEdit)` |

Keep only the latest form in memory on its original connection. Its opaque revision covers the whole file. Never split a combined draft into separate saves. Acknowledgment confirms persistence only. Read back before another edit and check runtime reload separately. Discard the form on reconnect, conflict or unconfirmed outcome. Ask the operator to review a fresh read before retrying.

An older daemon returns `unknown_method`. Keep the form disabled on that server. Handle `forbidden` as a refusal. Refresh after `config_conflict`, `invalid_config` or `unavailable`. No fallback to configure or automatic retry occurs.

Run `python3 testing/contacts/live.py --settings /path/to/botd 132` against a matching build using the directory test prerequisites. Use `128` for individual edits, `127` for description only and `old` for a server that returns `unknown_method` for `read_bot_settings`. All writes target a fresh disposable home.

</details>

## Releases

The [release workflow](./.github/workflows/release.yml) versions TypeScript, Python and Go together. It tags `vX.Y.Z` and `go/vX.Y.Z` and publishes `@botd/client` to npm and `botd` to PyPI. Blood builds are available from source.

## License

[MIT](./LICENSE).
