import { spawn } from "node:child_process";
import { readFile } from "node:fs/promises";
import { createConnection } from "node:net";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";
import type { Readable, Writable } from "node:stream";
import { parse } from "smol-toml";
import { BotdError } from "./wire.ts";

/**
 * One way to reach a server, as `[hosts.<name>].routes` in botd's
 * `config.toml` writes it.
 *
 * - `socket`: a local socket. No `path` means this machine's default socket.
 * - `bridge`: a command whose standard input and output become the
 *   connection, such as `["ssh", "nas", "bot", "bridge"]`.
 * - `tcp`: a server's TCP listener, which needs pairing. Not supported yet:
 *   this package skips it and tries the next route.
 */
export type Route =
  { kind: "socket"; path?: string } | { kind: "bridge"; command: string[] } | { kind: "tcp"; address: string };

/** A server this client can reach, from `[hosts.<name>]`. */
export type Host = { name: string; routes: Route[]; default: boolean };

/** The byte stream a route opened. */
export type Link = { input: Readable; output: Writable; close(): void; describe: string };

type Env = Record<string, string | undefined>;

/**
 * The local socket, by the same rule botd uses:
 * `$XDG_RUNTIME_DIR/botd/server.sock`, else `$XDG_STATE_HOME/botd/run/server.sock`,
 * where `XDG_STATE_HOME` is `~/.local/state` by default on every platform.
 */
export function defaultSocketPath(env: Env = process.env, home = homedir()): string {
  const runtime = xdg(env.XDG_RUNTIME_DIR);
  if (runtime) return join(runtime, "botd", "server.sock");
  const state = xdg(env.XDG_STATE_HOME) ?? join(home, ".local", "state");
  return join(state, "botd", "run", "server.sock");
}

/** Where botd's `config.toml` is: `$XDG_CONFIG_HOME/botd/`, where `XDG_CONFIG_HOME` is `~/.config` by default. */
export function defaultConfigPath(env: Env = process.env, home = homedir()): string {
  return join(xdg(env.XDG_CONFIG_HOME) ?? join(home, ".config"), "botd", "config.toml");
}

/** An XDG directory variable, which counts only when it is an absolute path, as botd reads it. */
function xdg(value: string | undefined): string | undefined {
  return value && isAbsolute(value) ? value : undefined;
}

/**
 * Reads the hosts in `config.toml`. A missing file has none but `local`,
 * which always exists and reaches this machine's socket unless the file
 * gives it other routes.
 */
export async function readHosts(path = defaultConfigPath()): Promise<Host[]> {
  let text = "";
  try {
    text = await readFile(path, "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
  const config = parse(text) as { hosts?: Record<string, { routes?: unknown; default?: unknown }> };
  const tables = { ...config.hosts };
  tables.local ??= {};
  const hosts = Object.entries(tables).map(([name, table]): Host => {
    const routes = table.routes === undefined ? [] : parseRoutes(table.routes, `${path}: hosts.${name}.routes`);
    if (routes.length === 0 && name === "local") routes.push({ kind: "socket" });
    if (routes.length === 0) throw new BotdError("invalid_config", `${path}: hosts.${name}.routes is required.`);
    return { name, routes, default: table.default === true };
  });
  const defaults = hosts.filter((h) => h.default);
  if (defaults.length > 1) {
    throw new BotdError(
      "invalid_config",
      `${path}: ${defaults.map((h) => h.name).join(" and ")} are both the default host.`,
    );
  }
  return hosts;
}

function parseRoutes(value: unknown, where: string): Route[] {
  if (!Array.isArray(value)) throw new BotdError("invalid_config", `${where} must be an array of route tables.`);
  return value.map((raw, i) => {
    const at = `${where}[${i}]`;
    const r = raw as Record<string, unknown>;
    const strings = (v: unknown) => Array.isArray(v) && v.length > 0 && v.every((s) => typeof s === "string");
    if (r.kind === "socket" && (r.path === undefined || typeof r.path === "string")) {
      return r.path ? { kind: "socket", path: r.path } : { kind: "socket" };
    }
    if (r.kind === "bridge" && strings(r.command)) return { kind: "bridge", command: r.command as string[] };
    if (r.kind === "tcp" && typeof r.address === "string") return { kind: "tcp", address: r.address };
    throw new BotdError("invalid_config", `${at} is not a socket, bridge or tcp route.`);
  });
}

/** Picks the host named `name`, else the one marked `default`, else `local`. */
export function pickHost(hosts: Host[], name?: string): Host {
  const found = name
    ? hosts.find((h) => h.name === name)
    : (hosts.find((h) => h.default) ?? hosts.find((h) => h.name === "local"));
  if (!found) {
    throw new BotdError(
      "unreachable",
      `No host named ${name} in config.toml. It has ${hosts.map((h) => h.name).join(", ")}.`,
    );
  }
  return found;
}

/** Opens a route. Rejects with `unreachable` when nothing answers there. */
export function dial(route: Route, env: Env = process.env): Promise<Link> {
  switch (route.kind) {
    case "socket":
      return dialSocket(route.path || defaultSocketPath(env));
    case "bridge":
      return dialBridge(route.command);
    case "tcp":
      return Promise.reject(
        new BotdError("unreachable", `${route.address}: tcp routes are not supported by this package yet.`),
      );
  }
}

function dialSocket(path: string): Promise<Link> {
  return new Promise((resolve, reject) => {
    const socket = createConnection(path);
    socket.once("error", (error: NodeJS.ErrnoException) => {
      const absent = error.code === "ENOENT" || error.code === "ECONNREFUSED";
      reject(new BotdError("unreachable", absent ? `Nothing answers at ${path}.` : `${path}: ${error.message}`));
    });
    socket.once("connect", () => {
      socket.removeAllListeners("error");
      resolve({ input: socket, output: socket, close: () => socket.destroy(), describe: path });
    });
  });
}

/**
 * Runs the bridge command and uses its standard input and output. Its
 * standard error is kept, so a bridge that fails can say why.
 */
function dialBridge(command: string[]): Promise<Link> {
  const [program, ...args] = command;
  const describe = command.join(" ");
  return new Promise((resolve, reject) => {
    const child = spawn(program!, args, { stdio: ["pipe", "pipe", "pipe"] });
    // Writes to a bridge that has exited fail; the exit handler says why.
    child.stdin.on("error", () => {});
    child.stdout.on("error", () => {});
    let stderr = "";
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk: string) => (stderr = (stderr + chunk).slice(-2000)));
    const link: Link = {
      input: child.stdout,
      output: child.stdin,
      close: () => {
        child.stdin.destroy();
        child.kill();
      },
      describe,
    };
    // A bridge that exits closes stdout; say why with its last error lines.
    child.once("exit", (code, signal) => {
      const why = stderr.trim() || (signal ? `killed by ${signal}` : `exited with status ${code}`);
      child.stdout.destroy(new BotdError("closed", `The bridge \`${describe}\` stopped: ${why}`));
    });
    child.once("error", (error) =>
      reject(new BotdError("unreachable", `Cannot run \`${describe}\`: ${error.message}`)),
    );
    child.once("spawn", () => resolve(link));
  });
}
