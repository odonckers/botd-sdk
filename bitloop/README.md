# Bitloop for Swift

Run `cargo test --locked` in `bitloop/` to check a tool call and cancellation against a local fake provider. The tests need no model account.

Use the Swift `Bitloop` product to run a conversation directly against a model provider. To follow sessions managed by botd over Wire, use [BotdClient](../swift/) instead.

The [Bitloop repository](https://github.com/odonckers/bitloop) publishes the [`botd-loop` crate](https://crates.io/crates/botd-loop). This folder holds its bindings.

- `bitloop-ffi`, a Rust crate that wraps the loop for other languages with [UniFFI](https://github.com/mozilla/uniffi-rs). The [manifest](./Cargo.toml) pins `botd-loop` and imports it as `bitloop`.
- The Swift package `Bitloop`, whose `Package.swift` is at the repository's root because SwiftPM needs it there. Its sources are in `swift/`.

The bindings reach only the provider's `base_url`. They read no botd file, run no command, and offer the model no tool but the ones your app hands them. There are no workspace tools, such as `bash` or file edits: a phone has no workspace.

## Swift

[Build the framework](#build) first. In an async throwing function, supply the app’s documents directory and provider key. Sending a turn contacts that provider.

```swift
import Bitloop

let agent = try Agent(
    provider: .mistral(key: key),
    model: "mistral-medium-latest",
    conversation: documents.appendingPathComponent("chats/first.jsonl")
)

var reply = ""
for try await event in agent.send("What does EADDRINUSE mean?") {
    if case .text(_, let delta) = event { reply += delta }
}
```

- `Provider(api:baseUrl:key:)` names a provider: `.mistral` or `.openai`, its address, and its key. `Provider.mistral(key:)` and `Provider.openai(baseURL:key:)` are shorthands. Keep the key in the Keychain and pass it in. Bitloop never stores it or prints it. `models()` lists the provider's models.
- `Agent` holds one chat. Its conversation is a JSONL file at the path you choose: Bitloop starts it when the file is missing, and carries it on when it exists. The format is botd's [conversation file](https://botd.sh/specs/conversation/).
- `agent.send(_:)` runs one turn and streams its `Event`s: `.text` and `.reasoning` pieces as they arrive, `.usage` token counts, and `.reply` once a model call's whole reply is saved. It throws a `BitloopError` when the turn fails. One turn runs at a time.
- `agent.cancel()` stops the running turn, and so does leaving the loop early. The conversation stays valid for the next turn.
- `agent.setModel(model:)` changes the model, from the next model call.

To offer the model your app's own tools, such as the calendar or a call to your botd, pass a `ToolHandler`:

```swift
final class Clock: ToolHandler {
    func list() -> [ToolDef] {
        [ToolDef(name: "clock", description: "The time.", parametersJson: #"{"type":"object"}"#)]
    }

    func call(name: String, argumentsJson: String) async -> ToolResult {
        ToolResult(content: Date().formatted(), isError: false)
    }
}

let agent = try Agent(provider: provider, model: model, conversation: file, tools: Clock())
```

With no handler, the model is offered no tools. A call to a tool the handler does not list is answered with an error and never reaches it.

## Build

For development in this folder, use the locked dependencies.

- `cargo fmt --check`, `cargo clippy --all-targets --features bindgen -- -D warnings`.
- `scripts/swift-bindings.sh`: generates the Swift bindings into `build/swift`, on Linux or macOS.

The Swift package needs macOS with Xcode. From the repository's root:

```sh
bitloop/scripts/build-xcframework.sh
swift test
```

The script builds the library for iPhone, the iOS simulator and macOS, all on Apple silicon, generates the bindings, and writes `bitloop/build/BitloopFFI.xcframework` and `bitloop/swift/Sources/Bitloop/Generated/Bitloop.swift`. Git ignores both. To use the package from an app from source, add the local checkout as a package in Xcode after running the script.

## Releases

Use the local source build. The [package manifest](../Package.swift) exposes `Bitloop` only when the XCFramework exists.
