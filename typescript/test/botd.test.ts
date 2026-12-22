// Runs the client against a real botd server and CLI.
//   BOTD_BIN=/path/to/botd npm test
// For split binaries at the pinned revision, also set BOT_BIN=/path/to/bot.
//
// Skipped when BOTD_BIN is unset. The server runs in a temporary home, with
// ../testing/claude standing in for Claude Code: it replays recorded turns,
// so each turn streams text, runs commands and edits files for nothing.
// botd runs its own PostgreSQL, so it needs PostgreSQL 16 or newer
// installed and refuses to run as root.
import assert from "node:assert/strict";
import { execFile, spawn, spawnSync, type ChildProcess } from "node:child_process";
import { accessSync, constants, existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { promisify } from "node:util";
import { commandId, connect, sessionContacts, type Client, type ThreadState } from "../src/index.ts";

const BOTD = process.env.BOTD_BIN;
let unified = false;
const skip = !BOTD;
const run = promisify(execFile);

let home = "";
let server: ChildProcess | undefined;
let env: NodeJS.ProcessEnv = {};
const socket = () => join(home, "run", "botd", "server.sock");

async function startServer(): Promise<void> {
  server = spawn(BOTD!, unified ? ["serve"] : [], { env, stdio: ["ignore", "ignore", "inherit"] });
  for (let i = 0; i < 300 && !existsSync(socket()); i++) {
    if (server.exitCode !== null || server.signalCode) throw new Error("botd stopped during startup");
    await new Promise((r) => setTimeout(r, 100));
  }
  if (!existsSync(socket())) throw new Error("botd did not open its socket");
}

async function stopServer(): Promise<void> {
  if (!server || server.exitCode !== null || server.signalCode) return;
  const exited = new Promise((r) => server!.once("exit", r));
  server.kill("SIGTERM");
  await exited;
}

before(async () => {
  if (skip) return;
  const standin = join(import.meta.dirname, "..", "..", "testing", "claude");
  accessSync(join(standin, "claude"), constants.X_OK);
  home = mkdtempSync(join(tmpdir(), "botd-sdk-"));
  for (const dir of ["config", "data", "state", "cache", "run"]) mkdirSync(join(home, dir), { mode: 0o700 });
  env = {
    PATH: `${standin}:${process.env.PATH}`,
    HOME: home,
    XDG_CONFIG_HOME: join(home, "config"),
    XDG_DATA_HOME: join(home, "data"),
    XDG_STATE_HOME: join(home, "state"),
    XDG_CACHE_HOME: join(home, "cache"),
    XDG_RUNTIME_DIR: join(home, "run"),
  };
  const usage = spawnSync(BOTD!, ["--help"], { env, encoding: "utf8", timeout: 10_000 });
  if (usage.error) throw usage.error;
  unified = /^\s*serve /m.test(usage.stdout);
  // A config.toml with a bridge host, the way `bot host add --ssh` writes one.
  const bridge = join(import.meta.dirname, "fixtures", "bridge.mjs");
  mkdirSync(join(home, "config", "botd"));
  writeFileSync(
    join(home, "config", "botd", "config.toml"),
    `[hosts.far]\nroutes = [{ kind = "bridge", command = [${JSON.stringify(process.execPath)}, ${JSON.stringify(bridge)}, ${JSON.stringify(socket())}] }]\n`,
  );
  await startServer();
});

after(async () => {
  await stopServer();
  if (home) rmSync(home, { recursive: true, force: true });
});

const local = () => connect({ routes: [{ kind: "socket", path: socket() }], name: "botd-sdk test" });

async function newProject(client: Client, name: string): Promise<string> {
  const root = join(home, name);
  mkdirSync(root);
  const project = commandId();
  const outcome = await client.command({
    method: "project_command",
    project,
    command: { type: "create", root, title: name },
  });
  assert.equal(outcome.result, "accepted");
  return project;
}

async function newSession(
  client: Client,
  project: string,
  title: string,
  text: string,
): Promise<{ thread: string; turn: string }> {
  const { defaults, profiles } = await client.request({ method: "describe_server" });
  const profile = defaults.profile ?? profiles[0]!.profile;
  const thread = commandId();
  const created = await client.command({
    method: "thread_command",
    thread,
    command: {
      type: "create",
      project,
      title,
      profile,
      model: defaults.model,
      permission_mode: defaults.permission_mode,
    },
  });
  assert.equal(created.result, "accepted");
  const turn = commandId();
  const sent = await client.command({
    method: "thread_command",
    thread,
    command: { type: "send_message", turn, item: commandId(), message: { text } },
  });
  assert.equal(sent.result, "accepted");
  return { thread, turn };
}

const settled = (turn: string) => (t: ThreadState) =>
  t.stream.thread?.turns.find((x) => x.id === turn)?.state.phase === "settled";

/**
 * Drops what a snapshot and a fold may spell differently but mean the
 * same: absent, null and empty values, and output, which a snapshot leaves
 * out and events carry.
 */
function normal(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(normal);
  if (!value || typeof value !== "object") return value;
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(value)) {
    if (v === null || v === undefined || (Array.isArray(v) && v.length === 0) || k === "output") continue;
    out[k] = normal(v);
  }
  return out;
}

