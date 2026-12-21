import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { discoveryCandidate, listContacts, resolveContact } from "../src/index.ts";

test("portable contacts", () => {
  const { saved, bot, thread, cases } = JSON.parse(
    readFileSync(new URL("../../testing/contacts/cases.json", import.meta.url), "utf8"),
  );
  for (const c of cases) {
    const current = {
      ...bot,
      id: c.id ?? bot.id,
      name: c.name ?? bot.name,
      standing_thread: c.noThread ? undefined : bot.standing_thread,
    };
    const candidate = {
      ...thread,
      archived: c.archived ?? false,
      parent: c.worker ? thread.id : undefined,
      task: c.task ? thread.id : undefined,
    };
    const bots = c.missing ? [] : [current];
    if (c.duplicate) bots.push(c.duplicate === "id" ? { ...current, name: "other" } : { ...current, id: thread.id });
    const rows = listContacts(
      c.fingerprint ?? saved.fingerprint,
      c.server,
      { bots, threads: c.absent ? [] : [candidate], decisions: [], projects: [] },
      c.sync ?? "live",
      c.role ?? "operator",
    );
    assert.deepEqual(
      rows.map((r) => r.address),
      c.address ? [c.address] : [],
    );
    assert.equal(rows[0]?.standingThread, c.read ? thread.id : undefined);
    const match = resolveContact(saved, rows);
    assert.equal(!!match, c.found ?? false);
    if (match) assert.deepEqual(match.key, saved);
    for (const row of rows) {
      assert.equal(row.role, c.role ?? "operator");
      assert.equal(row.directoryPolicy, "unknown");
    }
  }
});

test("Rust contacts v1", () => {
  const read = (file: string) =>
    JSON.parse(readFileSync(new URL("../../testing/contacts/" + file, import.meta.url), "utf8"));
  const { daemons, checks } = read("contacts-v1.json");
  const { thread } = read("cases.json");
  const hosts = new Map<string, ReturnType<typeof listContacts>>();
  for (const d of daemons) {
    const a = d.authenticated;
    const shell = {
      bots: [{ id: a.bot, name: a.name, standing_thread: thread.id }],
      threads: [{ ...thread, bot: a.bot }],
      projects: [],
      decisions: [],
    };
    const rows = listContacts(a.fingerprint, a.server, shell, "live", a.role);
    assert.equal(rows[0]?.address, d.address);
    assert.equal(rows[0]?.standingThread, thread.id);
    assert.equal(rows[0]?.role === "operator", d.may_send);
    hosts.set(a.server, rows);
  }
  for (const c of checks) {
    const row = resolveContact(hosts.get(c.saved)![0]!.key!, hosts.get(c.connected)!);
    assert.equal(row?.role === "operator" ? "resolve" : row ? "forbidden" : "wrong_daemon", c.expect);
  }
});

test("private discovery hints are untrusted and expire", () => {
  const { now, valid, invalid } = JSON.parse(
    readFileSync(new URL("../../testing/contacts/discovery.json", import.meta.url), "utf8"),
  );
  for (const data of valid) {
    const bytes = Buffer.from(data);
    const hint = discoveryCandidate(bytes, now);
    assert.deepEqual(hint, JSON.parse(data));
    assert.equal(discoveryCandidate(bytes, hint!.expires_at), undefined);
  }
  for (const data of invalid) assert.equal(discoveryCandidate(Buffer.from(data), now), undefined, data);
});
