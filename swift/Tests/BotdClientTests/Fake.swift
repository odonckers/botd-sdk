// A stand-in botd server over in-memory links, for tests of what a real
// server rarely does on cue: dropping a connection mid-command, going
// silent, or changing its log.
import Foundation
import XCTest

@testable import BotdClient

/// One end of an in-memory byte stream.
final class PipeEnd: Link, @unchecked Sendable {
    private let continuation: AsyncStream<Data>.Continuation
    private var iterator: AsyncStream<Data>.AsyncIterator
    var peer: PipeEnd?

    init() {
        var made: AsyncStream<Data>.Continuation?
        let stream = AsyncStream<Data> { made = $0 }
        continuation = made!
        iterator = stream.makeAsyncIterator()
    }

    static func pair() -> (PipeEnd, PipeEnd) {
        let a = PipeEnd(), b = PipeEnd()
        a.peer = b
        b.peer = a
        return (a, b)
    }

    func send(_ data: Data) { peer?.continuation.yield(data) }

    func receive() async throws -> Data {
        guard let data = await iterator.next() else { throw BotdError(.closed, "The pipe closed.") }
        return data
    }

    func close() {
        continuation.finish()
        peer?.continuation.finish()
    }
}

/// A connection to the fake server, from the server's side.
final class FakeConn: @unchecked Sendable {
    let link: PipeEnd
    private let lock = NSLock()
    private var received: [JSONValue] = []

    init(link: PipeEnd) { self.link = link }

    /// The frames the client sent after its hello.
    var frames: [JSONValue] { lock.locked { received } }

    func record(_ frame: JSONValue) { lock.locked { received.append(frame) } }

    func send(_ json: String) {
        let data = Data(json.utf8)
        let length = UInt32(data.count)
        link.send(Data([UInt8(length >> 24), UInt8(length >> 16 & 0xff), UInt8(length >> 8 & 0xff), UInt8(length & 0xff)]) + data)
    }

    func close() { link.close() }

    /// Waits for a frame of `type` with `method`, if given, and returns it.
    func frame(_ type: String, method: String? = nil, after skip: Int = 0) async throws -> JSONValue {
        try await eventually {
            frames.filter { $0["type"]?.string == type && (method == nil || $0["body"]?["method"]?.string == method) }
                .dropFirst(skip).first
        }
    }
}

final class FakeServer: @unchecked Sendable {
    private let lock = NSLock()
    private var conns: [FakeConn] = []
    var logID = "0190a000-0000-7000-8000-000000000000"
    var serverName = "fake"
    var role = "operator"
    var highWater: Int64?
    var heartbeatMs: Int64 = 10000
    /// When set, the hello is answered with this error, as a refused token is.
    var refuse: String?
    var reachable = true
    /// Called with each frame after the hello.
    var onFrame: @Sendable (FakeConn, JSONValue) -> Void = { _, _ in }
    /// Each hello the server got.
    var hellos: [JSONValue] { lock.locked { greeted } }
    private var greeted: [JSONValue] = []

    func dial() throws -> Link {
        guard lock.locked({ reachable }) else { throw BotdError(.unreachable, "The fake is down.") }
        let (client, server) = PipeEnd.pair()
        let conn = FakeConn(link: server)
        Task {
            var reader = FrameReader()
            var hello = false
            while let chunk = try? await server.receive(), let frames = try? reader.push(chunk) {
                for data in frames {
                    guard let frame = try? JSONDecoder().decode(JSONValue.self, from: data) else { continue }
                    if !hello, frame["type"]?.string == "hello" {
                        hello = true
                        lock.locked { greeted.append(frame) }
                        if let code = lock.locked({ refuse }) {
                            conn.send(#"{"type":"error","code":"\#(code)","message":"refused"}"#)
                            conn.close()
                            return
                        }
                        let high = lock.locked { highWater }.map { #","high_water":\#($0)"# } ?? ""
                        conn.send(#"{"type":"hello","protocol":1,"server":"\#(serverName)","log_id":"\#(logID)"\#(high),"role":"\#(role)","heartbeat_ms":\#(heartbeatMs)}"#)
                        lock.locked { conns.append(conn) }
                        continue
                    }
                    conn.record(frame)
                    onFrame(conn, frame)
                }
            }
        }
        return client
    }

    func syncConnections() -> [FakeConn] { lock.locked { conns } }

    /// Returns once `n` connections have said hello.
    func connection(_ n: Int) async throws -> FakeConn {
        try await eventually { lock.locked { conns.count >= n ? conns[n - 1] : nil } }
    }

    func client(name: String = "test") async throws -> Client {
        let client = Client(name: name, token: "bdt_test") { [self] in try self.dial() }
        try await client.start()
        return client
    }
}

/// Polls `check` until it returns a value, for up to `seconds`.
func eventually<T>(_ seconds: TimeInterval = 5, _ check: () async throws -> T?) async throws -> T {
    let until = Date().addingTimeInterval(seconds)
    while Date() < until {
        if let value = try await check() { return value }
        try await Task.sleep(nanoseconds: 5_000_000)
    }
    throw BotdError(.closed, "Timed out waiting.")
}

/// Runs `body`, failing it after `seconds`.
func within<T: Sendable>(_ seconds: TimeInterval = 10, _ body: @escaping @Sendable () async throws -> T) async throws -> T {
    try await withThrowingTaskGroup(of: T.self) { group in
        group.addTask { try await body() }
        group.addTask {
            try await Task.sleep(nanoseconds: UInt64(seconds * 1e9))
            throw BotdError(.closed, "Timed out after \(seconds) seconds.")
        }
        let value = try await group.next()!
        group.cancelAll()
        return value
    }
}

/// A shell snapshot with nothing in it, as JSON.
let emptyShell = #"{"kind":"shell","projects":[],"threads":[],"decisions":[]}"#
