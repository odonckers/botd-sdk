import Foundation
import XCTest
@testable import BotdClient

final class DirectoryTests: XCTestCase {
    func testAuthorizedAvatars() async throws {
        struct Vector: Decodable {
            struct Request: Decodable { let address: String? }
            let request: Request
            let response: JSONValue
            let reduced_motion: Bool
            let expected_without_poster: String
        }
        struct Fixture: Decodable { let cases: [Vector] }
        let root = (0..<4).reduce(URL(fileURLWithPath: #filePath)) { url, _ in url.deletingLastPathComponent() }
        let data = try Data(contentsOf: root.appendingPathComponent("testing/contacts/botline-avatar-cases.json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: data)
        let server = FakeServer()
        let pin = String(repeating: "1", count: 64)
        let client = Client(name: "test", token: "bdt_test", contactPin: pin) { try server.dial() }
        try await client.start()
        for vector in fixture.cases {
            let address = vector.request.address?.replacingOccurrences(of: "@home", with: "@fake")
            let response = String(decoding: try JSONEncoder().encode(vector.response), as: UTF8.self)
            server.onFrame = { conn, frame in
                guard case .number(let id) = frame["id"] else { return }
                XCTAssertEqual(frame["body"]?["method"]?.string, address == nil ? "list_contacts" : "resolve_contact")
                XCTAssertEqual(frame["body"]?["address"]?.string, address)
                conn.send(#"{"type":"response","id":\#(Int(id)),"body":\#(response)}"#)
            }
            guard case .available(let rows) = try await client.contactDirectory(address: address) else {
                return XCTFail("Expected supported directory")
            }
            if let first = rows.first {
                XCTAssertEqual(first.key?.fingerprint, pin)
                XCTAssertEqual(first.key?.bot, first.bot)
                let icon = vector.reduced_motion ? "initials" : first.avatar?.rawValue ?? "initials"
                XCTAssertEqual(icon, vector.expected_without_poster)
            } else {
                XCTAssertEqual(vector.expected_without_poster, "unavailable")
            }
        }
        await client.close()
    }

    func testDisposableDirectory() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let path = env["CONTACT_SOCKET"], let version = env["CONTACT_VERSION"] else {
            throw XCTSkip("Run testing/contacts/live.py with a disposable daemon.")
        }
        let client = Client(name: "directory-tests", token: nil) { try UnixLink(path: path) }
        try await client.start()
        defer { Task { await client.close() } }
        let result = try await client.contactDirectory()
        if version == "old" {
            XCTAssertEqual(result, .unsupported)
            return
        }
        guard case .available(let rows) = result else { return XCTFail("Expected supported directory") }
        let hello = await client.hello
        let host = try XCTUnwrap(hello?.server)
        XCTAssertEqual(rows.map(\.address), ["chief@" + host])
        XCTAssertNil(rows.first?.key)
        XCTAssertEqual(rows.first?.avatar, version == "124" ? .orbit : nil)
        let partial = try await client.contactDirectory(address: "hid@" + host)
        XCTAssertEqual(partial, .available([]))
        guard case .available(let exact) = try await client.contactDirectory(address: "hidden@" + host) else {
            return XCTFail("Missing exact answer")
        }
        let row = try XCTUnwrap(exact.first)
        XCTAssertEqual(row.avatar, version == "124" ? .blink : nil)
        let target = try await client.contactThread(row)
        let view = try await client.subscribeContact(row)
        let opened = try await within { try await view.until { _, state in state.sync == .live } }
        XCTAssertEqual(opened.stream.thread?.id, target)
    }
}

extension DirectoryTests {
    func testObserverCannotSendAndSelectionCannotMoveToAnotherClient() async throws {
        let server = FakeServer()
        server.role = "observer"
        let body = #"{"kind":"contacts","entries":[{"id":"00000000-0000-4000-8000-000000000007","name":"chief","standing_thread":"00000000-0000-4000-8000-000000000017"}]}"#
        server.onFrame = { conn, frame in
            guard case .number(let id) = frame["id"] else { return }
            conn.send(#"{"type":"response","id":\#(Int(id)),"body":\#(body)}"#)
        }
        let client = try await server.client()
        let another = try await server.client()
        guard case .available(let rows) = try await client.contactDirectory() else { return XCTFail("Unavailable") }
        let row = try XCTUnwrap(rows.first)
        XCTAssertEqual(row.role, .observer)
        do {
            _ = try await client.contactThread(row)
            XCTFail("Observer received a send target")
        } catch let error as BotdError {
            XCTAssertEqual(error.code, .forbidden)
        }
        do {
            _ = try await another.subscribeContact(row)
            XCTFail("Reused a selection on a different client")
        } catch let error as BotdError {
            XCTAssertEqual(error.code, .unavailable)
        }
        await client.close()
        await another.close()
    }
}
