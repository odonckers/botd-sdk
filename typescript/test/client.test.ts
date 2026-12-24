// The client against a stand-in server: what it does when the link drops,
// goes silent, or comes back to another log.
import assert from "node:assert/strict";
import { renameSync } from "node:fs";
import { after, test } from "node:test";
import { BotdError, connect, type ShellSnapshot } from "../src/index.ts";
import { FakeServer, type FakeConn } from "./fake.ts";

const fakes: FakeServer[] = [];
after(() => Promise.all(fakes.map((f) => f.stop())));
async function fake(): Promise<FakeServer> {
  const f = await FakeServer.start();
  fakes.push(f);
  return f;
}

const emptyShell: ShellSnapshot = {
  projects: [],
  threads: [],
  decisions: [],
  bots: [],
  tasks: [],
  agent_decisions: [],
};
const project = (id: string, title: string) => ({ id, title, root: `/p/${title}`, removed: false }) as never;

/** Answers subscribes with a snapshot of `shell` at `sequence`. */
function serveShell(f: FakeServer, shell: () => ShellSnapshot, sequence: () => number | null) {
  f.onFrame = (conn, frame) => {
    if (frame.type !== "request") return;
    const { id, body } = frame;
    if (body.method === "subscribe") {
      conn.send({ type: "response", id, body: { kind: "subscribed", resumed: false } });
      conn.send({
        type: "snapshot",
        subscription: body.subscription,
        sequence: sequence(),
        body: { kind: "shell", ...shell() },
      });
    } else if (body.method === "unsubscribe") {
      conn.send({ type: "response", id, body: { kind: "unsubscribed" } });
    }
  };
}

test("peer worker replies must match the requested action and assignment", async () => {
  const f = await fake();
  const ids = { parent: "p", task: "t", command: "c" };
  let text = "summary";
  f.onFrame = (conn, frame) => {
    if (frame.type !== "request") return;
    if (frame.body.method === "review_peer_worker")
      return conn.send({
        type: "response",
        id: frame.id,
        body: { ...ids, kind: "peer_worker_review", action: "present", review: "show", summary: "work" },
      });
    if (frame.body.method === "confirm_peer_worker" && frame.body.review === "show")
      return conn.send({ type: "response", id: frame.id, body: { ...ids, kind: "peer_worker_presented" } });
    conn.send({
      type: "response",
      id: frame.id,
      body: { ...ids, kind: "peer_worker_result", start: "s", release: "r", text },
    });
  };
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const call = { method: "confirm_peer_worker", ...ids, action: "receive", review: "v" } as const;
  try {
    const preview = { method: "review_peer_worker", ...ids, action: "present" } as const;
    const { review } = await client.request(preview);
    assert.equal((await client.request({ ...call, action: "present", review })).kind, "peer_worker_presented");
    await assert.rejects(client.request({ ...preview, action: "receive" }), { code: "unexpected" });
    assert.equal((await client.request(call)).kind, "peer_worker_result");
    await assert.rejects(client.request({ ...call, action: "present" }), { code: "unexpected" });
    await assert.rejects(client.request({ ...call, task: "different" }), { code: "unexpected" });
    for (text of ["\u001b[2J", "é".repeat(8193), "  "]) {
      await assert.rejects(client.request(call), { code: "unexpected" });
    }
    await assert.rejects(client.command(call as never), { code: "unexpected" });
  } finally {
    client.close();
  }
});

test("a command whose answer was lost is sent again under the same id, and answered once", async () => {
  const f = await fake();
  const ids: string[] = [];
  f.onFrame = (conn, frame) => {
    if (frame.type !== "request" || frame.body.method !== "thread_command") return;
    ids.push(frame.body.command_id);
    // The first connection dies with the command in flight.
    if (ids.length === 1) return conn.socket.destroy();
    conn.send({ type: "response", id: frame.id, body: { kind: "outcome", result: "accepted", events: 1, through: 7 } });
  };
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const outcome = await client.command({
    method: "thread_command",
    thread: "t",
    command: { type: "set_archived", archived: true },
  });
  assert.equal(outcome.result, "accepted");
  assert.equal(ids.length, 2);
  assert.equal(ids[0], ids[1]);
  assert.match(ids[0]!, /^[0-9a-f]{8}-[0-9a-f]{4}-7/);
  client.close();
});

