import Foundation
import XCTest
@testable import BotdClient

final class BotSettingsTests: XCTestCase {
    func testDisposableSettings() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let id = env["SETTINGS_BOT"], !id.isEmpty, let path = env["CONTACT_SOCKET"] else {
            throw XCTSkip("Run live.py --settings.")
        }
        let bot = Wire.BotId(id)
        let client = Client(name: "settings-tests", token: nil) { try UnixLink(path: path) }
        try await client.start()
        defer { Task { await client.close() } }
        let version = env["CONTACT_VERSION"]
        if version == "old" || version == "124" {
            do { _ = try await client.readBotSettings(bot: bot); XCTFail() }
            catch let error as BotdError { XCTAssertEqual(error.code, "unknown_method") }
            return
        }
        do { _ = try await client.readBotSettings(bot: "00000000-0000-4000-8000-000000000008"); XCTFail() }
        catch let error as BotdError { XCTAssertEqual(error.code, "config_conflict") }
        var form = try await client.readBotSettings(bot: bot)
        XCTAssertNil(form.description)
        try await client.saveBotSettings(form, edit: .setDescription(""))
        do { try await client.saveBotSettings(form, edit: .clearDescription); XCTFail() }
        catch let error as BotdError { XCTAssertEqual(error.code, "config_conflict") }
        form = try await client.readBotSettings(bot: bot)
        XCTAssertEqual(form.description, "")
        try await client.saveBotSettings(form, edit: .clearDescription)
        form = try await client.readBotSettings(bot: bot)
        XCTAssertNil(form.description)
        XCTAssertEqual(form.atomicDescriptionAvatar, version == "132")
        let pair: [BotSettingEdit] = [.setAvatar(.orbit), .setDescription("Plan the day")]
        if version == "132" {
            do { try await client.saveBotSettings(form, edits: [.clearDescription, .setDescription("bad")]); XCTFail() }
            catch let error as BotdError { XCTAssertEqual(error.code, "invalid_config") }
            try await client.saveBotSettings(form, edits: pair)
            do { try await client.saveBotSettings(form, edits: [.clearDescription, .clearAvatar]); XCTFail() }
            catch let error as BotdError { XCTAssertEqual(error.code, "config_conflict") }
            form = try await client.readBotSettings(bot: bot)
            XCTAssertEqual(form.description, "Plan the day")
            XCTAssertEqual(form.avatar?.value, "orbit")
            do {
                try await client.saveBotSettings(form, edits: [.clearAvatar, .setDescription(String(repeating: "x", count: 9000))])
                XCTFail()
            } catch let error as BotdError { XCTAssertEqual(error.code, "invalid_config") }
            form = try await client.readBotSettings(bot: bot)
            XCTAssertEqual(form.description, "Plan the day")
            XCTAssertEqual(form.avatar?.value, "orbit")
            try await client.saveBotSettings(form, edits: [.clearDescription, .clearAvatar])
            form = try await client.readBotSettings(bot: bot)
            XCTAssertNil(form.description)
            XCTAssertNil(form.avatar?.value)
        } else {
            do { try await client.saveBotSettings(form, edits: pair); XCTFail() }
            catch let error as BotdError { XCTAssertEqual(error.code, "invalid_config") }
        }
        if version == "127" {
            XCTAssertNil(form.avatar)
            do { try await client.saveBotSettings(form, edit: .clearAvatar); XCTFail() }
            catch let error as BotdError { XCTAssertEqual(error.code, "invalid_config") }
            return
        }
        XCTAssertTrue(form.avatar?.choices.contains(.orbit) == true)
        try await client.saveBotSettings(form, edit: .setAvatar(.orbit))
        form = try await client.readBotSettings(bot: bot)
        XCTAssertEqual(form.avatar?.value, "orbit")
        try await client.saveBotSettings(form, edit: .clearAvatar)
        form = try await client.readBotSettings(bot: bot)
        XCTAssertNil(form.avatar?.value)
    }
}

extension BotSettingsTests {
    func testRolesAndRedaction() async throws {
        for role in ["observer", "agent", "operator"] {
            let server = FakeServer()
            server.role = role
            server.onFrame = { conn, frame in
                guard case .number(let id) = frame["id"] else { return }
                XCTAssertEqual(role, "operator")
                conn.send(#"{"type":"error","id":\#(Int(id)),"code":"invalid_config","message":"private text"}"#)
            }
            let client = Client(name: "test", token: nil) { try server.dial() }
            try await client.start()
            do { _ = try await client.readBotSettings(bot: "00000000-0000-4000-8000-000000000007"); XCTFail() }
            catch let error as BotdError {
                XCTAssertEqual(error.code, role == "operator" ? "invalid_config" : "forbidden")
                XCTAssertFalse(error.message.contains("private"))
            }
            await client.close()
        }
    }

    func testOfferedChoicesAndSaveAcknowledgment() async throws {
        let server = FakeServer()
        let root = (0..<4).reduce(URL(fileURLWithPath: #filePath)) { url, _ in url.deletingLastPathComponent() }
        let data = try Data(contentsOf: root.appendingPathComponent("testing/contacts/settings-unknown.json"))
        let snapshot = String(decoding: try JSONEncoder().encode(JSONDecoder().decode(JSONValue.self, from: data)), as: UTF8.self)
        let bot: Wire.BotId = "00000000-0000-4000-8000-000000000007"
        server.onFrame = { conn, frame in
            guard case .number(let id) = frame["id"] else { return }
            let answer = frame["body"]?["method"]?.string == "read_bot_settings"
                ? snapshot
                : #"{"kind":"other"}"#
            conn.send(#"{"type":"response","id":\#(Int(id)),"body":\#(answer)}"#)
        }
        let client = Client(name: "test", token: nil) { try server.dial() }
        try await client.start()
        let form = try await client.readBotSettings(bot: bot)
        XCTAssertFalse(form.atomicDescriptionAvatar)
        XCTAssertEqual(form.avatar?.value, "future")
        XCTAssertEqual(form.avatar?.choices, [.orbit])
        do { try await client.saveBotSettings(form, edit: .setAvatar(.blink)); XCTFail() }
        catch let error as BotdError { XCTAssertEqual(error.code, "invalid_config") }
        do { try await client.saveBotSettings(form, edit: .clearDescription); XCTFail() }
        catch let error as BotdError { XCTAssertEqual(error.code, .malformed) }
        await client.close()
    }
}
