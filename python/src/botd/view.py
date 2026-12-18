"""A live view of a subscription."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import AsyncIterator, Callable
from typing import Generic, Literal, TypeVar

T = TypeVar("T")
A = TypeVar("A")

Sync = Literal["syncing", "live", "stale", "failed"]
"""How current a view is.

- `syncing`: waiting for a snapshot or a resume. `value` is the last one known, if any.
- `live`: following the server.
- `stale`: the connection dropped. `value` is what was last known.
- `failed`: the server refused the subscription. `error` says why.
"""

_UNSET = object()


def guard(listener: Callable[[A], None], arg: A) -> None:
    """Runs a caller's listener so a raise is reported without leaving the client half-updated."""
    try:
        listener(arg)
    except Exception as error:  # noqa: BLE001 - a listener's error is the caller's to see, not ours to stop on
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            traceback.print_exc()
        else:
            loop.call_exception_handler({"message": "A botd listener raised", "exception": error})


class View(Generic[T]):
    """The snapshot folded with every later event, in order. It stays readable while the
    connection is down and says so in `sync`."""

    def __init__(self, on_close: Callable[[], None]) -> None:
        self._value: T | None = None
        self._sync: Sync = "syncing"
        self._error: str | None = None
        self._sequence: int | None = None
        self._listeners: list[Callable[[View[T]], None]] = []
        self._closed = False
        self._on_close = on_close

    @property
    def value(self) -> T | None:
        """None until the first snapshot arrives, and after the server's log changed under it."""
        return self._value

    @property
    def sync(self) -> Sync:
        return self._sync

    @property
    def error(self) -> str | None:
        """Why the server refused the subscription, when `sync` is `failed`."""
        return self._error

    @property
    def sequence(self) -> int | None:
        """The last log sequence folded in. None before any, and for a snapshot of an empty log."""
        return self._sequence

    @property
    def closed(self) -> bool:
        return self._closed

    def on_change(self, listener: Callable[[View[T]], None]) -> Callable[[], None]:
        """Calls `listener` on every change. Returns a function that stops it."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    async def until(self, ready: Callable[[T], bool], *, live: bool = False) -> T:
        """Returns the value once `ready(value)` holds, checking now and on every change.
        With `live`, also waits for the view to be live. Raises if the view closes or fails first."""
        changed = asyncio.Event()
        stop = self.on_change(lambda _: changed.set())
        try:
            while True:
                value = self._value
                if value is not None and (not live or self._sync == "live") and ready(value):
                    return value
                if self._closed:
                    raise RuntimeError("The view closed.")
                if self._sync == "failed":
                    raise RuntimeError(f"The subscription failed: {self._error}")
                changed.clear()
                await changed.wait()
        finally:
            stop()

    async def reached(self, sequence: int | None) -> T:
        """Returns the value once the view is live and has folded `sequence`, such as an accepted command's `through`."""
        return await self.until(lambda _: sequence is None or (self._sequence or 0) >= sequence, live=True)

    async def __aiter__(self) -> AsyncIterator[View[T]]:
        """Yields the view now and on every change, until it closes. A slow reader skips to the latest value."""
        changed = asyncio.Event()
        changed.set()
        stop = self.on_change(lambda _: changed.set())
        try:
            while not self._closed:
                await changed.wait()
                changed.clear()
                if not self._closed:
                    yield self
        finally:
            stop()

    def close(self) -> None:
        """Ends the subscription."""
        if self._closed:
            return
        self._closed = True
        self._on_close()
        self._emit()
        self._listeners.clear()

    def _set(self, *, value=_UNSET, sync: Sync | None = None, error: str | None = None, sequence=_UNSET) -> None:
        if value is not _UNSET:
            self._value = value  # type: ignore[assignment]
        if sync:
            self._sync = sync
            if sync != "failed":
                self._error = None
        if error is not None:
            self._error = error
        if sequence is not _UNSET:
            self._sequence = sequence  # type: ignore[assignment]
        self._emit()

    def _emit(self) -> None:
        for listener in list(self._listeners):
            guard(listener, self)
