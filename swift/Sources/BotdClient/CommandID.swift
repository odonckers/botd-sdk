import Foundation

/// A new command id: a version 7 UUID, a millisecond timestamp then random
/// bits. botd keeps version 5 for the ids it derives, so a client mints its
/// own as version 7.
public func commandID(now: Date = Date()) -> Wire.CommandId {
    .v7(now: now)
}

extension WireString {
    /// A new version 7 UUID, for an id the client picks, such as the turn
    /// and item of a message it sends.
    public static func v7(now: Date = Date()) -> Self {
        var bytes = [UInt8](repeating: 0, count: 16)
        var random = SystemRandomNumberGenerator()
        for i in bytes.indices { bytes[i] = random.next() }
        let ms = UInt64(max(now.timeIntervalSince1970, 0) * 1000)
        for i in 0..<6 { bytes[i] = UInt8(truncatingIfNeeded: ms >> (8 * (5 - i))) }
        bytes[6] = 0x70 | (bytes[6] & 0x0f)
        bytes[8] = 0x80 | (bytes[8] & 0x3f)
        var text = ""
        for (i, byte) in bytes.enumerated() {
            if [4, 6, 8, 10].contains(i) { text += "-" }
            text += String(format: "%02x", byte)
        }
        return Self(rawValue: text)
    }
}
