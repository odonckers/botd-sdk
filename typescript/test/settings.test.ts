import assert from "node:assert/strict";
import { test } from "node:test";
import { connect } from "../src/index.ts";
import { FakeServer } from "./fake.ts";

const local = (path: string) => connect({ routes: [{ kind: "socket", path }] });
const bot = "00000000-0000-4000-8000-000000000007";

test("only operators request settings and error text stays private", async () => {
  for (const role of ["observer", "agent", "operator"] as const) {
    const fake = await FakeServer.start();
    fake.role = role;
    const client = await local(fake.path);
    fake.onFrame = (conn, f) => {
      if (f.type !== "request") return;
      assert.equal(role, "operator");
      conn.send({ type: "error", id: f.id, code: "invalid_config", message: "private text" });
    };
    try {
      await assert.rejects(client.readBotSettings(bot), {
        code: role === "operator" ? "invalid_config" : "forbidden",
        message: /^(?!.*private)/,
      });
    } finally {
      client.close();
      await fake.stop();
    }
  }
});

test("offer known choices only and require a save acknowledgment", async () => {
  const fake = await FakeServer.start();
  const client = await local(fake.path);
  const body = {
    kind: "bot_settings",
    settings: { bot, description: null, revision: "opaque", avatar: { value: "future", choices: ["orbit", "future"] } },
  };
  fake.onFrame = (conn, f) => {
    if (f.type === "request") conn.send({ type: "response", id: f.id, body: body as never });
  };
  try {
    const form = await client.readBotSettings(bot);
    assert.deepEqual(form.avatar, { value: "future", choices: ["orbit"] });
    for (const op of ["set_avatar", "set_id", "set_tools"])
      await assert.rejects(client.saveBotSettings(form, { op, value: "file:///private" } as never), {
        code: "invalid_config",
      });
    await assert.rejects(client.saveBotSettings(form, { op: "clear_description" }), { code: "malformed" });
  } finally {
    client.close();
    await fake.stop();
  }
});

test("disposable settings", { skip: !process.env.SETTINGS_BOT }, async () => {
  const client = await local(process.env.CONTACT_SOCKET!);
  const version = process.env.CONTACT_VERSION;
  try {
    if (version === "old" || version === "124") {
      await assert.rejects(client.readBotSettings(bot), { code: "unknown_method" });
      return;
    }
    await assert.rejects(client.readBotSettings("00000000-0000-4000-8000-000000000008"), { code: "config_conflict" });
    let form = await client.readBotSettings(bot);
    assert.equal(form.description, null);
    await client.saveBotSettings(form, { op: "set_description", value: "" });
    await assert.rejects(client.saveBotSettings(form, { op: "clear_description" }), { code: "config_conflict" });
    form = await client.readBotSettings(bot);
    assert.equal(form.description, "");
    await client.saveBotSettings(form, { op: "clear_description" });
    form = await client.readBotSettings(bot);
    assert.equal(form.description, null);
    if (version === "127") {
      assert.equal(form.avatar, undefined);
      return;
    }
    await client.saveBotSettings(form, { op: "set_avatar", value: "orbit" });
    form = await client.readBotSettings(bot);
    assert.equal(form.avatar?.value, "orbit");
    await client.saveBotSettings(form, { op: "clear_avatar" });
    assert.equal((await client.readBotSettings(bot)).avatar?.value, null);
  } finally {
    client.close();
  }
});
