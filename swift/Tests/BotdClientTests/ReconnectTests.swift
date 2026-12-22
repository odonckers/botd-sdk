import Foundation
import XCTest

@testable import BotdClient

final class ReconnectTests: XCTestCase {
    private func followThread(_ client: Client, _ server: FakeServer) async throws -> LiveView<ThreadState> {
        let view = await client.thread("th")
        let first = try await server.connection(1)
        let request = try await first.frame("request", method: "subscribe")
        let wire = try XCTUnwrap(request["body"]?["subscription"]?.number)
        first.send(#"{"type":"snapshot","subscription":\#(wire),"sequence":7,"body":{"kind":"thread","stream":{"id":"th","version":0}}}"#)
        _ = try await within { try await view.reached(7) }
        return view
    }

    func testNewAuthorityDropsTheCursorAndStopsCommandReplay() async throws {
        for change in ["role", "server", "log", "unknown role"] {
            let server = FakeServer()
            if change == "unknown role" { server.role = "future" }
            server.highWater = 7
            let client = try await server.client()
            let view = try await followThread(client, server)
            let first = try await server.connection(1)
            let attempt = Task {
                try await client.command(retryFor: 2) { id in
                    .threadCommand(.init(command: .interrupt(.init(turn: "t")), commandID: id, thread: "th"))
                }
            }
            let sent = try await first.frame("request", method: "thread_command")
            switch change {
            case "role": server.role = "observer"
            case "server": server.serverName = "another"
            case "log": server.logID = "0190a000-0000-7000-8000-00000000ffff"
            default: break
            }
            first.close()
            let second = try await server.connection(2)
            let request = try await second.frame("request", method: "subscribe")
            XCTAssertNil(request["body"]?["after"], change)
            XCTAssertNil(view.state.sequence, change)
            XCTAssertNil(view.value, change)
            do {
                _ = try await attempt.value
                XCTFail("A command crossed the change of \(change)")
            } catch let error as BotdError {
                XCTAssertEqual(error.code, .outcomeUnknown)
                XCTAssertEqual(sent["body"]?["command_id"]?.string, error.commandID?.rawValue)
            }
            XCTAssertFalse(second.frames.contains { $0["body"]?["method"]?.string == "thread_command" }, change)
            await client.close()
        }
    }

    func testRefusedSubscriptionClearsTheValueAndCursor() async throws {
        let server = FakeServer()
        server.highWater = 7
        let client = try await server.client()
        let view = try await followThread(client, server)
        try await server.connection(1).close()
        let second = try await server.connection(2)
        let request = try await second.frame("request", method: "subscribe")
        XCTAssertEqual(request["body"]?["after"], .number(7))
        let id = try XCTUnwrap(request["id"]?.number)
        second.send(#"{"type":"error","id":\#(id),"code":"forbidden","message":"Access revoked"}"#)
        let state = try await eventually { view.sync == .failed ? view.state : nil }
        XCTAssertNil(state.value)
        XCTAssertNil(state.sequence)
        XCTAssertEqual(state.error, "Access revoked")
        await client.close()
    }

    func testTerminalAuthenticationFailureClearsViewsAndPreservesTheUnansweredID() async throws {
        for code in ["unauthenticated", "certificate_changed"] {
            let server = FakeServer()
            let client = try await server.client()
            let view = try await followThread(client, server)
            let first = try await server.connection(1)
            let attempt = Task { try await client.sendMessage("hello", to: "th") }
            let sent = try await first.frame("request", method: "thread_command")
            server.refuse = code
            first.close()
            let error = try await eventually { () -> BotdError? in
                if case .disconnected(let error) = await client.status, error.needsPairing { return error }
                return nil
            }
            XCTAssertEqual(error.code.rawValue, code)
            XCTAssertNil(view.value)
            XCTAssertNil(view.state.sequence)
            XCTAssertEqual(view.sync, .failed)
            let next = await client.shell()
            XCTAssertEqual(next.sync, .failed)
            do {
                _ = try await attempt.value
                XCTFail("Expected an uncertain outcome")
            } catch let error as BotdError {
                XCTAssertEqual(error.code, .outcomeUnknown)
                XCTAssertEqual(sent["body"]?["command_id"]?.string, error.commandID?.rawValue)
            }
            await client.close()
        }
    }

    func testLiveAuthenticationFailureEndsTheSession() async throws {
        let server = FakeServer()
        let client = try await server.client()
        let view = try await followThread(client, server)
        let first = try await server.connection(1)
        first.send(#"{"type":"error","code":"unauthenticated","message":"Token revoked"}"#)
        _ = try await eventually { view.sync != .live ? true : nil }
        XCTAssertNil(view.value)
        XCTAssertEqual(view.sync, .failed)
        try await Task.sleep(nanoseconds: 400_000_000)
        XCTAssertEqual(server.hellos.count, 1)
        await client.close()
    }
}
