import type { Delta, DeltaChannel, Item, Thread, ThreadRecord, ThreadStream, Turn } from "./types.ts";

export type ThreadEvent = NonNullable<ThreadRecord["event"]>;

/** Text streaming on one channel of an item that is not recorded or closed yet. */
export type Streaming = { turn: string; item: string; channel: DeltaChannel; text: string };

/**
 * A thread as a front end shows it: the server's transcript window, folded
 * forward by each event, and the text still streaming.
 */
export type ThreadState = {
  /** The thread's stream. `stream.thread` is absent until the thread is created. It holds the latest turns: the first turn's `ordinal` says how many earlier ones the server left out. */
  stream: ThreadStream;
  /** Text streaming for items, in the order it began. Best effort, and dropped once the item is recorded or closed or its turn settles. */
  streaming: Streaming[];
  /** Command and tool items whose output this state lacks. Fetch one with an `item_output` request. */
  elided: string[];
};

export function threadFromSnapshot(stream: ThreadStream): ThreadState {
  // A snapshot carries no output bodies.
  const elided = (stream.thread?.items ?? []).filter((i) => i.outcome?.result).map((i) => i.id);
  return { stream, streaming: [], elided };
}

/**
 * Folds one recorded event in. Returns `undefined` when the event does not
 * follow the state, or is an inbox or decision event, which this package
 * leaves to a fresh snapshot: the caller then subscribes again.
 */
export function applyThreadRecord(state: ThreadState, record: ThreadRecord): ThreadState | undefined {
  const { stream } = state;
  if (record.version !== stream.version + 1) return undefined;
  const event = record.event;
  // An event this build of botd could not read still takes its version.
  if (!event) return { ...state, stream: { ...stream, version: record.version } };
  let next: ThreadState = { ...state, stream: { ...stream, version: record.version } };
  if (event.type === "thread_created") {
    if (stream.thread) return next;
    const { type: _type, ...spec } = event;
    next.stream.thread = {
      id: stream.id,
      ...spec,
      archived: false,
      created_at: record.recorded_at,
      last_activity_at: record.recorded_at,
      turns: [],
      items: [],
      requests: [],
    };
    return next;
  }
  if (!stream.thread) return next;
  const thread = foldThread({ ...stream.thread, last_activity_at: record.recorded_at }, event);
  if (!thread) return undefined;
  next.stream.thread = thread;
  if (record.output_elided && (event.type === "item_recorded" || event.type === "item_closed")) {
    next.elided = [...next.elided, event.item];
  }
  if (event.type === "item_recorded" || event.type === "item_closed") {
    next.streaming = next.streaming.filter((s) => s.item !== event.item);
  }
  if (event.type === "turn_settled") next.streaming = next.streaming.filter((s) => s.turn !== event.turn);
  return next;
}

/** Folds an event into a created thread, or `undefined` for one this package leaves to a fresh snapshot. */
function foldThread(thread: Thread, event: ThreadEvent): Thread | undefined {
  const turn = (id: string, change: (turn: Turn) => Turn): Thread => ({
    ...thread,
    turns: thread.turns.map((t) => (t.id === id ? change(t) : t)),
  });
  const item = (t: Thread, id: string, change: (item: Item) => Item): Thread => ({
    ...t,
    items: t.items.map((i) => (i.id === id ? change(i) : i)),
  });
  switch (event.type) {
    case "thread_created":
      return thread;
    case "thread_renamed":
      return { ...thread, title: event.title };
    case "thread_archived":
      return { ...thread, archived: true };
    case "thread_unarchived":
      return { ...thread, archived: false };
    case "permission_mode_set":
      return { ...thread, permission_mode: event.mode };
    case "model_set":
      return { ...thread, model: event.model };
    case "native_thread_bound":
      return { ...thread, native: { profile: event.profile, native: event.native } };
    case "turn_queued": {
      // A turn that carries an inbox item also changes the inbox.
      if (event.carries) return undefined;
      const queued: Turn = {
        id: event.turn,
        ordinal: (thread.turns.at(-1)?.ordinal ?? 0) + 1,
        prompt: event.item,
        state: { phase: "queued" },
        interrupt_requested: false,
        ran: false,
        prompt_dropped: false,
        ...(event.hops ? { hops: event.hops } : {}),
      };
      const prompt: Item = {
        id: event.item,
        turn: event.turn,
        content: { user_message: event.message },
        outcome: { status: "completed" },
      };
      return { ...thread, turns: [...thread.turns, queued], items: [...thread.items, prompt] };
    }
    case "turn_cancelled": {
      const t = thread.turns.find((x) => x.id === event.turn);
      const cancelled = turn(event.turn, (x) => ({ ...x, state: { phase: "cancelled" } }));
      return t ? item(cancelled, t.prompt, (p) => ({ ...p, outcome: { status: "interrupted" } })) : cancelled;
    }
    case "turn_starting":
      return turn(event.turn, (x) => ({
        ...x,
        state: { phase: "starting" },
        settings: { profile: event.profile, model: event.model, permission_mode: event.permission_mode },
      }));
    case "turn_primed":
      return turn(event.turn, (x) => ({ ...x, priming: event.priming }));
    case "turn_running":
      return turn(event.turn, (x) => ({ ...x, state: { phase: "running" }, ran: true }));
    case "prompt_dropped":
      return turn(event.turn, (x) => ({ ...x, prompt_dropped: true }));
    case "interrupt_requested":
      return turn(event.turn, (x) => ({ ...x, interrupt_requested: true }));
    case "item_recorded": {
      const recorded: Item = { id: event.item, turn: event.turn, content: { harness: event.content } };
      if (event.outcome) recorded.outcome = event.outcome;
      return { ...thread, items: [...thread.items, recorded] };
    }
    case "item_closed":
      return item(thread, event.item, (x) => ({ ...x, outcome: event.outcome }));
    case "request_opened":
      return {
        ...thread,
        requests: [...thread.requests, { id: event.request, turn: event.turn, details: event.details }],
      };
    case "request_resolved":
      return {
        ...thread,
        requests: thread.requests.map((r) => (r.id === event.request ? { ...r, resolution: event.resolution } : r)),
      };
    case "usage_recorded":
      return turn(event.turn, (x) => ({ ...x, usage: event.usage }));
    case "turn_finishing":
      return turn(event.turn, (x) => ({ ...x, state: { phase: "finishing", outcome: event.outcome } }));
    case "turn_settled":
      return turn(event.turn, (x) =>
        x.state.phase === "finishing"
          ? { ...x, state: { phase: "settled", outcome: x.state.outcome, checkpoint: event.checkpoint } }
          : x,
      );
    case "inbox_queued":
    case "inbox_dropped":
    case "decision_raised":
    case "decision_answered":
    case "decision_withdrawn":
      return undefined;
    default:
      // A kind added after this package takes its version and changes nothing, as the protocol says.
      return thread;
  }
}

/** Adds streamed text to the item it belongs to, unless that item is already recorded with its outcome. */
export function applyDelta(state: ThreadState, delta: Delta): ThreadState {
  if (delta.thread !== state.stream.id) return state;
  if (state.stream.thread?.items.some((i) => i.id === delta.item && i.outcome)) return state;
  const at = state.streaming.findIndex((s) => s.item === delta.item && s.channel === delta.channel);
  const streaming =
    at === -1
      ? [...state.streaming, { turn: delta.turn, item: delta.item, channel: delta.channel, text: delta.text }]
      : state.streaming.with(at, { ...state.streaming[at]!, text: state.streaming[at]!.text + delta.text });
  return { ...state, streaming };
}
