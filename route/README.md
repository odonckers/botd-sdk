# Open a configured SSH bridge

`botlib-route` is a Blood 0.0.22 executable for macOS and Linux. It opens one explicit SSH route and replaces itself with the system SSH executable. The calling app owns both pipes, the Wire v1 session, deadlines and cleanup. There is no Python runtime or background service.

For a local daemon run `botd bridge` directly. That command always bridges the machine where it runs. To reach a different machine, look up an explicit alias here and run the fixed command there.

## Build and test

From the repository root:

```sh
cd route
blood pkg fetch
blood check
blood test --engine vm
blood lint
blood build botroute.main --dev -o ./botlib-route
```

The nested workspace pins the first-party TOML package in `package.lock`. Building requires Clang 16 or newer. Pin the repository commit when consuming this executable.

## Select a route

Use a trusted botd config at `$XDG_CONFIG_HOME/botd/config.toml` when the environment variable is absolute, otherwise `$HOME/.config/botd/config.toml`. The file must be regular, at most 1 MiB and not a symlink. Only the selected host's routes determine the argv. This example matches the shape written by `botd host add --ssh synthetic.example.invalid nas`. The reserved example destination is for testing only.

```toml
[hosts.nas]
routes = [{ kind = "bridge", command = ["ssh", "synthetic.example.invalid", "botd", "bridge"] }]
```

Spawn the built executable by absolute path with separate arguments `["--host", "nas"]`. Connect its stdin and stdout to the Wire client and keep stderr separate. Pass the same alias to the shared client's resolver. Wait for the authenticated management snapshot and matching standing thread before enabling input. Discard the link on EOF, failure or a change of route. Never retry on the local socket.

- Exactly one route is required. The only accepted commands are the four-element arrays for `ssh DEST botd bridge` and the explicitly configured older `ssh DEST bot bridge`. There is no executable search, alias interpolation or local shell evaluation. The remote command words are fixed.
- Host aliases and destination components allow ASCII letters, digits, dots, underscores and hyphens. Each component has 1–253 bytes and cannot start with a dot or hyphen. The destination may include one separate user prefix ending in `@`. Configure ports or IPv6 using a trusted SSH alias.
- The executable calls `/usr/bin/ssh` with strict host key checking and batch mode. Provision trust separately. SSH configuration, known hosts and the SSH agent are part of the trusted transport. The opener passes only HOME and SSH_AUTH_SOCK when present. It never pairs devices, imports private keys or opens TCP routes itself.
- Usage, missing config, malformed TOML, unknown hosts, unsupported commands and ambiguous routes exit 2 with no protocol output. Failure to execute SSH exits 1. After exec the process has SSH's status. A bridge may close after a write without an answer. Reconcile the original command on that daemon.

## Qualification and rollback

Offline tests check the route policy. Qualify each deployment against its trusted SSH endpoint for host key rejection, agent isolation, remote bridge availability, binary framing, timeouts and transport loss. For paired TCP keep using the existing trusted credential and TLS implementation. The temporary Rust bridge can be replaced when a Blood endpoint independently passes those checks and Wire interoperability. Roll back by removing the opener from the caller and restoring its previous explicitly configured transport. This package changes no host configuration or stored data.
