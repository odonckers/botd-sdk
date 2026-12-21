# botd-sdk

Build a [front end for botd](https://botd.sh/protocols/front-end) in TypeScript, Python, Go or Swift. The clients handle the [wire protocol](https://botd.sh/specs/wire), reconnect after interruptions and keep session views up to date.

## Watch sessions from source

With [uv](https://docs.astral.sh/uv/) and a running [botd daemon](https://botd.sh/install), run the Python example from this checkout.

```sh
cd python
uv run --frozen python examples/sessions.py
```

The [watcher](./python/examples/sessions.py) prints each session's status and title when the view changes. It uses the default host. Pass a configured host name after `sessions.py` to select another one. Press Ctrl+C to stop.

## Choose a client

| Language | Client and setup |
| --- | --- |
| TypeScript | [`@botd/client`](./typescript) |
| Python | [`botd`](./python) |
| Go | [`github.com/odonckers/botd-sdk/go/botd`](./go) |
| Swift | [`BotdClient`](#swift) in [Package.swift](./Package.swift) |
| Rust | [`botd-client`](https://github.com/odonckers/botd/tree/main/crates/botd-client), the reference client in botd |

[Bitloop for Swift](./bitloop) is a separate binding for apps that talk directly to a model provider without a daemon.

## Daemon compatibility

The generated types and baseline integration tests use the botd revision in [protocol/SOURCE](./protocol/SOURCE). The [directory](#authenticated-bot-directory) and [settings editor](#editing-saved-bot-settings) depend on newer server features. Check support on the connected daemon before enabling them.

The unified CLI uses [`botd bridge`](https://botd.sh/commands#botd-bridge) and [`botd pair`](https://botd.sh/commands#botd-pair). At the pinned split CLI revision these are `bot bridge` and `bot pair`. Check for pairing support before using TCP on older builds.

## What every client does

- **Connects by route.** TypeScript, Python and Go read `[hosts]` from botd's `config.toml` for local sockets or bridge commands such as `ssh nas botd bridge` over SSH or Tailscale SSH. The Swift client takes an explicit local socket path or paired TLS credentials from the app.
- **Types every frame**, generated from botd's JSON Schema at the commit in [`protocol/SOURCE`](./protocol/SOURCE).
- **Keeps live views** of the shell (projects, sessions, bots, tasks, decisions) and of one thread. A view stays readable while the connection is down and says it is stale.
- **Sends commands once.** Each command gets a version 7 id. One whose answer was lost is sent again under the same id, and botd runs it once.
- **Starts nothing you did not ask for.** One connection, no background process. A bridge route runs the command you wrote. Starting botd when none answers is an option, off by default.
- **Reads session data over the wire.** Clients do not open the daemon’s database or run its harnesses.

## Layout

- `protocol/`: botd's wire protocol schema, copied from the botd commit in `protocol/SOURCE`. Every language generates its types from it.
- `testing/claude/`: a stand-in Claude Code that replays recorded turns, so each package's tests run real turns through a real botd.
- `typescript/`, `python/`, `go/`, `swift/`: one folder per language. The Swift client's `Package.swift` sits at the root.
- `bitloop/`: Bitloop's bindings, a Rust crate with UniFFI, and the Swift package whose `Package.swift` sits at the root.

## Swift

For a trusted local daemon on macOS, use `let client = try await Client.connect(socketPath: path)`. Supply an absolute Unix socket path shorter than 104 UTF-8 bytes. The client sends no device token and uses the role returned by the daemon. Local contacts have no paired fingerprint. Reconnects use the same socket path.

`BotdClient` lets an iPhone or Mac app reach botd on another machine, such as a NAS on the same tailnet, over [TCP and TLS](https://botd.sh/specs/wire/tcp). The server must listen on TCP first: set `[server] listen`, such as `["100.64.0.12:7443"]`, and restart it. Then `botd pair` on the server shows a QR code of a `botd-pair://` URI, which the app reads once:

```swift
import BotdClient

// Once: pair from the scanned code. The app keeps the credentials, which
// are Codable, with the token in the Keychain. The package stores nothing.
let credentials = try await Client.pair(PairingURI(scanned), deviceName: "Owen's iPhone")

// Every launch: connect with them. The client reconnects on its own.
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
- **Views.** `shell()` and `thread(_:)` return a `LiveView`, readable now with `state` and followed with `updates`, an `AsyncSequence` that skips to the latest state when the reader is slow. A view keeps its value while the connection is down, with `sync` of `stale`.
- **Requests.** `request(_:)` sends any request of the protocol, and `command(id:retryFor:_:)` any command, under a version 7 command id that a lost answer retries. `describeServer()`, `sendMessage(_:to:)`, `answerDecision(_:in:with:)` and `listDevices()` cover the common ones. Every type of the protocol is in `Wire`, generated from `protocol/`.
- **Errors.** A `BotdError` carries the protocol's code. `certificateChanged` and `unauthenticated` set `needsPairing`: the certificate is not the pinned one, or the device was revoked. The client stops reconnecting then, and the app asks the person to pair again. `statusUpdates()` follows the connection.
- **Roles.** A device paired with an observer code reads and subscribes, and every write is refused with `forbidden`. Pair a child's tablet that way.

It needs iOS 15 or macOS 12, and links nothing but Apple's frameworks. On Linux it builds with [swift-crypto](https://github.com/apple/swift-crypto) and has no TCP transport.

## Authenticated bot directory

The [bot directory](https://botd.sh/specs/wire/contacts) requests depend on [botd #122](https://github.com/odonckers/botd/pull/122). [#124](https://github.com/odonckers/botd/pull/124) adds optional avatar identifiers. These adapters use wire version 1 without changing the published schema pin. They do not require the newer server for ordinary SDK use.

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

Run `python3 testing/contacts/live.py /path/to/botd 124` with PostgreSQL 16 or newer on PATH and the SDK toolchains installed. Use `122` for the directory-only revision or `old` for the daemon built from the published pin. The runner creates a temporary home, opens a disposable socket, runs each SDK and closes the daemon. The [shared avatar cases](./testing/contacts/botline-avatar-cases.json) cover future identifiers and fallback without opening any files named by a server.

## Editing saved bot settings

Use the managed bot UUID on an authenticated operator connection. The [editor guide](https://botd.sh/specs/wire/bot-editor) explains the current controls. The [server field matrix](https://github.com/odonckers/botd/blob/b664d0f0b01cfd4b30acb4fc3c8cd35df73c803c/docs/specs/wire/bot-editor.md) describes all 21 keys. This helper exposes only the description ([#127](https://github.com/odonckers/botd/pull/127)) and the optional built-in animation control ([#128](https://github.com/odonckers/botd/pull/128)). The ID stays read-only. Keep local posters and all other fields unavailable. Directory access grants no editing authority.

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

Run `python3 testing/contacts/live.py --settings /path/to/botd 132` against a matching build using the directory test prerequisites. Use `128` for individual edits, `127` for description only and `old` for the published pin. All writes target a fresh disposable home.

## Contributing

See [AGENTS.md](./AGENTS.md) for per-language tests and schema generation.

### Releases

The [release workflow](./.github/workflows/release.yml) covers package versioning and requires maintainer approval.

## License

[MIT](./LICENSE).
