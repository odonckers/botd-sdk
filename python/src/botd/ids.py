import os
import time


def command_id(now_ms: int | None = None) -> str:
    """A new command id: a version 7 UUID, a millisecond timestamp then random bits.

    botd keeps version 5 for the ids it derives, so a client mints its own as version 7.
    """
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    b = bytearray(ms.to_bytes(6, "big") + os.urandom(10))
    b[6] = 0x70 | (b[6] & 0x0F)
    b[8] = 0x80 | (b[8] & 0x3F)
    h = b.hex()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
