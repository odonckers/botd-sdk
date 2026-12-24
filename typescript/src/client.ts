import { operation, settingsSnapshot, type BotSettingEdit, type BotSettings } from "./settings.ts";
import { directoryRequest, directoryRows, type DirectoryContact } from "./directory.ts";
import { spawn } from "node:child_process";
import { isDeepStrictEqual } from "node:util";
import { commandId } from "./ids.ts";
import { dial, defaultSocketPath, pickHost, readHosts, type Link, type Route } from "./routes.ts";
import { applyShellChanges } from "./shell.ts";
import { applyDelta, applyThreadRecord, threadFromSnapshot, type ThreadState } from "./thread.ts";
import type {
  ClientFrame,
  Delta,
  EventBody,
  RequestBody,
  ResponseBody,
  ServerFrame,
  ServerHello,
  ShellSnapshot,
  SnapshotBody,
  Target,
} from "./types.ts";
import { View, guard } from "./view.ts";
import { BotdError, FrameReader, PROTOCOL, encodeFrame } from "./wire.ts";

/** What each request method is answered with. A method added to the protocol fails to compile here until it is listed. */
const ANSWERS = {
  subscribe: "subscribed",
  unsubscribe: "unsubscribed",
  describe_server: "server",
  thread_command: "outcome",
  project_command: "outcome",
  bot_command: "outcome",
  submit_task: "task_submitted",
  read_task: "task",
  capture: "capture_stored",
  item_output: "item_output",
  curate_memory: "memory",
  query_activity: "activity",
  prune_activity: "pruned",
  configure: "configured",
  agent_command: "command_result",
  report_presence: "presence_reported",
  register_notifier: "notifier_registered",
  unregister_notifier: "notifier_unregistered",
  create_pairing_code: "pairing_code",
  list_devices: "devices",
  revoke_device: "device_revoked",
  revoke_peer_link: "peer_link_revoked",
  review_peer_worker: "peer_worker_review",
  confirm_peer_worker: { present: "peer_worker_presented", receive: "peer_worker_result" },
  review_peer_restage: "peer_send_review",
  restage_peer_task: "peer_restage_attempted",
  review_peer_send: "peer_send_review",
  send_peer_task: "peer_sent",
  read_peer_decision: "peer_decision_status",
  review_peer_task: "peer_task_review",
  decide_peer_task: "peer_task_decision",
  read_bot_settings: "bot_settings",
  preview_bot_model: "bot_model_impact",
  save_bot_settings: "bot_settings_saved",
  list_contacts: "contacts",
  resolve_contact: "contacts",
  subscribe_management: "subscribed",
  inspect_turn: "turn_observation",
  run_proposal: "proposal",
  release_proposal: "proposal",
  read_proposal_answer: "proposal_answer",
  grant_proposal: "proposal",
  read_proposal: "proposal",
  revoke_proposal: "proposal",
  propose_task: "proposal_received",
  create_guest_code: "pairing_code",
} as const satisfies {
  [M in RequestBody["method"]]: M extends "confirm_peer_worker"
    ? Record<Extract<RequestBody, { method: "confirm_peer_worker" }>["action"], ResponseBody["kind"]>
    : ResponseBody["kind"];
};

type Method = RequestBody["method"];
type DistributiveOmit<T, K extends PropertyKey> = T extends unknown ? Omit<T, K> : never;

/** A request this client sends for you: everything but subscriptions, which views manage. */
export type Request = Exclude<RequestBody, { method: "subscribe" | "subscribe_management" | "unsubscribe" }>;
/** The answer to a request of method `M`. */
export type Answer<M extends Method> = Extract<
  ResponseBody,
  {
    kind: M extends "confirm_peer_worker" ? (typeof ANSWERS)[M][keyof (typeof ANSWERS)[M]] : (typeof ANSWERS)[M];
  }
>;
/** A request that carries a command id, without it: the client mints one. */
export type Command = DistributiveOmit<Extract<RequestBody, { command_id: string }>, "command_id">;

