"""Exercise the native Blood transport against isolated Unix sockets."""

import json
import socket
import subprocess
import sys
import tempfile
import time


def check(executable, mode):
    with (
        tempfile.TemporaryDirectory() as home,
        socket.socket(socket.AF_UNIX) as listener,
    ):
        path = home + "/s"
        listener.bind(path)
        listener.listen()
        listener.settimeout(5)
        with subprocess.Popen([executable, "--socket", path, mode]) as child:
            try:
                with listener.accept()[0] as conn:
                    conn.settimeout(3)
                    if mode == "stall":
                        assert child.wait(timeout=3) == 0
                        assert conn.recv(1)
                    else:
                        size = int.from_bytes(conn.recv(4, socket.MSG_WAITALL), "big")
                        assert 0 < size < 512
                        assert (
                            json.loads(conn.recv(size, socket.MSG_WAITALL))["type"]
                            == "hello"
                        )
                        time.sleep(0.15)
                        conn.sendall(b"x")
                assert child.wait(timeout=3) == 0
            finally:
                if child.poll() is None:
                    child.kill()
        print("PASS", mode)


if __name__ == "__main__":
    for path in ("relative", "/" + "x" * 256):
        subprocess.run(
            [sys.argv[1], "--socket", path, "invalid"], check=True, timeout=3
        )
    for case in ("timeout-data-eof", "stall"):
        check(sys.argv[1], case)
