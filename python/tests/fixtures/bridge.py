"""A bridge for tests: joins this process's standard input and output to a local socket, as
`bot bridge` does over SSH."""

import os
import socket
import sys
import threading
from pathlib import Path

if len(sys.argv) > 2:
    Path(sys.argv[2]).write_text(str(os.getpid()))

conn = socket.socket(socket.AF_UNIX)
conn.connect(sys.argv[1])


def upstream() -> None:
    while data := sys.stdin.buffer.read1(65536):
        conn.sendall(data)
    conn.shutdown(socket.SHUT_WR)


threading.Thread(target=upstream, daemon=True).start()
while data := conn.recv(65536):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