export type ConnectOptions = {
  /** The host to reach, a `[hosts.<name>]` table in `config.toml`. Default: the host marked `default`, else `local`. */
  host?: string;
  /** Routes to try in order, instead of a host from `config.toml`. */
  routes?: Route[];
  /** The `config.toml` to read hosts from. Default: `$XDG_CONFIG_HOME/botd/config.toml`. */
  config?: string;
  /** The client's name and version, for the server's log. */
  name?: string;
  /**
   * The command that starts a server when a socket route finds none, such
   * as `["botd"]`. Off by default: without it this package starts nothing.
   */
  autostart?: string[];
};

/** The connection's state. */
export type Status =
  | { state: "connecting" }
  | { state: "connected"; hello: ServerHello; route: string }
  | { state: "disconnected"; reason: string };

/** How long the server has to answer the hello. */
const HELLO_MS = 30_000;
/** How long an auto-started server has to open its socket. */
const STARTUP_MS = 15_000;
/** The longest pause between reconnect attempts. */
const MAX_BACKOFF_MS = 5_000;
/** Delta credit granted per thread subscription, topped up at half. */
const CREDIT = 256;
/** How long `command` keeps trying a command whose outcome is unknown. */
const RETRY_FOR_MS = 30_000;

/** Connects to a botd server, and keeps the connection up from then on. Rejects with `unreachable` when no route answers. */
export function connect(options: ConnectOptions = {}): Promise<Client> {
  return Client.connect(options);
}

/** How a kind of subscription reads its frames. */
type Mirror<T> = {
  target: Target;
  /** Whether to resume from the view's cursor after a reconnect, rather than take a new snapshot. */
  resumes: boolean;
  snapshot(body: SnapshotBody): T | undefined;
  /** The value after the event, or `undefined` to start again from a snapshot. */
  event(value: T, body: EventBody): T | undefined;
  delta?(value: T, delta: Delta): T;
};

const shellMirror: Mirror<ShellSnapshot> = {
  target: { kind: "shell" },
  resumes: false,
  snapshot: (body) => (body.kind === "shell" ? body : undefined),
  event: (value, body) => (body.kind === "shell" ? applyShellChanges(value, body.changes) : undefined),
};

const threadMirror = (thread: string): Mirror<ThreadState> => ({
  target: { kind: "thread", thread },
  resumes: true,
  snapshot: (body) => (body.kind === "thread" ? threadFromSnapshot(body.stream) : undefined),
  event: (value, body) => (body.kind === "thread" ? applyThreadRecord(value, body) : undefined),
  delta: applyDelta,
});

/** One subscription the client keeps across connections. */
type Sub = { view: View<unknown>; mirror: Mirror<unknown>; wire: number | undefined; spent: number };

type Pending =
  | { kind: "request"; resolve: (body: ResponseBody) => void; reject: (error: BotdError) => void }
  | { kind: "subscribe"; sub: Sub; wire: number }
  | { kind: "ignore" };

/** One open link that has said hello. */
type Live = {
  route: number;
  link: Link;
  hello: ServerHello;
  since: number;
  lastSent: number;
  lastHeard: number;
  timer: NodeJS.Timeout | undefined;
  /** Frames that came in the same chunk as the hello, read once attached. */
  early: ServerFrame[];
};

/**
 * A connection to a botd server. It reconnects with capped, jittered
 * backoff when the link drops or goes silent, and resubscribes every open
 * view. It runs no process of its own: a bridge route runs the command you
 * wrote, and a server is started only when you pass `autostart`.
 */
export class Client {
  readonly #routes: Route[];
  readonly #options: ConnectOptions;
  #live: Live | undefined;
  #status: Status = { state: "connecting" };
  #scope: { route: number; endpoint: string; server: string; log: string; role: ServerHello["role"] } | undefined;
  #lastHello: ServerHello | undefined;
  #nextCall = 1;
  #nextWire = 1;
  #failures = 0;
  #retry: NodeJS.Timeout | undefined;
  #closed = false;
  readonly #pending = new Map<number, Pending>();
  readonly #subs = new Set<Sub>();
  readonly #statusListeners = new Set<(status: Status) => void>();

