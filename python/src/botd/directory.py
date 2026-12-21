"""Directory replies stay separate from the administrative shell."""

from dataclasses import dataclass, field
from typing import Any, Literal

from .contacts import _BOT, _ID
from .wire import BotdError


@dataclass(frozen=True)
class DirectoryContact:
    """One authorized session entry. A socket or bridge supplies no durable TLS identity."""

    bot: str
    address: str
    role: str
    standing_thread: str | None
    avatar: Literal["orbit", "blink", "bounce"] | None
    _session: object = field(repr=False)


def directory_request(server: str, address: str | None) -> dict[str, str] | None:
    if not _BOT.fullmatch(server):
        raise BotdError("malformed", "Invalid server name.")
    if address is None:
        return {"method": "list_contacts"}
    parts = address.split("@")
    if len(parts) != 2 or not all(_BOT.fullmatch(p) for p in parts):
        raise BotdError("malformed", "Expected bot@server.")
    if parts[1] != server:
        return None
    return {"method": "resolve_contact", "address": address}


def directory_rows(
    raw: dict[str, Any], server: str, role: str, address: str | None, session: object
) -> list[DirectoryContact]:
    invalid = BotdError("malformed", "Invalid contact directory response.")
    entries = raw.get("entries")
    if raw.get("kind") != "contacts" or not isinstance(entries, list) or (address is not None and len(entries) > 1):
        raise invalid
    ids, names = set(), set()
    rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise invalid
        bot, name = entry.get("id"), entry.get("name")
        thread, avatar = entry.get("standing_thread"), entry.get("avatar")
        if (
            not isinstance(bot, str)
            or not _ID.fullmatch(bot)
            or not isinstance(name, str)
            or not _BOT.fullmatch(name)
            or name in ("person", "botd")
            or name in names
            or bot in ids
            or (thread is not None and (not isinstance(thread, str) or not _ID.fullmatch(thread)))
            or (avatar is not None and not isinstance(avatar, str))
        ):
            raise invalid
        display = f"{name}@{server}"
        if address is not None and display != address:
            raise invalid
        ids.add(bot)
        names.add(name)
        rows.append(
            DirectoryContact(
                bot, display, role, thread, avatar if avatar in ("orbit", "blink", "bounce") else None, session
            )
        )
    return rows
