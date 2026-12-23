// Runs the client against a real botd server and CLI.
//   BOTD_BIN=/path/to/botd swift test -j 2
// For split binaries, also set BOT_BIN=/path/to/bot.
//
// Skipped when BOTD_BIN is unset. The server runs in a temporary home, with
// testing/claude standing in for Claude Code: it replays recorded turns, so
// each turn streams text, runs commands and edits files for nothing. botd
// runs its own PostgreSQL, so it needs PostgreSQL 16 or newer on the PATH
// and refuses to run as root.
//
// The tests on the local socket run anywhere; on Linux the package has no
// socket link, so they bring their own. The tests over TCP and TLS need
// Network.framework, so they run on Apple platforms only.
import Foundation
import XCTest

@testable import BotdClient

#if canImport(Glibc)
    import Glibc
#elseif canImport(Darwin)
    import Darwin
#endif

/// A botd server in a temporary home, listening on its socket and on a
/// TCP port of the loopback interface.
final class Botd: @unchecked Sendable {
    let home: String
    let env: [String: String]
    let bot: String
    private let process: Process
    var socket: String { home + "/run/botd/server.sock" }

    /// Starts a server, or skips the test when BOTD_BIN is unset.
    static func start() throws -> Botd {
        let environment = ProcessInfo.processInfo.environment
        guard let botd = environment["BOTD_BIN"] else {
            throw XCTSkip("BOTD_BIN is not set.")
        }
        let bot = environment["BOT_BIN"] ?? botd
        let standIn = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../../../testing/claude").standardizedFileURL.path
        guard FileManager.default.isExecutableFile(atPath: standIn + "/claude") else {
            throw BotdError(.unreachable, "Missing Claude test fixture.")
        }
        // A short path: a Unix socket's path holds at most 104 bytes on macOS.
        var template = Array("/tmp/botd-swift-XXXXXX".utf8CString)
        guard let made = mkdtemp(&template) else { throw BotdError(.closed, "mkdtemp failed") }
        let home = String(cString: made)
        let files = FileManager.default
        for dir in ["config", "data", "state", "cache", "run"] {
            try files.createDirectory(atPath: "\(home)/\(dir)", withIntermediateDirectories: false,
                                      attributes: [.posixPermissions: 0o700])
        }
        try files.createDirectory(atPath: "\(home)/config/botd", withIntermediateDirectories: false)
        try "[server]\nlisten = [\"127.0.0.1:0\"]\n".write(
            toFile: "\(home)/config/botd/config.toml", atomically: true, encoding: .utf8)
        let env = [
            "PATH": "\(standIn):\(environment["PATH"] ?? "/usr/bin:/bin")",
            "HOME": home,
            "XDG_CONFIG_HOME": "\(home)/config",
            "XDG_DATA_HOME": "\(home)/data",
            "XDG_STATE_HOME": "\(home)/state",
            "XDG_CACHE_HOME": "\(home)/cache",
            "XDG_RUNTIME_DIR": "\(home)/run",
        ]
        let process = Process()
        process.executableURL = URL(fileURLWithPath: botd)
        if bot == botd { process.arguments = ["serve"] }
        process.environment = env
        process.standardOutput = FileHandle.nullDevice
        try process.run()
        let server = Botd(home: home, env: env, bot: bot, process: process)
        for _ in 0..<300 {
            if files.fileExists(atPath: server.socket) || !process.isRunning { break }
            Thread.sleep(forTimeInterval: 0.1)
        }
        guard files.fileExists(atPath: server.socket) else {
            server.stop()
            throw BotdError(.unreachable, "botd did not open its socket.")
        }
        return server
    }

    private init(home: String, env: [String: String], bot: String, process: Process) {
        self.home = home
        self.env = env
        self.bot = bot
        self.process = process
    }

