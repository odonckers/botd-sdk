"""Run only against a disposable daemon started here."""

import os
import select
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from loop import disposable, receive, send


def request(conn, call, method, **args):
    send(conn, type="request", id=call, body=dict(method=method, **args))
    response = receive(conn)
    assert response["type"] == "response" and response["id"] == call
    return response["body"]


def exercise(conn):
    send(conn, type="hello", protocol=1, client="paired-test")
    assert receive(conn)["server"] == "nas"
    rows = request(conn, 1, "resolve_contact", address="chief@nas")["entries"]
    assert len(rows) == 1
    invitation = request(conn, 2, "create_pairing_code", role="observer", label="desk")
    host, port = invitation["addresses"][0].split(":")
    assert host == "127.0.0.1"
    args = [sys.argv[1], port, invitation["fingerprint"], "live"]
    with (
        disposable(invitation["fingerprint"], rows[0]["id"]),
        subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as client,
    ):
        client.stdin.write((invitation["code"] + " " + rows[0]["id"]).encode())
        client.stdin.flush()
        if not select.select([client.stderr], [], [], 30)[0]:
            client.kill()
            raise TimeoutError("client did not authenticate")
        status = client.stderr.readline()
        assert status == b"connected\n", status
        result = request(conn, 3, "revoke_device", device="desk")
        assert result["kind"] == "device_revoked"
        client.stdin.write(b"x")
        client.stdin.flush()
        assert client.wait(timeout=8) == 0, client.returncode
        print("botd observer paired, restored, disconnected and rejected after revocation")


with tempfile.TemporaryDirectory() as home:
    env = {"HOME": home, "PATH": str(Path(__file__).parent / "claude") + ":" + os.environ["PATH"]}
    for part in ("config", "data", "state", "cache", "run"):
        path = Path(home, part)
        path.mkdir(mode=0o700)
        env["XDG_RUNTIME_DIR" if part == "run" else f"XDG_{part.upper()}_HOME"] = str(path)
    config = Path(home, "config/botd")
    config.mkdir()
    (config / "config.toml").write_text('[server]\nname = "nas"\nlisten = ["127.0.0.1:0"]\n')
    address = Path(home, "run/botd/server.sock")
    with subprocess.Popen([os.environ["BOTD_BIN"], "serve"], env=env, cwd=home) as server:
        try:
            for _ in range(300):
                if address.exists():
                    break
                assert server.poll() is None
                time.sleep(0.1)
            with socket.socket(socket.AF_UNIX) as local:
                local.settimeout(10)
                local.connect(str(address))
                exercise(local)
        finally:
            server.terminate()