  private constructor(routes: Route[], options: ConnectOptions) {
    this.#routes = structuredClone(routes);
    this.#options = options;
  }

  /** @see connect */
  static async connect(options: ConnectOptions = {}): Promise<Client> {
    const routes = options.routes ?? pickHost(await readHosts(options.config), options.host).routes;
    if (routes.length === 0) throw new BotdError("unreachable", "No routes to try.");
    const client = new Client(routes, options);
    client.#attach(await client.#open());
    return client;
  }

  get status(): Status {
    return this.#status;
  }

  /** The server's hello on the current connection, or the last one. */
  get hello(): ServerHello | undefined {
    return this.#lastHello;
  }

  /** Calls `listener` on every change of status. Returns a function that stops it. */
  onStatus(listener: (status: Status) => void): () => void {
    this.#statusListeners.add(listener);
    return () => this.#statusListeners.delete(listener);
  }

  /** Follows the shell: projects, thread summaries, bots, tasks and the decision queue. */
  shell(): View<ShellSnapshot> {
    return this.#subscribe(shellMirror);
  }

  #settings = new WeakMap<BotSettings, { session: object; revision: string }>();

  async #settingsRequest(request: object, session: object | undefined): Promise<unknown> {
    const live = this.#live;
    if (!live) throw new BotdError("not_connected", "No active daemon.");
    if (live.hello.role !== "operator") throw new BotdError("forbidden", "Operator required.");
    if (live !== session) throw new BotdError("config_conflict", "Read the settings again.");
    let raw: unknown;
    try {
      raw = await this.#call(request as RequestBody);
    } catch (error) {
      const code = error instanceof BotdError ? error.code : "";
      const known = [
        "unknown_method",
        "config_conflict",
        "invalid_config",
        "forbidden",
        "unavailable",
        "unauthenticated",
        "malformed",
        "not_found",
        "too_large",
      ];
      throw new BotdError(known.includes(code) ? code : "unavailable", "Could not confirm bot settings.");
    }
    if (this.#live !== live) throw new BotdError("unavailable", "Connection changed.");
    return raw;
  }

  /** Read a managed bot. Older servers throw unknown_method. */
  async readBotSettings(bot: string): Promise<BotSettings> {
    const session = this.#live;
    const raw = await this.#settingsRequest({ method: "read_bot_settings", bot }, session);
    const { form, revision } = settingsSnapshot(raw, bot);
    this.#settings.set(form, { session: session!, revision });
    return form;
  }

