import Foundation
import XCTest

@testable import BotdClient

final class FramingTests: XCTestCase {
    func testFramesSplitAcrossChunksAndJoinedInOneAreReadWhole() throws {
        let one = try encodeFrame(Wire.ClientFrame.heartbeat)
        let two = try encodeFrame(Wire.ClientFrame.credit(.init(frames: 64, subscription: 1)))
        var reader = FrameReader()
        let all = one + two
        XCTAssertEqual(try reader.push(all.prefix(3)), [])
        let frames = try reader.push(all.dropFirst(3))
        XCTAssertEqual(frames.count, 2)
        XCTAssertEqual(String(decoding: frames[0], as: UTF8.self), #"{"type":"heartbeat"}"#)
        let credit = try JSONDecoder().decode(JSONValue.self, from: frames[1])
        XCTAssertEqual(credit, .object(["type": .string("credit"), "frames": .number(64), "subscription": .number(1)]))
        XCTAssertEqual(Array(one.prefix(4)), [0, 0, 0, 20])
    }

    func testAFrameOver16MiBIsRefused() {
        var reader = FrameReader()
        XCTAssertThrowsError(try reader.push(Data([0x01, 0x00, 0x00, 0x01]))) { error in
            XCTAssertEqual((error as? BotdError)?.code, .malformed)
        }
    }

    func testCommandIDsAreVersion7AndSortByTime() {
        let earlier = commandID(now: Date(timeIntervalSince1970: 1_700_000_000))
        let later = commandID(now: Date(timeIntervalSince1970: 1_700_000_001))
        let pattern = try! NSRegularExpression(pattern: "^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        for id in [earlier, later] {
            XCTAssertEqual(pattern.numberOfMatches(in: id.rawValue, range: NSRange(location: 0, length: 36)), 1, id.rawValue)
        }
        XCTAssertLessThan(earlier.rawValue, later.rawValue)
    }
}

final class WireTests: XCTestCase {
    func testServerFramesDecodeIntoTheirVariants() throws {
        let hello = try decodeFrame(Data(#"{"type":"hello","protocol":1,"server":"nas","log_id":"0190a000-0000-7000-8000-000000000000","high_water":42,"role":"operator","heartbeat_ms":10000,"paired":{"device":"owens-iphone","token":"bdt_0f","proof":"a9"}}"#.utf8))
        guard case .hello(let h) = hello else { return XCTFail("\(hello)") }
        XCTAssertEqual(h.highWater, 42)
        XCTAssertEqual(h.role, .operator)
        XCTAssertEqual(h.paired?.device, "owens-iphone")
        let error = try decodeFrame(Data(#"{"type":"error","code":"unauthenticated","message":"pair it again"}"#.utf8))
        guard case .error(let e) = error else { return XCTFail("\(error)") }
        XCTAssertNil(e.id)
        XCTAssertEqual(e.code, .unauthenticated)
    }

    func testAVariantANewerServerAddedReadsAsOtherAndKeepsItsFields() throws {
        let frame = try decodeFrame(Data(#"{"type":"gossip","subscription":3}"#.utf8))
        guard case .other(let value) = frame else { return XCTFail("\(frame)") }
        XCTAssertEqual(frame.type, "gossip")
        XCTAssertEqual(value["subscription"], .number(3))
        let code = try JSONDecoder().decode(Wire.ErrorCode.self, from: Data(#""brand_new""#.utf8))
        XCTAssertEqual(code.rawValue, "brand_new")
    }

    func testARequestEncodesWithItsTagAndItsFields() throws {
        let body = Wire.RequestBody.threadCommand(.init(
            command: .sendMessage(.init(item: "i", message: .init(text: "hi"), turn: "t")), commandID: "c", thread: "th"))
        let json = try JSONValue(encoding: body)
        XCTAssertEqual(json["method"], .string("thread_command"))
        XCTAssertEqual(json["command_id"], .string("c"))
        XCTAssertEqual(json["command"]?["type"], .string("send_message"))
        XCTAssertEqual(json["command"]?["message"]?["text"], .string("hi"))
        XCTAssertNil(json["command"]?["message"]?["attachments"])
        XCTAssertEqual(try json.decode(as: Wire.RequestBody.self), body)
        XCTAssertEqual(try JSONValue(encoding: Wire.RequestBody.listDevices), .object(["method": .string("list_devices")]))
    }
}

final class PairingTests: XCTestCase {
    func testProofsMatchBotdsVectors() {
        let zero = Data(count: 32)
        XCTAssertEqual(
            Pairing.proof(code: "0000000000000000", fingerprint: zero, side: .client),
            "e0a034ab68d8de18845420085db7295abcc835c4d7d993312ffcc2c90263e33c")
        XCTAssertEqual(
            Pairing.proof(code: "0000000000000000", fingerprint: zero, side: .server),
            "d5fe1367e269f839a0d11fd1a50ab8324f68a186e4e02be1d2852ddfa0ce0033")
        XCTAssertEqual(
            Pairing.fingerprint(of: Data("cert".utf8)).hex,
            "06298432e8066b29e2223bcc23aa9504b56ae508fabf3435508869b9c3190e22")
    }

    func testTheProofsOfTheTwoSidesDifferAndCoverTheCertificate() {
        let code = "7KQ2M9XD4TRBHC0W"
        let seen = Pairing.fingerprint(of: Data("the server's certificate".utf8))
        let other = Pairing.fingerprint(of: Data("a certificate in the middle".utf8))
        let client = Pairing.proof(code: code, fingerprint: seen, side: .client)
        XCTAssertTrue(Pairing.verify(client, code: code, fingerprint: seen, side: .client))
        XCTAssertFalse(Pairing.verify(client, code: code, fingerprint: seen, side: .server))
        XCTAssertFalse(Pairing.verify(client, code: code, fingerprint: other, side: .client))
        XCTAssertFalse(Pairing.verify(client, code: "7KQ2M9XD4TRBHC0X", fingerprint: seen, side: .client))
        XCTAssertFalse(Pairing.verify("nope", code: code, fingerprint: seen, side: .client))
    }

    func testACodeIsNormalizedTheWayAPersonMightTypeIt() {
        XCTAssertEqual(Pairing.normalize("7kq2-m9xd 4trb-hcOw"), "7KQ2M9XD4TRBHC0W")
        XCTAssertEqual(Pairing.normalize("lI00-0000-0000-0000"), "1100000000000000")
        XCTAssertNil(Pairing.normalize("7KQ2-M9XD-4TRB"))
        XCTAssertNil(Pairing.normalize("UUUU-UUUU-UUUU-UUUU"))
    }

    func testAPairingURIIsRead() throws {
        let fp = Pairing.fingerprint(of: Data("cert".utf8)).hex
        let uri = try PairingURI("botd-pair://nas.tailnet.ts.net:7443?code=7KQ2-M9XD-4TRB-HC0W&fp=\(fp.uppercased())&name=my%20nas")
        XCTAssertEqual(uri.host, "nas.tailnet.ts.net")
        XCTAssertEqual(uri.port, 7443)
        XCTAssertEqual(uri.code, "7KQ2-M9XD-4TRB-HC0W")
        XCTAssertEqual(uri.fingerprint, fp)
        XCTAssertEqual(uri.name, "my nas")
        let bare = try PairingURI("  botd-pair://[::1]:7443/?code=7KQ2M9XD4TRBHC0W ")
        XCTAssertEqual(bare.host, "::1")
        XCTAssertNil(bare.fingerprint)
        for bad in [
            "https://nas:7443?code=7KQ2-M9XD-4TRB-HC0W", "botd-pair://nas?code=7KQ2-M9XD-4TRB-HC0W",
            "botd-pair://nas:7443?fp=00", "botd-pair://nas:7443?code=7KQ2-M9XD-4TRB-HC0W&fp=00",
            "botd-pair://nas:99999?code=7KQ2-M9XD-4TRB-HC0W", "botd-pair://:7443?code=7KQ2-M9XD-4TRB-HC0W",
        ] {
            XCTAssertThrowsError(try PairingURI(bad), bad) { XCTAssertEqual(($0 as? BotdError)?.code, .invalidURI) }
        }
    }

    func testPrintedCredentialsLeaveTheTokenOut() {
        let credentials = Credentials(
            host: "nas", port: 7443, fingerprint: String(repeating: "a", count: 64), token: "bdt_secret",
            device: "phone", server: "nas", role: .operator)
        XCTAssertFalse("\(credentials)".contains("secret"))
        XCTAssertFalse(String(reflecting: credentials).contains("secret"))
    }
}

final class FoldTests: XCTestCase {
    private func shell(_ json: String) throws -> Wire.ShellSnapshot {
        try JSONDecoder().decode(Wire.ShellSnapshot.self, from: Data(json.utf8))
    }

    private func changes(_ json: String) throws -> [Wire.ShellChange] {
        try JSONDecoder().decode([Wire.ShellChange].self, from: Data(json.utf8))
    }

    func testShellRowsAreKeptInIDOrderReplacedByIDAndRemovedByID() throws {
        let project = { (id: String, title: String) in
            #"{"kind":"project_upserted","project":{"id":"\#(id)","title":"\#(title)","root":"/x","created_at":1}}"#
        }
        var s = try shell(#"{"projects":[],"threads":[],"decisions":[]}"#)
        s = applyShellChanges(s, try changes("[\(project("b", "B")),\(project("a", "A")),\(project("c", "C"))]"))
        XCTAssertEqual(s.projects.map(\.id), ["a", "b", "c"])
        s = applyShellChanges(s, try changes("[\(project("b", "B2")),{\"kind\":\"project_removed\",\"project\":\"a\"}]"))
        XCTAssertEqual(s.projects.map(\.title), ["B2", "C"])
        let bot = #"{"kind":"bot_upserted","bot":{"id":"b1","name":"scout"}}"#
        s = applyShellChanges(s, try changes("[\(bot)]"))
        XCTAssertEqual(s.bots?.map(\.name), ["scout"])
    }

    func testAShellChangeOfAnUnknownKindChangesNothing() throws {
        let s = try shell(#"{"projects":[],"threads":[],"decisions":[]}"#)
        let unknown = try changes(#"[{"kind":"weather_changed","sky":"blue"}]"#)
        guard case .other = unknown[0] else { return XCTFail("\(unknown)") }
        XCTAssertEqual(applyShellChanges(s, unknown), s)
    }

    private let created = #"{"id":"th","version":1,"thread":{"id":"th","project":"p","title":"t","profile":"claude","model":{"model":"m"},"permission_mode":"auto","archived":false,"created_at":1,"last_activity_at":1,"turns":[],"items":[],"requests":[]}}"#

    private func record(_ version: Int64, _ event: String?) throws -> Wire.ThreadRecord {
        let body = event.map { #","event":\#($0)"# } ?? ""
        return try JSONDecoder().decode(Wire.ThreadRecord.self, from: Data(
            #"{"version":\#(version),"command":"c","recorded_at":\#(version * 10)\#(body)}"#.utf8))
    }

    private func state() throws -> ThreadState {
        ThreadState(snapshot: try JSONDecoder().decode(Wire.ThreadStream.self, from: Data(created.utf8)))
    }

    func testAThreadEventThatSkipsAVersionIsAGap() throws {
        XCTAssertNil(try state().applying(try record(3, #"{"type":"thread_renamed","title":"x"}"#)))
    }

    func testAnEventBotdCouldNotReadStillTakesItsVersion() throws {
        let next = try XCTUnwrap(try state().applying(try record(2, nil)))
        XCTAssertEqual(next.stream.version, 2)
        let unknown = try XCTUnwrap(try state().applying(try record(2, #"{"type":"thread_painted","color":"red"}"#)))
        XCTAssertEqual(unknown.stream.version, 2)
        XCTAssertEqual(unknown.stream.thread?.title, "t")
    }

    func testInboxAndDecisionEventsAreLeftToAFreshSnapshot() throws {
        XCTAssertNil(try state().applying(try record(2, #"{"type":"inbox_dropped","item":"i"}"#)))
        XCTAssertNil(try state().applying(try record(2, #"{"type":"decision_withdrawn","decision":"d"}"#)))
    }

    func testATurnFoldsFromQueuedToSettledAndItsStreamingTextGoes() throws {
        var s = try state()
        let events = [
            #"{"type":"turn_queued","turn":"t1","item":"i1","message":{"text":"hi"}}"#,
            #"{"type":"turn_starting","turn":"t1","profile":"claude","model":{"model":"m"},"permission_mode":"auto"}"#,
            #"{"type":"turn_running","turn":"t1"}"#,
        ]
        for (i, event) in events.enumerated() { s = try XCTUnwrap(s.applying(try record(Int64(i + 2), event))) }
        s = s.applying(try JSONDecoder().decode(Wire.Delta.self, from: Data(
            #"{"thread":"th","turn":"t1","item":"i2","channel":"assistant_text","text":"hel"}"#.utf8)))
        s = s.applying(try JSONDecoder().decode(Wire.Delta.self, from: Data(
            #"{"thread":"th","turn":"t1","item":"i2","channel":"assistant_text","text":"lo"}"#.utf8)))
        XCTAssertEqual(s.streaming.map(\.text), ["hello"])
        let more = [
            #"{"type":"item_recorded","turn":"t1","item":"i2","content":{"kind":"assistant_message","text":"hello"},"outcome":{"status":"completed"}}"#,
            #"{"type":"turn_finishing","turn":"t1","outcome":{"kind":"completed"}}"#,
            #"{"type":"turn_settled","turn":"t1","checkpoint":{"kind":"not_captured"}}"#,
        ]
        for (i, event) in more.enumerated() { s = try XCTUnwrap(s.applying(try record(Int64(i + 5), event))) }
        let thread = try XCTUnwrap(s.stream.thread)
        XCTAssertEqual(thread.turns.count, 1)
        XCTAssertTrue(thread.turns[0].ran)
        guard case .settled = thread.turns[0].state else { return XCTFail("\(thread.turns[0].state)") }
        XCTAssertEqual(thread.items.map(\.id), ["i1", "i2"])
        XCTAssertEqual(thread.items[0].content.userMessage?.text, "hi")
        XCTAssertEqual(thread.lastActivityAt, 70)
        XCTAssertEqual(s.streaming, [])
    }
}
