// What the generated bindings leave to the app, in Swift's own style: a
// turn as an AsyncSequence, the conversation as a file URL, and Mistral by
// name.

import Foundation

extension Provider {
    /// Mistral's API, at https://api.mistral.ai/v1.
    public static func mistral(key: String) throws -> Provider {
        try Provider(api: .mistral, baseUrl: "https://api.mistral.ai/v1", key: key)
    }

    /// An OpenAI-compatible server, such as Fireworks AI at
    /// https://api.fireworks.ai/inference/v1, or a local one with no key.
    public static func openai(baseURL: URL, key: String? = nil) throws -> Provider {
        try Provider(api: .openai, baseUrl: baseURL.absoluteString, key: key)
    }
}

extension Agent {
    /// An agent that keeps its conversation in the file at `conversation`.
    /// It carries on the conversation there, or starts one when the file
    /// does not exist.
    public convenience init(
        provider: Provider,
        model: String,
        conversation: URL,
        system: String = "",
        tools: ToolHandler? = nil
    ) throws {
        try self.init(
            provider: provider,
            model: model,
            conversationPath: conversation.path,
            system: system,
            tools: tools
        )
    }

    /// Sends `text` and streams what the turn does, until the model answers
    /// without a tool call. The stream throws a `BitloopError` when the
    /// turn fails. Leaving the loop early, or cancelling its task, cancels
    /// the turn.
    ///
    ///     for try await event in agent.send("What does EADDRINUSE mean?") {
    ///         if case .text(_, let delta) = event { reply += delta }
    ///     }
    public func send(_ text: String) -> AsyncThrowingStream<Event, Error> {
        AsyncThrowingStream { continuation in
            let listener = StreamListener(continuation)
            let task = Task {
                do {
                    try await self.send(text: text, listener: listener)
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { termination in
                if case .cancelled = termination {
                    self.cancel()
                    task.cancel()
                }
            }
        }
    }
}

/// Hands each event of a turn to a stream.
final class StreamListener: Listener {
    private let continuation: AsyncThrowingStream<Event, Error>.Continuation

    init(_ continuation: AsyncThrowingStream<Event, Error>.Continuation) {
        self.continuation = continuation
    }

    func onEvent(event: Event) {
        continuation.yield(event)
    }
}
