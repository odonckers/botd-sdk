import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { connect } from "../src/index.ts";
import { FakeServer } from "./fake.ts";

const local = (path: string) => connect({ routes: [{ kind: "socket", path }] });

test("directory avatars come only from authorized responses", async () => {
  const fixture = JSON.parse(
    readFileSync(new URL("../../testing/contacts/botline-avatar-cases.json", import.meta.url), "utf8"),
  );
  const fake = await FakeServer.start();
  const client = await local(fake.path);
  try {
    for (const c of fixture.cases) {
      const address = c.request.address?.replace("@home", "@fake");
      fake.onFrame = (conn, frame) => {
        if (frame.type !== "request") return;
        assert.deepEqual(frame.body, address ? { method: "resolve_contact", address } : { method: "list_contacts" });
        conn.send({ type: "response", id: frame.id, body: c.response });
      };
      const rows = await client.contactDirectory(address);
      assert.ok(rows);
      const icon = !rows.length ? "unavailable" : c.reduced_motion ? "initials" : (rows[0]?.avatar ?? "initials");
      assert.equal(icon, c.expected_without_poster);
    }
    const [row] = (await client.contactDirectory("chief@fake"))!;
    fake.onFrame = (conn, f) => {
      if (f.type === "request")
        conn.send({ type: "response", id: f.id, body: { ...fixture.cases[0].response, entries: [] } });
    };
    await assert.rejects(client.contactThread(row!), { code: "unavailable" });
    fake.onFrame = (conn, f) => {
      if (f.type === "request") conn.send({ type: "error", id: f.id, code: "forbidden", message: "denied" });
    };
    await assert.rejects(client.contactDirectory(), { code: "forbidden" });
  } finally {
    client.close();
    await fake.stop();
  }
});

test("disposable directory", { skip: !process.env.CONTACT_SOCKET }, async () => {
  const client = await local(process.env.CONTACT_SOCKET!);
  try {
    const version = process.env.CONTACT_VERSION;
    const rows = await client.contactDirectory();
    if (version === "old") {
      assert.equal(rows, undefined);
      return;
    }
    const host = client.hello!.server;
    assert.deepEqual(
      rows?.map((r) => r.address),
      ["chief@" + host],
    );
    assert.equal(rows?.[0]?.avatar, version === "123" ? "orbit" : undefined);
    assert.deepEqual(await client.contactDirectory("hid@" + host), []);
    const row = (await client.contactDirectory("hidden@" + host))?.[0];
    assert.ok(row);
    assert.equal(row.avatar, version === "123" ? "blink" : undefined);
    const target = await client.contactThread(row);
    const view = await client.subscribeContact(row);
    const opened = await view.until((_, v) => v.sync === "live");
    assert.equal(opened.stream.thread?.id, target);
  } finally {
    client.close();
  }
});

test("an observer cannot send or reuse a selection on a second client", async () => {
  const fake = await FakeServer.start();
  fake.role = "observer";
  const client = await local(fake.path),
    other = await local(fake.path);
  try {
    const response = JSON.parse(
      readFileSync(new URL("../../testing/contacts/botline-avatar-cases.json", import.meta.url), "utf8"),
    ).cases[0].response;
    fake.onFrame = (conn, f) => {
      if (f.type === "request") conn.send({ type: "response", id: f.id, body: response });
    };
    const [row] = (await client.contactDirectory())!;
    assert.equal(row?.role, "observer");
    await assert.rejects(client.contactThread(row!), { code: "forbidden" });
    await assert.rejects(other.subscribeContact(row!), { code: "unavailable" });
  } finally {
    client.close();
    other.close();
    await fake.stop();
  }
});
