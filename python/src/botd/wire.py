"""Framing: a 4-byte big-endian length, then that many bytes of one JSON object."""

from __future__ import annotations

import json
import struct
from typing import Any

PROTOCOL = 1
"""The wire protocol version this package speaks."""

MAX_FRAME = 16 * 1024 * 1024
"""The largest frame, in bytes of JSON, either side may send."""


class BotdError(Exception):
    """A request the server refused, or a connection that failed.

    `code` is the protocol's error code, or one of this package's own:
    `unreachable`, `not_connected`, `outcome_unknown`, `closed`, `unexpected`.
    For `outcome_unknown`, `command_id` is the id to send the command again under.
    """

    def __init__(self, code: str, message: str, command_id: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.command_id = command_id


def encode_frame(frame: Any) -> bytes:
    data = json.dumps(frame, separators=(",", ":"), ensure_ascii=False).encode()
    if len(data) > MAX_FRAME:
        raise BotdError("too_large", f"A frame of {len(data)} bytes is over the limit.")
    return struct.pack(">I", len(data)) + data


class FrameReader:
    """Splits a byte stream into frames."""

    def __init__(self) -> None:
        self._buffer = b""

    def push(self, chunk: bytes) -> list[Any]:
        self._buffer += chunk
        frames = []
        while len(self._buffer) >= 4:
            (length,) = struct.unpack(">I", self._buffer[:4])
            if length > MAX_FRAME:
                raise BotdError("malformed", f"botd sent a frame of {length} bytes.")
            if len(self._buffer) < 4 + length:
                break
            frames.append(json.loads(self._buffer[4 : 4 + length]))
            self._buffer = self._buffer[4 + length :]
        return frames