test("a command that cannot be delivered in time reports its id as outcome unknown", async () => {
  const f = await fake();
  f.onFrame = (conn) => conn.socket.destroy();
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  await assert.rejects(
    client.command({ method: "capture", text: "x" }, { id: "0193a000-0000-7000-8000-000000000001", retryFor: 300 }),
    (e: unknown) =>
      e instanceof BotdError && e.code === "outcome_unknown" && e.commandId === "0193a000-0000-7000-8000-000000000001",
  );
  client.close();
});

test("a refusal is an error with the protocol's code", async () => {
  const f = await fake();
  f.onFrame = (conn, frame) => {
    if (frame.type === "request") conn.send({ type: "error", id: frame.id, code: "forbidden", message: "No." });
  };
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  await assert.rejects(
    client.request({ method: "describe_server" }),
    (e: unknown) => e instanceof BotdError && e.code === "forbidden",
  );
  client.close();
});

test("a view goes stale when the link drops, then live again from a fresh snapshot", async () => {
  const f = await fake();
  let shell = { ...emptyShell, projects: [project("01", "one")] };
  let seq = 3;
  serveShell(
    f,
    () => shell,
    () => seq,
  );
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const view = client.shell();
  await view.until((s) => s.projects.length === 1);
  assert.equal(view.sync, "live");
  const syncs: string[] = [];
  view.onChange((v) => syncs.push(v.sync));
  shell = { ...emptyShell, projects: [project("01", "one"), project("02", "two")] };
  seq = 5;
  f.conns[0]!.socket.destroy();
  await view.until((s, v) => v.sync === "live" && s.projects.length === 2);
  assert.ok(syncs.includes("stale"), `went through ${syncs.join(", ")}`);
  assert.equal(view.sequence, 5);
  client.close();
});

test("an event that skips one takes the view again from a snapshot", async () => {
  const f = await fake();
  let snapshots = 0;
  const shell = { ...emptyShell };
  f.onFrame = (conn, frame) => {
    if (frame.type !== "request" || frame.body.method !== "subscribe") return;
    snapshots++;
    const sub = frame.body.subscription;
    conn.send({ type: "response", id: frame.id, body: { kind: "subscribed", resumed: false } });
    conn.send({ type: "snapshot", subscription: sub, sequence: 10, body: { kind: "shell", ...shell } });
    if (snapshots === 1) {
      // 11 is missing.
      conn.send({ type: "event", subscription: sub, sequence: 12, previous: 11, body: { kind: "shell", changes: [] } });
    }
  };
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const view = client.shell();
  await view.until(() => snapshots === 2);
  assert.equal(view.sequence, 10);
  client.close();
});

test("events fold into the view in order", async () => {
  const f = await fake();
  f.onFrame = (conn, frame) => {
    if (frame.type !== "request" || frame.body.method !== "subscribe") return;
    const subscription = frame.body.subscription;
    conn.send({ type: "response", id: frame.id, body: { kind: "subscribed", resumed: false } });
    conn.send({ type: "snapshot", subscription, sequence: null, body: { kind: "shell", ...emptyShell } });
    conn.send({
      type: "event",
      subscription,
      sequence: 1,
      body: { kind: "shell", changes: [{ kind: "project_upserted", project: project("02", "b") }] },
    });
    conn.send({
      type: "event",
      subscription,
      sequence: 2,
      previous: 1,
      body: { kind: "shell", changes: [{ kind: "project_upserted", project: project("01", "a") }] },
    });
    conn.send({
      type: "event",
      subscription,
      sequence: 3,
      previous: 2,
      body: { kind: "shell", changes: [{ kind: "something_new" } as never] },
    });
  };
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const view = client.shell();
  const shell = await view.reached(3);
  assert.deepEqual(
    shell.projects.map((p) => p.title),
    ["a", "b"],
  );
  client.close();
});

