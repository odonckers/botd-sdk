import Foundation
import XCTest

@testable import BotdClient

final class ClientTests: XCTestCase {
    #if canImport(Network)
        func testLocalSocketRejectsInvalidPathsBeforeDialing() async throws {
            let paths = ["", "relative.sock", "tcp://localhost:7443", "/tmp/a\0b",
                         "/" + String(repeating: "x", count: 103),
                         "/" + String(repeating: "é", count: 52)]
            for path in paths {
                do {
                    let client = try await Client.connect(socketPath: path)
                    await client.close()
                    XCTFail("Accepted invalid socket path")
                } catch let error as BotdError {
                    XCTAssertEqual(error.code, .unreachable)
                    XCTAssertEqual(error.message, "Expected an absolute Unix socket path under 104 bytes.")
                }
            }
        }
    #endif

    func testTokenlessHelloKeepsTheServersRoleAndHasNoPin() async throws {
        let server = FakeServer()
        server.role = "observer"
        let client = Client(name: "local", token: nil) { try server.dial() }
        try await client.start()
        let hello = try XCTUnwrap(server.hellos.first)
        XCTAssertTrue(hello["token"] == nil || hello["token"] == .null)
        let session = await client.directorySession
        XCTAssertNil(session?.pin)
        XCTAssertEqual(session?.hello.role, .observer)
        await client.close()
    }

