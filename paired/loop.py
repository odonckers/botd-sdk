import hashlib
import hmac
import json
import os
import re
from contextlib import contextmanager
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

BOT = "01900000-0000-7000-8000-000000000012"
LOG = "01900000-0000-7000-8000-000000000013"
TOKEN = "bdt_" + "b" * 64


def send(conn, **obj):
    data = json.dumps(obj).encode()
    conn.sendall(struct.pack(">I", len(data)) + data)


def receive(conn):
    size, = struct.unpack(">I", exact(conn, 4))
    return json.loads(exact(conn, size))


def exact(conn, size):
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        assert chunk
        data += chunk
    return data


@contextmanager
def disposable(pin, bot, preferred=None):
    if sys.platform != "darwin":
        if preferred:
            os.environ["TEST_PREFERRED"] = preferred
        yield
        os.environ.pop("TEST_PREFERRED", None)
        return
    service = os.environ["TEST_SERVICE"]
    if not re.fullmatch(r"sh\.botd\.mac\.test\.[A-Fa-f0-9-]{36}", service):
        raise RuntimeError("Missing disposable Keychain service")
    account = "preferred-server" if preferred else f"{pin}/{bot}"
    if preferred:
        subprocess.run(["/usr/bin/security", "add-generic-password", "-s", service,
                        "-a", account, "-w", preferred], check=True)
    try:
        yield
    finally:
        result = subprocess.run(["/usr/bin/security", "delete-generic-password",
                                 "-s", service, "-a", account], capture_output=True)
        if result.returncode not in (0, 44):
            raise RuntimeError("Could not clean up disposable Keychain item")


def check(ctx, fp, mode, alternate):
    def proof(side):
        return hmac.digest(b"7KQ2M9XD4TRBHC0W", f"botd-pair-{side}:".encode() + fp, "sha256").hex()

    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(5)
        pin = "0" * 64 if mode == "certificate_changed" else fp.hex()
        port = listener.getsockname()[1]
        preferred = None
        if mode == "preferred":
            preferred = json.dumps(dict(host="127.0.0.1", port=port, fingerprint=pin, token=TOKEN,
                                        server="nas", device="desk-2", role="observer"))
        with disposable(pin, BOT, preferred), subprocess.Popen([sys.argv[1], str(port), pin, mode]) as proc:
            for i in ([2] if preferred else range(3)):
                try:
                    sock, _ = listener.accept()
                except TimeoutError:
                    raise RuntimeError((i, proc.poll()))
                sock.settimeout(5)
                if mode == "certificate_changed" or (i == 2 and mode == "changed_on_restore"):
                    if i == 2:
                        ctx = alternate
                    try:
                        with ctx.wrap_socket(sock, server_side=True) as conn:
                            assert not conn.recv(1)
                    except ssl.SSLError as error:
                        assert "ALERT" in str(error)
                    break
                with ctx.wrap_socket(sock, server_side=True) as conn:
                    assert conn.version() == "TLSv1.3"
                    frame = receive(conn)
                    assert frame["protocol"] == 1 and frame["type"] == "hello"
                    hello = dict(type="hello", protocol=1, server="nas", role="guest" if mode == "guest" else "observer",
                                 log_id=LOG, high_water=42, heartbeat_ms=10000)
                    if mode == "guest":
                        del hello["high_water"]
                        hello["log_id"] = f"01900000-0000-7000-8000-{i+1:012}"
                    if not i:
                        assert "token" not in frame
                        assert frame["pair"] == dict(name="desk", proof=proof("client"))
                        if mode == "invalid_code":
                            send(conn, type="error", code=mode, message="refused")
                            break
                        send(conn, **hello, paired=dict(device="desk-2", token=TOKEN,
                             proof=proof("client" if mode == "invalid_proof" else "server")))
                        if mode == "invalid_proof":
                            break
                        continue
                    assert frame["token"] == TOKEN and "pair" not in frame
                    if i == 2 and mode == "unauthenticated":
                        send(conn, type="error", code=mode, message="revoked")
                        break
                    if i == 2 and mode == "role_changed":
                        hello["role"] = "operator"
                        send(conn, **hello)
                        break
                    if i == 2 and mode == "malformed":
                        conn.sendall(struct.pack(">I", 0xFFFFFFFF))
                        break
                    send(conn, **hello)
                    req = receive(conn)
                    assert req["body"] == dict(method="resolve_contact", address="chief@nas")
                    entry = dict(id=BOT, name="chief")
                    if i == 2 and mode == "identity_changed":
                        entry["id"] = LOG
                    send(conn, type="response", id=req["id"],
                         body=dict(kind="contacts", entries=[] if i == 2 and mode == "forbidden" else [entry]))
                    if i == 2 and mode in ("", "guest"):
                        assert receive(conn) == {"type": "heartbeat"}
                        send(conn, type="heartbeat")
            assert proc.wait(timeout=5) == 0, (mode, proc.returncode)
    print(mode or "paired and reconnected")


def certificate(directory):
    cert = Path(directory) / "cert"
    key = Path(directory) / "key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-subj", "/CN=botd", "-keyout", key, "-out", cert], check=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context, hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).digest()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        context, digest = certificate(directory)
        alternate, _ = certificate(directory)
        for case in ["certificate_changed", "invalid_code", "invalid_proof", "unauthenticated",
                     "identity_changed", "forbidden", "malformed", "guest", "preferred",
                     "role_changed", "changed_on_restore", ""]:
            check(context, digest, case, alternate)
