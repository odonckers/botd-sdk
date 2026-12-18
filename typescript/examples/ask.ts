// Starts a session in a folder, sends it a message, and prints the reply as
// it streams.
//
//   node --experimental-strip-types examples/ask.ts <folder> <message>
import { resolve } from "node:path";
import { commandId, connect } from "../src/index.ts";

const [folder = ".", text = "Say hello."] = process.argv.slice(2);
const client = await connect({ name: "ask example" });

const project = commandId();
const root = resolve(folder);
await client.command({ method: "project_command", project, command: { type: "create", root, title: root } });

const { defaults } = await client.request({ method: "describe_server" });
const thread = commandId();
await client.command({
  method: "thread_command",
  thread,
  command: {
    type: "create",
    project,
    title: text.slice(0, 60),
    profile: defaults.profile!,
    model: defaults.model,
    permission_mode: defaults.permission_mode,
  },
});
const turn = commandId();
await client.command({
  method: "thread_command",
  thread,
  command: { type: "send_message", turn, item: commandId(), message: { text } },
});

let printed = 0;
for await (const view of client.thread(thread)) {
  const t = view.value?.stream.thread;
  const reply = [
    ...(t?.items ?? []).flatMap((i) =>
      "harness" in i.content && i.content.harness.kind === "assistant_message" && i.turn === turn
        ? [i.content.harness.text]
        : [],
    ),
    ...(view.value?.streaming ?? [])
      .filter((s) => s.turn === turn && s.channel === "assistant_text")
      .map((s) => s.text),
  ].join("\n\n");
  process.stdout.write(reply.slice(printed));
  printed = reply.length;
  if (t?.turns.find((x) => x.id === turn)?.state.phase === "settled") break;
}
console.log();
client.close();
