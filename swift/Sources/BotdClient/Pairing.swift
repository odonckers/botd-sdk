import Foundation

#if canImport(CryptoKit)
    import CryptoKit
#else
    import Crypto
#endif

/// What a device needs to reach botd again after it paired: where the
/// server listens, the fingerprint of the certificate it pinned, and its
/// device token.
///
/// This package never stores credentials. The app keeps them, the token
/// in the Keychain, and passes them to `Client.connect(_:)`. `description`
/// leaves the token out, so printing credentials never shows it.
public struct Credentials: Codable, Sendable, Hashable, CustomStringConvertible, CustomDebugStringConvertible {
    /// The server's host name or address, without brackets for IPv6.
    public var host: String
    public var port: UInt16
    /// The SHA-256 of the server's certificate, as 64 lowercase hexadecimal digits.
    public var fingerprint: String
    /// The device token, `bdt_` and 64 hexadecimal digits. A secret.
    public var token: Wire.DeviceToken
    /// The device's name on the server.
    public var device: Wire.DeviceName
    /// The server's name, as its hello gives it.
    public var server: String
    /// What the device may do: `operator` or `observer`.
    public var role: Wire.Role

    public init(host: String, port: UInt16, fingerprint: String, token: Wire.DeviceToken, device: Wire.DeviceName,
                server: String, role: Wire.Role)
    {
        self.host = host
        self.port = port
        self.fingerprint = fingerprint
        self.token = token
        self.device = device
        self.server = server
        self.role = role
    }

    public var description: String {
        "\(device) on \(server) at \(host):\(port) as \(role), certificate \(fingerprint.prefix(16))…"
    }

    public var debugDescription: String { description }
}

/// A pairing URI, as `bot pair` prints it and its QR code carries:
/// `botd-pair://<host>:<port>?code=<code>&fp=<fingerprint>&name=<name>`.
public struct PairingURI: Sendable, Hashable {
    /// The server's host name or address, without brackets for IPv6.
    public var host: String
    public var port: UInt16
    /// The pairing code, as it was written.
    public var code: String
    /// The certificate's fingerprint, 64 lowercase hexadecimal digits. With
    /// it, pairing refuses a server whose certificate differs before it
    /// sends anything.
    public var fingerprint: String?
    /// The server's name, to offer as the name of the host.
    public var name: String?

    /// Reads a pairing URI. Throws `invalidURI` with a message that says
    /// what is wrong.
    public init(_ text: String) throws {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let scheme = "botd-pair://"
        guard text.hasPrefix(scheme) else {
            throw BotdError(.invalidURI, "A pairing URI starts with `\(scheme)`.")
        }
        let rest = text.dropFirst(scheme.count)
        let parts = rest.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        var address = String(parts[0])
        while address.hasSuffix("/") { address.removeLast() }
        guard let colon = address.lastIndex(of: ":"), let port = UInt16(address[address.index(after: colon)...]),
              colon != address.startIndex
        else {
            throw BotdError(.invalidURI, "`\(address)` is not a `host:port`.")
        }
        var host = String(address[..<colon])
        if host.hasPrefix("["), host.hasSuffix("]") { host = String(host.dropFirst().dropLast()) }
        var code: String?
        var fingerprint: String?
        var name: String?
        for pair in (parts.count > 1 ? parts[1] : "").split(separator: "&") {
            let kv = pair.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
            let value = (kv.count > 1 ? String(kv[1]) : "").removingPercentEncoding ?? ""
            switch kv[0] {
            case "code": code = value
            case "fp":
                guard Data(hex: value)?.count == 32 else {
                    throw BotdError(.invalidURI, "`fp` is not a fingerprint of 64 hexadecimal digits.")
                }
                fingerprint = value.lowercased()
            case "name" where !value.isEmpty: name = value
            default: break
            }
        }
        guard let code else { throw BotdError(.invalidURI, "The pairing URI has no `code`.") }
        guard Pairing.normalize(code) != nil else { throw BotdError(.invalidURI, "`\(code)` is not a pairing code.") }
        self.host = host
        self.port = port
        self.code = code
        self.fingerprint = fingerprint
        self.name = name
    }
}

/// The proofs of pairing, as `docs/specs/wire/tcp.md` defines them.
enum Pairing {
    static let alphabet = Set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")

    /// A code as a proof takes it: upper-cased, `-` and spaces removed, `O`
    /// read as `0`, and `I` and `L` as `1`. Nil when what is left is not a code.
    static func normalize(_ code: String) -> String? {
        let normal = String(code.uppercased().compactMap { c -> Character? in
            switch c {
            case "-", " ", "\t", "\n": return nil
            case "O": return "0"
            case "I", "L": return "1"
            default: return c
            }
        })
        guard normal.count == 16, normal.allSatisfy({ alphabet.contains($0) }) else { return nil }
        return normal
    }

    /// The SHA-256 of a certificate's DER bytes.
    static func fingerprint(of der: Data) -> Data {
        Data(SHA256.hash(data: der))
    }

    enum Side: String {
        case client = "botd-pair-client:"
        case server = "botd-pair-server:"
    }

    /// Lowercase hex of HMAC-SHA256 keyed with the normalized code, over the
    /// side's label and the fingerprint's 32 bytes.
    static func proof(code: String, fingerprint: Data, side: Side) -> String {
        let key = SymmetricKey(data: Data(code.utf8))
        let mac = HMAC<SHA256>.authenticationCode(for: Data(side.rawValue.utf8) + fingerprint, using: key)
        return Data(mac).hex
    }

    /// Whether `proof` is the proof of `side`, compared in constant time.
    static func verify(_ proof: String, code: String, fingerprint: Data, side: Side) -> Bool {
        let expected = Array(Self.proof(code: code, fingerprint: fingerprint, side: side).utf8)
        let given = Array(proof.lowercased().utf8)
        guard expected.count == given.count else { return false }
        return zip(expected, given).reduce(UInt8(0)) { $0 | ($1.0 ^ $1.1) } == 0
    }
}

extension Data {
    /// Lowercase hexadecimal.
    var hex: String { map { String(format: "%02x", $0) }.joined() }

    /// Reads hexadecimal of either case. Nil when it is not.
    init?(hex: String) {
        guard hex.count % 2 == 0, hex.allSatisfy(\.isHexDigit) else { return nil }
        var bytes = [UInt8]()
        bytes.reserveCapacity(hex.count / 2)
        var index = hex.startIndex
        while index < hex.endIndex {
            let next = hex.index(index, offsetBy: 2)
            guard let byte = UInt8(hex[index..<next], radix: 16) else { return nil }
            bytes.append(byte)
            index = next
        }
        self.init(bytes)
    }
}
