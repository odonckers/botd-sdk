"""Folds a thread's recorded events into its transcript, as botd's own reducer does."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

Row = dict[str, Any]

# Events that change the inbox or the decisions. This package leaves them to a fresh snapshot.
_SNAPSHOT_AGAIN = {"inbox_queued", "inbox_dropped", "decision_raised", "decision_answered", "decision_withdrawn"}


@dataclass(frozen=True)
class Streaming:
    """Text streaming on one channel of an item that is not recorded or closed yet."""

    turn: str
    item: str
    channel: str
    text: str


@dataclass(frozen=True)
class ThreadState:
    """A thread as a front end shows it: the server's transcript window, folded
    forward by each event, and the text still streaming.

    `stream["thread"]` is absent until the thread is created. It holds the
    latest turns: the first turn's `ordinal` says how many earlier ones the
    server left out. `elided` lists command and tool items whose output this
    state lacks; fetch one with an `item_output` request.
    """

    stream: Row
    streaming: tuple[Streaming, ...] = ()
    elided: tuple[str, ...] = field(default=())

    @property
    def thread(self) -> Row | None:
        return self.stream.get("thread")


def thread_from_snapshot(stream: Row) -> ThreadState:
    # A snapshot carries no output bodies.
    items = (stream.get("thread") or {}).get("items", [])
    elided = tuple(i["id"] for i in items if (i.get("outcome") or {}).get("result"))
    return ThreadState(stream=stream, elided=elided)


def apply_thread_record(state: ThreadState, record: Row) -> ThreadState | None:
    """Folds one recorded event in.

    Returns None when the event does not follow the state, or is an inbox or
    decision event, which this package leaves to a fresh snapshot: the caller
    then subscribes again.
    """
    stream = state.stream
    if record["version"] != stream["version"] + 1:
        return None
    event = record.get("event")
    stream = {**stream, "version": record["version"]}
    # An event this build of botd could not read still takes its version.
    if not event:
        return replace(state, stream=stream)
    if event["type"] == "thread_created":
        if not stream.get("thread"):
            spec = {k: v for k, v in event.items() if k != "type"}
            stream["thread"] = {
                "id": stream["id"],
                **spec,
                "archived": False,
                "created_at": record["recorded_at"],
                "last_activity_at": record["recorded_at"],
                "turns": [],
                "items": [],
                "requests": [],
            }
        return replace(state, stream=stream)
    if not stream.get("thread"):
        return replace(state, stream=stream)
    thread = _fold({**stream["thread"], "last_activity_at": record["recorded_at"]}, event)
    if thread is None:
        return None
    stream["thread"] = thread
    streaming, elided = state.streaming, state.elided
    kind = event["type"]
    if kind in ("item_recorded", "item_closed"):
        streaming = tuple(s for s in streaming if s.item != event["item"])
        if record.get("output_elided"):
            elided = (*elided, event["item"])
    if kind == "turn_settled":
        streaming = tuple(s for s in streaming if s.turn != event["turn"])
    return ThreadState(stream=stream, streaming=streaming, elided=elided)


def _fold(thread: Row, event: Row) -> Row | None:
    """Folds an event into a created thread, or None for one this package leaves to a fresh snapshot."""
    kind = event["type"]

    def turn(change) -> Row:
        return {**thread, "turns": [change(t) if t["id"] == event["turn"] else t for t in thread["turns"]]}

    if kind in _SNAPSHOT_AGAIN:
        return None
    if kind == "thread_renamed":
        return {**thread, "title": event["title"]}
    if kind == "thread_archived":
        return {**thread, "archived": True}
    if kind == "thread_unarchived":
        return {**thread, "archived": False}
    if kind == "permission_mode_set":
        return {**thread, "permission_mode": event["mode"]}
    if kind == "model_set":
        return {**thread, "model": event["model"]}
    if kind == "native_thread_bound":
        return {**thread, "native": {"profile": event["profile"], "native": event["native"]}}
    if kind == "turn_queued":
        # A turn that carries an inbox item also changes the inbox.
        if event.get("carries"):
            return None
        turns = thread["turns"]
        queued = {
            "id": event["turn"],
            "ordinal": (turns[-1]["ordinal"] if turns else 0) + 1,
            "prompt": event["item"],
            "state": {"phase": "queued"},
            "interrupt_requested": False,
            "ran": False,
            "prompt_dropped": False,
        }
        if event.get("hops"):
            queued["hops"] = event["hops"]
        prompt = {
            "id": event["item"],
            "turn": event["turn"],
            "content": {"user_message": event["message"]},
            "outcome": {"status": "completed"},
        }
        return {**thread, "turns": [*turns, queued], "items": [*thread["items"], prompt]}
    if kind == "turn_cancelled":
        found = next((t for t in thread["turns"] if t["id"] == event["turn"]), None)
        cancelled = turn(lambda t: {**t, "state": {"phase": "cancelled"}})
        if found:
            cancelled["items"] = [
                {**i, "outcome": {"status": "interrupted"}} if i["id"] == found["prompt"] else i
                for i in cancelled["items"]
            ]
        return cancelled
    if kind == "turn_starting":
        settings = {k: event[k] for k in ("profile", "model", "permission_mode")}
        return turn(lambda t: {**t, "state": {"phase": "starting"}, "settings": settings})
    if kind == "turn_primed":
        return turn(lambda t: {**t, "priming": event["priming"]})
    if kind == "turn_running":
        return turn(lambda t: {**t, "state": {"phase": "running"}, "ran": True})
    if kind == "prompt_dropped":
        return turn(lambda t: {**t, "prompt_dropped": True})
    if kind == "interrupt_requested":
        return turn(lambda t: {**t, "interrupt_requested": True})
    if kind == "item_recorded":
        item = {"id": event["item"], "turn": event["turn"], "content": {"harness": event["content"]}}
        if event.get("outcome"):
            item["outcome"] = event["outcome"]
        return {**thread, "items": [*thread["items"], item]}
    if kind == "item_closed":
        return {
            **thread,
            "items": [{**i, "outcome": event["outcome"]} if i["id"] == event["item"] else i for i in thread["items"]],
        }
    if kind == "request_opened":
        request = {"id": event["request"], "turn": event["turn"], "details": event["details"]}
        return {**thread, "requests": [*thread["requests"], request]}
    if kind == "request_resolved":
        return {
            **thread,
            "requests": [
                {**r, "resolution": event["resolution"]} if r["id"] == event["request"] else r
                for r in thread["requests"]
            ],
        }
    if kind == "usage_recorded":
        return turn(lambda t: {**t, "usage": event["usage"]})
    if kind == "turn_finishing":
        return turn(lambda t: {**t, "state": {"phase": "finishing", "outcome": event["outcome"]}})
    if kind == "turn_settled":

        def settle(t: Row) -> Row:
            if t["state"]["phase"] != "finishing":
                return t
            state = {"phase": "settled", "outcome": t["state"]["outcome"], "checkpoint": event["checkpoint"]}
            return {**t, "state": state}

        return turn(settle)
    # A kind added after this package takes its version and changes nothing, as the protocol says.
    return thread


def apply_delta(state: ThreadState, delta: Row) -> ThreadState:
    """Adds streamed text to the item it belongs to, unless that item is already recorded with its outcome."""
    if delta["thread"] != state.stream["id"]:
        return state
    items = (state.thread or {}).get("items", [])
    if any(i["id"] == delta["item"] and i.get("outcome") for i in items):
        return state
    streaming = list(state.streaming)
    for at, s in enumerate(streaming):
        if s.item == delta["item"] and s.channel == delta["channel"]:
            streaming[at] = replace(s, text=s.text + delta["text"])
            break
    else:
        streaming.append(Streaming(delta["turn"], delta["item"], delta["channel"], delta["text"]))
    return replace(state, streaming=tuple(streaming))
