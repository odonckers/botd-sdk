# Paired Wire on macOS

Use Blood 0.0.22 and OpenSSL 3. The `paired` library depends on the Git-pinned `botlib` Wire v1 package. Add it to a consumer with

```blood
Dep {
    name: "paired"
    source: .Git { url: "https://github.com/odonckers/botlib.git", rev: "<reviewed commit>", path: "paired/wire" }
    allow_ffi: true
}
```

Run `blood pkg lock` and commit the lock. Link OpenSSL 3 in the app build and include its libraries in the signed distribution. The adapter also links Security and CoreFoundation. A release build must resolve those libraries on the target Mac.

## Open one account

Run on a dedicated OS thread. Keep the session on that thread, with one active connection per thread. The resolver, TLS and Keychain calls are synchronous. Provide `paired.Platform` at the application boundary. Only use the high-level session operations.

- `paired.matches(uri, pin)` checks a Wire pairing URI. Require the full lowercase SHA-256 fingerprint of the server certificate from a trusted source. An optional URI fingerprint must match. Never log the URI or code.
- `paired.pair_uri(uri, pin, deviceName, address, bot)` pairs once. For separate fields use `paired.pair(host, port, pin, code, deviceName, address, bot)` with an unbracketed host and a `u16` port. Supply the exact qualified address and the selected stable bot UUID. A botd pairing link alone has no bot identity.
- `paired.connect(pin, bot)` opens a saved account. There is no automatic selection, replacement or retry.
- `paired.connect_preferred(binding)` reads Oxi's existing `sh.botd.mac` / `preferred-server` generic password for a known observer or operator contact. Pass a `paired.Binding` with `fingerprint`, `device`, `log_id`, `address` and `bot` from that selection. No fallback to this account occurs.

Each open returns a `paired.Session`. Only use it when `error` is empty. Read `server`, `device`, `role`, `log_id` and `bot` from this session. The role is valid only while connected. Keep grants on the daemon. A bot selection does not limit an operator token's server-wide privileges.

The transport has sent the authenticated hello and completed request 1 for `resolve_contact`. For a compatible `botlib.client.Client`, call `start()` for its state transition, discard its outbound hello and feed `session.hello.view_of()` once. Write the resulting bytes with `session.write(bytes)`. Feed subsequent framed bytes from `session.read()`. An empty read without an error is an idle poll (250 ms). Send heartbeats on the negotiated interval and close after three missed beats. Partial frames have a ten-second deadline. A false write leaves the outcome uncertain. Never replay it automatically. Call `session.close()` on the same thread before replacing the session.

Clear the live view and queued actions on every loss. Check `error` before doing more I/O.

| Result | Caller action |
| --- | --- |
| `unauthenticated` | Stop reconnecting. Wire gives the same result for an unknown or revoked token. |
| `closed`, `unreachable` | A lost connection alone cannot establish revocation. A new connection must authenticate again. |
| `identity_changed`, `certificate_changed`, `forbidden` | Stop and verify the selection and its current access. |
| `account_exists` | Leave the account intact. No code was sent on a successful preflight lookup. |
| `keychain` | Stop. Access or insertion failed. If botd already issued a token, review the new device on the server. |
| Other nonempty error | Stop and surface the failure. Never fall back to an unverified endpoint. |

## Trust and persistence

The [Wire TCP contract](https://github.com/odonckers/botd/blob/f0bc20bdfbe795d1fd988acab8b53ae98baa9f4c/docs/specs/wire/tcp.md) uses a pinned self-signed leaf. OpenSSL verifies the DER digest during the TLS 1.3 handshake. HMAC-SHA256 covers the side-specific label and the 32 certificate digest bytes. The client verifies the server proof, opens a second pinned connection with the issued token and requires exactly one matching directory entry before saving. During contact resolution, heartbeats share the 10-second reply deadline. A response or refusal must match request ID 1. A wrong ID is `malformed`, and deadline expiry is `closed`. Every restore rechecks the server, role, address, UUID and log. A guest gets an isolated new log each time. Discard prior guest state.

New generic passwords use service `sh.botd.mac`, account `<fingerprint>/<bot UUID>` and `kSecAttrAccessibleWhenUnlockedThisDeviceOnly`. JSON fields are `host`, numeric `port`, `fingerprint`, `token`, `device`, `server`, `role`, `log_id`, `bot` and `address`. Only insertion is supported. A duplicate, including a concurrent insertion, cannot overwrite an account. This package has no replacement or deletion API. Linux production builds refuse storage.

## Verify

From this directory on macOS with Clang 16+, Python 3.11+, Blood and Homebrew OpenSSL 3 installed, run

```sh
unset BOTD_BIN
blood pkg fetch && blood check && blood lint
sh verify.sh --memory && sh verify.sh
```

On macOS the harness discovers OpenSSL with `brew --prefix openssl@3`. Set `OPENSSL_PREFIX` to use a different installation. For a consumer build, run `python3 /path/to/paired/with_openssl.py blood build <entry> --release` from the consumer workspace. The helper wraps `BLOOD_CC` (default `clang`) for that command only. It passes explicit include and library paths because Blood can strip `CPATH` and `LIBRARY_PATH` from compiler subprocesses. Linux keeps its default search paths unless given a prefix.

Both runs build a release probe in scratch and use synthetic TLS loopback fixtures. `--memory` replaces storage only in that copy. The default on macOS uses a new `sh.botd.mac.test.<UUID>` Keychain service and deletes only the fixture accounts. Linux always uses memory. Leave Keychain access controls unchanged.

A timeout before restore TLS means the probe has yet to reconnect. Check the last stage (`pair or save`, `duplicate lookup` or `restore`). If only the Keychain run stalls, investigate storage access at that stage. An exited probe reports its status and known errors. The harness kills and reaps stalled probes before cleanup. If cleanup fails, inspect only the printed disposable service in Keychain Access.

For the live check set `BOTD_BIN` to an absolute path to the combined botd executable built at [the schema pin](../protocol/SOURCE) or the TCP contract revision above. Put PostgreSQL 16+ tools on PATH and run `sh verify.sh` again. The script starts botd in a fresh home with a loopback listener and a local operator socket. It pairs an observer, restores it, revokes it locally and checks the next token hello. No model is invoked.
