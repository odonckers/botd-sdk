import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import {
  BotdError,
  FrameReader,
  applyShellChanges,
  applyThreadRecord,
  commandId,
  defaultSocketPath,
  encodeFrame,
  pickHost,
  readHosts,
  threadFromSnapshot,
  type ShellSnapshot,
  type ThreadRecord,
} from "../src/index.ts";

test("frames split across chunks and joined in one are read whole", () => {
  const a = encodeFrame({ type: "heartbeat" });
  const b = encodeFrame({ type: "request", id: 1, body: { method: "describe_server" } });
  const both = Buffer.concat([a, b]);
  const reader = new FrameReader();
  assert.deepEqual(reader.push(both.subarray(0, 3)), []);
  assert.deepEqual(reader.push(both.subarray(3, a.length + 5)), [{ type: "heartbeat" }]);
  assert.deepEqual(reader.push(both.subarray(a.length + 5)), [
    { type: "request", id: 1, body: { method: "describe_server" } },
  ]);
});

test("a frame over 16 MiB is refused", () => {
  const head = Buffer.alloc(4);
  head.writeUInt32BE(16 * 1024 * 1024 + 1);
  assert.throws(
    () => new FrameReader().push(head),
    (e: unknown) => e instanceof BotdError && e.code === "malformed",
  );
});

test("command ids are version 7 and sort by time", () => {
  const early = commandId(1_700_000_000_000);
  const late = commandId(1_700_000_000_001);
  assert.match(early, /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.ok(early < late);
});

test("the default socket follows XDG_RUNTIME_DIR, then XDG_STATE_HOME", () => {
  assert.equal(defaultSocketPath({ XDG_RUNTIME_DIR: "/run/u" }, "/h"), "/run/u/botd/server.sock");
  assert.equal(defaultSocketPath({ XDG_STATE_HOME: "/s" }, "/h"), "/s/botd/run/server.sock");
  assert.equal(defaultSocketPath({}, "/h"), "/h/.local/state/botd/run/server.sock");
});

function config(text: string): string {
  const path = join(mkdtempSync(join(tmpdir(), "botd-sdk-config-")), "config.toml");
  writeFileSync(path, text);
  return path;
}

test("with no config.toml, the only host is local, on the default socket", async () => {
  const hosts = await readHosts(join(tmpdir(), "no-such-dir", "config.toml"));
  assert.deepEqual(hosts, [{ name: "local", routes: [{ kind: "socket" }], default: false }]);
  assert.equal(pickHost(hosts).name, "local");
});

test("hosts and their routes are read from config.toml, and the default host is picked", async () => {
  const hosts = await readHosts(
    config(`
[hosts.home]
default = true
routes = [
  { kind = "bridge", command = ["ssh", "home-mac", "bot", "bridge"] },
  { kind = "tcp", address = "home-mac.tailnet.ts.net:7443" },
]

[hosts.local]
autostart = false
`),
  );
  const home = pickHost(hosts);
  assert.equal(home.name, "home");
  assert.deepEqual(home.routes[0], { kind: "bridge", command: ["ssh", "home-mac", "bot", "bridge"] });
  assert.deepEqual(pickHost(hosts, "local").routes, [{ kind: "socket" }]);
  assert.throws(() => pickHost(hosts, "nas"), /No host named nas/);
});

test("a route that is not one of the three kinds is an error", async () => {
  await assert.rejects(readHosts(config(`[hosts.x]\nroutes = [{ kind = "bridge" }]\n`)), /hosts.x.routes\[0\]/);
  await assert.rejects(
    readHosts(
      config(
        `[hosts.a]\ndefault = true\nroutes = [{ kind = "socket" }]\n[hosts.b]\ndefault = true\nroutes = [{ kind = "socket" }]\n`,
      ),
    ),
    /both the default host/,
  );
});

const shell: ShellSnapshot = { projects: [], threads: [], decisions: [] };
const project = (id: string) => ({ id, title: id, root: `/${id}`, created_at: 0 });

test("shell rows are kept in id order, replaced by id and removed by id", () => {
  let s = applyShellChanges(shell, [
    { kind: "project_upserted", project: project("b") },
    { kind: "project_upserted", project: project("a") },
    { kind: "project_upserted", project: project("c") },
  ]);
  assert.deepEqual(
    s.projects.map((p) => p.id),
    ["a", "b", "c"],
  );
  s = applyShellChanges(s, [
    { kind: "project_upserted", project: { ...project("b"), title: "B" } },
    { kind: "project_removed", project: "a" },
  ]);
  assert.deepEqual(
    s.projects.map((p) => p.title),
    ["B", "c"],
  );
});

test("a shell change of an unknown kind changes nothing", () => {
  assert.equal(applyShellChanges(shell, [{ kind: "from_the_future" } as never]), shell);
});

const record = (version: number, event?: ThreadRecord["event"]): ThreadRecord => ({
  version,
  command: "c",
  recorded_at: 0,
  output_elided: false,
  ...(event ? { event } : {}),
});

test("a thread event that skips a version is a gap", () => {
  const state = threadFromSnapshot({ id: "t", version: 3 });
  assert.equal(applyThreadRecord(state, record(5)), undefined);
});

test("an event botd could not read still takes its version", () => {
  const state = threadFromSnapshot({ id: "t", version: 3 });
  assert.equal(applyThreadRecord(state, record(4))?.stream.version, 4);
});

test("inbox and decision events are left to a fresh snapshot", () => {
  const created = applyThreadRecord(
    threadFromSnapshot({ id: "t", version: 0 }),
    record(1, {
      type: "thread_created",
      project: "p",
      title: "t",
      profile: "c",
      model: { model: "m" },
      permission_mode: "auto",
    }),
  )!;
  assert.equal(created.stream.thread?.title, "t");
  const inbox = record(2, { type: "inbox_queued", item: "i", source: { kind: "person" }, text: "hi" } as never);
  assert.equal(applyThreadRecord(created, inbox), undefined);
});
