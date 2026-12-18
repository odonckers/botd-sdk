import type { ClientFrame } from "./types.ts";

/** The wire protocol version this package speaks. */
export const PROTOCOL = 1;

/** The largest frame, in bytes of JSON, either side may send. */
export const MAX_FRAME = 16 * 1024 * 1024;

/** A request the server refused, or a connection that failed. `code` is the protocol's error code, or one of this package's own: `unreachable`, `not_connected`, `outcome_unknown`, `closed`, `unexpected`. */
export class BotdError extends Error {
  readonly code: string;
  /** For `outcome_unknown`: the command id to send the command again under. */
  readonly commandId: string | undefined;
  constructor(code: string, message: string, commandId?: string) {
    super(message);
    this.name = "BotdError";
    this.code = code;
    this.commandId = commandId;
  }
}

/** Splits a byte stream into frames: a 4-byte big-endian length, then that many bytes of JSON. */
export class FrameReader {
  private buffer: Buffer = Buffer.alloc(0);

  push(chunk: Buffer): unknown[] {
    this.buffer = this.buffer.length === 0 ? chunk : Buffer.concat([this.buffer, chunk]);
    const frames: unknown[] = [];
    while (this.buffer.length >= 4) {
      const length = this.buffer.readUInt32BE(0);
      if (length > MAX_FRAME) throw new BotdError("malformed", `botd sent a frame of ${length} bytes.`);
      if (this.buffer.length < 4 + length) break;
      frames.push(JSON.parse(this.buffer.subarray(4, 4 + length).toString("utf8")));
      this.buffer = this.buffer.subarray(4 + length);
    }
    return frames;
  }
}

export function encodeFrame(frame: ClientFrame): Buffer {
  const json = Buffer.from(JSON.stringify(frame), "utf8");
  if (json.length > MAX_FRAME) throw new BotdError("too_large", `A frame of ${json.length} bytes is over the limit.`);
  const head = Buffer.alloc(4);
  head.writeUInt32BE(json.length, 0);
  return Buffer.concat([head, json]);
}
