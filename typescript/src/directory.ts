import { BotdError } from "./wire.ts";

/** A transient authorized directory entry. Socket and bridge sessions have no TLS pin. */
export interface DirectoryContact {
  readonly bot: string;
  readonly address: string;
  readonly role: "operator" | "observer";
  readonly standingThread?: string;
  readonly avatar?: "orbit" | "blink" | "bounce";
}

const label = /^[a-z0-9-]{1,64}$/;
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;

export function directoryRequest(server: string, address?: string) {
  if (!label.test(server)) throw new BotdError("malformed", "Invalid server name.");
  if (address === undefined) return { method: "list_contacts" };
  const parts = address.split("@");
  if (parts.length !== 2 || !parts.every((p) => label.test(p)))
    throw new BotdError("malformed", "Expected bot@server.");
  if (parts[1] !== server) return;
  return { method: "resolve_contact", address };
}

export function directoryRows(
  raw: unknown,
  server: string,
  role: DirectoryContact["role"],
  address?: string,
): DirectoryContact[] {
  const invalid = new BotdError("malformed", "Invalid directory response.");
  if (
    !raw ||
    typeof raw !== "object" ||
    !("kind" in raw) ||
    raw.kind !== "contacts" ||
    !("entries" in raw) ||
    !Array.isArray(raw.entries) ||
    (address !== undefined && raw.entries.length > 1)
  )
    throw invalid;
  const ids = new Set<string>(),
    names = new Set<string>();
  return raw.entries.map((entry) => {
    if (!entry || typeof entry !== "object") throw invalid;
    const { id, name, standing_thread: thread, avatar } = entry;
    if (
      typeof id !== "string" ||
      !uuid.test(id) ||
      typeof name !== "string" ||
      !label.test(name) ||
      name === "person" ||
      name === "botd" ||
      ids.has(id) ||
      names.has(name) ||
      (thread != null && (typeof thread !== "string" || !uuid.test(thread))) ||
      (avatar != null && typeof avatar !== "string")
    )
      throw invalid;
    const display = name + "@" + server;
    if (address !== undefined && address !== display) throw invalid;
    ids.add(id);
    names.add(name);
    return Object.freeze({
      bot: id,
      address: display,
      role,
      standingThread: thread ?? undefined,
      avatar: avatar === "orbit" || avatar === "blink" || avatar === "bounce" ? avatar : undefined,
    });
  });
}
