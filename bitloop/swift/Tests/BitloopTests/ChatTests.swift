// A chat through the Swift package, against a local OpenAI-compatible
// server: the answer streams, and the app's own tool runs.

import Bitloop
import Foundation
import Network
import XCTest

final class ChatTests: XCTestCase {
    func testAChatStreamsItsAnswerAndCarriesOnFromItsFile() async throws {
        let server = try await FakeServer.start(answers: [says("Hello."), says("Again.")])
        let file = conversationFile()

        let agent = try Agent(provider: .openai(baseURL: server.url), model: "small", conversation: file)
        var reply = ""
        for try await event in agent.send("Hi") {
            if case .text(_, let delta) = event { reply += delta }
        }
        XCTAssertEqual(reply, "Hello.")
        XCTAssertTrue(FileManager.default.fileExists(atPath: file.path))

        let again = try Agent(provider: .openai(baseURL: server.url), model: "small", conversation: file)
        reply = ""
        for try await event in again.send("More") {
            if case .text(_, let delta) = event { reply += delta }
        }
        XCTAssertEqual(reply, "Again.")
        let said = server.requests[1].contains("\"Hello.\"")
        XCTAssertTrue(said, "the second turn carries the first")
    }

    func testTheAppsToolRunsAndTheModelReadsItsResult() async throws {
        let call = #"{"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"clock","arguments":"{}"}}]}}]}"#
        let done = #"{"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}"#
        let server = try await FakeServer.start(answers: [stream([call, done]), says("Noon.")])
        let clock = Clock()
        let agent = try Agent(
            provider: .openai(baseURL: server.url),
            model: "small",
            conversation: conversationFile(),
            tools: clock
        )

        var reply = ""
        for try await event in agent.send("What time is it?") {
            if case .text(_, let delta) = event { reply += delta }
        }

        XCTAssertEqual(reply, "Noon.")
        XCTAssertEqual(clock.calls, ["clock"])
        XCTAssertTrue(server.requests[1].contains("It is noon."))
    }
}

/// An app with one tool, `clock`, that records its calls.
final class Clock: ToolHandler, @unchecked Sendable {
    private let lock = NSLock()
    private var called: [String] = []

    var calls: [String] {
        lock.lock()
        defer { lock.unlock() }
        return called
    }

    func list() -> [ToolDef] {
        [ToolDef(name: "clock", description: "The time.", parametersJson: #"{"type":"object","properties":{}}"#)]
    }

    func call(name: String, argumentsJson: String) async -> ToolResult {
        lock.lock()
        called.append(name)
        lock.unlock()
        return ToolResult(content: "It is noon.", isError: false)
    }
}

func conversationFile() -> URL {
    FileManager.default.temporaryDirectory
        .appendingPathComponent(UUID().uuidString)
        .appendingPathComponent("chat.jsonl")
}

/// A streamed answer made of `chunks`, each a JSON text.
func stream(_ chunks: [String]) -> String {
    chunks.map { "data: \($0)\n\n" }.joined() + "data: [DONE]\n\n"
}

/// A streamed answer of one text chunk.
func says(_ text: String) -> String {
    stream([
        #"{"choices":[{"index":0,"delta":{"content":"\#(text)"}}]}"#,
        #"{"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":2}}"#,
    ])
}

/// A local server that answers each request with the next of its answers,
/// as a text/event-stream, and keeps each request's body. Everything it
/// holds is touched only on its queue.
final class FakeServer: @unchecked Sendable {
    private let listener: NWListener
    private let queue = DispatchQueue(label: "fake-server")
    private var answers: [String]
    private var bodies: [String] = []
    private var ready: CheckedContinuation<Void, Error>?

    private init(answers: [String]) throws {
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any)
        listener = try NWListener(using: parameters)
        self.answers = answers
    }

    static func start(answers: [String]) async throws -> FakeServer {
        let server = try FakeServer(answers: answers)
        try await withCheckedThrowingContinuation { (ready: CheckedContinuation<Void, Error>) in
            server.queue.async {
                server.ready = ready
                server.listener.stateUpdateHandler = { state in
                    switch state {
                    case .ready:
                        server.ready?.resume()
                        server.ready = nil
                    case .failed(let error):
                        server.ready?.resume(throwing: error)
                        server.ready = nil
                    default:
                        break
                    }
                }
                server.listener.newConnectionHandler = { connection in
                    connection.start(queue: server.queue)
                    server.read(connection, Data())
                }
                server.listener.start(queue: server.queue)
            }
        }
        return server
    }

    var url: URL {
        URL(string: "http://127.0.0.1:\(listener.port!.rawValue)/v1")!
    }

    /// The bodies of the requests so far.
    var requests: [String] {
        queue.sync { bodies }
    }

    private func read(_ connection: NWConnection, _ buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { data, _, isComplete, error in
            var buffer = buffer
            if let data { buffer.append(data) }
            if let body = Self.body(of: buffer) {
                self.answer(connection, body)
            } else if isComplete || error != nil {
                connection.cancel()
            } else {
                self.read(connection, buffer)
            }
        }
    }

    /// The request's body, once all of it is in.
    private static func body(of buffer: Data) -> Data? {
        let bytes = [UInt8](buffer)
        let crlf2: [UInt8] = Array("\r\n\r\n".utf8)
        guard bytes.count >= 4,
              let end = (0...(bytes.count - 4)).first(where: { Array(bytes[$0..<$0 + 4]) == crlf2 })
        else { return nil }
        let head = String(decoding: bytes[..<end], as: UTF8.self).lowercased()
        let length = head
            .components(separatedBy: "\r\n")
            .compactMap { line -> Int? in
                guard line.hasPrefix("content-length:") else { return nil }
                return Int(line.dropFirst("content-length:".count).trimmingCharacters(in: .whitespaces))
            }
            .first ?? 0
        let start = end + 4
        guard bytes.count >= start + length else { return nil }
        return Data(bytes[start..<start + length])
    }

    private func answer(_ connection: NWConnection, _ body: Data) {
        bodies.append(String(decoding: body, as: UTF8.self))
        let answer = answers.isEmpty ? "" : answers.removeFirst()
        let response = "HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\nconnection: close\r\n\r\n" + answer
        connection.send(
            content: Data(response.utf8),
            contentContext: .finalMessage,
            isComplete: true,
            completion: .contentProcessed { _ in connection.cancel() }
        )
    }
}
