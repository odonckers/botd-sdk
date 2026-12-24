"""A connection to a botd server that stays up, keeps live views, and sends commands once."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Self

from .directory import DirectoryContact, directory_request, directory_rows
from .ids import command_id
from .routes import Link, Route, bridge_error, default_socket_path, dial, pick_host, read_hosts
from .settings import BotSettingEdit, BotSettings, snapshot
from .shell import apply_shell_changes
from .thread import ThreadState, apply_delta, apply_thread_record, thread_from_snapshot
from .view import View, guard
from .wire import PROTOCOL, BotdError, FrameReader, encode_frame

# What each request method is answered with.
ANSWERS = {
    "subscribe": "subscribed",
    "unsubscribe": "unsubscribed",
    "describe_server": "server",
    "thread_command": "outcome",
    "project_command": "outcome",
    "bot_command": "outcome",
    "submit_task": "task_submitted",
    "read_task": "task",
    "capture": "capture_stored",
    "item_output": "item_output",
    "curate_memory": "memory",
    "query_activity": "activity",
    "prune_activity": "pruned",
    "configure": "configured",
    "agent_command": "command_result",
    "report_presence": "presence_reported",
    "register_notifier": "notifier_registered",
    "unregister_notifier": "notifier_unregistered",
    "create_pairing_code": "pairing_code",
    "list_devices": "devices",
    "revoke_device": "device_revoked",
    "revoke_peer_link": "peer_link_revoked",
    "review_peer_restage": "peer_send_review",
    "restage_peer_task": "peer_restage_attempted",
    "review_peer_send": "peer_send_review",
    "send_peer_task": "peer_sent",
    "read_peer_decision": "peer_decision_status",
    "review_peer_task": "peer_task_review",
    "decide_peer_task": "peer_task_decision",
    "read_bot_settings": "bot_settings",
    "preview_bot_model": "bot_model_impact",
    "save_bot_settings": "bot_settings_saved",
    "list_contacts": "contacts",
    "resolve_contact": "contacts",
    "subscribe_management": "subscribed",
    "inspect_turn": "turn_observation",
    "run_proposal": "proposal",
    "release_proposal": "proposal",
    "read_proposal_answer": "proposal_answer",
    "grant_proposal": "proposal",
    "read_proposal": "proposal",
    "revoke_proposal": "proposal",
    "propose_task": "proposal_received",
    "create_guest_code": "pairing_code",
}

HELLO_SECONDS = 30.0
"""How long the server has to answer the hello."""
STARTUP_SECONDS = 15.0
"""How long an auto-started server has to open its socket."""
MAX_BACKOFF_SECONDS = 5.0
"""The longest pause between reconnect attempts."""
CREDIT = 256
"""Delta credit granted per thread subscription, topped up at half."""
RETRY_FOR_SECONDS = 30.0
"""How long `command` keeps trying a command whose outcome is unknown."""

_RETRYABLE = {"outcome_unknown", "not_connected", "unavailable"}


@dataclass(frozen=True)
class Status:
    """The connection's state: `connecting`, `connected` (with the server's hello and the
    route it came by) or `disconnected` (with the reason)."""

    state: str
    hello: dict[str, Any] | None = None
    route: str | None = None
    reason: str | None = None


@dataclass
class _Mirror:
    """How a kind of subscription reads its frames."""

    target: dict[str, Any]
    resumes: bool
    snapshot: Callable[[dict], Any]
    event: Callable[[Any, dict], Any]
    delta: Callable[[Any, dict], Any] | None = None


_SHELL = _Mirror(
    target={"kind": "shell"},
    resumes=False,
    snapshot=lambda body: {k: v for k, v in body.items() if k != "kind"} if body.get("kind") == "shell" else None,
    event=lambda value, body: apply_shell_changes(value, body["changes"]) if body.get("kind") == "shell" else None,
)


def _thread_mirror(thread: str) -> _Mirror:
    return _Mirror(
        target={"kind": "thread", "thread": thread},
        resumes=True,
        snapshot=lambda body: thread_from_snapshot(body["stream"]) if body.get("kind") == "thread" else None,
        event=lambda value, body: apply_thread_record(value, body) if body.get("kind") == "thread" else None,
        delta=apply_delta,
    )


@dataclass(eq=False)
class _Sub:
    """One subscription the client keeps across connections."""

    view: View[Any]
    mirror: _Mirror
    wire: int | None = None
    spent: int = 0


@dataclass(eq=False)
class _Live:
    """One open link that has said hello."""

    link: Link
    hello: dict[str, Any]
    since: float
    last_sent: float
    last_heard: float
    reader: FrameReader
    route: int
    early: list[dict] = field(default_factory=list)
    tasks: list[asyncio.Task[None]] = field(default_factory=list)


async def connect(
    *,
    host: str | None = None,
    routes: list[Route] | None = None,
    config: str | None = None,
    name: str = "botd-client-python",
    autostart: list[str] | None = None,
) -> Client:
    """Connects to a botd server, and keeps the connection up from then on.

    `host` names a `[hosts.<name>]` table in config.toml (default: the host marked `default`,
    else `local`). `routes` replaces it with routes of your own. `autostart` is the command
    that starts a server when a socket route finds none, such as `["botd"]`. It is off by
    default: without it this package starts nothing. Raises `unreachable` when no route answers.
    """
    if routes is None:
        routes = pick_host(read_hosts(config), host).routes
    if not routes:
        raise BotdError("unreachable", "No routes to try.")
    client = Client(routes, name, autostart)
    client._attach(await client._open())
    return client


class Client:
    """A connection to a botd server. It reconnects with capped, jittered backoff when the
    link drops or goes silent, and resubscribes every open view. It runs no process of its
    own: a bridge route runs the command you wrote, and a server is started only when you
    pass `autostart`. Use `connect()` to make one."""

    def __init__(self, routes: list[Route], name: str, autostart: list[str] | None) -> None:
        self._routes = copy.deepcopy(routes)
        self._name = name
        self._autostart = autostart
        self._live: _Live | None = None
        self._status = Status("connecting")
        self._scope: tuple[int, str, str, str, str] | None = None
        self._generation = 0
        self._hello: dict[str, Any] | None = None
        self._next_call = 1
        self._next_wire = 1
        self._failures = 0
        self._retry: asyncio.Task[None] | None = None
        self._closed = False
        self._pending: dict[int, tuple[str, Any]] = {}
        self._subs: list[_Sub] = []
        self._status_listeners: list[Callable[[Status], None]] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        live = self._live
        self.close()
        if live and live.link.process:
            # A descendant of the bridge may still hold a pipe open.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(live.link.process.wait(), 1)

    @property
    def status(self) -> Status:
        return self._status

    @property
    def hello(self) -> dict[str, Any] | None:
        """The server's hello on the current connection, or the last one."""
        return self._hello

    def on_status(self, listener: Callable[[Status], None]) -> Callable[[], None]:
        """Calls `listener` on every change of status. Returns a function that stops it."""
        self._status_listeners.append(listener)
        return lambda: self._status_listeners.remove(listener) if listener in self._status_listeners else None

    def shell(self) -> View[dict[str, Any]]:
        """Follows the shell: projects, thread summaries, bots, tasks and the decision queue."""
        return self._subscribe(_SHELL)

    def thread(self, thread: str) -> View[ThreadState]:
        """Follows one thread: its latest turns, then every event, with streaming text."""
        return self._subscribe(_thread_mirror(thread))

    async def _settings_request(self, body: dict, form: BotSettings | None = None) -> dict:
        live = self._live
        if live is None:
            raise BotdError("not_connected", "No active daemon.")
        if live.hello["role"] != "operator":
            raise BotdError("forbidden", "Operator required.")
        if form is not None and form._session is not self._directory_session:
            raise BotdError("config_conflict", "Read the settings again.")
        try:
            # The settings projection checks its own response kind and reports
            # a missing save acknowledgment as malformed.
            answer = await self._call(body)
        except BotdError as error:
            known = (
                "unknown_method",
                "config_conflict",
                "invalid_config",
                "forbidden",
                "unavailable",
                "malformed",
                "unauthenticated",
                "not_found",
                "too_large",
            )
            code = error.code if error.code in known else "unavailable"
            raise BotdError(code, "Could not confirm bot settings.") from None
        if self._live is not live:
            raise BotdError("unavailable", "Connection changed.")
        return answer

    async def read_bot_settings(self, bot: str) -> BotSettings:
        """Read an operator form. An older daemon raises unknown_method."""
        answer = await self._settings_request({"method": "read_bot_settings", "bot": bot})
        return snapshot(answer, bot, self._directory_session)

    async def save_bot_settings(self, form: BotSettings, edit: BotSettingEdit | list[BotSettingEdit]) -> None:
        """Persist one change or a supported atomic pair. Read again after every attempt, without automatic retry."""
        edits = edit if isinstance(edit, list) else [edit]
        if len(edits) != 1 and not (len(edits) == 2 and form.atomic_description_avatar):
            raise BotdError("invalid_config", "Unsupported bot settings combination.")
        if not all(isinstance(item, BotSettingEdit) for item in edits):
            raise BotdError("invalid_config", "Invalid bot setting.")
        operations = [item._operation(form) for item in edits]
        if len({item["op"].split("_", 1)[1] for item in operations}) != len(edits):
            raise BotdError("invalid_config", "Duplicate field.")
        answer = await self._settings_request(
            {
                "method": "save_bot_settings",
                "bot": form.bot,
                "expected_revision": form._revision,
                "edits": operations,
            },
            form,
        )
        if answer.get("kind") != "bot_settings_saved":
            raise BotdError("malformed", "Invalid bot settings response.")

    async def contact_directory(self, address: str | None = None) -> list[DirectoryContact] | None:
        """Public list or one exact address. None means unsupported, an empty list means no match."""
        live = self._live
        if live is None:
            raise BotdError("not_connected", "No active daemon.")
        server, role = live.hello["server"], live.hello["role"]
        if role not in ("operator", "observer"):
            raise BotdError("forbidden", "This role cannot read contacts.")
        request = directory_request(server, address)
        if request is None:
            return []
        try:
            answer = await self.request(request)
        except BotdError as error:
            if error.code == "unknown_method" and self._live is live:
                return None
            raise
        if self._live is not live:
            raise BotdError("unavailable", "Connection changed.")
        return directory_rows(answer, server, role, address, self._directory_session)

    async def _current_contact(self, contact: DirectoryContact) -> str:
        unavailable = BotdError("unavailable", "Refresh the contact before continuing.")
        if self._live is None or self._directory_session is not contact._session or not contact.standing_thread:
            raise unavailable
        rows = await self.contact_directory(contact.address)
        if (
            not rows
            or rows[0]._session is not contact._session
            or rows[0].bot != contact.bot
            or rows[0].role != contact.role
            or rows[0].standing_thread != contact.standing_thread
        ):
            raise unavailable
        return contact.standing_thread

    async def contact_thread(self, contact: DirectoryContact) -> str:
        """Recheck an operator's selection before sending on this connection."""
        if contact.role != "operator":
            raise BotdError("forbidden", "An observer cannot send.")
        return await self._current_contact(contact)

    async def subscribe_contact(self, contact: DirectoryContact) -> View[ThreadState]:
        """Recheck the selection and subscribe. Wait for the view to become live."""
        return self.thread(await self._current_contact(contact))

    async def request(self, body: dict[str, Any]) -> dict[str, Any]:
        """Sends a request and returns its answer.

        A refusal raises `BotdError` with the protocol's code. A request sent while disconnected
        raises `not_connected`, and one whose connection dropped before the answer `outcome_unknown`.
        """
        method = body.get("method")
        if method in ("subscribe", "subscribe_management", "unsubscribe"):
            raise ValueError("Views manage subscriptions: use client.shell() or client.thread().")
        answer = await self._call(body)
        if method in ("review_peer_worker", "confirm_peer_worker"):
            action = body.get("action")
            review = method == "review_peer_worker"
            matched = (
                answer.get("kind") == "peer_worker_review" and answer.get("action") == action and answer.get("review")
                if review
                else answer.get("kind")
                == {"present": "peer_worker_presented", "receive": "peer_worker_result"}.get(action)
            )
            if review or action == "receive":
                text = answer.get("summary" if review else "text")
                allowed = "\n" if review else "\n\t"
                if (
                    not isinstance(text, str)
                    or not text.strip()
                    or any(
                        c not in allowed and (ord(c) < 32 or 127 <= ord(c) < 160 or 0xD800 <= ord(c) <= 0xDFFF)
                        for c in text
                    )
                ):
                    raise BotdError("unexpected", "Invalid peer worker text.")
                if not review and (
                    len(text.encode()) > 16384
                    or not answer.get("start")
                    or not answer.get("release")
                    or answer["start"] == answer["release"]
                ):
                    raise BotdError("unexpected", "Invalid peer worker result.")
            if (
                action not in ("present", "receive")
                or not matched
                or any(not body.get(k) or body[k] != answer.get(k) for k in ("parent", "command", "task"))
            ):
                raise BotdError("unexpected", "Peer worker reply does not match the request.")
            return answer
        expected = ANSWERS.get(method, None)
        if expected and answer.get("kind") != expected:
            raise BotdError("unexpected", f"botd answered {method} with {answer.get('kind')}, not {expected}.")
        return answer

    async def command(
        self, body: dict[str, Any], *, id: str | None = None, retry_for: float = RETRY_FOR_SECONDS
    ) -> dict[str, Any]:
        """Sends a command under a new version 7 command id, or under `id`.

        When the connection drops before the answer, or the server answers `unavailable`,
        it retries with the same id while the original route, server, role and log still match.
        A change or expired deadline returns `outcome_unknown` with the original `command_id`.
        """
        if body.get("method") in ("review_peer_worker", "confirm_peer_worker"):
            raise ValueError("Use a single request for peer worker operations.")
        cid = id or command_id()
        until = time.monotonic() + retry_for
        request = {**body, "command_id": cid}

        def unknown() -> BotdError:
            return BotdError(
                "outcome_unknown",
                f"botd did not answer command {cid}. Check its outcome on the original server before retrying with that id.",
                cid,
            )

        # Another log has no record of the id, so a retry there could run the command twice.
        generation = self._generation
        attempt = 0
        while True:
            try:
                if self._generation != generation:
                    raise unknown()
                left = until - time.monotonic()
                try:
                    if left <= 0:
                        raise unknown()
                    async with asyncio.timeout(left):
                        return await self.request(request)
                except TimeoutError:
                    raise unknown() from None
            except BotdError as error:
                if error.code not in _RETRYABLE or error.command_id == cid:
                    raise
                left = until - time.monotonic()
                if left <= 0 or self._closed:
                    raise unknown() from None
                base = min(0.1 * 2 ** min(attempt, 5), MAX_BACKOFF_SECONDS)
                await asyncio.sleep(min(left, base / 2 + random.random() * base / 2))
                await self._connected(until - time.monotonic())
                attempt += 1

    def close(self) -> None:
        """Closes the connection and every view."""
        if self._closed:
            return
        self._closed = True
        if self._retry:
            self._retry.cancel()
        for sub in list(self._subs):
            sub.view.close()
        self._drop("The client closed.")

    # ---- Views ----------------------------------------------------------------

    def _subscribe(self, mirror: _Mirror) -> View[Any]:
        sub: _Sub

        def on_close() -> None:
            if sub in self._subs:
                self._subs.remove(sub)
            if sub.wire is not None:
                self._unsubscribe(sub.wire)

        sub = _Sub(View(on_close), mirror)
        if self._closed:
            sub.view._set(sync="failed", error="The client is closed.")
            return sub.view
        self._subs.append(sub)
        if self._live:
            self._send_subscribe(sub)
        else:
            sub.view._set(sync="stale")
        return sub.view

    def _send_subscribe(self, sub: _Sub) -> None:
        """Subscribes under a new wire id, resuming from the view's cursor where its kind allows."""
        wire = self._next_wire
        self._next_wire += 1
        sub.wire = wire
        sub.spent = 0
        sub.view._set(sync="syncing")
        body: dict[str, Any] = {"method": "subscribe", "subscription": wire, "target": sub.mirror.target}
        if sub.mirror.resumes and sub.view.value is not None and sub.view.sequence is not None:
            body["after"] = sub.view.sequence
        call = self._next_call
        self._next_call += 1
        self._pending[call] = ("subscribe", (sub, wire))
        self._send({"type": "request", "id": call, "body": body})
        if sub.mirror.delta:
            self._send({"type": "credit", "subscription": wire, "frames": CREDIT})

    def _unsubscribe(self, wire: int) -> None:
        if not self._live:
            return
        call = self._next_call
        self._next_call += 1
        self._pending[call] = ("ignore", None)
        self._send({"type": "request", "id": call, "body": {"method": "unsubscribe", "subscription": wire}})

    def _restart(self, sub: _Sub) -> None:
        """Drops a view's cursor and takes it again from a snapshot. Its last value stays readable meanwhile."""
        if sub.wire is not None:
            self._unsubscribe(sub.wire)
        sub.view._set(sequence=None)
        self._send_subscribe(sub)

    def _sub_of(self, wire: int) -> _Sub | None:
        return next((s for s in self._subs if s.wire == wire), None)

    # ---- The connection -------------------------------------------------------

    async def _open(self) -> _Live:
        """Tries each route in order, and says hello on the first that answers."""
        reasons = []
        for index, route in enumerate(self._routes):
            try:
                return await self._hello_on(await self._dial(route), index)
            except BotdError as error:
                if error.code not in ("unreachable", "closed"):
                    raise
                reasons.append(error.message)
        raise BotdError("unreachable", "Could not reach botd. " + " ".join(reasons))

    async def _dial(self, route: Route) -> Link:
        try:
            return await dial(route)
        except BotdError:
            if route.get("kind") != "socket" or not self._autostart:
                raise
        command = self._autostart
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd="/",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as e:
            raise BotdError("unreachable", f"Cannot run `{' '.join(command)}`: {e}") from None
        del process
        until = time.monotonic() + STARTUP_SECONDS
        while True:
            await asyncio.sleep(0.05)
            try:
                return await dial(route)
            except BotdError:
                if time.monotonic() > until:
                    path = route.get("path") or default_socket_path()
                    raise BotdError(
                        "unreachable", f"Started `{' '.join(command)}`, but nothing answered at {path}."
                    ) from None

    async def _hello_on(self, link: Link, index: int) -> _Live:
        try:
            link.writer.write(encode_frame({"type": "hello", "protocol": PROTOCOL, "client": self._name}))
            await link.writer.drain()
            reader = FrameReader()
            frames: list[dict] = []
            async with asyncio.timeout(HELLO_SECONDS):
                while not frames:
                    chunk = await link.reader.read(65536)
                    if not chunk:
                        why = await bridge_error(link) if link.process else ""
                        if why:
                            raise BotdError("closed", f"The bridge `{link.describe}` stopped: {why}")
                        raise BotdError("closed", f"{link.describe}: botd closed the connection before its hello.")
                    frames = reader.push(chunk)
        except TimeoutError:
            link.close()
            raise BotdError("unreachable", f"{link.describe}: botd did not answer the hello.") from None
        except (OSError, BotdError) as error:
            link.close()
            if isinstance(error, BotdError):
                raise
            why = await bridge_error(link) if link.process else str(error)
            raise BotdError("closed", f"{link.describe}: {why}") from None
        first = frames.pop(0)
        if first.get("type") == "error":
            link.close()
            raise BotdError(first["code"], first["message"])
        if first.get("type") != "hello":
            link.close()
            raise BotdError("malformed", f"botd answered the hello with {first.get('type')}.")
        now = time.monotonic()
        return _Live(link, first, now, now, now, reader, index, early=frames)

    def _attach(self, live: _Live) -> None:
        hello = live.hello
        self._directory_session = object()
        self._live = live
        scope = (live.route, live.link.describe, hello["server"], hello["log_id"], hello["role"])
        changed = self._scope != scope or hello["role"] not in ("operator", "observer", "agent")
        if changed:
            self._generation += 1
        self._scope = scope
        for sub in list(self._subs):
            ahead = (sub.view.sequence or 0) > (hello.get("high_water") or 0)
            if changed or ahead:
                sub.view._set(value=None, sequence=None)
        self._hello = hello
        live.tasks.append(asyncio.ensure_future(self._read(live)))
        live.tasks.append(asyncio.ensure_future(self._beat(live)))
        self._set_status(Status("connected", hello=hello, route=live.link.describe))
        for sub in list(self._subs):
            self._send_subscribe(sub)
        early, live.early = live.early, []
        for frame in early:
            self._receive(frame)

    async def _read(self, live: _Live) -> None:
        reason = "botd closed the connection."
        try:
            while True:
                chunk = await live.link.reader.read(65536)
                if not chunk:
                    if live.link.process:
                        reason = f"The bridge `{live.link.describe}` stopped: {await bridge_error(live.link)}"
                    break
                live.last_heard = time.monotonic()
                for frame in live.reader.push(chunk):
                    self._receive(frame)
                    if self._live is not live:
                        return
        except asyncio.CancelledError:
            return
        except (OSError, BotdError, ValueError) as error:
            reason = str(error)
        self._lost(live, reason)

    async def _beat(self, live: _Live) -> None:
        beat = max(live.hello["heartbeat_ms"], 1) / 1000
        with contextlib.suppress(asyncio.CancelledError):
            while self._live is live:
                await asyncio.sleep(max(beat / 4, 0.01))
                now = time.monotonic()
                if now - live.last_heard > 3 * beat:
                    return self._lost(live, "botd went silent.")
                if now - live.last_sent >= beat:
                    self._send({"type": "heartbeat"})

    def _lost(self, live: _Live | None, reason: str) -> None:
        if live is None or self._live is not live:
            return
        self._drop(reason)
        if self._closed:
            return
        # Only a connection that held counts as a success, so a server that drops every
        # connection at once still gets backed off.
        if time.monotonic() - live.since >= live.hello["heartbeat_ms"] / 1000:
            self._failures = 0
        self._schedule()

    def _drop(self, reason: str) -> None:
        live, self._live = self._live, None
        if live:
            current = asyncio.current_task()
            for task in live.tasks:
                if task is not current:
                    task.cancel()
            live.link.close()
        pending, self._pending = self._pending, {}
        for kind, waiter in pending.values():
            if kind == "request" and not waiter.done():
                waiter.set_exception(
                    BotdError("outcome_unknown", f"The connection dropped before botd answered: {reason}")
                )
        for sub in self._subs:
            sub.wire = None
            sub.view._set(sync="stale")
        self._set_status(Status("disconnected", reason=reason))

    def _schedule(self) -> None:
        self._failures += 1
        base = min(0.1 * 2 ** min(self._failures, 6), MAX_BACKOFF_SECONDS)
        pause = base / 2 + random.random() * base / 2

        async def again() -> None:
            await asyncio.sleep(pause)
            if self._closed:
                return
            self._set_status(Status("connecting"))
            try:
                live = await self._open()
            except BotdError as error:
                if self._closed:
                    return
                if error.code in ("forbidden", "unauthenticated"):
                    self._generation += 1
                    for sub in list(self._subs):
                        sub.view._set(value=None, sequence=None)
                self._set_status(Status("disconnected", reason=error.message))
                self._schedule()
                return
            if self._closed:
                live.link.close()
                return
            self._attach(live)

        self._retry = asyncio.ensure_future(again())

    async def _connected(self, seconds: float) -> None:
        """Returns once connected, or after `seconds`."""
        if self._live:
            return
        event = asyncio.Event()
        stop = self.on_status(lambda s: event.set() if s.state == "connected" else None)
        try:
            await asyncio.wait_for(event.wait(), max(seconds, 0))
        except TimeoutError:
            pass
        finally:
            stop()

    def _set_status(self, status: Status) -> None:
        self._status = status
        for listener in list(self._status_listeners):
            guard(listener, status)

    def _send(self, frame: dict[str, Any]) -> None:
        live = self._live
        if not live or live.link.writer.is_closing():
            return
        live.last_sent = time.monotonic()
        live.link.writer.write(encode_frame(frame))

    async def _call(self, body: dict[str, Any]) -> dict[str, Any]:
        if self._closed:
            raise BotdError("not_connected", "The client is closed.")
        if not self._live:
            raise BotdError("not_connected", "Not connected to botd, so nothing was sent.")
        call = self._next_call
        self._next_call += 1
        waiter: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[call] = ("request", waiter)
        self._send({"type": "request", "id": call, "body": body})
        try:
            return await waiter
        finally:
            self._pending.pop(call, None)

    # ---- Frames from the server -----------------------------------------------

    def _current(self, pending: tuple[str, Any] | None) -> _Sub | None:
        """The view a subscribe answer is for, if it still uses that wire id."""
        if pending and pending[0] == "subscribe":
            sub, wire = pending[1]
            if sub.wire == wire:
                return sub
        return None

    def _receive(self, frame: dict[str, Any]) -> None:
        kind = frame.get("type")
        if kind == "response":
            pending = self._pending.pop(frame["id"], None)
            body = frame["body"]
            if pending and pending[0] == "request" and not pending[1].done():
                pending[1].set_result(body)
            sub = self._current(pending)
            # A resumed subscription gets no snapshot: it is live as it stands.
            if sub and body.get("kind") == "subscribed" and body.get("resumed"):
                sub.view._set(sync="live")
        elif kind == "error":
            if frame.get("id") is None:
                return self._lost(self._live, frame["message"])
            pending = self._pending.pop(frame["id"], None)
            if pending and pending[0] == "request" and not pending[1].done():
                pending[1].set_exception(BotdError(frame["code"], frame["message"]))
            sub = self._current(pending)
            if sub:
                sub.wire = None
                sub.view._set(value=None, sequence=None, sync="failed", error=frame["message"])
        elif kind == "snapshot":
            sub = self._sub_of(frame["subscription"])
            if not sub:
                return
            value = sub.mirror.snapshot(frame["body"])
            if value is None:
                return self._restart(sub)
            sub.view._set(value=value, sequence=frame.get("sequence"), sync="live")
        elif kind == "event":
            sub = self._sub_of(frame["subscription"])
            if not sub:
                return
            current = sub.view.value
            follows = current is not None and sub.view.sequence == frame.get("previous")
            value = sub.mirror.event(current, frame["body"]) if follows else None
            if value is None:
                return self._restart(sub)
            sub.view._set(value=value, sequence=frame["sequence"])
        elif kind == "delta":
            sub = self._sub_of(frame["subscription"])
            if not sub or not sub.mirror.delta:
                return
            if sub.view.value is not None:
                sub.view._set(value=sub.mirror.delta(sub.view.value, frame["delta"]))
            sub.spent += 1
            if sub.spent >= CREDIT // 2:
                self._send({"type": "credit", "subscription": frame["subscription"], "frames": sub.spent})
                sub.spent = 0
        elif kind == "resync":
            # The server already ended it: subscribe afresh, from a snapshot.
            sub = self._sub_of(frame["subscription"])
            if sub:
                sub.wire = None
                sub.view._set(sequence=None)
                self._send_subscribe(sub)
        # Heartbeats, and frame types a newer server added, need nothing.
