import Foundation

/// A connection to a botd server over a local socket or paired TLS. It reconnects with capped, jittered backoff when the link drops
/// or goes silent, and resubscribes every open view. It stops reconnecting
/// when the certificate changed or the server refuses the token, since only
/// pairing again helps.
///
/// It runs no process, reads no file and stores nothing: the app keeps the
/// `Credentials` that `pair(_:deviceName:name:)` returns, the token in the
/// Keychain, and passes them to `connect(_:name:)`.
public actor Client {
    /// The connection's state.
    public enum Status: Sendable, Hashable {
        case connecting
        case connected(Wire.ServerHello)
        /// Down, and why. When `error.needsPairing`, the client has stopped
        /// reconnecting.
        case disconnected(BotdError)
    }

    /// The name this package gives itself in the hello, for the server's log.
    public static let defaultName = "botd-swift 0.1.0"

    /// How long the server has to answer the hello.
    static let helloSeconds: TimeInterval = 30
    /// The longest pause between reconnect attempts.
    static let maxBackoffSeconds: TimeInterval = 5
    /// Delta credit granted per thread subscription, topped up at half.
    static let credit: Int64 = 256
    /// How long `command` keeps trying a command whose outcome is unknown.
    public static let retrySeconds: TimeInterval = 30

    /// What each request method is answered with.
    static let answers: [String: String] = [
        "subscribe": "subscribed",
        "unsubscribe": "unsubscribed",
        "describe_server": "server",
        "thread_command": "outcome",
        "project_command": "outcome",
        "bot_command": "outcome",
        "submit_task": "task_submitted",
        "read_task": "task",
        "capture": "capture_stored",
        "item_output": "item_output",
        "curate_memory": "memory",
        "query_activity": "activity",
        "prune_activity": "pruned",
        "configure": "configured",
        "agent_command": "command_result",
        "report_presence": "presence_reported",
        "register_notifier": "notifier_registered",
        "unregister_notifier": "notifier_unregistered",
        "create_pairing_code": "pairing_code",
        "list_devices": "devices",
        "revoke_device": "device_revoked",
        "revoke_peer_link": "peer_link_revoked",
        "review_peer_restage": "peer_send_review",
        "restage_peer_task": "peer_restage_attempted",
        "review_peer_send": "peer_send_review",
        "send_peer_task": "peer_sent",
        "read_peer_decision": "peer_decision_status",
        "review_peer_task": "peer_task_review",
        "decide_peer_task": "peer_task_decision",
        "read_bot_settings": "bot_settings",
        "preview_bot_model": "bot_model_impact",
        "save_bot_settings": "bot_settings_saved",
        "list_contacts": "contacts",
        "resolve_contact": "contacts",
        "subscribe_management": "subscribed",
        "inspect_turn": "turn_observation",
        "run_proposal": "proposal",
        "release_proposal": "proposal",
        "read_proposal_answer": "proposal_answer",
        "grant_proposal": "proposal",
        "read_proposal": "proposal",
        "revoke_proposal": "proposal",
        "propose_task": "proposal_received",
        "create_guest_code": "pairing_code",
    ]

    typealias Dial = @Sendable () async throws -> Link

    private let dial: Dial
    private let token: Wire.DeviceToken?
    private let name: String

    private var live: Live?
    private let contactPin: String?
    private var contactSession = UUID()
    var directorySession: (id: UUID, pin: String?, hello: Wire.ServerHello)? {
        guard let live else { return nil }
        return (contactSession, contactPin, live.hello)
    }
    private var lives: UInt64 = 0
    public private(set) var status: Status = .connecting
    private var authority = UUID()
    private var lastHello: Wire.ServerHello?
    private var nextCall: Wire.CallId = 1
    private var nextWire: Wire.SubscriptionId = 1
    private var failures = 0
    private var retry: Task<Void, Never>?
    private var closed = false
    private var pending: [Wire.CallId: Pending] = [:]
    private var subs: [AnySub] = []
    private var statusStreams: [UUID: AsyncStream<Status>.Continuation] = [:]
    private var waiters: [UUID: CheckedContinuation<Void, Never>] = [:]

    init(name: String, token: Wire.DeviceToken?, contactPin: String? = nil, dial: @escaping Dial) {
        self.contactPin = contactPin
        self.name = name
        self.token = token
        self.dial = dial
    }

    // MARK: Pairing and connecting

    #if canImport(Network)
        /// Connects to a trusted local botd Unix socket. Never sends a device token.
        public static func connect(socketPath: String, name: String = defaultName) async throws -> Client {
            let client = Client(name: name, token: nil) { try await NetworkLink.local(socketPath) }
            try await client.start()
            return client
        }

        /// Pairs this device with botd from a pairing URI, as `bot pair`
        /// prints it and its QR code carries, and returns the credentials to
        /// keep. It checks the server's certificate against the URI's
        /// fingerprint before it sends anything, and that the server knew
        /// the code before it trusts the token.
        ///
        /// - Parameters:
        ///   - deviceName: The name the device would like, such as its
        ///     name in Settings. The server tidies it, and a label given to
        ///     `bot pair` wins over it.
        ///   - name: The client's name and version, for the server's log.
        public static func pair(_ uri: PairingURI, deviceName: String? = nil, name: String = defaultName) async throws
            -> Credentials
        {
            let pin: Pin = try uri.fingerprint.map { hex in
                guard let bytes = Data(hex: hex) else { throw BotdError(.invalidURI, "`fp` is not a fingerprint.") }
                return .fingerprint(bytes)
            } ?? .any
            let (link, fingerprint) = try await NetworkLink.open(host: uri.host, port: uri.port, pin: pin)
            return try await pair(uri, over: link, fingerprint: fingerprint, deviceName: deviceName, name: name)
        }

        /// Connects with the credentials of a device that paired, and keeps
        /// the connection up from then on. Throws `certificateChanged` or
        /// `unauthenticated` when the device must pair again, and
        /// `unreachable` when botd does not answer.
        public static func connect(_ credentials: Credentials, name: String = defaultName) async throws -> Client {
            guard let pinned = Data(hex: credentials.fingerprint), pinned.count == 32 else {
                throw BotdError(.invalidURI, "The credentials hold no certificate fingerprint.")
            }
            let client = Client(name: name, token: credentials.token, contactPin: pinned.hex) {
                try await NetworkLink.open(host: credentials.host, port: credentials.port, pin: .fingerprint(pinned)).0
            }
            try await client.start()
            return client
        }
    #endif

    /// Pairs over a link that is open, with the fingerprint of the
    /// certificate it saw.
    static func pair(_ uri: PairingURI, over link: Link, fingerprint: Data, deviceName: String?, name: String)
        async throws -> Credentials
    {
        defer { link.close() }
        guard let code = Pairing.normalize(uri.code) else {
            throw BotdError(.invalidURI, "`\(uri.code)` is not a pairing code.")
        }
        let proof = Pairing.proof(code: code, fingerprint: fingerprint, side: .client)
        let hello = Wire.ClientHello(client: name, protocol: protocolVersion, pair: .init(proof: proof, name: deviceName))
        let (server, _, _) = try await handshake(link, hello)
        guard let paired = server.paired else {
            throw BotdError(.pairingFailed, "botd answered the pairing hello without a token.")
        }
        guard Pairing.verify(paired.proof, code: code, fingerprint: fingerprint, side: .server) else {
            throw BotdError(
                .pairingFailed, "The server could not prove it knew the code, so its token was discarded. Pair again.")
        }
        return Credentials(
            host: uri.host, port: uri.port, fingerprint: fingerprint.hex, token: paired.token, device: paired.device,
            server: server.server, role: server.role)
    }

    /// Opens the first connection, or throws why it could not.
    func start() async throws {
        do {
            attach(try await open())
        } catch let error as BotdError {
            setStatus(.disconnected(error))
            throw error
        }
    }

    /// The latest server hello, cleared if the device must pair again.
    public var hello: Wire.ServerHello? { lastHello }

    /// The status now and on every change, until the client closes.
    public func statusUpdates() -> AsyncStream<Status> {
        let id = UUID()
        var made: AsyncStream<Status>.Continuation?
        let stream = AsyncStream<Status>(bufferingPolicy: .bufferingNewest(8)) { made = $0 }
        guard let continuation = made else { return stream }
        continuation.yield(status)
        if closed {
            continuation.finish()
            return stream
        }
        statusStreams[id] = continuation
        continuation.onTermination = { [weak self] _ in
            Task { await self?.dropStatusStream(id) }
        }
        return stream
    }

    private func dropStatusStream(_ id: UUID) {
        statusStreams.removeValue(forKey: id)
    }

    // MARK: Views

    /// Follows the general shell. A paired connection may see sessions
    /// only. Use the directory for contacts.
    public func shell() -> LiveView<Wire.ShellSnapshot> {
        shell(management: false)
    }

    /// Explicit operator inventory for task and decision management. Requires
    /// a connected operator. A refusal or authority change ends this view.
    public func managementShell() -> LiveView<Wire.ShellSnapshot> {
        shell(management: true)
    }

    private func shell(management: Bool) -> LiveView<Wire.ShellSnapshot> {
        subscribe(Fold(
            target: .shell, resumes: false,
            snapshot: { body in
                if case .shell(let shell) = body { return shell }
                return nil
            },
            event: { value, body in
                if case .shell(let event) = body { return applyShellChanges(value, event.changes) }
                return nil
            },
            delta: nil), management: management)
    }

    /// Follows one thread: its latest turns, then every event, with
    /// streaming text.
    public func thread(_ id: Wire.ThreadId) -> LiveView<ThreadState> {
        subscribe(Fold(
            target: .thread(.init(thread: id)), resumes: true,
            snapshot: { body in
                if case .thread(let snapshot) = body { return ThreadState(snapshot: snapshot.stream) }
                return nil
            },
            event: { value, body in
                if case .thread(let record) = body { return value.applying(record) }
                return nil
            },
            delta: { value, delta in value.applying(delta) }))
    }

    private func subscribe<Value: Sendable>(_ fold: Fold<Value>, management: Bool = false) -> LiveView<Value> {
        let sub = Sub<Value>(fold: fold)
        let key = sub.key
        let view = LiveView<Value>(onClose: { [weak self] in
            Task { await self?.forget(key) }
        })
        sub.view = view
        if closed {
            view.update {
                $0.sync = .failed
                $0.error = "The client is closed."
            }
            return view
        }
        if case .disconnected(let error) = status, error.needsPairing {
            sub.fail(error.message)
            return view
        }
        if management {
            guard live?.hello.role == .operator else {
                sub.fail("Task management requires a connected operator.")
                return view
            }
            sub.managementAuthority = authority
        }
        subs.append(sub)
        if live != nil {
            sendSubscribe(sub)
        } else {
            view.update { $0.sync = .stale }
        }
        return view
    }

    private func forget(_ key: UUID) {
        guard let at = subs.firstIndex(where: { $0.key == key }) else { return }
        if let wire = subs.remove(at: at).wire { unsubscribe(wire) }
    }

    /// Subscribes under a new wire id, resuming from the view's cursor
    /// where its kind allows.
    private func sendSubscribe(_ sub: AnySub) {
        if let original = sub.managementAuthority,
           original != authority || live?.hello.role != .operator {
            subs.removeAll { $0 === sub }
            sub.fail("The operator connection changed. Open task management again.")
            return
        }
        let wire = nextWire
        nextWire += 1
        sub.wire = wire
        sub.spent = 0
        sub.setSync(.syncing)
        let id = nextCall
        nextCall += 1
        pending[id] = .subscribe(sub, wire: wire)
        let body: Wire.RequestBody
        if sub.managementAuthority != nil {
            // This method is newer than the pinned schema. Management always
            // takes a new snapshot, never an ordinary subscription or cursor.
            body = .other(.object([
                "method": .string("subscribe_management"), "subscription": .number(Double(wire))
            ]))
        } else {
            body = .subscribe(.init(subscription: wire, target: sub.target, after: sub.resumeAfter))
        }
        send(.request(.init(body: body, id: id)))
        if sub.streams { send(.credit(.init(frames: Client.credit, subscription: wire))) }
    }

    private func unsubscribe(_ wire: Wire.SubscriptionId) {
        guard live != nil else { return }
        let id = nextCall
        nextCall += 1
        pending[id] = .ignore
        send(.request(.init(body: .unsubscribe(.init(subscription: wire)), id: id)))
    }

    /// Drops a view's cursor and takes it again from a snapshot. Its last
    /// value stays readable meanwhile.
    private func restart(_ sub: AnySub) {
        if let wire = sub.wire { unsubscribe(wire) }
        sub.resetCursor()
        sendSubscribe(sub)
    }

    private func sub(on wire: Wire.SubscriptionId) -> AnySub? {
        subs.first { $0.wire == wire }
    }

    // MARK: Requests

    /// Sends a request and returns its answer. A refusal throws a
    /// `BotdError` carrying the protocol's code. A request sent while
    /// disconnected throws `notConnected`, and one whose connection dropped
    /// before the answer `outcomeUnknown`.
    public func request(_ body: Wire.RequestBody) async throws -> Wire.ResponseBody {
        try await call(body, deadline: nil)
    }

    /// Sends a command under a new version 7 command id, or under `id`.
    /// `make` builds the request around the id. When the connection drops
    /// before the answer, or the server answers `unavailable`, it waits for
    /// the connection and retries under the original id while the server,
    /// role and log stay the same. A change or timeout throws `outcomeUnknown`
    /// with the id to reconcile on the original server.
    public func command(
        id: Wire.CommandId? = nil, retryFor: TimeInterval = retrySeconds,
        _ make: (Wire.CommandId) -> Wire.RequestBody
    ) async throws -> Wire.ResponseBody {
        if case .disconnected(let error) = status, error.needsPairing { throw error }
        let id = id ?? commandID()
        let body = make(id)
        switch body {
        case .reviewPeerWorker, .confirmPeerWorker:
            throw BotdError(.unexpected, "Use a single request for peer worker operations.")
        default: break
        }
        let until = Date().addingTimeInterval(retryFor)
        let unknown = BotdError(
            .outcomeUnknown, "Check command \(id) on the original server before retrying.", commandID: id)
        let original = authority
        var attempt = 0
        while true {
            do {
                guard original == authority, attempt == 0 || until.timeIntervalSinceNow > 0 else { throw unknown }
                return try await call(body, deadline: until, unknown: unknown)
            } catch let error as BotdError {
                let retry = [.outcomeUnknown, .notConnected, .unavailable].contains(error.code)
                if !retry || error.commandID == id { throw error }
                let left = until.timeIntervalSinceNow
                if left <= 0 || closed || authority != original { throw unknown }
                let base = min(0.1 * pow(2, Double(min(attempt, 5))), Client.maxBackoffSeconds)
                await delay(min(left, base / 2 + Double.random(in: 0...(base / 2))))
                guard original == authority else { throw unknown }
                await connected(within: until.timeIntervalSinceNow)
                attempt += 1
            }
        }
    }

    /// Closes the connection and every view.
    public func close() {
        if closed { return }
        closed = true
        retry?.cancel()
        let views = subs
        subs = []
        drop(BotdError(.closed, "The client closed."))
        for sub in views { sub.close() }
        for (_, stream) in statusStreams { stream.finish() }
        statusStreams = [:]
        for (_, waiter) in waiters { waiter.resume() }
        waiters = [:]
    }

    // Settings and contacts validate each control against the original JSON.
    // A newer control can have a shape the generated client does not know.
    func projection(_ body: [String: JSONValue]) async throws -> JSONValue {
        let reply = try await call(.other(.object(body)), deadline: nil, projected: true)
        guard case .other(let value) = reply else { throw BotdError(.malformed, "Invalid projection.") }
        return value
    }

    private func call(
        _ body: Wire.RequestBody, deadline: Date?, unknown: BotdError? = nil, projected: Bool = false
    ) async throws
        -> Wire.ResponseBody
    {
        if closed { throw BotdError(.notConnected, "The client is closed.") }
        guard live != nil else { throw BotdError(.notConnected, "Not connected to botd, so nothing was sent.") }
        if body.method == "subscribe_management" {
            throw BotdError(.unexpected, "Use the operator management view.")
        }
        let id = nextCall
        nextCall += 1
        let answer: Wire.ResponseBody = try await withCheckedThrowingContinuation { continuation in
            pending[id] = .request(continuation, projected: projected)
            send(.request(.init(body: body, id: id)))
            if let deadline {
                let late = unknown ?? BotdError(.outcomeUnknown, "botd did not answer in time.")
                Task { [weak self] in
                    await delay(deadline.timeIntervalSinceNow)
                    await self?.expire(id, late)
                }
            }
        }
        if projected { return answer }
        func workerText(_ text: String, result: Bool) -> Bool {
            if result && text.utf8.count > 16_384 { return false }
            return !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                && text.unicodeScalars.allSatisfy {
                    $0.properties.generalCategory != .control || $0 == "\n" || (result && $0 == "\t")
                }
        }
        switch (body, answer) {
        case (.reviewPeerWorker(let request), .peerWorkerReview(let reply))
            where [.present, .receive].contains(request.action) && request.action == reply.action
                && !reply.review.rawValue.isEmpty && workerText(reply.summary, result: false)
                && request.command == reply.command && request.parent == reply.parent && request.task == reply.task:
            return answer
        case (.confirmPeerWorker(let request), .peerWorkerPresented(let reply))
            where request.action == .present && request.command == reply.command
                && request.parent == reply.parent && request.task == reply.task:
            return answer
        case (.confirmPeerWorker(let request), .peerWorkerResult(let reply))
            where request.action == .receive && request.command == reply.command
                && !reply.start.rawValue.isEmpty && !reply.release.rawValue.isEmpty && reply.start != reply.release
                && workerText(reply.text, result: true)
                && request.parent == reply.parent && request.task == reply.task:
            return answer
        case (.reviewPeerWorker, _), (.confirmPeerWorker, _):
            throw BotdError(.unexpected, "Peer worker reply does not match the request.")
        default: break
        }
        let expected = Client.answers[body.method]
        if let expected, answer.kind != expected {
            throw BotdError(.unexpected, "botd answered \(body.method) with \(answer.kind), not \(expected).")
        }
        return answer
    }

    private func expire(_ id: Wire.CallId, _ error: BotdError) {
        guard case .request(let continuation, _) = pending[id] else { return }
        pending.removeValue(forKey: id)
        continuation.resume(throwing: error)
    }

    /// Returns once connected, or after `seconds`.
    private func connected(within seconds: TimeInterval) async {
        if live != nil || closed { return }
        let id = UUID()
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            waiters[id] = continuation
            Task { [weak self] in
                await delay(seconds)
                await self?.wake(id)
            }
        }
    }

    private func wake(_ id: UUID) {
        waiters.removeValue(forKey: id)?.resume()
    }

    // MARK: The connection

    /// One open link that has said hello.
    private struct Live {
        let id: UInt64
        let link: Link
        let hello: Wire.ServerHello
        let since: Date
        var lastSent: Date
        var lastHeard: Date
        var early: [Data]
        var reader: FrameReader
        var tasks: [Task<Void, Never>] = []
    }

    private func open() async throws -> Live {
        let link: Link
        do {
            link = try await dial()
        } catch let error as BotdError {
            throw error
        } catch {
            throw BotdError(.unreachable, "Could not reach botd: \(error).")
        }
        let hello = Wire.ClientHello(client: name, protocol: protocolVersion, token: token)
        let (server, early, reader) = try await Client.handshake(link, hello)
        lives += 1
        let now = Date()
        return Live(id: lives, link: link, hello: server, since: now, lastSent: now, lastHeard: now, early: early,
                    reader: reader)
    }

    /// Says hello on a link and reads the server's hello. Returns it with
    /// the frames that came after it in the same reads.
    static func handshake(_ link: Link, _ hello: Wire.ClientHello) async throws
        -> (Wire.ServerHello, [Data], FrameReader)
    {
        let timer = Task {
            await delay(helloSeconds)
            if !Task.isCancelled { link.close() }
        }
        defer { timer.cancel() }
        do {
            link.send(try encodeFrame(Wire.ClientFrame.hello(hello)))
            var reader = FrameReader()
            var frames: [Data] = []
            while frames.isEmpty {
                frames = try reader.push(try await link.receive())
            }
            let first = frames.removeFirst()
            switch try? decodeFrame(first) {
            case .hello(let server):
                return (server, frames, reader)
            case .error(let error):
                throw BotdError(error)
            default:
                throw BotdError(.unexpected, "botd answered the hello with something other than a hello.")
            }
        } catch let error as BotdError {
            link.close()
            if error.code == .closed {
                throw BotdError(.unreachable, "botd closed the connection before its hello. \(error.message)")
            }
            throw error
        }
    }

    private func attach(_ newLive: Live) {
        contactSession = UUID()
        var live = newLive
        let hello = live.hello
        let changed = lastHello?.server != hello.server || lastHello?.logID != hello.logID
            || lastHello?.role != hello.role || ![.operator, .observer, .agent].contains(hello.role)
        if changed { authority = UUID() }
        for sub in subs {
            let ahead = (sub.sequence ?? 0) > (hello.highWater ?? 0)
            if changed || ahead { sub.reset() }
        }
        lastHello = hello
        let id = live.id
        let link = live.link
        let first = live.reader
        live.reader = FrameReader()
        let early = live.early
        live.early = []
        let beat = max(TimeInterval(hello.heartbeatMs) / 1000, 0.01)
        live.tasks = [
            Task { [weak self] in
                var reader = first
                do {
                    while !Task.isCancelled {
                        let frames = try reader.push(try await link.receive())
                        guard let self else { return }
                        await self.received(frames, on: id)
                    }
                } catch {
                    await self?.lost(id, (error as? BotdError) ?? BotdError(.closed, "\(error)"))
                }
            },
            Task { [weak self] in
                while !Task.isCancelled {
                    await delay(max(beat / 4, 0.01))
                    guard let self, await self.tick(id, beat: beat) else { return }
                }
            },
        ]
        self.live = live
        setStatus(.connected(hello))
        for (_, waiter) in waiters { waiter.resume() }
        waiters = [:]
        for sub in subs { sendSubscribe(sub) }
        received(early, on: id)
    }

    /// Sends a heartbeat when due, and drops a link that went silent.
    /// Returns false once the link is gone.
    private func tick(_ id: UInt64, beat: TimeInterval) -> Bool {
        guard let live, live.id == id else { return false }
        let now = Date()
        if now.timeIntervalSince(live.lastHeard) > 3 * beat {
            lost(id, BotdError(.closed, "botd went silent."))
            return false
        }
        if now.timeIntervalSince(live.lastSent) >= beat { send(.heartbeat) }
        return true
    }

    private func received(_ frames: [Data], on id: UInt64) {
        guard live?.id == id else { return }
        live?.lastHeard = Date()
        for frame in frames {
            guard live?.id == id else { return }
            receive(frame)
        }
    }

    private func lost(_ id: UInt64, _ error: BotdError) {
        guard let live, live.id == id else { return }
        drop(error)
        if closed || error.needsPairing { return }
        // Only a connection that held counts as a success, so a server
        // that drops every connection at once still gets backed off.
        if Date().timeIntervalSince(live.since) >= TimeInterval(live.hello.heartbeatMs) / 1000 { failures = 0 }
        schedule()
    }

    private func drop(_ error: BotdError) {
        if let live {
            self.live = nil
            for task in live.tasks { task.cancel() }
            live.link.close()
        }
        let open = pending
        pending = [:]
        for (_, call) in open {
            if case .request(let continuation, _) = call {
                continuation.resume(throwing: BotdError(
                    .outcomeUnknown, "The connection dropped before botd answered: \(error.message)"))
            }
        }
        if error.needsPairing {
            authority = UUID()
            lastHello = nil
            for (_, waiter) in waiters { waiter.resume() }
            waiters = [:]
        }
        for sub in subs {
            sub.wire = nil
            if sub.managementAuthority != nil { sub.reset() }
            if error.needsPairing { sub.fail(error.message) } else { sub.setSync(.stale) }
        }
        setStatus(.disconnected(error))
    }

    private func schedule() {
        failures += 1
        let base = min(0.1 * pow(2, Double(min(failures, 6))), Client.maxBackoffSeconds)
        let pause = base / 2 + Double.random(in: 0...(base / 2))
        retry = Task { [weak self] in
            await delay(pause)
            if Task.isCancelled { return }
            await self?.reconnect()
        }
    }

    private func reconnect() async {
        if closed { return }
        setStatus(.connecting)
        do {
            let live = try await open()
            if closed {
                live.link.close()
                return
            }
            attach(live)
        } catch {
            if closed { return }
            let error = (error as? BotdError) ?? BotdError(.unreachable, "\(error)")
            drop(error)
            if !error.needsPairing { schedule() }
        }
    }

    private func setStatus(_ status: Status) {
        self.status = status
        for (_, stream) in statusStreams { stream.yield(status) }
    }

    private func send(_ frame: Wire.ClientFrame) {
        guard let link = live?.link, let data = try? encodeFrame(frame) else { return }
        live?.lastSent = Date()
        link.send(data)
    }

    // MARK: Frames from the server

    private func receive(_ data: Data) {
        // Only the specific pending projection can bypass typed decoding.
        // Ordinary requests and subscriptions keep their strict wire types.
        if !pending.isEmpty, let head = try? JSONDecoder().decode(FrameHead.self, from: data),
           head.type == "response", let id = head.id,
           case .request(let continuation, projected: true) = pending[id] {
            pending.removeValue(forKey: id)
            struct Envelope: Decodable { let body: JSONValue }
            guard let reply = try? JSONDecoder().decode(Envelope.self, from: data) else {
                continuation.resume(throwing: BotdError(.malformed, "Invalid projection."))
                return
            }
            continuation.resume(returning: .other(reply.body))
            return
        }
        let frame: Wire.ServerFrame
        do {
            frame = try decodeFrame(data)
        } catch {
            unreadable(data, error)
            return
        }
        switch frame {
        case .response(let response):
            let call = pending.removeValue(forKey: response.id)
            if case .request(let continuation, _) = call { continuation.resume(returning: response.body) }
            // A resumed subscription gets no snapshot: it is live as it stands.
            if case .subscribe(let sub, let wire) = call, sub.wire == wire,
               case .subscribed(let subscribed) = response.body, subscribed.resumed
            {
                sub.setSync(.live)
            }
        case .error(let error):
            guard let id = error.id else {
                if let live { lost(live.id, BotdError(error)) }
                return
            }
            let call = pending.removeValue(forKey: id)
            if case .request(let continuation, _) = call { continuation.resume(throwing: BotdError(error)) }
            if case .subscribe(let sub, let wire) = call, sub.wire == wire {
                sub.wire = nil
                if sub.managementAuthority != nil { subs.removeAll { $0 === sub } }
                sub.fail(error.message)
            }
        case .snapshot(let snapshot):
            guard let sub = sub(on: snapshot.subscription) else { return }
            if !sub.snapshot(snapshot.body, sequence: snapshot.sequence) { restart(sub) }
        case .event(let event):
            guard let sub = sub(on: event.subscription) else { return }
            if !sub.event(event) { restart(sub) }
        case .delta(let delta):
            guard let sub = sub(on: delta.subscription), sub.streams else { return }
            sub.delta(delta.delta)
            sub.spent += 1
            if sub.spent >= Client.credit / 2 {
                send(.credit(.init(frames: sub.spent, subscription: delta.subscription)))
                sub.spent = 0
            }
        case .resync(let resync):
            // The server already ended it: subscribe afresh, from a snapshot.
            guard let sub = sub(on: resync.subscription) else { return }
            sub.wire = nil
            sub.resetCursor()
            sendSubscribe(sub)
        case .hello, .notification, .heartbeat, .other:
            // Heartbeats, and frame types a newer server added.
            break
        }
    }

    /// A frame of a known type that this package could not read: fail the
    /// request it answers, or take its subscription again from a snapshot.
    private func unreadable(_ data: Data, _ error: Error) {
        guard let head = try? JSONDecoder().decode(FrameHead.self, from: data) else {
            if let live { lost(live.id, BotdError(.malformed, "botd sent a frame that is not JSON.")) }
            return
        }
        if let id = head.id, head.type == "response" || head.type == "error" {
            let call = pending.removeValue(forKey: id)
            if case .request(let continuation, _) = call {
                continuation.resume(throwing: BotdError(.unexpected, "botd's answer could not be read: \(error)"))
            }
            if case .subscribe(let sub, let wire) = call, sub.wire == wire { restart(sub) }
        } else if let wire = head.subscription, let sub = sub(on: wire), head.type != "delta" {
            restart(sub)
        }
    }
}