test("a client on the local socket is an operator", { skip }, async () => {
  const client = await local();
  assert.equal(client.hello?.protocol, 1);
  assert.equal(client.hello?.role, "operator");
  const info = await client.request({ method: "describe_server" });
  assert.equal(info.kind, "server");
  client.close();
});

test("a host from config.toml reaches botd over a bridge route", { skip }, async () => {
  const client = await connect({ host: "far", config: join(home, "config", "botd", "config.toml") });
  assert.equal(client.hello?.role, "operator");
  assert.match(client.status.state === "connected" ? client.status.route : "", /bridge\.mjs/);
  client.close();
});

test("a thread view folded from events matches a fresh snapshot", { skip }, async () => {
  const client = await local();
  const project = await newProject(client, "fold");
  const thread = commandId();
  // Follow the thread from before it exists, so every event folds in.
  const view = client.thread(thread);
  await view.until((t, v) => v.sync === "live" && t.stream.thread === undefined);
  const { defaults, profiles } = await client.request({ method: "describe_server" });
  const profile = defaults.profile ?? profiles[0]!.profile;
  await client.command({
    method: "thread_command",
    thread,
    command: {
      type: "create",
      project,
      title: "Fold",
      profile,
      model: defaults.model,
      permission_mode: defaults.permission_mode,
    },
  });
  const turn = commandId();
  const send = { type: "send_message", turn, item: commandId(), message: { text: "fix the test" } } as const;
  await client.command({ method: "thread_command", thread, command: send });
  const folded = await view.until(settled(turn));
  const items = folded.stream.thread!.items.map((i) =>
    "harness" in i.content ? i.content.harness.kind : "user_message",
  );
  assert.ok(items.includes("command") && items.includes("file_change"), `items: ${items.join(", ")}`);
  assert.ok(folded.stream.thread!.turns[0]!.usage, "usage folded in");
  // A second view starts from a snapshot taken now.
  const fresh = client.thread(thread);
  const snapshot = await fresh.until(settled(turn));
  assert.equal(folded.stream.version, snapshot.stream.version);
  assert.deepEqual(normal(folded.stream), normal(snapshot.stream));
  assert.deepEqual(folded.streaming, [], "streamed text is dropped once its item is recorded");
  view.close();
  fresh.close();
  client.close();
});

test("an approval opens on the thread view, and answering it settles the turn", { skip }, async () => {
  const client = await local();
  const project = await newProject(client, "approval");
  const { defaults } = await client.request({ method: "describe_server" });
  const thread = commandId();
  const view = client.thread(thread);
  await view.until((_, v) => v.sync === "live");
  await client.command({
    method: "thread_command",
    thread,
    command: {
      type: "create",
      project,
      title: "Approve",
      profile: defaults.profile!,
      model: defaults.model,
      permission_mode: "approval_required",
    },
  });
  const turn = commandId();
  await client.command({
    method: "thread_command",
    thread,
    command: { type: "send_message", turn, item: commandId(), message: { text: "approval: clean up" } },
  });
  const waiting = await view.until((t) => (t.stream.thread?.requests ?? []).some((r) => !r.resolution));
  const request = waiting.stream.thread!.requests.find((r) => !r.resolution)!;
  assert.equal(request.details.kind, "approval");
  const option = request.details.kind === "approval" ? request.details.options[0]!.id : "";
  const answered = await client.command({
    method: "thread_command",
    thread,
    command: { type: "answer_request", request: request.id, answer: { kind: "choose", option } },
  });
  assert.equal(answered.result, "accepted", JSON.stringify(answered));
  const folded = await view.until(settled(turn));
  assert.ok(folded.stream.thread!.requests.every((r) => r.resolution));
  const snapshot = await client.thread(thread).until(settled(turn));
  assert.deepEqual(normal(folded.stream), normal(snapshot.stream));
  client.close();
});

