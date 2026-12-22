// A stand-in botd server on a temporary socket, for tests of what a real
// server rarely does on cue: dropping a connection mid-command, going
// silent, or changing its log.
import { mkdtempSync, rmSync } from "node:fs";
import { createServer, type Server, type Socket } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { FrameReader } from "../src/wire.ts";
import type { ClientFrame, ServerFrame } from "../src/types.ts";

export type FakeConn = { socket: Socket; send(frame: ServerFrame): void; frames: ClientFrame[] };

export class FakeServer {
  readonly dir = mkdtempSync(join(tmpdir(), "botd-sdk-fake-"));
  readonly path = join(this.dir, "s.sock");
  readonly conns: FakeConn[] = [];
  serverName = "fake";
  refuseHello = false;
  logId = "0190a000-0000-7000-8000-000000000000";
  highWater: number | null = null;
  role: "operator" | "observer" | "agent" = "operator";
  heartbeatMs = 10_000;
  /** Called with each frame after the hello. */
  onFrame: (conn: FakeConn, frame: ClientFrame) => void = () => {};
  private server: Server;
  private waiters: Array<() => void> = [];

  private constructor() {
    this.server = createServer((socket) => this.accept(socket));
  }

  static async start(): Promise<FakeServer> {
    const fake = new FakeServer();
    await new Promise<void>((r) => fake.server.listen(fake.path, r));
    return fake;
  }

  private accept(socket: Socket): void {
    const reader = new FrameReader();
    const conn: FakeConn = {
      socket,
      frames: [],
      send: (frame) => {
        const json = Buffer.from(JSON.stringify(frame));
        const head = Buffer.alloc(4);
        head.writeUInt32BE(json.length);
        if (!socket.destroyed) socket.write(Buffer.concat([head, json]));
      },
    };
    let greeted = false;
    socket.on("error", () => {});
    socket.on("data", (chunk: Buffer) => {
      for (const frame of reader.push(chunk) as ClientFrame[]) {
        if (!greeted && frame.type === "hello") {
          greeted = true;
          this.conns.push(conn);
          if (this.refuseHello) {
            conn.send({ type: "error", code: "forbidden", message: "denied" });
            this.waiters.splice(0).forEach((w) => w());
            continue;
          }
          conn.send({
            type: "hello",
            protocol: 1,
            server: this.serverName,
            log_id: this.logId,
            high_water: this.highWater,
            role: this.role,
            heartbeat_ms: this.heartbeatMs,
          });
          this.waiters.splice(0).forEach((w) => w());
          continue;
        }
        conn.frames.push(frame);
        this.onFrame(conn, frame);
      }
    });
  }

  /** Resolves once `n` connections have said hello. */
  async connections(n: number): Promise<FakeConn> {
    while (this.conns.length < n) await new Promise<void>((r) => this.waiters.push(r));
    return this.conns[n - 1]!;
  }

  async stop(): Promise<void> {
    for (const c of this.conns) c.socket.destroy();
    await new Promise((r) => this.server.close(r));
    rmSync(this.dir, { recursive: true, force: true });
  }
}