private enum Pending {
    case request(CheckedContinuation<Wire.ResponseBody, Error>, projected: Bool)
    case subscribe(AnySub, wire: Wire.SubscriptionId)
    case ignore
}

/// How a kind of subscription reads its frames.
struct Fold<Value: Sendable> {
    let target: Wire.Target
    /// Whether to resume from the view's cursor after a reconnect, rather
    /// than take a new snapshot.
    let resumes: Bool
    let snapshot: (Wire.SnapshotBody) -> Value?
    /// The value after the event, or nil to start again from a snapshot.
    let event: (Value, Wire.EventBody) -> Value?
    let delta: ((Value, Wire.Delta) -> Value)?
}

/// One subscription the client keeps across connections, whatever its value.
private class AnySub {
    var managementAuthority: UUID?
    let key = UUID()
    var wire: Wire.SubscriptionId?
    var spent: Int64 = 0
    var target: Wire.Target { fatalError() }
    var streams: Bool { fatalError() }
    var resumeAfter: Wire.Sequence? { fatalError() }
    var sequence: Wire.Sequence? { fatalError() }
    func setSync(_ sync: Sync) { fatalError() }
    func fail(_ message: String) { fatalError() }
    func resetCursor() { fatalError() }
    func reset() { fatalError() }
    func snapshot(_ body: Wire.SnapshotBody, sequence: Wire.Sequence?) -> Bool { fatalError() }
    func event(_ frame: Wire.EventFrame) -> Bool { fatalError() }
    func delta(_ delta: Wire.Delta) { fatalError() }
    func close() { fatalError() }
}

