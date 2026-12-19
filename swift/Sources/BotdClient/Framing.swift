import Foundation

/// The wire protocol version this package speaks.
public let protocolVersion: Int64 = 1

/// The largest frame, in bytes of JSON, either side may send.
let maxFrame = 16 * 1024 * 1024

/// Encodes a frame: a 4-byte big-endian length, then that many bytes of JSON.
func encodeFrame<T: Encodable>(_ frame: T) throws -> Data {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.withoutEscapingSlashes]
    let json = try encoder.encode(frame)
    guard json.count <= maxFrame else {
        throw BotdError(.tooLarge, "A frame of \(json.count) bytes is over the limit.")
    }
    var out = Data(capacity: 4 + json.count)
    let length = UInt32(json.count)
    out.append(contentsOf: [UInt8(length >> 24), UInt8(length >> 16 & 0xff), UInt8(length >> 8 & 0xff), UInt8(length & 0xff)])
    out.append(json)
    return out
}

/// Splits a byte stream into frames, each the JSON of one frame.
struct FrameReader {
    private var buffer: [UInt8] = []

    mutating func push(_ chunk: Data) throws -> [Data] {
        buffer.append(contentsOf: chunk)
        var frames: [Data] = []
        var start = 0
        while buffer.count - start >= 4 {
            let length = Int(buffer[start]) << 24 | Int(buffer[start + 1]) << 16 | Int(buffer[start + 2]) << 8 | Int(buffer[start + 3])
            if length > maxFrame {
                throw BotdError(.malformed, "botd sent a frame of \(length) bytes.")
            }
            guard buffer.count - start - 4 >= length else { break }
            frames.append(Data(buffer[(start + 4)..<(start + 4 + length)]))
            start += 4 + length
        }
        buffer.removeFirst(start)
        return frames
    }
}

/// What a frame says about itself before it is read in full, so one this
/// package cannot read still reaches the request or subscription it is for.
struct FrameHead: Decodable {
    var type: String
    var id: Int64?
    var subscription: Int64?
}

/// Reads a frame from the server. A frame of a type this package does not
/// know reads as `.other`.
func decodeFrame(_ data: Data) throws -> Wire.ServerFrame {
    try JSONDecoder().decode(Wire.ServerFrame.self, from: data)
}