    private func accepted(_ conn: FakeConn, _ request: JSONValue, through: Int64 = 1) {
        conn.send(#"{"type":"response","id":\#(request["id"]!.number!),"body":{"kind":"outcome","result":"accepted","events":1,"through":\#(through)}}"#)
    }

    func testTheHelloCarriesTheTokenAndTheClientsName() async throws {
        let server = FakeServer()
        let client = try await server.client(name: "phone 1.0")
        XCTAssertEqual(server.hellos.first?["token"], .string("bdt_test"))
        XCTAssertEqual(server.hellos.first?["client"], .string("phone 1.0"))
        XCTAssertEqual(server.hellos.first?["protocol"], .number(1))
        let status = await client.status
        guard case .connected(let hello) = status else { return XCTFail("\(status)") }
        XCTAssertEqual(hello.server, "fake")
        await client.close()
    }

    func testWorkerRepliesMatchActionAndAssignment() async throws {
        let server = FakeServer()
        let client = try await server.client()
        server.onFrame = { conn, frame in
            guard frame["type"]?.string == "request" else { return }
            if frame["body"]?["method"]?.string == "review_peer_worker" {
                conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"peer_worker_review","command":"c","parent":"p","task":"t","action":"present","review":"show","summary":"work"}}"#)
                return
            }
            if frame["body"]?["review"]?.string == "show" {
                conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"peer_worker_presented","command":"c","parent":"p","task":"t"}}"#)
                return
            }
            let text = frame["body"]?["review"]?.string == "bad" ? #"\u001B[2J"# : "summary"
            conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"peer_worker_result","command":"c","parent":"p","task":"t","start":"s","release":"r","text":"\#(text)"}}"#)
        }
        func call(_ action: Wire.PeerWorkerAction, _ task: Wire.TaskId) -> Wire.RequestBody {
            .confirmPeerWorker(.init(action: action, command: "c", parent: "p", review: "v", task: task))
        }
        let preview = try await client.request(.reviewPeerWorker(
            .init(action: .present, command: "c", parent: "p", task: "t")))
        guard case .peerWorkerReview(let review) = preview else {
            await client.close()
            return XCTFail("Missing preview")
        }
        let shown = try await client.request(.confirmPeerWorker(
            .init(action: .present, command: "c", parent: "p", review: review.review, task: "t")))
        XCTAssertEqual(shown.kind, "peer_worker_presented")
        let request = call(.receive, "t")
        let reply = try await client.request(request)
        XCTAssertEqual(reply.kind, "peer_worker_result")
        let unsafe = Wire.RequestBody.confirmPeerWorker(
            .init(action: .receive, command: "c", parent: "p", review: "bad", task: "t"))
        let wrongReview = Wire.RequestBody.reviewPeerWorker(
            .init(action: .receive, command: "c", parent: "p", task: "t"))
        for wrong in [call(.present, "t"), call(.receive, "different"), unsafe, wrongReview] {
            do {
                _ = try await client.request(wrong)
                XCTFail("Accepted a mismatched reply")
            } catch let error as BotdError {
                XCTAssertEqual(error.code, .unexpected)
            }
        }
        do {
            _ = try await client.command { _ in request }
            XCTFail("Accepted an operation that cannot be retried")
        } catch let error as BotdError {
            XCTAssertEqual(error.code, .unexpected)
        }
        await client.close()
    }

    func testACommandWhoseAnswerWasLostIsSentAgainUnderTheSameIDAndAnsweredOnce() async throws {
        let server = FakeServer()
        let client = try await server.client()
        server.onFrame = { conn, frame in
            guard frame["body"]?["method"]?.string == "thread_command" else { return }
            // The first connection drops the command; the second answers it.
            if conn === (try? server.connectionNow(1)) { conn.close() } else {
                conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"outcome","result":"accepted","events":1,"through":7}}"#)
            }
        }
        let sent = try await client.sendMessage("hi", to: "th")
        XCTAssertEqual(sent.through, 7)
        let first = try await server.connection(1).frame("request", method: "thread_command")
        let second = try await server.connection(2).frame("request", method: "thread_command")
        XCTAssertEqual(first["body"]?["command_id"], second["body"]?["command_id"])
        XCTAssertEqual(second["body"]?["command"]?["turn"]?.string, sent.turn.rawValue)
        await client.close()
    }

    func testACommandThatCannotBeDeliveredInTimeReportsItsIDAsOutcomeUnknown() async throws {
        let server = FakeServer()
        let client = try await server.client()
        do {
            _ = try await client.command(retryFor: 0.3) { id in
                .threadCommand(.init(command: .interrupt(.init(turn: "t")), commandID: id, thread: "th"))
            }
            XCTFail("answered")
        } catch let error as BotdError {
            XCTAssertEqual(error.code, .outcomeUnknown)
            let sent = try await server.connection(1).frame("request", method: "thread_command")
            XCTAssertEqual(sent["body"]?["command_id"]?.string, error.commandID?.rawValue)
        }
        await client.close()
    }

    func testARefusalIsAnErrorWithTheProtocolsCode() async throws {
        let server = FakeServer()
        server.onFrame = { conn, frame in
            conn.send(#"{"type":"error","id":\#(frame["id"]!.number!),"code":"forbidden","message":"An observer cannot send commands."}"#)
        }
        let client = try await server.client()
        do {
            _ = try await client.sendMessage("hi", to: "th")
            XCTFail("answered")
        } catch let error as BotdError {
            XCTAssertEqual(error.code, .forbidden)
            XCTAssertEqual(error.message, "An observer cannot send commands.")
        }
        await client.close()
    }

    func testARejectedCommandThrowsRejectedWithTheRejection() async throws {
        let server = FakeServer()
        server.onFrame = { conn, frame in
            conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"outcome","result":"rejected","rejection":{"type":"thread_not_found"}}}"#)
        }
        let client = try await server.client()
        do {
            _ = try await client.sendMessage("hi", to: "th")
            XCTFail("answered")
        } catch let error as BotdError {
            XCTAssertEqual(error.code, .rejected)
            XCTAssertEqual(error.rejection?.type, "thread_not_found")
        }
        await client.close()
    }

    func testAViewGoesStaleWhenTheLinkDropsThenLiveAgainFromAFreshSnapshot() async throws {
        let server = FakeServer()
        server.onFrame = { conn, frame in
            guard frame["body"]?["method"]?.string == "subscribe" else { return }
            let wire = frame["body"]!["subscription"]!.number!
            conn.send(#"{"type":"snapshot","subscription":\#(wire),"sequence":5,"body":\#(emptyShell)}"#)
            conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"subscribed","resumed":false}}"#)
        }
        let client = try await server.client()
        let view = await client.shell()
        _ = try await within { try await view.until { _, state in state.sync == .live } }
        XCTAssertEqual(view.state.sequence, 5)
        try await server.connection(1).close()
        _ = try await within { try await view.until { _, state in state.sync == .stale } }
        XCTAssertNotNil(view.value, "a stale view keeps its value")
        _ = try await server.connection(2)
        _ = try await within { try await view.until { _, state in state.sync == .live } }
        await client.close()
        XCTAssertTrue(view.isClosed)
    }

    func testEventsFoldInOrderAndOneThatSkipsTakesTheViewAgainFromASnapshot() async throws {
        let server = FakeServer()
        server.onFrame = { conn, frame in
            guard frame["body"]?["method"]?.string == "subscribe" else { return }
            let wire = frame["body"]!["subscription"]!.number!
            conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"subscribed","resumed":false}}"#)
            conn.send(#"{"type":"snapshot","subscription":\#(wire),"sequence":5,"body":\#(emptyShell)}"#)
        }
        let client = try await server.client()
        let view = await client.shell()
        _ = try await within { try await view.until { _, state in state.sync == .live } }
        let conn = try await server.connection(1)
        let project = #"{"kind":"project_upserted","project":{"id":"p1","title":"one","root":"/x","created_at":1}}"#
        conn.send(#"{"type":"event","subscription":1,"sequence":6,"previous":5,"body":{"kind":"shell","changes":[\#(project)]}}"#)
        let one = try await within { try await view.until { shell, _ in shell.projects.count == 1 } }
        XCTAssertEqual(one.projects.first?.title, "one")
        XCTAssertEqual(view.state.sequence, 6)
        // Sequence 7 was missed.
        conn.send(#"{"type":"event","subscription":1,"sequence":8,"previous":7,"body":{"kind":"shell","changes":[]}}"#)
        let again = try await conn.frame("request", method: "subscribe", after: 1)
        XCTAssertEqual(again["body"]?["subscription"], .number(2))
        _ = try await conn.frame("request", method: "unsubscribe")
        await client.close()
    }

    func testAThreadViewResumesAfterAReconnectFromWhereItWas() async throws {
        let server = FakeServer()
        server.highWater = 9
        let stream = #"{"id":"th","version":0}"#
        server.onFrame = { conn, frame in
            guard frame["body"]?["method"]?.string == "subscribe" else { return }
            let wire = frame["body"]!["subscription"]!.number!
            let resumed = frame["body"]?["after"] != nil
            conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"subscribed","resumed":\#(resumed)}}"#)
            if !resumed {
                conn.send(#"{"type":"snapshot","subscription":\#(wire),"sequence":9,"body":{"kind":"thread","stream":\#(stream)}}"#)
            }
        }
        let client = try await server.client()
        let view = await client.thread("th")
        _ = try await within { try await view.until { _, state in state.sync == .live } }
        let credit = try await server.connection(1).frame("credit")
        XCTAssertEqual(credit["frames"], .number(256))
        try await server.connection(1).close()
        let again = try await server.connection(2).frame("request", method: "subscribe")
        XCTAssertEqual(again["body"]?["after"], .number(9))
        _ = try await within { try await view.until { _, state in state.sync == .live } }
        XCTAssertEqual(view.state.sequence, 9)
        await client.close()
    }

    func testAServerThatGoesSilentIsLeftAndTheClientReconnects() async throws {
        let server = FakeServer()
        server.heartbeatMs = 50
        let client = try await server.client()
        let first = try await server.connection(1)
        _ = try await first.frame("heartbeat")
        _ = try await server.connection(2)
        await client.close()
    }

    func testAViewOfAnotherLogIsDroppedNotShownAsThisServers() async throws {
        let server = FakeServer()
        server.onFrame = { conn, frame in
            guard frame["body"]?["method"]?.string == "subscribe" else { return }
            let wire = frame["body"]!["subscription"]!.number!
            conn.send(#"{"type":"response","id":\#(frame["id"]!.number!),"body":{"kind":"subscribed","resumed":false}}"#)
            if wire == 1 {
                conn.send(#"{"type":"snapshot","subscription":1,"sequence":5,"body":\#(emptyShell)}"#)
            }
        }
        let client = try await server.client()
        let view = await client.shell()
        _ = try await within { try await view.until { _, state in state.sync == .live } }
        server.logID = "0190a000-0000-7000-8000-00000000ffff"
        try await server.connection(1).close()
        _ = try await server.connection(2)
        let state = try await eventually { view.state.sync == .syncing && view.state.value == nil ? view.state : nil }
        XCTAssertNil(state.sequence)
        let resubscribe = try await server.connection(2).frame("request", method: "subscribe")
        XCTAssertNil(resubscribe["body"]?["after"])
        await client.close()
    }

    func testARefusedTokenStopsReconnectingUntilThePersonPairsAgain() async throws {
        let server = FakeServer()
        let client = try await server.client()
        server.refuse = "unauthenticated"
        try await server.connection(1).close()
        let status = try await within {
            for await status in await client.statusUpdates() {
                if case .disconnected(let error) = status, error.needsPairing { return error }
            }
            throw BotdError(.closed, "no status")
        }
        XCTAssertEqual(status.code, .unauthenticated)
        let hellos = server.hellos.count
        try await Task.sleep(nanoseconds: 500_000_000)
        XCTAssertEqual(server.hellos.count, hellos, "no more attempts")
        do {
            _ = try await client.sendMessage("hi", to: "th")
            XCTFail("sent")
        } catch let error as BotdError {
            XCTAssertEqual(error.code, .unauthenticated)
        }
        await client.close()
    }

    func testAConnectionThatIsRefusedAtTheHelloThrowsItsCode() async throws {
        let server = FakeServer()
        server.refuse = "unauthenticated"
        do {
            _ = try await server.client()
            XCTFail("connected")
        } catch let error as BotdError {
            XCTAssertEqual(error.code, .unauthenticated)
            XCTAssertTrue(error.needsPairing)
        }
    }

    func testPairingChecksTheServersProofBeforeItKeepsTheToken() async throws {
        let fingerprint = Pairing.fingerprint(of: Data("the server's certificate".utf8))
        let uri = try PairingURI("botd-pair://nas:7443?code=7KQ2-M9XD-4TRB-HC0W")
        for honest in [true, false] {
            let (client, server) = PipeEnd.pair()
            let serving = Task {
                var reader = FrameReader()
                var frames: [Data] = []
                while frames.isEmpty { frames = try reader.push(try await server.receive()) }
                let hello = try JSONDecoder().decode(JSONValue.self, from: frames[0])
                let code = honest ? "7KQ2M9XD4TRBHC0W" : "0000000000000000"
                let proof = Pairing.proof(code: code, fingerprint: fingerprint, side: .server)
                FakeConn(link: server).send(#"{"type":"hello","protocol":1,"server":"nas","log_id":"0190a000-0000-7000-8000-000000000000","role":"observer","heartbeat_ms":10000,"paired":{"device":"kitchen","token":"bdt_abc","proof":"\#(proof)"}}"#)
                return hello
            }
            do {
                let credentials = try await Client.pair(uri, over: client, fingerprint: fingerprint, deviceName: "kitchen",
                                                        name: "test")
                XCTAssertTrue(honest)
                XCTAssertEqual(credentials.token, "bdt_abc")
                XCTAssertEqual(credentials.device, "kitchen")
                XCTAssertEqual(credentials.role, .observer)
                XCTAssertEqual(credentials.fingerprint, fingerprint.hex)
                XCTAssertEqual(credentials.host, "nas")
            } catch let error as BotdError {
                XCTAssertFalse(honest, "\(error)")
                XCTAssertEqual(error.code, .pairingFailed)
            }
            let hello = try await serving.value
            XCTAssertEqual(hello["pair"]?["proof"]?.string,
                           Pairing.proof(code: "7KQ2M9XD4TRBHC0W", fingerprint: fingerprint, side: .client))
            XCTAssertEqual(hello["pair"]?["name"], .string("kitchen"))
            XCTAssertNil(hello["token"])
        }
    }
}

extension FakeServer {
    /// The `n`th connection, if it has said hello yet.
    func connectionNow(_ n: Int) throws -> FakeConn {
        let connections = syncConnections()
        guard n > 0, n <= connections.count else {
            throw BotdError(.closed, "No connection \(n) yet.")
        }
        return connections[n - 1]
    }
}

extension JSONValue {
    var number: Int64? {
        if case .number(let value) = self { return Int64(value) }
        return nil
    }
}