    /// Runs `bot` with `arguments` against this server and returns what it printed.
    func run(_ arguments: [String]) throws -> Data {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: bot)
        process.arguments = arguments
        process.environment = env
        let out = Pipe()
        process.standardOutput = out
        try process.run()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw BotdError(.closed, "bot \(arguments.joined(separator: " ")) failed: \(String(decoding: data, as: UTF8.self))")
        }
        return data
    }

    /// A new pairing code, as `bot pair --json` prints it.
    func pairingURI(role: String = "operator") throws -> String {
        let printed = try JSONDecoder().decode(JSONValue.self, from: run(["pair", "--json", "--role", role]))
        guard let uri = printed["uri"]?.string else { throw BotdError(.unexpected, "bot pair printed no uri") }
        return uri
    }

    /// A client on the local socket, where botd ignores the token.
    func local() async throws -> Client {
        #if canImport(Network)
        return try await Client.connect(socketPath: socket)
        #else
        let path = socket
        let client = Client(name: "botd-swift test", token: nil) { try UnixLink(path: path) }
        try await client.start()
        return client
        #endif
    }

    func stop() {
        if process.isRunning {
            process.terminate()
            process.waitUntilExit()
        }
        try? FileManager.default.removeItem(atPath: home)
    }
}

/// A Unix socket, for the tests only: the package reaches botd over TCP.
final class UnixLink: Link, @unchecked Sendable {
    private let fd: Int32
    private let queue = DispatchQueue(label: "botd-swift-test.unix")
    private let closed = Once()

    init(path: String) throws {
        #if canImport(Glibc)
            fd = Glibc.socket(AF_UNIX, Int32(SOCK_STREAM.rawValue), 0)
        #else
            fd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
        #endif
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        withUnsafeMutableBytes(of: &address.sun_path) { raw in
            for (i, byte) in bytes.prefix(raw.count - 1).enumerated() { raw[i] = byte }
        }
        let connected = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connected == 0 else {
            _ = Self.closeFD(fd)
            throw BotdError(.unreachable, "Could not connect to \(path).")
        }
    }

    func send(_ data: Data) {
        data.withUnsafeBytes { raw in
            var sent = 0
            while sent < raw.count {
                let n = write(fd, raw.baseAddress! + sent, raw.count - sent)
                if n <= 0 { return }
                sent += n
            }
        }
    }

    func receive() async throws -> Data {
        let fd = fd
        return try await withCheckedThrowingContinuation { continuation in
            queue.async {
                var buffer = [UInt8](repeating: 0, count: 64 * 1024)
                let n = read(fd, &buffer, buffer.count)
                if n > 0 {
                    continuation.resume(returning: Data(buffer[0..<n]))
                } else {
                    continuation.resume(throwing: BotdError(.closed, "botd closed the connection."))
                }
            }
        }
    }

    func close() {
        guard closed.claim() else { return }
        shutdown(fd, Int32(SHUT_RDWR))
        // The read in flight returns first, then the descriptor goes.
        queue.async { [fd] in _ = Self.closeFD(fd) }
    }

    private static func closeFD(_ fd: Int32) -> Int32 {
        #if canImport(Glibc)
            Glibc.close(fd)
        #else
            Darwin.close(fd)
        #endif
    }
}

final class BotdTests: XCTestCase {
    private var server: Botd!

    override func setUpWithError() throws {
        server = try Botd.start()
    }

    override func tearDown() {
        server?.stop()
    }

    private func newProject(_ client: Client, _ name: String) async throws -> Wire.ProjectId {
        let root = "\(server.home)/\(name)"
        try FileManager.default.createDirectory(atPath: root, withIntermediateDirectories: false)
        let project = Wire.ProjectId.v7()
        let answer = try await client.command { id in
            .projectCommand(.init(command: .create(.init(root: root, title: name)), commandID: id, project: project))
        }
        guard case .outcome(.accepted) = answer else { throw BotdError(.unexpected, "\(answer)") }
        return project
    }