test("a server that goes silent is left, and the client reconnects", async () => {
  const f = await fake();
  f.heartbeatMs = 50;
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const first: FakeConn = f.conns[0]!;
  // Stop answering anything on the first connection.
  first.socket.pause();
  await f.connections(2);
  await new Promise<void>((r) =>
    client.status.state === "connected" ? r() : client.onStatus((s) => s.state === "connected" && r()),
  );
  client.close();
});

test("a view of another log is dropped, not shown as this server's", async () => {
  const f = await fake();
  serveShell(
    f,
    () => ({ ...emptyShell, projects: [project("01", "old")] }),
    () => 4,
  );
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const view = client.shell();
  await view.until((s) => s.projects.length === 1);
  const values: Array<ShellSnapshot | undefined> = [];
  view.onChange((v) => values.push(v.value));
  f.logId = "0190a000-0000-7000-8000-000000000099";
  serveShell(
    f,
    () => emptyShell,
    () => null,
  );
  f.conns[0]!.socket.destroy();
  await view.until((s, v) => v.sync === "live" && s.projects.length === 0);
  assert.ok(values.includes(undefined), "the old log's value was cleared");
  client.close();
});

test("a bridge route uses a command's standard input and output", async () => {
  const f = await fake();
  f.onFrame = (conn, frame) => {
    if (frame.type === "request")
      conn.send({ type: "response", id: frame.id, body: { kind: "unsubscribed" } as never });
  };
  const bridge = new URL("./fixtures/bridge.mjs", import.meta.url).pathname;
  const client = await connect({ routes: [{ kind: "bridge", command: [process.execPath, bridge, f.path] }] });
  assert.equal(client.hello?.server, "fake");
  assert.match(client.status.state === "connected" ? client.status.route : "", /bridge\.mjs/);
  client.close();
});

test("a bridge that fails says why", async () => {
  await assert.rejects(
    connect({ routes: [{ kind: "bridge", command: ["sh", "-c", "echo no route to host >&2; exit 255"] }] }),
    (e: unknown) => e instanceof BotdError && e.code === "unreachable" && /no route to host/.test(e.message),
  );
});

test("routes are tried in order, and nothing answering anywhere is unreachable", async () => {
  const f = await fake();
  const client = await connect({
    routes: [
      { kind: "socket", path: `${f.dir}/nothing.sock` },
      { kind: "tcp", address: "example:7443" },
      { kind: "socket", path: f.path },
    ],
  });
  assert.equal(client.hello?.server, "fake");
  client.close();
  await assert.rejects(
    connect({ routes: [{ kind: "socket", path: `${f.dir}/nothing.sock` }] }),
    (e: unknown) => e instanceof BotdError && e.code === "unreachable",
  );
});

test("a server that refuses the hello is not retried on another route", async () => {
  const f = await fake();
  // A server that answers the hello with an error.
  const { createServer } = await import("node:net");
  const path = `${f.dir}/refuse.sock`;
  const server = createServer((s) => {
    const json = Buffer.from(JSON.stringify({ type: "error", code: "version_mismatch", message: "Update botd." }));
    const head = Buffer.alloc(4);
    head.writeUInt32BE(json.length);
    s.end(Buffer.concat([head, json]));
  });
  await new Promise<void>((r) => server.listen(path, r));
  await assert.rejects(
    connect({
      routes: [
        { kind: "socket", path },
        { kind: "socket", path: f.path },
      ],
    }),
    (e: unknown) => e instanceof BotdError && e.code === "version_mismatch",
  );
  server.close();
});

