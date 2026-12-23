import XCTest

@testable import BotdClient

final class ManagementTests: XCTestCase {
    private func snapshot(_ connection: FakeConn) async throws {
        let frame = try await connection.frame("request", method: "subscribe_management")
        let id = try XCTUnwrap(frame["id"]?.number)
        let wire = try XCTUnwrap(frame["body"]?["subscription"]?.number)
        XCTAssertNil(frame["body"]?["target"])
        XCTAssertNil(frame["body"]?["after"])
        connection.send(#"{"type":"response","id":\#(id),"body":{"kind":"subscribed","resumed":false}}"#)
        connection.send(#"{"type":"snapshot","subscription":\#(wire),"sequence":7,"body":{"kind":"shell","threads":[],"projects":[],"decisions":[],"bots":[{"id":"b","name":"chief"}],"tasks":[]}}"#)
    }

    func testOrdinaryShellIsSeparateAndObserversNeverAskForManagement() async throws {
        for role in ["operator", "observer", "agent", "guest"] {
            let server = FakeServer()
            server.role = role
            let client = try await server.client()
            let connection = try await server.connection(1)
            let managed = await client.managementShell()
            let general = await client.shell()
            let request = try await connection.frame("request", method: "subscribe")
            XCTAssertEqual(request["body"]?["target"]?["kind"]?.string, "shell")
            if role == "operator" {
                try await snapshot(connection)
                _ = try await within { try await managed.reached(7) }
                XCTAssertEqual(managed.value?.bots?.first?.name, "chief")
                XCTAssertNil(general.value)
            } else {
                XCTAssertEqual(managed.sync, .failed)
                XCTAssertNil(managed.value)
                XCTAssertFalse(connection.frames.contains { $0["body"]?["method"]?.string == "subscribe_management" })
            }
            await client.close()
        }
    }

    func testReconnectRequiresFreshInventoryAndOriginalOperator() async throws {
        for change in ["server", "log", "role"] {
            let server = FakeServer()
            server.highWater = 7
            let client = try await server.client()
            let managed = await client.managementShell()
            let first = try await server.connection(1)
            try await snapshot(first)
            _ = try await within { try await managed.reached(7) }
            first.close()
            let second = try await server.connection(2)
            _ = try await second.frame("request", method: "subscribe_management")
            XCTAssertNil(managed.value)
            XCTAssertNil(managed.state.sequence)
            try await snapshot(second)
            _ = try await within { try await managed.reached(7) }
            switch change {
            case "server": server.serverName = "other"
            case "log": server.logID = "0190a000-0000-7000-8000-00000000ffff"
            default: server.role = "observer"
            }
            second.close()
            let last = try await server.connection(3)
            _ = try await eventually { managed.sync == .failed ? true : nil }
            XCTAssertNil(managed.value)
            XCTAssertNil(managed.state.sequence)
            XCTAssertFalse(last.frames.contains { $0["type"]?.string == "request" })
            await client.close()
        }
    }

    func testManagementRefusalNeverFallsBackOrRetries() async throws {
        for code in ["forbidden", "unknown_method"] {
            let server = FakeServer()
            let client = try await server.client()
            let view = await client.managementShell()
            let first = try await server.connection(1)
            let frame = try await first.frame("request", method: "subscribe_management")
            let id = try XCTUnwrap(frame["id"]?.number)
            first.send(#"{"type":"error","id":\#(id),"code":"\#(code)","message":"refused"}"#)
            _ = try await eventually { view.sync == .failed ? true : nil }
            XCTAssertEqual(first.frames.count, 1)
            first.close()
            let second = try await server.connection(2)
            let thread = await client.thread("th")
            let next = try await second.frame("request", method: "subscribe")
            XCTAssertEqual(next["body"]?["target"]?["kind"]?.string, "thread")
            XCTAssertFalse(second.frames.contains { $0["body"]?["method"]?.string == "subscribe_management" })
            XCTAssertEqual(view.sync, .failed)
            XCTAssertNil(view.value)
            thread.close()
            await client.close()
        }
    }
}
