// Prints botd's sessions, then a line each time one changes.
//
//   node --experimental-strip-types examples/sessions.ts [host]
import { connect } from "../src/index.ts";

const client = await connect({ host: process.argv[2], name: "sessions example" });
console.log(`connected to ${client.hello?.server} as ${client.hello?.role}`);

for await (const view of client.shell()) {
  if (view.sync !== "live" || !view.value) continue;
  for (const thread of view.value.threads) console.log(`${thread.status.padEnd(8)} ${thread.title}`);
  console.log("--");
}
