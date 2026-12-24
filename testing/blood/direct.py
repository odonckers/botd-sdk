"""Real sockets and the shared client. No daemon or credentials required."""

import json
import socket
import sys
import tempfile
import time

from botd import encode_frame
from replay import CORPUS, process, step


def frame(conn):
    n = int.from_bytes(conn.recv(4, socket.MSG_WAITALL), "big")
    assert 0 < n <= 16777216
    return json.loads(conn.recv(n, socket.MSG_WAITALL))


def poll(probe, until, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        state = step(probe, "poll")
        if until(state):
            return state
        assert not state["error"], state
    raise AssertionError(state)


def connect(probe, listener):
    step(probe, "open")
    conn, _ = listener.accept()
    conn.settimeout(2)
    assert frame(conn)["type"] == "hello"
    return conn


def run(executable):
    hello, initial, delta1, delta2, record, opened, *_ = map(
        json.loads, CORPUS.read_text().splitlines()
    )
    thread = initial["body"]["stream"]["id"]
    with (
        tempfile.TemporaryDirectory() as home,
        socket.socket(socket.AF_UNIX) as listener,
    ):
        path = home + "/s"
        listener.bind(path)
        listener.listen()
        listener.settimeout(3)
        with process([executable, "--local", path, thread]) as probe:
            with connect(probe, listener) as conn:
                raw = encode_frame(hello)
                conn.sendall(raw[:2])
                assert not step(probe, "poll")["live"]
                conn.sendall(raw[2:])
                poll(probe, lambda s: s["log"])
                assert frame(conn)["body"]["target"]["thread"] == thread
                assert frame(conn)["type"] == "credit"
                conn.sendall(
                    b"".join(
                        map(encode_frame, [initial, delta1, delta2, record, opened])
                    )
                )
                live = poll(probe, lambda s: s["pending"])
                assert live["live"] and not live["streaming"]
            lost = step(probe, "poll")
            assert (
                not lost["live"]
                and not lost["pending"]
                and lost["epoch"] > live["epoch"]
            )
            for change in (
                dict(server="other"),
                dict(log_id="changed"),
                dict(role="guest"),
            ):
                with connect(probe, listener) as conn:
                    conn.sendall(
                        encode_frame(dict(hello, **change)) + encode_frame(initial)
                    )
                    refused = poll(probe, lambda s: s["error"])
                    assert (
                        refused["error"] == "identity_changed" and not refused["live"]
                    )
                    assert conn.recv(1) == b""
            with connect(probe, listener) as conn:
                conn.sendall(encode_frame(dict(hello, heartbeat_ms=100)))
                poll(probe, lambda s: s["log"])
                assert "after" not in frame(conn)["body"]
                assert frame(conn)["type"] == "credit"
                conn.sendall(encode_frame(initial))
                assert poll(probe, lambda s: s["live"])["epoch"] > live["epoch"]
                conn.sendall(b"\0")
                expired = poll(probe, lambda s: s["error"])
                assert expired["error"] == "timeout" and not expired["live"]
                assert frame(conn)["type"] == "heartbeat"
            with connect(probe, listener) as conn:
                conn.sendall(b"\1\0\0\1")
                assert step(probe, "poll")["error"] == "malformed"
        print(
            "PASS direct events, EOF, identity refusal, fresh snapshot, heartbeat, silence and oversize"
        )


if __name__ == "__main__":
    run(sys.argv[1])
