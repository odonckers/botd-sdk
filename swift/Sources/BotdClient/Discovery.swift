import Foundation

/// An untrusted, expiring suggestion. It cannot supply a contact key.
public struct DiscoveryCandidate: Sendable, Hashable {
    public let v: Int
    public let endpoint: String
    public let expiresAt: Int64
}

/// Decode one opted-in private offer offline. Recheck at selection using Unix milliseconds.
public func discoveryCandidate(_ data: Data, now: Int64) -> DiscoveryCandidate? {
    guard data.count <= 512, now >= 0, let text = String(data: data, encoding: .utf8),
        text.utf8.first != 0xef,
        let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
        object.count == 3, let endpoint = object["endpoint"] as? String,
        let version = object["v"] as? Int, version == 1,
        let expiry = object["expires_at"] as? Int64, expiry > now, expiry - now <= 120_000
    else { return nil }

    // Foundation collapses duplicate keys and bridges booleans to integers.
    let syntax = text.replacingOccurrences(
        of: #""(?:[^"\\]|\\.)*""#, with: "", options: .regularExpression)
    guard !syntax.replacingOccurrences(of: #"\s"#, with: "", options: .regularExpression).contains(",}"),
        syntax.filter({ $0 == ":" }).count == 3,
        syntax.range(of: #"[^0-9{}:,\x20\t\r\n]"#, options: .regularExpression) == nil
    else { return nil }

    let parts = endpoint.components(separatedBy: ":")
    guard parts.count == 2, parts[0].utf8.count <= 253, let port = UInt16(parts[1]),
        port > 0, String(port) == parts[1]
    else { return nil }
    let labels = parts[0].components(separatedBy: ".")
    guard labels.count >= 2, labels.last?.range(of: #"\A[a-z]"#, options: .regularExpression) != nil,
        labels.allSatisfy({
            $0.range(of: #"\A[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\z"#, options: .regularExpression) != nil
        })
    else { return nil }
    return DiscoveryCandidate(v: version, endpoint: endpoint, expiresAt: expiry)
}