test("an autostart command that cannot run is unreachable, not a crash", async () => {
  const f = await fake();
  await assert.rejects(
    connect({ routes: [{ kind: "socket", path: `${f.dir}/none.sock` }], autostart: [`${f.dir}/no-such-botd`] }),
    (e: unknown) => e instanceof BotdError && e.code === "unreachable" && /Cannot run/.test(e.message),
  );
});

test("a command answered unavailable is sent again after a pause, not in a tight loop", async () => {
  const f = await fake();
  let sent = 0;
  f.onFrame = (conn, frame) => {
    if (frame.type !== "request") return;
    sent++;
    if (sent < 4) return conn.send({ type: "error", id: frame.id, code: "unavailable", message: "Not yet." });
    conn.send({ type: "response", id: frame.id, body: { kind: "capture_stored", capture: "c", bot: "b" } });
  };
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const answer = await client.command({ method: "capture", text: "x" });
  assert.equal(answer.capture, "c");
  assert.equal(sent, 4);
  client.close();
});

test("a server that never answers a command gives up after retryFor", async () => {
  const f = await fake();
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  await assert.rejects(
    client.command({ method: "capture", text: "x" }, { retryFor: 200 }),
    (e: unknown) => e instanceof BotdError && e.code === "outcome_unknown" && Boolean(e.commandId),
  );
  client.close();
});

test("an answer to a subscribe the view has since replaced does not mark it live", async () => {
  const f = await fake();
  const stream = { id: "t", version: 0 };
  let subs = 0;
  f.highWater = 9;
  f.onFrame = (conn, frame) => {
    if (frame.type !== "request" || frame.body.method !== "subscribe") return;
    subs++;
    const subscription = frame.body.subscription;
    if (frame.body.after != null) {
      // As botd does when it cannot replay: a resync, then an answer that says resumed.
      conn.send({ type: "resync", subscription, reason: "behind" });
      conn.send({ type: "response", id: frame.id, body: { kind: "subscribed", resumed: true } });
      return;
    }
    conn.send({ type: "response", id: frame.id, body: { kind: "subscribed", resumed: false } });
    const sequence = subs === 1 ? 5 : 9;
    setTimeout(
      () => conn.send({ type: "snapshot", subscription, sequence, body: { kind: "thread", stream } }),
      subs === 1 ? 0 : 200,
    );
  };
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  const view = client.thread("t");
  await view.reached(5);
  f.conns[0]!.socket.destroy();
  await view.until((_, v) => v.sync === "live" && f.conns.length === 2);
  assert.equal(view.sequence, 9, "live only once the new snapshot arrived");
  client.close();
});

for (const change of ["role", "log", "server", "route", "neither"]) {
  test(`thread reconnect when ${change} changes`, { timeout: 3000 }, async (t) => {
    const f = await fake();
    const next = change === "route" ? await fake() : f;
    next.highWater = f.highWater = 7;
    const commands: string[] = [];
    const reports: string[] = [];
    const cursors: (number | null | undefined)[] = [];
    next.onFrame = f.onFrame = (conn, frame) => {
      if (frame.type !== "request") return;
      if (frame.body.method === "capture") {
        commands.push(frame.body.command_id);
        if (commands.length === 1) return conn.socket.destroy();
        return conn.send({ type: "response", id: frame.id, body: { kind: "capture_stored", capture: "c", bot: "b" } });
      }
      if (frame.body.method === "report_presence" || frame.body.method === "register_notifier") {
        reports.push(frame.body.method);
        const kind = frame.body.method === "report_presence" ? "presence_reported" : "notifier_registered";
        return conn.send({ type: "response", id: frame.id, body: { kind } });
      }
      if (frame.body.method !== "subscribe") return;
      const { after, subscription } = frame.body;
      cursors.push(after);
      conn.send({ type: "response", id: frame.id, body: { kind: "subscribed", resumed: after != null } });
      if (after == null) {
        conn.send({
          type: "snapshot",
          subscription,
          sequence: 7,
          body: { kind: "thread", stream: { id: "t", version: 1 } },
        });
      }
    };
    const client = await connect({
      routes: [
        { kind: "socket", path: f.path },
        { kind: "socket", path: next.path },
      ],
    });
    t.after(() => client.close());
    const view = client.thread("t");
    const original = await view.reached(7);
    const atConnect: unknown[] = [];
    client.onStatus((status) => {
      if (status.state === "connected") atConnect.push([view.value, view.sequence]);
    });
    await client.request({ method: "report_presence", presence: "focused", viewing: "t" });
    await client.request({ method: "register_notifier" });
    if (change === "route") renameSync(f.path, f.path + ".offline");
    if (change === "server") f.serverName = "other";
    if (change === "role") f.role = "observer";
    if (change === "log") f.logId = "0190a000-0000-7000-8000-000000000099";
    const id = "0193a000-0000-7000-8000-000000000001";
    const command = client.command({ method: "capture", text: "private" }, { id });
    if (change === "neither") await command;
    else
      await assert.rejects(
        command,
        (e: unknown) => e instanceof BotdError && e.code === "outcome_unknown" && e.commandId === id,
      );
    assert.deepEqual(commands, change === "neither" ? [id, id] : [id]);
    await view.until((_, v) => cursors.length === 2 && v.sync === "live");
    assert.deepEqual(reports, ["report_presence", "register_notifier"]);
    assert.deepEqual(atConnect, [change === "neither" ? [original, 7] : [undefined, undefined]]);
    assert.deepEqual(cursors, [undefined, change === "neither" ? 7 : undefined]);
  });
}

