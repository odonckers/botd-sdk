import { randomBytes } from "node:crypto";

/**
 * A new command id: a version 7 UUID, a millisecond timestamp then random
 * bits. botd keeps version 5 for the ids it derives, so a client mints
 * its own as version 7.
 */
export function commandId(now = Date.now()): string {
  const b = randomBytes(16);
  b.writeUIntBE(now, 0, 6);
  b[6] = 0x70 | (b[6]! & 0x0f);
  b[8] = 0x80 | (b[8]! & 0x3f);
  const h = b.toString("hex");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}