test("two clients see each other's sessions live", { skip }, async () => {
  const watcher = await local();
  const driver = await local();
  const shell = watcher.shell();
  await shell.until((_, v) => v.sync === "live");
  const project = await newProject(driver, "live");
  const { thread } = await newSession(driver, project, "From the SDK", "hello");
  const seen = await shell.until((s) => s.threads.some((t) => t.id === thread));
  assert.equal(seen.threads.find((t) => t.id === thread)?.title, "From the SDK");
  watcher.close();
  driver.close();
});

test("a session started by the bot CLI shows up in the shell view", { skip }, async (t) => {
  const cli = unified ? BOTD : process.env.BOT_BIN;
  if (!cli) return t.skip("BOT_BIN is not set for the split CLI");
  const client = await local();
  const shell = client.shell();
  const root = join(home, "cli-project");
  mkdirSync(root);
  const { stdout } = await run(cli, ["new", "--project", root, "--title", "From the CLI", "hello"], { env });
  const id = stdout.trim().split(/\s+/).at(-1);
  const seen = await shell.until((s) => s.threads.some((t) => t.id === id));
  assert.equal(seen.threads.find((t) => t.id === id)?.title, "From the CLI");
  client.close();
});

test("a command sent twice under one id runs once", { skip }, async () => {
  const client = await local();
  const root = join(home, "twice");
  mkdirSync(root);
  const project = commandId();
  const id = commandId();
  const body = { method: "project_command", project, command: { type: "create", root, title: "twice" } } as const;
  const first = await client.command(body, { id });
  const again = await client.command(body, { id });
  assert.deepEqual(again, first);
  client.close();
});

test("views go stale when botd stops, and come back live when it starts again", { skip }, async () => {
  const client = await local();
  const project = await newProject(client, "restart");
  const { thread, turn } = await newSession(client, project, "Restart", "hello");
  const shell = client.shell();
  const transcript = client.thread(thread);
  await transcript.until(settled(turn));
  await shell.until((_, v) => v.sync === "live");
  await stopServer();
  await shell.until((_, v) => v.sync === "stale");
  assert.equal(transcript.sync, "stale");
  assert.ok(transcript.value?.stream.thread, "a stale view stays readable");
  await startServer();
  await shell.until((s, v) => v.sync === "live" && s.threads.some((t) => t.id === thread));
  // Sent after the restart, on the same client.
  const turn2 = commandId();
  await client.command({
    method: "thread_command",
    thread,
    command: { type: "send_message", turn: turn2, item: commandId(), message: { text: "again" } },
  });
  const after = await transcript.until(settled(turn2));
  assert.equal(after.stream.thread?.turns.length, 2);
  client.close();
});

test("resolve chief from the live shell", { skip }, async () => {
  const client = await local();
  try {
    const shell = client.shell();
    const now = await shell.until(
      (s, v) => v.sync === "live" && !!s.bots?.some((b) => b.name === "chief" && b.standing_thread),
    );
    const hello = client.hello!;
    const rows = sessionContacts(hello.server, now, shell.sync, hello.role);
    const match = rows.find((row) => row.address === "chief@" + hello.server);
    assert.equal(match?.key, undefined);
    assert.ok(match?.standingThread);
    const expected = now.bots!.find((b) => b.name === "chief")!;
    assert.equal(match.bot, expected.id);
    const view = client.thread(match.standingThread);
    const opened = await view.until((_, v) => v.sync === "live");
    assert.equal(opened.stream.thread?.id, expected.standing_thread);
  } finally {
    client.close();
  }
});
