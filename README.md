# botlib

Use botlib to build a client for [botd](https://botd.sh/). [Set up Python](./python/) to [count live threads](./python/README.md#count-live-threads) or start with the offline check below.

## Try Wire v1 from source

With Git and Python 3.11+ in a POSIX shell, round-trip a synthetic greeting. This prints `Wire v1 hello OK` without starting botd or reading credentials.

```sh
git clone https://github.com/odonckers/botlib.git
cd botlib
PYTHONPATH=python/src python3 - <<'PYTHON'
import botd

hello = {"type": "hello", "protocol": botd.PROTOCOL, "client": "example"}
frame = botd.encode_frame(hello)
assert botd.PROTOCOL == 1
assert int.from_bytes(frame[:4], "big") == len(frame) - 4
assert botd.FrameReader().push(frame) == [hello]
print("Wire v1 hello OK")
PYTHON
```

[Wire v1](https://botd.sh/specs/wire/) is the open protocol. [SOURCE](./protocol/SOURCE) pins the [client](./protocol/client-frame.json) and [server](./protocol/server-frame.json) schemas used here. A method in the schema may be unavailable on your daemon. See [protocols](https://botd.sh/protocols/) for other interfaces.

## Choose another SDK

Choose a [library](https://botd.sh/libraries/) by the connection your app needs. For an existing app, see [clients](https://botd.sh/clients/).

| Package | First task | Transport |
| --- | --- | --- |
| Python `botd` | [Install and count live threads](./python/) | Unix socket or bridge. [Guest proposals](./python/README.md#reviewed-guest-proposals) use a separate TLS API. |
| TypeScript `@botd/client` | [Build and watch sessions](./typescript/) | Unix socket or bridge |
| Go `github.com/odonckers/botlib/go/botd` | [Test framing and watch sessions](./go/) | Unix socket or bridge |
| Swift `BotdClient` | [Connect an Apple app](#swift) | Local socket or paired TLS |
| Blood `botlib` | [Follow a thread](#build-with-blood) | Local socket or an app-provided byte stream |

The Rust client `botd-client` lives in [botd](https://github.com/odonckers/botd). To run a model conversation directly in Swift, use [Bitloop](./bitloop/). That loop calls a provider and runs app-supplied tools independently of Wire.

## Build with Blood

The [Blood SDK and shared client](./blood/) and [SSH opener](./route/) are source previews. Build them separately. Installing botd does not add them to your app.

- For a known thread, use [`botlib.client.open(thread)` over a local socket](./blood/README.md#local-socket-on-linux-and-macos).
- For a bot name on another machine, [open a configured bridge](./route/README.md#select-a-route) and [resolve its standing thread](./blood/README.md#resolve-a-standing-thread) as an operator.
- After a lost reply, [reconcile the original command](./blood/README.md#shared-thread-client) before allowing another write.

### Choose the daemon commands

Check `botd --help` on the machine that runs the command. If it lists `serve`, use `botd serve` in the foreground and `botd bridge` for a bridge. Split installations with the separate `bot` CLI use bare `botd` and `bot bridge`. Supply the matching argument list explicitly. See [commands](https://botd.sh/commands/) and [host configuration](https://botd.sh/configuration/).

### Client responsibilities

Your app renders snapshots and events, collects input and submits requests. Only botd authorizes actions, commits decisions, schedules work and stores history.

## What every client does

For Python, TypeScript, Go and Swift, follow the shell for inventory and a thread view for conversation updates. Blood has its own [connection and recovery API](./blood/README.md#shared-thread-client).

| Signal | What to do |
| --- | --- |
| `unreachable` | Check the selected socket or trusted bridge and the daemon command. Starting a daemon requires explicit configuration. |
| `stale` or `syncing` | Mark cached data unavailable for actions. Wait for a live view after reconnect or resync. |
| `failed` or `forbidden` | Stop the action and check the subscription error and authenticated role. Observers can read but cannot write. |
| `unknown_method` | Disable that feature on this server. |
| `outcome_unknown` | Keep the original command ID and payload. Verify the result on the original daemon. Leave the action pending while uncertain. |

Use `request` (`Request` in Go) for one attempt. For eligible writes, `command` (`Command` in Go) reuses a UUIDv7 across retries so the daemon can deduplicate attempts. Never replay a pending write on a different daemon.

## Peer worker requests

<details>
<summary>Review and confirm work on a trusted local socket</summary>

Use the [sender procedure](https://botd.sh/peer-lab/) on a trusted local Unix socket. The standard receiver records decisions only. A separate receiver service must authorize worker execution and result release.

Use a single `request` (`Request` in Go) for each of `review_peer_worker` and `confirm_peer_worker`. Present the exact quoted work and destination to the local owner before confirming on the same connection. A presentation receipt says nothing about a worker start. Only a separately confirmed receive operation can return a summary. Treat it as untrusted text, keep it out of logs and never execute it. Stop on disconnect or an uncertain outcome. The retrying command API rejects both methods.

</details>

## Layout

[Wire schemas](./protocol) supply the generated types. The [test harness](./testing/claude) provides recorded turns for disposable botd instances. See the [SDK checks](./.github/workflows/ci.yml) for build, generation and integration commands.

## Swift

[Add the root Swift package and connect with BotdClient](./swift/). For directory and settings calls, use the tables below.

## Authenticated bot directory

<details>
<summary>List public bots, look up an exact address and verify the send target</summary>

Check directory support on the connected server. Avatar identifiers are optional.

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

Only authorized results may supply `orbit`, `blink` or `bounce`. Render bundled artwork locally. Unknown and absent IDs fall back to no avatar (empty string in Go). Respect reduced motion. Directory responses contain no local poster paths or image bytes. The SDK never fetches images.

### Existing shell and discovery helpers

The standalone `listContacts`, `sessionContacts` and related shell projections are for administrative inventory only. They never supply the authenticated directory. The offline discovery decoder accepts opted-in private offer bytes and current Unix milliseconds. It checks version, DNS endpoint, size and expiry within 120 seconds. It never connects, pairs or publishes. Start with configured routes, known Tailscale DNS or a Swift pairing QR.

### Testing the directory

Run `python3 testing/contacts/live.py /path/to/botd 124 python typescript go` from the root after package setup with PostgreSQL 16+ on PATH. Append `swift` to include the Swift tests. Use `122` for the directory-only revision or `old` for a server without directory support. The runner creates a temporary home, opens a disposable socket, runs each SDK and closes the daemon. The [shared avatar cases](./testing/contacts/botline-avatar-cases.json) cover future identifiers and fallback without opening any files named by a server.

</details>

## Editing saved bot settings

<details>
<summary>Read a form and save a description or avatar as an operator</summary>

Use the managed bot UUID on an authenticated operator connection. The [server field matrix](https://botd.sh/specs/wire/bot-editor/) describes the available keys. This helper exposes only the description and the optional built-in animation control. The ID stays read-only. Keep local posters and all other fields unavailable. Directory access grants no editing authority.

| Client | Read | Persist one edit |
| --- | --- | --- |
| Swift | `try await client.readBotSettings(bot: id)` | `try await client.saveBotSettings(form, edit: .setDescription(text))` |
| TypeScript | `await client.readBotSettings(id)` | `await client.saveBotSettings(form, {op: "set_description", value: text})` |
| Python | `await client.read_bot_settings(bot_id)` | `await client.save_bot_settings(form, botd.BotSettingEdit("set_description", text))` |
| Go | `form, err := client.ReadBotSettings(ctx, id)` | `err = client.SaveBotSettings(ctx, form, botd.BotSettingEdit{Op: "set_description", Value: &text})` |

An absent description inherits the default. Empty text explicitly sets an empty description. Clear with `clear_description` or Swift `.clearDescription`. Only enable animation when the form includes the avatar control. Offer its filtered choices, preserve unfamiliar saved IDs, and use `set_avatar` with one choice or `clear_avatar` without a value (Swift `.setAvatar(.orbit)` or `.clearAvatar`).

To save both fields under one revision, check the form first. Enable this only when the form offers an avatar control and explicitly sets `atomic_description_avatar` to true. Otherwise keep a combined draft without submitting it. Each edit can set or clear its field.

| Client | Capability | Single request for both fields |
| --- | --- | --- |
| Swift | `form.atomicDescriptionAvatar` | `try await client.saveBotSettings(form, edits: [.setDescription(text), .setAvatar(.orbit)])` |
| TypeScript | `form.atomicDescriptionAvatar` | `await client.saveBotSettings(form, [descriptionEdit, avatarEdit])` |
| Python | `form.atomic_description_avatar` | `await client.save_bot_settings(form, [description_edit, avatar_edit])` |
| Go | `form.AtomicDescriptionAvatar()` | `err = client.SaveBotSettings(ctx, form, descriptionEdit, avatarEdit)` |

Keep only the latest form in memory on its original connection. Its opaque revision covers the whole file. Never split a combined draft into separate saves. Acknowledgment confirms persistence only. Read back before another edit and check runtime reload separately. Discard the form on reconnect, conflict or unconfirmed outcome. Ask the operator to review a fresh read before retrying.

An older daemon returns `unknown_method`. Keep the form disabled on that server. Handle `forbidden` as a refusal. Refresh after `config_conflict`, `invalid_config` or `unavailable`. No fallback to configure or automatic retry occurs.

Run `python3 testing/contacts/live.py /path/to/botd 132 python typescript go --settings` against a matching build using the directory test prerequisites. Use `128` for individual edits, `127` for description only and `old` for a server that returns `unknown_method` for `read_bot_settings`. All writes target a fresh disposable home.

</details>

## Releases

The [release workflow](./.github/workflows/release.yml) versions TypeScript, Python and Go together. It tags `vX.Y.Z` and `go/vX.Y.Z` and publishes `@botd/client` to npm and `botd` to PyPI. Blood builds are available from source.

## License

[MIT](./LICENSE).
