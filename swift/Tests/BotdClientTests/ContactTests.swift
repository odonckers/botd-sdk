import BotdClient
import Foundation
import XCTest

final class ContactTests: XCTestCase {
    private struct Fixture: Decodable {
        let saved: ContactKey
        let bot: Wire.BotSummary
        let thread: Wire.ThreadSummary
        let cases: [Scenario]
    }

    private struct Scenario: Decodable {
        let server: String
        let duplicate, address, fingerprint, name, sync: String?
        let id: Wire.BotId?
        let role: Wire.Role?
        let archived, worker, task, absent, read: Bool?
        let missing, noThread, found: Bool?
    }

    func testPortableContacts() throws {
        let root = (0..<4).reduce(URL(fileURLWithPath: #filePath)) { url, _ in url.deletingLastPathComponent() }
        let data = try Data(contentsOf: root.appendingPathComponent("testing/contacts/cases.json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: data)
        for c in fixture.cases {
            var bot = fixture.bot
            bot.id = c.id ?? bot.id
            bot.name = c.name ?? bot.name
            if c.noThread == true { bot.standingThread = nil }
            let fingerprint = c.fingerprint ?? fixture.saved.fingerprint
            var thread = fixture.thread
            thread.archived = c.archived == true
            if c.worker == true { thread.parent = thread.id }
            if c.task == true { thread.task = .init(rawValue: thread.id.rawValue) }
            var bots = c.missing == true ? [] : [bot]
            if let duplicate = c.duplicate {
                var other = bot
                if duplicate == "id" { other.name = "other" }
                else { other.id = .init(rawValue: thread.id.rawValue) }
                bots.append(other)
            }
            let shell = Wire.ShellSnapshot(
                decisions: [], projects: [], threads: c.absent == true ? [] : [thread],
                bots: bots)
            let rows = listContacts(
                fingerprint: fingerprint, server: c.server, shell: shell,
                sync: try XCTUnwrap(Sync(rawValue: c.sync ?? "live")), role: c.role ?? .operator)
            XCTAssertEqual(rows.map(\.address), c.address.map { [$0] } ?? [])
            let match = resolveContact(fixture.saved, in: rows)
            XCTAssertEqual(match != nil, c.found == true)
            for row in rows {
                XCTAssertEqual(row.standingThread, c.read == true ? thread.id : nil)
                XCTAssertEqual(row.role, c.role ?? .operator)
                XCTAssertEqual(row.directoryPolicy, "unknown")
            }
        }
    }
}

extension ContactTests {
    private struct Contract: Decodable {
        struct Host: Decodable {
            struct Auth: Decodable {
                let fingerprint, server, name: String
                let bot: Wire.BotId
                let role: Wire.Role
            }
            let authenticated: Auth
            let address: String
            let may_send: Bool
        }
        struct Check: Decodable {
            let saved, connected, expect: String
        }
        let daemons: [Host]
        let checks: [Check]
    }

    func testRustContactsV1() throws {
        let root = (0..<4).reduce(URL(fileURLWithPath: #filePath)) { url, _ in url.deletingLastPathComponent() }
        let directory = root.appendingPathComponent("testing/contacts")
        let data = try Data(contentsOf: directory.appendingPathComponent("contacts-v1.json"))
        let contract = try JSONDecoder().decode(Contract.self, from: data)
        let cases = try Data(contentsOf: directory.appendingPathComponent("cases.json"))
        var thread = try JSONDecoder().decode(Fixture.self, from: cases).thread
        var hosts: [String: [Contact]] = [:]
        for daemon in contract.daemons {
            let auth = daemon.authenticated
            thread.bot = auth.bot
            let bot = Wire.BotSummary(id: auth.bot, name: auth.name, standingThread: thread.id)
            let shell = Wire.ShellSnapshot(decisions: [], projects: [], threads: [thread], bots: [bot])
            let rows = listContacts(
                fingerprint: auth.fingerprint, server: auth.server, shell: shell, sync: .live, role: auth.role)
            let row = try XCTUnwrap(rows.first)
            XCTAssertEqual(row.address, daemon.address)
            XCTAssertEqual(row.standingThread, thread.id)
            XCTAssertEqual(row.role == .operator, daemon.may_send)
            hosts[auth.server] = rows
        }
        for check in contract.checks {
            let key = try XCTUnwrap(hosts[check.saved]?.first?.key)
            let row = resolveContact(key, in: try XCTUnwrap(hosts[check.connected]))
            XCTAssertEqual(row == nil ? "wrong_daemon" : row?.role != .operator ? "forbidden" : "resolve", check.expect)
        }
    }
}

extension ContactTests {
    func testPrivateDiscoveryHints() throws {
        struct Cases: Decodable {
            let now: Int64
            let valid, invalid: [String]
        }
        let root = (0..<4).reduce(URL(fileURLWithPath: #filePath)) { url, _ in url.deletingLastPathComponent() }
        let data = try Data(contentsOf: root.appendingPathComponent("testing/contacts/discovery.json"))
        let cases = try JSONDecoder().decode(Cases.self, from: data)
        for raw in cases.valid {
            let bytes = Data(raw.utf8)
            let hint = try XCTUnwrap(discoveryCandidate(bytes, now: cases.now))
            XCTAssertNil(discoveryCandidate(bytes, now: hint.expiresAt))
        }
        for raw in cases.invalid {
            XCTAssertNil(discoveryCandidate(Data(raw.utf8), now: cases.now), raw)
        }
    }
}