private final class Sub<Value: Sendable>: AnySub {
    let fold: Fold<Value>
    weak var view: LiveView<Value>?

    init(fold: Fold<Value>) {
        self.fold = fold
    }

    override var target: Wire.Target { fold.target }
    override var streams: Bool { fold.delta != nil }

    override var resumeAfter: Wire.Sequence? {
        guard fold.resumes, let state = view?.state, state.value != nil else { return nil }
        return state.sequence
    }

    override var sequence: Wire.Sequence? { view?.state.sequence }

    override func setSync(_ sync: Sync) { view?.update { $0.sync = sync } }

    override func fail(_ message: String) {
        view?.update {
            $0.sync = .failed
            $0.error = message
            $0.value = nil
            $0.cursor = .none
        }
    }

    override func resetCursor() { view?.update { $0.cursor = .none } }

    override func reset() {
        view?.update {
            $0.value = nil
            $0.cursor = .none
        }
    }

    override func snapshot(_ body: Wire.SnapshotBody, sequence: Wire.Sequence?) -> Bool {
        guard let value = fold.snapshot(body) else { return false }
        view?.update {
            $0.value = value
            $0.cursor = Cursor(sequence)
            $0.sync = .live
        }
        return true
    }

    override func event(_ frame: Wire.EventFrame) -> Bool {
        guard let view else { return true }
        let state = view.state
        guard let value = state.value, state.cursor == Cursor(frame.previous),
              let next = fold.event(value, frame.body)
        else { return false }
        view.update {
            $0.value = next
            $0.cursor = .at(frame.sequence)
        }
        return true
    }

    override func delta(_ delta: Wire.Delta) {
        guard let apply = fold.delta else { return }
        view?.update { state in
            if let value = state.value { state.value = apply(value, delta) }
        }
    }

    override func close() { view?.close() }
}

/// Sleeps for `seconds`, or less when the task is cancelled.
func delay(_ seconds: TimeInterval) async {
    guard seconds > 0 else { return }
    try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
}
