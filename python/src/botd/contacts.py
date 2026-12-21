"""Project an authorized shell into contacts without retaining credentials."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Literal

from .types import ShellSnapshot
from .view import Sync

_ID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
_BOT = re.compile(r"[a-z0-9-]{1,64}")
_PIN = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class ContactKey:
    """Portable reference. Use only a certificate pin verified on this connection."""

    fingerprint: str
    bot: str


@dataclass(frozen=True)
class Contact:
    """One shell reading. Inventory only. The hello role grants no per-bot permission."""

    key: ContactKey | None
    bot: str
    address: str
    sync: Sync
    standing_thread: str | None
    role: str
    directory_policy: Literal["unknown"] = "unknown"


def list_contacts(fingerprint: str, server: str, shell: ShellSnapshot | None, sync: Sync, role: str) -> list[Contact]:
    """Supply the TLS fingerprint verified by the paired connection on every route."""
    if not _PIN.fullmatch(fingerprint):
        return []
    return [replace(row, key=ContactKey(fingerprint, row.bot)) for row in session_contacts(server, shell, sync, role)]


def session_contacts(server: str, shell: ShellSnapshot | None, sync: Sync, role: str) -> list[Contact]:
    """Transient inventory for a single authorized session. No durable key."""
    if shell is None or sync != "live" or role not in ("operator", "observer") or not _BOT.fullmatch(server):
        return []
    ids, names = set(), set()
    rows = []
    owners = {
        t["id"]: t.get("bot")
        for t in shell["threads"]
        if t["archived"] is False and t.get("parent") is None and t.get("task") is None
    }
    for bot in shell.get("bots", []):
        if (
            bot["id"] in ids
            or bot["name"] in names
            or not _ID.fullmatch(bot["id"])
            or not _BOT.fullmatch(bot["name"])
            or bot["name"] in ("person", "botd")
        ):
            return []
        ids.add(bot["id"])
        names.add(bot["name"])
        thread = bot.get("standing_thread")
        if not thread or not _ID.fullmatch(thread) or owners.get(thread) != bot["id"]:
            thread = None
        rows.append(
            Contact(
                None,
                bot["id"],
                f"{bot['name']}@{server}",
                sync,
                thread,
                role,
            )
        )
    return rows


def resolve_contact(saved: ContactKey, rows: Iterable[Contact]) -> Contact | None:
    """Look up a saved reference in the current live inventory."""
    return next((r for r in rows if r.sync == "live" and r.key is not None and r.key == saved), None)