  /** Persist one edit or a supported atomic pair. Read again before editing further. */
  async saveBotSettings(form: BotSettings, edit: BotSettingEdit | readonly BotSettingEdit[]): Promise<void> {
    const items: readonly BotSettingEdit[] = Array.isArray(edit) ? edit : [edit as BotSettingEdit];
    if (items.length !== 1 && !(items.length === 2 && form.atomicDescriptionAvatar))
      throw new BotdError("invalid_config", "Unsupported bot settings combination.");
    const edits = Array.from(items, (item) => operation(form, item));
    if (new Set(edits.map((item) => item.op.split("_")[1])).size !== items.length)
      throw new BotdError("invalid_config", "Duplicate field.");
    const slot = this.#settings.get(form);
    const answer = await this.#settingsRequest(
      { method: "save_bot_settings", bot: form.bot, expected_revision: slot?.revision, edits },
      slot?.session,
    );
    if (!answer || typeof answer !== "object" || !("kind" in answer) || answer.kind !== "bot_settings_saved")
      throw new BotdError("malformed", "Invalid bot settings response.");
  }

  #directoryRows = new WeakSet<DirectoryContact>();

  /** Public list or exact lookup. Undefined means unsupported. Empty means no match. */
  async contactDirectory(address?: string): Promise<DirectoryContact[] | undefined> {
    const live = this.#live;
    if (!live) throw new BotdError("not_connected", "No active daemon.");
    const { server, role } = live.hello;
    if (role !== "operator" && role !== "observer") throw new BotdError("forbidden", "This role cannot read contacts.");
    const request = directoryRequest(server, address);
    if (!request) return [];
    let raw: unknown;
    try {
      // Forward-compatible request while the published schema predates the directory.
      raw = await this.#call(request as unknown as RequestBody);
    } catch (error) {
      if (this.#live === live && error instanceof BotdError && error.code === "unknown_method") return;
      throw error;
    }
    if (this.#live !== live) throw new BotdError("unavailable", "Connection changed.");
    const rows = directoryRows(raw, server, role, address);
    for (const row of rows) this.#directoryRows.add(row);
    return rows;
  }

  async #currentContact(contact: DirectoryContact): Promise<string> {
    const unavailable = new BotdError("unavailable", "Refresh the contact before continuing.");
    if (!this.#live || !this.#directoryRows.has(contact) || !contact.standingThread) throw unavailable;
    const row = (await this.contactDirectory(contact.address))?.[0];
    if (
      !this.#directoryRows.has(contact) ||
      row?.bot !== contact.bot ||
      row.role !== contact.role ||
      row.standingThread !== contact.standingThread
    )
      throw unavailable;
    return row.standingThread;
  }

  /** Recheck an operator's selection before sending on this connection. */
  async contactThread(contact: DirectoryContact): Promise<string> {
    if (contact.role !== "operator") throw new BotdError("forbidden", "An observer cannot send.");
    const id = await this.#currentContact(contact);
    if (!this.#live || !this.#directoryRows.has(contact)) throw new BotdError("unavailable", "Connection changed.");
    return id;
  }

  /** Recheck the selection and subscribe. Wait for the view to become live. */
  async subscribeContact(contact: DirectoryContact): Promise<View<ThreadState>> {
    const id = await this.#currentContact(contact);
    if (!this.#live || !this.#directoryRows.has(contact)) throw new BotdError("unavailable", "Connection changed.");
    return this.thread(id);
  }

  /** Follows one thread: its latest turns, then every event, with streaming text. */
  thread(id: string): View<ThreadState> {
    return this.#subscribe(threadMirror(id));
  }

  /**
   * Sends a request and resolves with its answer. A refusal rejects with a
   * `BotdError` carrying the protocol's code. A request sent while
   * disconnected rejects with `not_connected`, and one whose connection
   * dropped before the answer with `outcome_unknown`.
   */
  async request<R extends Request>(body: R): Promise<Answer<R["method"]>> {
    const answer = await this.#call(body);
    if (body.method === "review_peer_worker" || body.method === "confirm_peer_worker") {
      const validText = (s: string, result: boolean) =>
        typeof s === "string" &&
        s.trim() !== "" &&
        (!result || Buffer.byteLength(s) <= 16384) &&
        !/[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]/u.test(s) &&
        (result || !s.includes("\t"));
      const matches =
        body.method === "review_peer_worker"
          ? answer.kind === ANSWERS.review_peer_worker &&
            answer.action === body.action &&
            answer.review &&
            validText(answer.summary, false)
          : answer.kind === ANSWERS.confirm_peer_worker[body.action] &&
            (answer.kind === "peer_worker_presented" ||
              (answer.start && answer.release && answer.start !== answer.release && validText(answer.text, true)));
      if (
        (body.action !== "present" && body.action !== "receive") ||
        !matches ||
        !("parent" in answer) ||
        !("command" in answer) ||
        !("task" in answer) ||
        body.parent !== answer.parent ||
        body.command !== answer.command ||
        body.task !== answer.task
      )
        throw new BotdError("unexpected", "Peer worker reply does not match the request.");
      return answer as Answer<R["method"]>;
    }
    const expected = ANSWERS[body.method];
    if (answer.kind !== expected) {
      throw new BotdError("unexpected", `botd answered ${body.method} with ${answer.kind}, not ${expected}.`);
    }
    return answer as Answer<R["method"]>;
  }

  /**
   * Sends a command under a new version 7 command id, or under `id`. When
   * the connection drops before the answer, or the server answers
   * `unavailable`, it waits for the connection and sends the command
   * again under the same id if the route, server, log and role still match.
   * Otherwise it raises `outcome_unknown` with the original id. After `retryFor`
   * milliseconds it gives up with `outcome_unknown`, whose `commandId` is
   * the id to send it again under.
   */
  async command<C extends Command>(
    body: C,
    options: { id?: string; retryFor?: number } = {},
  ): Promise<Answer<C["method"]>> {
    // JavaScript callers can bypass the Command type.
    const method: string = body.method;
    if (method === "review_peer_worker" || method === "confirm_peer_worker")
      throw new BotdError("unexpected", "Use a single request for peer worker operations.");
    const id = options.id ?? commandId();
    const until = Date.now() + (options.retryFor ?? RETRY_FOR_MS);
    const request = { ...body, command_id: id } as unknown as Request;
    const unknown = () =>
      new BotdError("outcome_unknown", `botd did not answer command ${id}. Send it again under the same id.`, id);
    const scope = this.#scope;
    for (let attempt = 0; ; attempt++) {
      try {
        if (this.#scope !== scope)
          throw new BotdError("outcome_unknown", `Connection changed. Check command ${id} on the original server.`, id);
        return (await deadline(this.request(request), until - Date.now(), unknown)) as Answer<C["method"]>;
      } catch (error) {
        const retry =
          error instanceof BotdError && ["outcome_unknown", "not_connected", "unavailable"].includes(error.code);
        if (!retry || (error as BotdError).commandId === id) throw error;
        const left = until - Date.now();
        if (left <= 0 || this.#closed) throw unknown();
        const base = Math.min(100 * 2 ** Math.min(attempt, 5), MAX_BACKOFF_MS);
        await sleep(Math.min(left, base / 2 + Math.random() * (base / 2)));
        await this.#connected(until - Date.now());
        if (Date.now() >= until) throw unknown();
      }
    }
  }

  /** Closes the connection and every view. */
  close(): void {
    if (this.#closed) return;
    this.#closed = true;
    clearTimeout(this.#retry);
    for (const sub of [...this.#subs]) sub.view.close();
    this.#drop("The client closed.");
  }

  // ---- Views ----------------------------------------------------------------

  #subscribe<T>(mirror: Mirror<T>): View<T> {
    const sub: Sub = {
      mirror: mirror as Mirror<unknown>,
      wire: undefined,
      spent: 0,
      view: new View<unknown>(() => {
        this.#subs.delete(sub);
        if (sub.wire !== undefined) this.#unsubscribe(sub.wire);
      }),
    };
    if (this.#closed) {
      sub.view._set({ sync: "failed", error: "The client is closed." });
      return sub.view as View<T>;
    }
    this.#subs.add(sub);
    if (this.#live) this.#sendSubscribe(sub);
    else sub.view._set({ sync: "stale" });
    return sub.view as View<T>;
  }

  /** Subscribes under a new wire id, resuming from the view's cursor where its kind allows. */
  #sendSubscribe(sub: Sub): void {
    const wire = this.#nextWire++;
    sub.wire = wire;
    sub.spent = 0;
    sub.view._set({ sync: "syncing" });
    const after = sub.mirror.resumes && sub.view.value !== undefined ? sub.view.sequence : undefined;
    const id = this.#nextCall++;
    this.#pending.set(id, { kind: "subscribe", sub, wire });
    this.#send({
      type: "request",
      id,
      body: { method: "subscribe", subscription: wire, target: sub.mirror.target, ...(after != null ? { after } : {}) },
    });
    if (sub.mirror.delta) this.#send({ type: "credit", subscription: wire, frames: CREDIT });
  }

  #unsubscribe(wire: number): void {
    if (!this.#live) return;
    const id = this.#nextCall++;
    this.#pending.set(id, { kind: "ignore" });
    this.#send({ type: "request", id, body: { method: "unsubscribe", subscription: wire } });
  }

  /** Drops a view's cursor and takes it again from a snapshot. Its last value stays readable meanwhile. */
  #restart(sub: Sub): void {
    if (sub.wire !== undefined) this.#unsubscribe(sub.wire);
    sub.view._set({ sequence: undefined });
    this.#sendSubscribe(sub);
  }

  #subOf(wire: number): Sub | undefined {
    for (const sub of this.#subs) if (sub.wire === wire) return sub;
    return undefined;
  }

  // ---- The connection -------------------------------------------------------

  /** Tries each route in order, and says hello on the first that answers. */
  async #open(): Promise<Live> {
    const reasons: string[] = [];
    for (const [index, route] of this.#routes.entries()) {
      try {
        return await this.#hello(await this.#dial(route), index);
      } catch (error) {
        if (error instanceof BotdError && error.code !== "unreachable" && error.code !== "closed") throw error;
        reasons.push((error as Error).message);
      }
    }
    throw new BotdError("unreachable", `Could not reach botd. ${reasons.join(" ")}`);
  }

  async #dial(route: Route): Promise<Link> {
    try {
      return await dial(route);
    } catch (error) {
      const autostart = this.#options.autostart;
      if (route.kind !== "socket" || !autostart?.length) throw error;
      let failed: Error | undefined;
      const child = spawn(autostart[0]!, autostart.slice(1), { cwd: "/", stdio: "ignore", detached: true });
      child.once("error", (e) => (failed = e));
      child.unref();
      const until = Date.now() + STARTUP_MS;
      for (;;) {
        await sleep(50);
        if (failed) throw new BotdError("unreachable", `Cannot run \`${autostart.join(" ")}\`: ${failed.message}`);
        try {
          return await dial(route);
        } catch (again) {
          if (Date.now() > until) {
            const path = route.path || defaultSocketPath();
            throw new BotdError("unreachable", `Started \`${autostart.join(" ")}\`, but nothing answered at ${path}.`);
          }
        }
      }
    }
  }

  #hello(link: Link, route: number): Promise<Live> {
    return new Promise((resolve, reject) => {
      const reader = new FrameReader();
      const fail = (error: Error) => {
        clearTimeout(timer);
        link.input.removeAllListeners("data");
        link.close();
        reject(error instanceof BotdError ? error : new BotdError("closed", `${link.describe}: ${error.message}`));
      };
      const timer = setTimeout(
        () => fail(new BotdError("unreachable", `${link.describe}: botd did not answer the hello.`)),
        HELLO_MS,
      );
      link.input.once("error", fail);
      link.input.once("close", () =>
        fail(new BotdError("closed", `${link.describe}: botd closed the connection before its hello.`)),
      );
      link.input.on("data", (chunk: Buffer) => {
        let frames: unknown[];
        try {
          frames = reader.push(chunk);
        } catch (error) {
          return fail(error as Error);
        }
        const first = frames.shift() as ServerFrame | undefined;
        if (!first) return;
        clearTimeout(timer);
        link.input.removeAllListeners();
        if (first.type === "error") return fail(new BotdError(first.code, first.message));
        if (first.type !== "hello")
          return fail(new BotdError("malformed", `botd answered the hello with ${first.type}.`));
        const now = Date.now();
        const early = frames as ServerFrame[];
        const live: Live = {
          route,
          link,
          hello: first,
          since: now,
          lastSent: now,
          lastHeard: now,
          timer: undefined,
          early,
        };
        link.input.on("data", (more: Buffer) => this.#read(live, reader, more));
        link.input.on("error", (error: Error) => this.#lost(live, error.message));
        link.input.on("close", () => this.#lost(live, "botd closed the connection."));
        resolve(live);
      });
      const hello: ClientFrame = { type: "hello", protocol: PROTOCOL, client: this.#options.name ?? "botd-client-ts" };
      link.output.write(encodeFrame(hello));
    });
  }

  #attach(live: Live): void {
    const { hello } = live;
    this.#directoryRows = new WeakSet();
    this.#live = live;
    const scope = {
      route: live.route,
      endpoint: live.link.describe,
      server: hello.server,
      log: hello.log_id,
      role: hello.role,
    };
    const changed = !["operator", "observer", "agent"].includes(hello.role) || !isDeepStrictEqual(this.#scope, scope);
    if (changed) this.#scope = scope;
    for (const sub of this.#subs) {
      const ahead = (sub.view.sequence ?? 0) > (hello.high_water ?? 0);
      if (changed || ahead) sub.view._set({ value: undefined, sequence: undefined });
    }
    this.#lastHello = hello;
    const beat = Math.max(hello.heartbeat_ms, 1);
    live.timer = setInterval(
      () => {
        const now = Date.now();
        if (now - live.lastHeard > 3 * beat) return this.#lost(live, "botd went silent.");
        if (now - live.lastSent >= beat) this.#send({ type: "heartbeat" });
      },
      Math.max(beat / 4, 10),
    );
    live.timer.unref();
    this.#setStatus({ state: "connected", hello, route: live.link.describe });
    for (const sub of this.#subs) this.#sendSubscribe(sub);
    for (const frame of live.early.splice(0)) this.#receive(frame);
  }

  #read(live: Live, reader: FrameReader, chunk: Buffer): void {
    if (this.#live !== live) return;
    live.lastHeard = Date.now();
    let frames: unknown[];
    try {
      frames = reader.push(chunk);
    } catch (error) {
      return this.#lost(live, (error as Error).message);
    }
    for (const frame of frames) this.#receive(frame as ServerFrame);
  }

  #lost(live: Live | undefined, reason: string): void {
    if (!live || this.#live !== live) return;
    this.#drop(reason);
    if (this.#closed) return;
    // Only a connection that held counts as a success, so a server that
    // drops every connection at once still gets backed off.
    if (Date.now() - live.since >= live.hello.heartbeat_ms) this.#failures = 0;
    this.#schedule();
  }

  #drop(reason: string): void {
    const live = this.#live;
    this.#live = undefined;
    if (live) {
      clearInterval(live.timer);
      live.link.input.removeAllListeners();
      live.link.input.on("error", () => {});
      live.link.close();
    }
    for (const pending of this.#pending.values()) {
      if (pending.kind === "request") {
        pending.reject(new BotdError("outcome_unknown", `The connection dropped before botd answered: ${reason}`));
      }
    }
    this.#pending.clear();
    for (const sub of this.#subs) {
      sub.wire = undefined;
      sub.view._set({ sync: "stale" });
    }
    this.#setStatus({ state: "disconnected", reason });
  }

  #schedule(): void {
    this.#failures++;
    const base = Math.min(100 * 2 ** Math.min(this.#failures, 6), MAX_BACKOFF_MS);
    const pause = base / 2 + Math.random() * (base / 2);
    this.#retry = setTimeout(async () => {
      if (this.#closed) return;
      this.#setStatus({ state: "connecting" });
      try {
        const live = await this.#open();
        if (this.#closed) return live.link.close();
        this.#attach(live);
      } catch (error) {
        if (this.#closed) return;
        if (error instanceof BotdError && ["forbidden", "unauthenticated"].includes(error.code)) {
          this.#scope = undefined;
          for (const sub of this.#subs) sub.view._set({ value: undefined, sequence: undefined });
        }
        this.#setStatus({ state: "disconnected", reason: (error as Error).message });
        this.#schedule();
      }
    }, pause);
  }

  /** Resolves once connected, or after `ms`. */
  #connected(ms: number): Promise<void> {
    if (this.#live || ms <= 0) return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => {
        clearTimeout(timer);
        stop();
        resolve();
      };
      const timer = setTimeout(done, ms);
      const stop = this.onStatus((s) => s.state === "connected" && done());
    });
  }

  #setStatus(status: Status): void {
    this.#status = status;
    for (const listener of [...this.#statusListeners]) guard(() => listener(status));
  }

  #send(frame: ClientFrame): void {
    if (!this.#live) return;
    this.#live.lastSent = Date.now();
    this.#live.link.output.write(encodeFrame(frame));
  }

  #call(body: RequestBody): Promise<ResponseBody> {
    if (this.#closed) return Promise.reject(new BotdError("not_connected", "The client is closed."));
    if (!this.#live)
      return Promise.reject(new BotdError("not_connected", "Not connected to botd, so nothing was sent."));
    const id = this.#nextCall++;
    return new Promise((resolve, reject) => {
      this.#pending.set(id, { kind: "request", resolve, reject });
      this.#send({ type: "request", id, body });
    });
  }

  // ---- Frames from the server -----------------------------------------------

  #receive(frame: ServerFrame): void {
    switch (frame.type) {
      case "response": {
        const pending = this.#pending.get(frame.id);
        this.#pending.delete(frame.id);
        if (pending?.kind === "request") pending.resolve(frame.body);
        // A resumed subscription gets no snapshot: it is live as it stands.
        if (current(pending) && frame.body.kind === "subscribed" && frame.body.resumed) {
          pending.sub.view._set({ sync: "live" });
        }
        return;
      }
      case "error": {
        if (frame.id == null) return this.#lost(this.#live, frame.message);
        const pending = this.#pending.get(frame.id);
        this.#pending.delete(frame.id);
        if (pending?.kind === "request") pending.reject(new BotdError(frame.code, frame.message));
        if (current(pending)) {
          pending.sub.wire = undefined;
          pending.sub.view._set({ value: undefined, sequence: undefined, sync: "failed", error: frame.message });
        }
        return;
      }
      case "snapshot": {
        const sub = this.#subOf(frame.subscription);
        if (!sub) return;
        const value = sub.mirror.snapshot(frame.body);
        if (value === undefined) return this.#restart(sub);
        sub.view._set({ value, sequence: frame.sequence ?? null, sync: "live" });
        return;
      }
      case "event": {
        const sub = this.#subOf(frame.subscription);
        if (!sub) return;
        const current = sub.view.value;
        const follows = current !== undefined && (sub.view.sequence ?? null) === (frame.previous ?? null);
        const value = follows ? sub.mirror.event(current, frame.body) : undefined;
        if (value === undefined) return this.#restart(sub);
        sub.view._set({ value, sequence: frame.sequence });
        return;
      }
      case "delta": {
        const sub = this.#subOf(frame.subscription);
        if (!sub?.mirror.delta) return;
        if (sub.view.value !== undefined) sub.view._set({ value: sub.mirror.delta(sub.view.value, frame.delta) });
        if (++sub.spent >= CREDIT / 2) {
          this.#send({ type: "credit", subscription: frame.subscription, frames: sub.spent });
          sub.spent = 0;
        }
        return;
      }
      case "resync": {
        // The server already ended it: subscribe afresh, from a snapshot.
        const sub = this.#subOf(frame.subscription);
        if (!sub) return;
        sub.wire = undefined;
        sub.view._set({ sequence: undefined });
        this.#sendSubscribe(sub);
        return;
      }
      default:
        // Heartbeats, and frame types a newer server added.
        return;
    }
  }
}

/** A subscribe answered on the wire id its view still uses: a view resubscribed since ignores the old answer. */
function current(pending: Pending | undefined): pending is Extract<Pending, { kind: "subscribe" }> {
  return pending?.kind === "subscribe" && pending.sub.wire === pending.wire;
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, Math.max(ms, 0)));
}

/** Rejects with `timedOut()` after `ms`. */
function deadline<T>(promise: Promise<T>, ms: number, timedOut: () => Error): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  const late = new Promise<never>((_, reject) => (timer = setTimeout(() => reject(timedOut()), Math.max(ms, 0))));
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}
