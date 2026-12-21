import type { ShellSnapshot, ThreadId } from "./types.ts";
import type { Sync } from "./view.ts";

/** Portable reference. Use only a certificate pin verified on this connection. */
export interface ContactKey {
  readonly fingerprint: string;
  readonly bot: string;
}

/** One shell reading. Inventory only. The hello role grants no per-bot permission. */
export interface Contact {
  readonly key?: ContactKey;
  readonly bot: string;
  readonly address: string;
  readonly sync: Sync;
  readonly standingThread?: ThreadId;
  readonly role: "observer" | "operator";
  readonly directoryPolicy: "unknown";
}

const id = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
const botName = /^[a-z0-9-]{1,64}$/;
/** Supply the TLS fingerprint verified by the paired connection on every route. */
export function listContacts(
  fingerprint: string,
  server: string,
  shell: ShellSnapshot | undefined,
  sync: Sync,
  role: string,
): Contact[] {
  if (!/^[0-9a-f]{64}$/.test(fingerprint)) return [];
  return sessionContacts(server, shell, sync, role).map((row) => ({ ...row, key: { fingerprint, bot: row.bot } }));
}

/** Transient inventory for a single authorized session. No durable key. */
export function sessionContacts(server: string, shell: ShellSnapshot | undefined, sync: Sync, role: string): Contact[] {
  if (
    !shell ||
    sync !== "live" ||
    (role !== "observer" && role !== "operator") ||
    typeof server !== "string" ||
    !botName.test(server)
  )
    return [];
  const ids = new Set<string>();
  const names = new Set<string>();
  const rows: Contact[] = [];
  const owners = new Map(
    shell.threads.filter((t) => t.archived === false && t.parent == null && t.task == null).map((t) => [t.id, t.bot]),
  );
  for (const bot of shell.bots ?? []) {
    if (
      ids.has(bot.id) ||
      names.has(bot.name) ||
      !id.test(bot.id) ||
      typeof bot.name !== "string" ||
      !botName.test(bot.name) ||
      bot.name === "person" ||
      bot.name === "botd"
    )
      return [];
    ids.add(bot.id);
    names.add(bot.name);
    const thread = bot.standing_thread;
    const standingThread = thread && id.test(thread) && owners.get(thread) === bot.id ? thread : undefined;
    rows.push({
      bot: bot.id,
      address: `${bot.name}@${server}`,
      sync,
      standingThread,
      role,
      directoryPolicy: "unknown",
    });
  }
  return rows;
}

/** Look up a saved reference in the current live inventory. */
export function resolveContact(saved: ContactKey, rows: readonly Contact[]): Contact | undefined {
  return rows.find(
    (r) =>
      r.sync === "live" && r.key !== undefined && r.key.fingerprint === saved.fingerprint && r.key.bot === saved.bot,
  );
}
