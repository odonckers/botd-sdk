import Foundation

/// A request botd refused, or a connection that failed.
public struct BotdError: Error, Sendable, Hashable, CustomStringConvertible, LocalizedError {
    /// The protocol's error code, such as `forbidden`, or one of this package's own.
    public struct Code: WireString {
        public var rawValue: String
        public init(rawValue: String) { self.rawValue = rawValue }

        // This package's own.
        /// botd could not be reached, or did not answer the hello.
        public static let unreachable = Code(rawValue: "unreachable")
        /// A request sent while disconnected. Nothing was sent.
        public static let notConnected = Code(rawValue: "not_connected")
        /// The connection dropped before botd answered. `commandID` is the
        /// id to send the command again under.
        public static let outcomeUnknown = Code(rawValue: "outcome_unknown")
        /// The connection closed, or the client or view was closed.
        public static let closed = Code(rawValue: "closed")
        /// botd answered with something this package did not expect.
        public static let unexpected = Code(rawValue: "unexpected")
        /// The server's certificate is not the one pinned when the device
        /// paired. Nothing was sent. Pair again.
        public static let certificateChanged = Code(rawValue: "certificate_changed")
        /// The server could not prove it knew the pairing code.
        public static let pairingFailed = Code(rawValue: "pairing_failed")
        /// A pairing URI or code that is not one.
        public static let invalidURI = Code(rawValue: "invalid_uri")
        /// botd rejected a command. `rejection` says why.
        public static let rejected = Code(rawValue: "rejected")

        // The protocol's, among them the ones this package acts on.
        /// The device token is unknown or revoked. Pair again.
        public static let unauthenticated = Code(rawValue: "unauthenticated")
        /// The pairing proof matched no open code.
        public static let invalidCode = Code(rawValue: "invalid_code")
        public static let forbidden = Code(rawValue: "forbidden")
        public static let unavailable = Code(rawValue: "unavailable")
        public static let malformed = Code(rawValue: "malformed")
        public static let tooLarge = Code(rawValue: "too_large")
    }

    public var code: Code
    /// A sentence for the person.
    public var message: String
    /// For `outcomeUnknown`: the command id to send the command again under.
    public var commandID: Wire.CommandId?
    /// For `rejected`: what botd rejected the command with.
    public var rejection: Wire.Rejection?

    public init(_ code: Code, _ message: String, commandID: Wire.CommandId? = nil, rejection: Wire.Rejection? = nil) {
        self.code = code
        self.message = message
        self.commandID = commandID
        self.rejection = rejection
    }

    init(_ frame: Wire.ErrorFrame) {
        self.init(Code(rawValue: frame.code.rawValue), frame.message)
    }

    /// Whether reconnecting cannot help until the person pairs the device
    /// again: the certificate changed, or the token was refused. The client
    /// stops reconnecting on either.
    public var needsPairing: Bool { code == .certificateChanged || code == .unauthenticated }

    public var description: String { message }
    public var errorDescription: String? { message }
}
