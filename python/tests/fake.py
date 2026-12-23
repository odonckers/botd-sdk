"""A stand-in botd server on a temporary socket, for what a real server rarely does on cue:
dropping a connection mid-command, going silent, or changing its log."""

from __future__ import annotations

import asyncio
import json
import struct
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from botd import FrameReader


class FakeConn:
    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        self.frames: list[dict[str, Any]] = []

    def send(self, frame: dict[str, Any]) -> None:
        data = json.dumps(frame).encode()
        if not self.writer.is_closing():
            self.writer.write(struct.pack(">I", len(data)) + data)

    def drop(self) -> None:
        self.writer.transport.abort()


class FakeServer:
    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="botd-sdk-fake-")
        self.path = str(Path(self.dir) / "s.sock")
        self.conns: list[FakeConn] = []
        self.role = "operator"
        self.name = "fake"
        self.refuse_hello = False
        self.log_id = "0190a000-0000-7000-8000-000000000000"
        self.high_water: int | None = None
        self.heartbeat_ms = 10_000
        self.silent = False
        self.on_frame: Callable[[FakeConn, dict[str, Any]], None] = lambda conn, frame: None
        self._server: asyncio.Server | None = None
        self._changed = asyncio.Event()

    async def start(self) -> FakeServer:
        self._server = await asyncio.start_unix_server(self._accept, self.path)
        return self

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn = FakeConn(writer)
        frames = FrameReader()
        greeted = False
        try:
            while chunk := await reader.read(65536):
                for frame in frames.push(chunk):
                    if not greeted and frame.get("type") == "hello":
                        greeted = True
                        self.conns.append(conn)
                        if self.refuse_hello:
                            conn.send({"type": "error", "code": "forbidden", "message": "denied"})
                            self._changed.set()
                            continue
                        conn.send(
                            {
                                "type": "hello",
                                "protocol": 1,
                                "server": self.name,
                                "log_id": self.log_id,
                                "high_water": self.high_water,
                                "role": self.role,
                                "heartbeat_ms": self.heartbeat_ms,
                            }
                        )
                        self._changed.set()
                        continue
                    conn.frames.append(frame)
                    if not self.silent:
                        self.on_frame(conn, frame)
        except (ConnectionError, OSError):
            pass

    async def connections(self, n: int) -> FakeConn:
        while len(self.conns) < n:
            self._changed.clear()
            await self._changed.wait()
        return self.conns[n - 1]

    async def stop(self) -> None:
        for conn in self.conns:
            conn.drop()
        if self._server:
            self._server.close()
