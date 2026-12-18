"""Folds shell changes into a shell snapshot, as botd's own reducer does."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

Row = dict[str, Any]


def _upsert(rows: list[Row], row: Row, key: str) -> list[Row]:
    """Replaces the row with `row`'s key, or inserts it in key order."""
    k = row[key]
    for at, existing in enumerate(rows):
        if existing[key] == k:
            return [*rows[:at], row, *rows[at + 1 :]]
        if existing[key] > k:
            return [*rows[:at], row, *rows[at:]]
    return [*rows, row]


def _field(shell: Row, name: str) -> list[Row]:
    return shell.get(name) or []


# One row per change kind: how it folds into the shell.
_FOLDS: dict[str, Callable[[Row, Row], Row]] = {
    "project_upserted": lambda s, c: {**s, "projects": _upsert(_field(s, "projects"), c["project"], "id")},
    "project_removed": lambda s, c: {**s, "projects": [p for p in _field(s, "projects") if p["id"] != c["project"]]},
    "thread_upserted": lambda s, c: {**s, "threads": _upsert(_field(s, "threads"), c["thread"], "id")},
    "bot_upserted": lambda s, c: {**s, "bots": _upsert(_field(s, "bots"), c["bot"], "id")},
    "bot_removed": lambda s, c: {**s, "bots": [b for b in _field(s, "bots") if b["id"] != c["bot"]]},
    "task_upserted": lambda s, c: {**s, "tasks": _upsert(_field(s, "tasks"), c["task"], "id")},
    "task_removed": lambda s, c: {**s, "tasks": [t for t in _field(s, "tasks") if t["id"] != c["task"]]},
    "decision_opened": lambda s, c: {
        **s,
        "decisions": [d for d in _field(s, "decisions") if d["request"] != c["decision"]["request"]] + [c["decision"]],
    },
    "decision_closed": lambda s, c: {
        **s,
        "decisions": [d for d in _field(s, "decisions") if d["request"] != c["request"]],
    },
    "agent_decision_opened": lambda s, c: {
        **s,
        "agent_decisions": [d for d in _field(s, "agent_decisions") if d["decision"] != c["decision"]["decision"]]
        + [c["decision"]],
    },
    "agent_decision_closed": lambda s, c: {
        **s,
        "agent_decisions": [d for d in _field(s, "agent_decisions") if d["decision"] != c["decision"]],
    },
}


def apply_shell_changes(shell: Row, changes: Iterable[Row]) -> Row:
    """Folds changes into a shell, returning a new one. A change of a kind this package does not know changes nothing."""
    for change in changes:
        fold = _FOLDS.get(change.get("kind", ""))
        if fold:
            shell = fold(shell, change)
    return shell