test("a refused resubscription clears cached data even with the same role", { timeout: 3000 }, async (t) => {
  const f = await fake();
  f.highWater = 4;
  serveShell(
    f,
    () => ({ ...emptyShell, projects: [project("01", "private")] }),
    () => 4,
  );
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  t.after(() => client.close());
  const view = client.shell();
  await view.reached(4);
  f.onFrame = (conn, frame) => {
    if (frame.type === "request" && frame.body.method === "subscribe") {
      conn.send({ type: "error", id: frame.id, code: "forbidden", message: "Access revoked" });
    }
  };
  f.conns[0]!.socket.destroy();
  await assert.rejects(
    view.until(() => false),
    /Access revoked/,
  );
  assert.equal(view.value, undefined);
  assert.equal(view.sequence, undefined);
  await assert.rejects(
    view.until(() => true),
    /Access revoked/,
  );
});

test("a reconnect after the deadline does not resend the command", { timeout: 3000 }, async (t) => {
  const f = await fake();
  let sends = 0;
  f.onFrame = (conn, frame) => {
    if (frame.type !== "request") return;
    if (frame.body.method === "capture") {
      sends++;
      if (sends === 1) return conn.socket.destroy();
    }
    conn.send({ type: "error", id: frame.id, code: "forbidden", message: "No." });
  };
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  t.after(() => client.close());
  const now = Date.now;
  client.onStatus((status) => {
    if (status.state === "connected") t.mock.method(Date, "now", () => now() + 4000);
  });
  await assert.rejects(
    client.command({ method: "capture", text: "x" }, { retryFor: 2000 }),
    (e: unknown) => e instanceof BotdError && e.code === "outcome_unknown",
  );
  await assert.rejects(client.request({ method: "describe_server" }), /No\./);
  assert.equal(sends, 1);
});

test("a refused hello invalidates stale data before notifying listeners", { timeout: 3000 }, async (t) => {
  const f = await fake();
  serveShell(
    f,
    () => emptyShell,
    () => 7,
  );
  const client = await connect({ routes: [{ kind: "socket", path: f.path }] });
  t.after(() => client.close());
  const view = client.shell();
  await view.reached(7);
  const denied = new Promise<void>((resolve) => {
    client.onStatus((s) => {
      if (s.state === "disconnected" && s.reason === "denied") resolve();
    });
  });
  f.refuseHello = true;
  f.conns[0]!.socket.destroy();
  await denied;
  assert.equal(view.value, undefined);
  assert.equal(view.sequence, undefined);
});
