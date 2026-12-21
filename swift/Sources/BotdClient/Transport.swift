import Foundation

/// One open byte stream to a server.
protocol Link: AnyObject, Sendable {
    /// Queues bytes to send, in the order of the calls. A failure closes
    /// the link, which `receive` then reports.
    func send(_ data: Data)
    /// The next bytes that arrive. Throws `closed` once the link is closed.
    func receive() async throws -> Data
    /// Closes the link. A pending `receive` throws.
    func close()
}

/// What a TLS link accepts as the server's certificate.
enum Pin: Sendable {
    /// Only the certificate whose SHA-256 is this.
    case fingerprint(Data)
    /// Any certificate: only while pairing without a fingerprint, since the
    /// pairing proofs then cover the certificate seen.
    case any
}

/// How long the TLS handshake may take. The server closes a connection
/// that has not said hello 10 seconds after it opened.
let connectSeconds: TimeInterval = 10

#if canImport(Network)
    import Network
    import Security

    /// Network.framework byte stream for pinned TLS or a local socket.
    final class NetworkLink: Link, @unchecked Sendable {
        private let connection: NWConnection
        private let queue: DispatchQueue

        private init(connection: NWConnection, queue: DispatchQueue) {
            self.connection = connection
            self.queue = queue
        }

        /// Opens a connection, and returns it with the fingerprint of the
        /// certificate the server presented. Throws `certificateChanged`
        /// when the certificate is not the pinned one, before anything is
        /// sent, and `unreachable` when the server cannot be reached.
        static func open(host: String, port: UInt16, pin: Pin) async throws -> (NetworkLink, Data) {
            guard let nwPort = NWEndpoint.Port(rawValue: port) else {
                throw BotdError(.unreachable, "\(port) is not a port.")
            }
            let queue = DispatchQueue(label: "botd-client.tls")
            let seen = Seen()
            let tls = NWProtocolTLS.Options()
            let security = tls.securityProtocolOptions
            sec_protocol_options_set_min_tls_protocol_version(security, .TLSv13)
            sec_protocol_options_set_verify_block(security, { _, trust, complete in
                let secTrust = sec_trust_copy_ref(trust).takeRetainedValue()
                guard let chain = SecTrustCopyCertificateChain(secTrust) as? [SecCertificate],
                      let leaf = chain.first
                else {
                    complete(false)
                    return
                }
                let fingerprint = Pairing.fingerprint(of: SecCertificateCopyData(leaf) as Data)
                seen.set(fingerprint)
                switch pin {
                case .any: complete(true)
                case .fingerprint(let pinned): complete(fingerprint == pinned)
                }
            }, queue)
            let tcp = NWProtocolTCP.Options()
            tcp.connectionTimeout = Int(connectSeconds)
            tcp.noDelay = true
            let connection = NWConnection(
                host: NWEndpoint.Host(host), port: nwPort, using: NWParameters(tls: tls, tcp: tcp))
            let where_ = "\(host):\(port)"

            let link = try await start(connection, queue, where_, pin: pin, seen: seen)
            guard let fingerprint = seen.get() else {
                connection.cancel()
                throw BotdError(.unreachable, "botd at \(where_) presented no certificate.")
            }
            return (link, fingerprint)
        }

        static func local(_ path: String) async throws -> NetworkLink {
            guard path.hasPrefix("/"), !path.utf8.contains(0), path.utf8.count < 104 else {
                throw BotdError(.unreachable, "Expected an absolute Unix socket path under 104 bytes.")
            }
            let connection = NWConnection(to: .unix(path: path), using: .tcp)
            return try await start(connection, DispatchQueue(label: "botd-client.local"), path)
        }

        private static func start(_ connection: NWConnection, _ queue: DispatchQueue, _ where_: String,
                                  pin: Pin? = nil, seen: Seen? = nil) async throws -> NetworkLink {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                let once = Once()
                @Sendable func finish(_ result: Result<Void, Error>) {
                    guard once.claim() else { return }
                    connection.stateUpdateHandler = nil
                    if case .failure = result { connection.cancel() }
                    continuation.resume(with: result)
                }
                @Sendable func failure(_ error: NWError?) -> BotdError {
                    if case .fingerprint(let pinned)? = pin, let fingerprint = seen?.get(), fingerprint != pinned {
                        return BotdError(
                            .certificateChanged,
                            "The server at \(where_) presented a certificate other than the pinned one. Nothing was sent. Pair again with a new code."
                        )
                    }
                    return BotdError(.unreachable, "Could not reach botd at \(where_): \(error.map { "\($0)" } ?? "the connection closed").")
                }
                connection.stateUpdateHandler = { state in
                    switch state {
                    case .ready: finish(.success(()))
                    // A connection that waits would retry on its own;
                    // the client keeps its own backoff instead.
                    case .waiting(let error), .failed(let error): finish(.failure(failure(error)))
                    case .cancelled: finish(.failure(failure(nil)))
                    default: break
                    }
                }
                connection.start(queue: queue)
                queue.asyncAfter(deadline: .now() + connectSeconds) {
                    finish(.failure(BotdError(.unreachable, "botd at \(where_) did not answer in time.")))
                }
            }
            return NetworkLink(connection: connection, queue: queue)
        }

        func send(_ data: Data) {
            connection.send(content: data, completion: .contentProcessed { [connection] error in
                if error != nil { connection.cancel() }
            })
        }

        func receive() async throws -> Data {
            try await withCheckedThrowingContinuation { continuation in
                connection.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) { data, _, isComplete, error in
                    if let data, !data.isEmpty {
                        continuation.resume(returning: data)
                    } else if let error {
                        continuation.resume(throwing: BotdError(.closed, "The connection failed: \(error)."))
                    } else if isComplete {
                        continuation.resume(throwing: BotdError(.closed, "botd closed the connection."))
                    } else {
                        continuation.resume(returning: Data())
                    }
                }
            }
        }

        func close() {
            connection.cancel()
        }
    }
#endif

/// A value set once from one queue and read from another.
final class Seen: @unchecked Sendable {
    private let lock = NSLock()
    private var value: Data?
    func set(_ data: Data) { lock.locked { value = data } }
    func get() -> Data? { lock.locked { value } }
}

/// True the first time only.
final class Once: @unchecked Sendable {
    private let lock = NSLock()
    private var done = false
    func claim() -> Bool {
        lock.locked {
            if done { return false }
            done = true
            return true
        }
    }
}
