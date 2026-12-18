// A bridge for tests: joins this process's standard input and output to a
// local socket, as `bot bridge` does over SSH.
import { createConnection } from "node:net";

const socket = createConnection(process.argv[2]);
process.stdin.pipe(socket);
socket.pipe(process.stdout);
socket.on("close", () => process.exit(0));
process.stdin.on("end", () => socket.end());
