"""One-shot TLS requests for a paired directory guest."""

import asyncio
import hashlib
import hmac
import json
import re
import ssl
import unicodedata
from typing import Any

from .directory import DirectoryContact, directory_request, directory_rows
from .wire import MAX_FRAME, PROTOCOL, BotdError, encode_frame

_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[47][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def _valid(text: str, limit: int) -> bool:
    return (
        isinstance(text, str)
        and bool(text.strip())
        and len(text) <= limit
        and all(c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs") for c in text)
        and len(text.encode()) <= limit
    )


def _target(command: str, bot: str) -> None:
    if command == bot or not all(isinstance(x, str) and _ID.fullmatch(x) for x in (command, bot)):
        raise BotdError("malformed", "Expected distinct command and bot UUIDs.")


async def _frame(reader: asyncio.StreamReader) -> dict[str, Any]:
    while True:
        size = int.from_bytes(await reader.readexactly(4), "big")
        if not 0 < size <= MAX_FRAME:
            raise ValueError
        frame = json.loads((await reader.readexactly(size)).decode())
        if not isinstance(frame, dict):
            raise TypeError
        if frame.get("type") != "heartbeat":
            return frame


class Guest:
    """An explicit paired endpoint. Calls are serialized and never replayed."""

    def __init__(self, server: str, host: str, port: int, *, fingerprint: str, token: str):
        directory_request(server, None)
        if (
            not host
            or type(port) is not int
            or not 1 <= port <= 65535
            or not re.fullmatch("[0-9a-f]{64}", fingerprint)
            or not re.fullmatch("bdt_[0-9a-f]{64}", token)
        ):
            raise BotdError("malformed", "Invalid paired endpoint.")
        self._server, self._host, self._port = server, host, port
        self._pin, self._token = fingerprint, token
        self._lock = asyncio.Lock()

    async def contact_directory(self, address: str | None = None) -> list[DirectoryContact]:
        """Read the invited contacts, without thread access."""
        request = directory_request(self._server, address)
        if request is None:
            return []
        rows = directory_rows(await self._request(request), self._server, "guest", address, object())
        if any(row.standing_thread is not None for row in rows):
            raise BotdError("malformed", "Unexpected guest thread.")
        return rows

    async def propose_task(self, command: str, bot: str, prompt: str) -> None:
        """Submit one exact proposal for local review."""
        _target(command, bot)
        if not _valid(prompt, 4096):
            raise BotdError("malformed", "Invalid proposal text.")
        result = await self._request({"method": "propose_task", "command": command, "bot": bot, "prompt": prompt})
        if result != {"kind": "proposal_received", "command": command}:
            raise BotdError("outcome_unknown", "Unconfirmed proposal.", command)

    async def read_proposal_answer(self, command: str, bot: str) -> str:
        """Read the exact answer released to this device."""
        _target(command, bot)
        result = await self._request({"method": "read_proposal_answer", "command": command, "bot": bot})
        answer = result.get("answer")
        if result != {"kind": "proposal_answer", "command": command, "bot": bot, "answer": answer} or not _valid(
            answer, 8192
        ):
            raise BotdError("outcome_unknown", "Unconfirmed answer.", command)
        return answer

    async def _request(self, body: dict[str, str]) -> dict[str, Any]:
        async with self._lock:
            sent = False
            try:
                async with asyncio.timeout(30):
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
                    # Pairing authenticates the exact leaf certificate before hello.
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    reader, writer = await asyncio.open_connection(self._host, self._port, ssl=ctx)
                    try:
                        tls = writer.get_extra_info("ssl_object")
                        if tls is None or not hmac.compare_digest(
                            hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest(), self._pin
                        ):
                            raise BotdError("unauthenticated", "Server certificate changed.")
                        writer.write(
                            encode_frame(
                                {"type": "hello", "protocol": PROTOCOL, "client": "botd-python", "token": self._token}
                            )
                        )
                        await writer.drain()
                        hello = await _frame(reader)
                        if (
                            hello.get("type") != "hello"
                            or type(hello.get("protocol")) is not int
                            or hello["protocol"] != PROTOCOL
                            or hello.get("role") != "guest"
                            or hello.get("server") != self._server
                            or hello.get("high_water", 0) != 0
                        ):
                            raise BotdError("unauthenticated", "Expected the paired guest server.")
                        sent = True
                        writer.write(encode_frame({"type": "request", "id": 1, "body": body}))
                        await writer.drain()
                        reply = await _frame(reader)
                        if type(reply.get("id")) is not int or reply["id"] != 1:
                            raise ValueError
                        if reply.get("type") == "error" and reply.get("code") in (
                            "forbidden",
                            "invalid_request",
                            "unsupported",
                            "malformed",
                            "unauthenticated",
                        ):
                            raise BotdError(reply["code"], "Guest request refused.")
                        if reply.get("type") != "response" or not isinstance(reply.get("body"), dict):
                            raise ValueError
                        return reply["body"]
                    finally:
                        writer.close()
            except (OSError, EOFError, TypeError, ValueError, RecursionError):
                if sent:
                    raise BotdError("outcome_unknown", "No confirmed reply.", body.get("command")) from None
                raise BotdError("unreachable", "Guest connection failed.") from None
