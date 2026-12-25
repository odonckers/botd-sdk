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
import time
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
    if sys.platform != "darwin" or os.environ.get("TEST_MEMORY") == "1":
        if preferred:
            os.environ["TEST_PREFERRED"] = preferred
        try:
            yield
        finally:
            os.environ.pop("TEST_PREFERRED", None)
        return
    service = os.environ["TEST_SERVICE"]
    if not re.fullmatch(r"sh\.botd\.mac\.test\.[A-Fa-f0-9-]{36}", service):
        raise RuntimeError("Missing disposable Keychain service")
    account = "preferred-server" if preferred else f"{pin}/{bot}"
    try:
        if preferred:
            command = f"add-generic-password -s {service} -a preferred-server -X {preferred.encode().hex()}\n"
            result = subprocess.run(["/usr/bin/security", "-i"], input=command.encode(),
                                    capture_output=True, timeout=10)
            if result.returncode:
                raise RuntimeError("Could not seed disposable Keychain item")
        yield
    finally:
        result = subprocess.run(["/usr/bin/security", "delete-generic-password",
                                 "-s", service, "-a", account], capture_output=True, timeout=10)
        if result.returncode not in (0, 44):
            raise RuntimeError("Could not clean up disposable Keychain item")


@contextmanager
def probe(args, mode):
    with tempfile.TemporaryFile() as log:
        child = subprocess.Popen(args, stdout=log, stderr=log)
        try:
            yield child
            if child.wait(timeout=5):
                raise RuntimeError("probe failed")
        except Exception as error:
            status = child.poll()
            log.seek(0)
            lines = log.read().splitlines()
            allowed = {b"duplicate lookup", b"restore", b"malformed", b"closed", b"keychain",
                       b"unreachable", b"forbidden", b"unauthenticated", b"identity_changed",
                       b"certificate_changed", b"invalid_proof", b"refused", b"missing_account"}
            detail = ", ".join(line.decode() for line in lines if line in allowed) or "pair or save"
            reason = str(error) if isinstance(error, RuntimeError) else type(error).__name__
            state = "running" if status is None else f"exit {status}"
            raise RuntimeError(f"{mode or 'pair'} {reason} ({state}) {detail}") from None
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
        log.seek(0)
        if log.read().splitlines() not in ([], [b"duplicate lookup", b"restore"]):
            raise RuntimeError("unexpected probe output")


def accept(listener, child, stage, timeout=12):
    end = time.monotonic() + timeout
    while child.poll() is None:
        left = end - time.monotonic()
        if left <= 0:
            raise RuntimeError(f"timeout waiting for {stage}")
        listener.settimeout(min(left, 0.1))
        try:
            return listener.accept()[0]
        except TimeoutError:
            pass
    raise RuntimeError(f"stopped before {stage}")


def check_cleanup():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        for script, expected in [
            ("import time; time.sleep(60)", "timeout waiting for restore TLS (running)"),
            ("import sys; print('keychain'); sys.exit(1)", "stopped before restore TLS (exit 1) keychain"),
        ]:
            try:
                with probe([sys.executable, "-c", script], "cleanup") as child:
                    accept(listener, child, "restore TLS", timeout=1)
            except RuntimeError as error:
                assert expected in str(error), str(error)
                assert child.returncode is not None
            else:
                raise AssertionError("expected failed restore")
    print("stalled and exited probes reaped")


def check(ctx, fp, mode, alternate):
    def proof(side):
        return hmac.digest(b"7KQ2M9XD4TRBHC0W", f"botd-pair-{side}:".encode() + fp, "sha256").hex()

    with socket.create_server(("127.0.0.1", 0)) as listener:
        pin = "0" * 64 if mode == "certificate_changed" else fp.hex()
        port = listener.getsockname()[1]
        preferred = None
        if mode == "preferred":
            preferred = json.dumps(dict(host="127.0.0.1", port=port, fingerprint=pin, token=TOKEN,
                                        server="nas", device="desk-2", role="observer"))
        with disposable(pin, BOT, preferred), probe([sys.argv[1], str(port), pin, mode], mode) as proc:
            for i in ([2] if preferred else range(3)):
                stage = ("pair TLS", "token TLS", "restore TLS")[i]
                sock = accept(listener, proc, stage)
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
                        if mode == "early_beat":
                            send(conn, type="heartbeat")
                            break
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
                    assert req["id"] == 1
                    if mode in ("guest", "preferred") or i == 1:
                        send(conn, type="heartbeat")
                        send(conn, type="heartbeat")
                    if i == 1 and mode == "beats_only":
                        start = time.monotonic()
                        conn.settimeout(0.25)
                        while time.monotonic() - start < 13:
                            try:
                                if conn.recv(1) == b"":
                                    break
                                raise AssertionError("unexpected client frame")
                            except TimeoutError:
                                send(conn, type="heartbeat")
                        assert 9 <= time.monotonic() - start < 13
                        break
                    if i == 1 and mode in ("wrong_error", "contact_refused"):
                        send(conn, type="error", id=2 if mode == "wrong_error" else 1,
                             code="unauthenticated" if mode == "wrong_error" else "forbidden", message=TOKEN)
                        break
                    if i == 1 and mode == "wrong_id":
                        send(conn, type="response", id=2, body=dict(kind="contacts", entries=[entry]))
                        break
                    send(conn, type="response", id=req["id"],
                         body=dict(kind="contacts", entries=[] if i == 2 and mode == "forbidden" else [entry]))
                    if i == 2 and mode in ("", "guest"):
                        assert receive(conn) == {"type": "heartbeat"}
                        send(conn, type="heartbeat")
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
        check_cleanup()
        for case in ["early_beat", "wrong_id", "wrong_error", "contact_refused", "beats_only",
                     "certificate_changed", "invalid_code", "invalid_proof", "unauthenticated",
                     "identity_changed", "forbidden", "malformed", "guest", "preferred",
                     "role_changed", "changed_on_restore", ""]:
            check(context, digest, case, alternate)
