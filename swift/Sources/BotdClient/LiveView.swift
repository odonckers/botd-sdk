import Foundation

/// How current a view is.
public enum Sync: String, Sendable, Hashable {
    /// Waiting for a snapshot or a resume. The value is the last one known, if any.
    case syncing
    /// Following the server.
    case live
    /// The connection dropped. The value is what was last known.
    case stale
    /// The subscription or authentication failed. `error` says why.
    case failed
}

/// One reading of a view.
public struct ViewState<Value: Sendable>: Sendable {
    /// Nil before a snapshot, after a change of server, role or log,
    /// or after a subscription or authentication failure.
    public var value: Value?
    public var sync: Sync
    /// Why the server refused the subscription, when `sync` is `failed`.
    public var error: String?
    /// The last log sequence folded in: nil before any, and for a snapshot
    /// of an empty log.
    public var sequence: Wire.Sequence? {
        if case .at(let sequence) = cursor { return sequence }
        return nil
    }

    var cursor: Cursor
}

extension ViewState: Equatable where Value: Equatable {}

/// Where a view stands in the server's log.
enum Cursor: Hashable, Sendable {
    /// Before any snapshot.
    case none
    /// A snapshot of an empty log.
    case empty
    case at(Wire.Sequence)

    init(_ sequence: Wire.Sequence?) {
        self = sequence.map { .at($0) } ?? .empty
    }
}

/// A live view of a subscription: the snapshot folded with every later
/// event, in order. It stays readable while the connection is down and
/// says so in `sync`.
///
/// Read it with `state`, or follow it with `updates`.
public final class LiveView<Value: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var current = ViewState<Value>(value: nil, sync: .syncing, error: nil, cursor: .none)
    private var continuations: [UUID: AsyncStream<ViewState<Value>>.Continuation] = [:]
    private var closed = false
    private let onClose: @Sendable () -> Void

    init(onClose: @escaping @Sendable () -> Void) {
        self.onClose = onClose
    }

    deinit {
        // A view no one holds ends its subscription.
        if !closed { onClose() }
    }

    /// The view now.
    public var state: ViewState<Value> { lock.locked { current } }
    /// The current value, as `state.value`.
    public var value: Value? { state.value }
    public var sync: Sync { state.sync }
    public var isClosed: Bool { lock.locked { closed } }

    /// The view now and on every change, until it closes. A slow reader
    /// skips to the latest state.
    public var updates: AsyncStream<ViewState<Value>> {
        AsyncStream(bufferingPolicy: .bufferingNewest(1)) { continuation in
            let id = UUID()
            let done: Bool = lock.locked {
                if closed { return true }
                continuations[id] = continuation
                continuation.yield(current)
                return false
            }
            if done {
                continuation.finish()
                return
            }
            // The stream keeps the view while someone reads it.
            continuation.onTermination = { _ in
                _ = self.lock.locked { self.continuations.removeValue(forKey: id) }
            }
        }
    }

    /// Returns the value once `ready` holds for it, checking now and on
    /// every change. Throws if the view closes or fails first.
    public func until(_ ready: (Value, ViewState<Value>) throws -> Bool) async throws -> Value {
        for await state in updates {
            if let value = state.value, try ready(value, state) { return value }
            if state.sync == .failed {
                throw BotdError(.closed, "The subscription failed: \(state.error ?? "")")
            }
        }
        throw BotdError(.closed, "The view closed.")
    }

    /// Returns the value once the view is live and has folded `sequence`,
    /// such as an accepted command's `through`.
    public func reached(_ sequence: Wire.Sequence?) async throws -> Value {
        try await until { _, state in
            state.sync == .live && (sequence.map { (state.sequence ?? 0) >= $0 } ?? true)
        }
    }

    /// Ends the subscription.
    public func close() {
        let streams: [AsyncStream<ViewState<Value>>.Continuation]? = lock.locked {
            if closed { return nil }
            closed = true
            defer { continuations.removeAll() }
            return Array(continuations.values)
        }
        guard let streams else { return }
        onClose()
        for stream in streams { stream.finish() }
    }

    /// Changes the view and tells every reader. Only the client calls it.
    func update(_ change: (inout ViewState<Value>) -> Void) {
        let (state, streams): (ViewState<Value>, [AsyncStream<ViewState<Value>>.Continuation]) = lock.locked {
            change(&current)
            if current.sync != .failed { current.error = nil }
            return (current, Array(continuations.values))
        }
        for stream in streams { stream.yield(state) }
    }
}

extension NSLock {
    /// Runs `body` holding the lock. NSLock's own `withLock` needs iOS 16.
    func locked<T>(_ body: () throws -> T) rethrows -> T {
        lock()
        defer { unlock() }
        return try body()
    }
}