    private func newThread(_ client: Client, in project: Wire.ProjectId, _ thread: Wire.ThreadId = .v7()) async throws
        -> Wire.ThreadId
    {
        let info = try await client.describeServer()
        let profile = info.defaults.profile ?? info.profiles[0].profile
        let create = Wire.ThreadCommand.create(.init(
            model: info.defaults.model, permissionMode: info.defaults.permissionMode, profile: profile,
            project: project, title: "Swift"))
        let answer = try await client.command { id in .threadCommand(.init(command: create, commandID: id, thread: thread)) }
        guard case .outcome(.accepted) = answer else { throw BotdError(.unexpected, "\(answer)") }
        return thread
    }

    private func settled(_ turn: Wire.TurnId) -> (ThreadState, ViewState<ThreadState>) -> Bool {
        { state, _ in
            guard case .settled = state.stream.thread?.turns.first(where: { $0.id == turn })?.state else { return false }
            return true
        }
    }

    func testAThreadViewFoldedFromEventsMatchesAFreshSnapshot() async throws {
        let client = try await server.local()
        let hello = await client.hello
        XCTAssertEqual(hello?.role, .operator)
        let project = try await newProject(client, "fold")
        let thread = Wire.ThreadId.v7()
        // Follow the thread from before it exists, so every event folds in.
        let view = await client.thread(thread)
        _ = try await within { try await view.until { t, v in v.sync == .live && t.stream.thread == nil } }
        _ = try await newThread(client, in: project, thread)
        let sent = try await client.sendMessage("fix the test", to: thread)
        let folded = try await within { try await view.until(self.settled(sent.turn)) }
        let kinds = folded.stream.thread!.items.map { $0.content.harness?.kind ?? "user_message" }
        XCTAssertTrue(kinds.contains("command") && kinds.contains("file_change"), "items: \(kinds)")
        XCTAssertNotNil(folded.stream.thread!.turns[0].usage, "usage folded in")
        // A second view starts from a snapshot taken now.
        let fresh = await client.thread(thread)
        let snapshot = try await within { try await fresh.until(self.settled(sent.turn)) }
        XCTAssertEqual(folded.stream.version, snapshot.stream.version)
        XCTAssertEqual(try normal(folded.stream), try normal(snapshot.stream))
        XCTAssertEqual(folded.streaming, [], "streamed text is dropped once its item is recorded")
        view.close()
        fresh.close()
        await client.close()
    }

    func testTheShellShowsAThreadAndBotsAndGoesStaleWhenBotdStops() async throws {
        let client = try await server.local()
        let shell = await client.shell()
        let project = try await newProject(client, "shell")
        let thread = try await newThread(client, in: project)
        let seen = try await within { try await shell.until { s, _ in s.threads.contains { $0.id == thread } } }
        XCTAssertTrue(seen.projects.contains { $0.id == project })
        let chief = try XCTUnwrap(seen.bots?.first { $0.name == "chief" })
        let current = await client.hello
        let hello = try XCTUnwrap(current)
        let rows = sessionContacts(server: hello.server, shell: seen, sync: shell.sync, role: hello.role)
        let match = try XCTUnwrap(rows.first { $0.address == "chief@" + hello.server })
        XCTAssertNil(match.key)
        XCTAssertEqual(match.bot, chief.id)
        let standing = try XCTUnwrap(match.standingThread)
        let view = await client.thread(standing)
        let opened = try await within { try await view.until { _, v in v.sync == .live } }
        XCTAssertEqual(opened.stream.thread?.id, chief.standingThread)
        server.stop()
        _ = try await within { try await shell.until { _, v in v.sync == .stale } }
        XCTAssertNotNil(shell.value, "a stale view keeps its value")
        let stale = sessionContacts(server: hello.server, shell: shell.value, sync: shell.sync, role: hello.role)
        XCTAssertTrue(stale.isEmpty)
        await client.close()
    }

