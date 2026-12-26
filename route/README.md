# Open a configured SSH bridge

Build this source preview to open one trusted SSH bridge on macOS or Linux. The check below rejects a missing alias without starting SSH or writing [Wire](https://botd.sh/specs/wire/) bytes.

## Build and test

From the repository root with Blood 0.0.22 and Clang 16+, expect `Missing host refused` after the build.

```sh
cd route
blood pkg fetch
blood check
blood test --engine vm
blood lint
blood build botroute.main --dev -o ./botlib-route
(
  set -e
  XDG_CONFIG_HOME=$(mktemp -d)
  export XDG_CONFIG_HOME
  code=0
  ./botlib-route --host missing > "$XDG_CONFIG_HOME/wire" || code=$?
  test "$code" = 2
  test ! -s "$XDG_CONFIG_HOME/wire"
  echo "Missing host refused"
)
```

The nested workspace pins the first-party TOML package in `package.lock`. Pin the repository commit when consuming this executable.

## Select a route

The opener replaces itself with SSH. Your app owns the pipes, deadlines and cleanup. Use a trusted [botd config](https://botd.sh/configuration/) at `$XDG_CONFIG_HOME/botd/config.toml` when the environment variable is absolute, otherwise `$HOME/.config/botd/config.toml`. The file must be regular, at most 1 MiB and not a symlink. Only the selected host's routes determine the argv. This example matches the shape written by `botd host add --ssh synthetic.example.invalid nas`. The reserved example destination is for testing only.

```toml
[hosts.nas]
routes = [{ kind = "bridge", command = ["ssh", "synthetic.example.invalid", "botd", "bridge"] }]
```

Spawn the built executable by absolute path with separate arguments `["--host", "nas"]`. Connect its stdin and stdout to the Wire client and keep stderr separate. Pass the same alias to the [shared client’s resolver](../blood/README.md#resolve-a-standing-thread). Wait for the authenticated management snapshot and matching standing thread before enabling input. Discard the link on EOF, failure or a change of route. Never retry on the local socket.

- Exactly one route is required. The only accepted commands are the four-element arrays for `ssh DEST botd bridge` and the explicitly configured older `ssh DEST bot bridge`. There is no executable search, alias interpolation or local shell evaluation. The remote command words are fixed.
- Host aliases and destination components allow ASCII letters, digits, dots, underscores and hyphens. Each component has 1–253 bytes and cannot start with a dot or hyphen. The destination may include one separate user prefix ending in `@`. Configure ports or IPv6 using a trusted SSH alias.
- The executable calls `/usr/bin/ssh` with strict host key checking and batch mode. Provision trust separately. SSH configuration, known hosts and the SSH agent are part of the trusted transport. The opener passes only HOME and SSH_AUTH_SOCK when present. It never pairs devices, imports private keys or opens TCP routes itself.
- Usage, missing config, malformed TOML, unknown hosts, unsupported commands and ambiguous routes exit 2 with no protocol output. Failure to execute SSH exits 1. After exec the process has SSH's status. A bridge may close after a write without an answer. Reconcile the original command on that daemon.

## Qualification and rollback

Offline tests check the route policy. Qualify each deployment against its trusted SSH endpoint for host key rejection, agent isolation, remote bridge availability, binary framing, timeouts and transport loss. For paired TCP keep using the existing trusted credential and TLS implementation. Roll back by removing the opener from the caller and restoring its previous explicitly configured transport. This package changes no host configuration or stored data.