    #if canImport(Network)
        func testADevicePairsConnectsOverTLSAndIsClosedWhenRevoked() async throws {
            let uri = try PairingURI(try server.pairingURI())
            let credentials = try await Client.pair(uri, deviceName: "swift-test")
            XCTAssertEqual(credentials.device, "swift-test")
            XCTAssertEqual(credentials.role, .operator)
            XCTAssertTrue(credentials.token.rawValue.hasPrefix("bdt_"))
            XCTAssertEqual(credentials.fingerprint, uri.fingerprint)
            // The code worked once.
            do {
                _ = try await Client.pair(uri, deviceName: "again")
                XCTFail("a code paired twice")
            } catch let error as BotdError {
                XCTAssertEqual(error.code, .invalidCode)
            }

            let client = try await Client.connect(credentials)
            let hello = await client.hello
            XCTAssertEqual(hello?.role, .operator)
            let shell = await client.shell()
            _ = try await within { try await shell.until { _, v in v.sync == .live } }
            let project = try await newProject(client, "tls")
            let thread = try await newThread(client, in: project)
            let view = await client.thread(thread)
            let sent = try await client.sendMessage("fix the test", to: thread)
            _ = try await within { try await view.until(self.settled(sent.turn)) }
            let devices = try await client.listDevices()
            XCTAssertEqual(devices.map(\.device), ["swift-test"])

            // Pinning: a certificate that is not the pinned one is refused
            // before the token is sent.
            var wrong = credentials
            wrong.fingerprint = String(repeating: "0", count: 64)
            do {
                _ = try await Client.connect(wrong)
                XCTFail("connected with another certificate pinned")
            } catch let error as BotdError {
                XCTAssertEqual(error.code, .certificateChanged)
                XCTAssertTrue(error.needsPairing)
            }

            // Revoking closes the connection, and the token no longer works.
            _ = try server.run(["devices", "revoke", "swift-test"])
            let down = try await within {
                for await status in await client.statusUpdates() {
                    if case .disconnected(let error) = status, error.needsPairing { return error }
                }
                throw BotdError(.closed, "no status")
            }
            XCTAssertEqual(down.code, .unauthenticated)
            XCTAssertEqual(shell.sync, .failed)
            XCTAssertNil(shell.value)
            XCTAssertNil(shell.state.sequence)
            XCTAssertEqual(view.sync, .failed)
            XCTAssertNil(view.value)
            XCTAssertNil(view.state.sequence)
            await client.close()
        }

        func testAnObserverDeviceReadsButIsRefusedAWrite() async throws {
            let credentials = try await Client.pair(try PairingURI(try server.pairingURI(role: "observer")))
            XCTAssertEqual(credentials.role, .observer)
            let client = try await Client.connect(credentials)
            let shell = await client.shell()
            _ = try await within { try await shell.until { _, v in v.sync == .live } }
            let current = await client.hello
            let hello = try XCTUnwrap(current)
            if case .available(let rows) = try await client.contactDirectory(address: "chief@" + hello.server) {
                let row = try XCTUnwrap(rows.first)
                XCTAssertEqual(row.key?.fingerprint, credentials.fingerprint)
                XCTAssertEqual(row.role, .observer)
                do {
                    _ = try await client.contactThread(row)
                    XCTFail("Observer received a send target")
                } catch let error as BotdError {
                    XCTAssertEqual(error.code, .forbidden)
                }
            }
            _ = try await client.describeServer()
            do {
                _ = try await client.sendMessage("hi", to: .v7())
                XCTFail("an observer sent a message")
            } catch let error as BotdError {
                XCTAssertEqual(error.code, .forbidden)
            }
            await client.close()
        }
    #endif
}

/// Drops what a snapshot and a fold may spell differently but mean the
/// same: absent, null and empty values, and output, which a snapshot
/// leaves out and events carry.
private func normal<T: Encodable>(_ value: T) throws -> JSONValue {
    func strip(_ value: JSONValue) -> JSONValue? {
        switch value {
        case .null: return nil
        case .array(let items): return items.isEmpty ? nil : .array(items.compactMap(strip))
        case .object(let fields):
            var out: [String: JSONValue] = [:]
            for (key, field) in fields where key != "output" {
                if let kept = strip(field) { out[key] = kept }
            }
            return .object(out)
        default: return value
        }
    }
    return strip(try JSONValue(encoding: value)) ?? .null
}
