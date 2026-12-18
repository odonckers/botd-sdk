"""Routes to a botd server, from `[hosts]` in botd's config.toml, and opening them."""

from __future__ import annotations

import asyncio
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .wire import BotdError

Route = dict[str, Any]
"""One way to reach a server, as `[hosts.<name>].routes` writes it:

- `{"kind": "socket", "path": ...}`: a local socket. No path means this machine's default socket.
- `{"kind": "bridge", "command": [...]}`: a command whose standard input and output become the
  connection, such as `["ssh", "nas", "bot", "bridge"]`.
- `{"kind": "tcp", "address": ...}`: a server's TCP listener, which needs pairing. Not supported
  yet: this package skips it and tries the next route.
"""


@dataclass(frozen=True)
class Host:
    """A server this client can reach, from `[hosts.<name>]`."""

    name: str
    routes: list[Route]
    default: bool = False


@dataclass
class Link:
    """The byte stream a route opened."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    describe: str
    process: asyncio.subprocess.Process | None = None
    stderr_tail: str = ""
    _drain: asyncio.Task[None] | None = None

    def close(self) -> None:
        if not self.writer.is_closing():
            self.writer.close()
        if self.process and self.process.returncode is None:
            self.process.kill()


def _xdg(env: Mapping[str, str], name: str) -> str | None:
    """An XDG directory variable, which counts only when it is an absolute path, as botd reads it."""
    value = env.get(name)
    return value if value and os.path.isabs(value) else None


def default_socket_path(env: Mapping[str, str] | None = None, home: str | None = None) -> str:
    """The local socket, by the same rule botd uses: `$XDG_RUNTIME_DIR/botd/server.sock`, else
    `$XDG_STATE_HOME/botd/run/server.sock`, where `XDG_STATE_HOME` is `~/.local/state` on every platform."""
    env = os.environ if env is None else env
    home = home or str(Path.home())
    runtime = _xdg(env, "XDG_RUNTIME_DIR")
    if runtime:
        return os.path.join(runtime, "botd", "server.sock")
    state = _xdg(env, "XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    return os.path.join(state, "botd", "run", "server.sock")


def default_config_path(env: Mapping[str, str] | None = None, home: str | None = None) -> str:
    """botd's config.toml: `$XDG_CONFIG_HOME/botd/`, where `XDG_CONFIG_HOME` is `~/.config`."""
    env = os.environ if env is None else env
    home = home or str(Path.home())
    return os.path.join(_xdg(env, "XDG_CONFIG_HOME") or os.path.join(home, ".config"), "botd", "config.toml")


def read_hosts(path: str | None = None) -> list[Host]:
    """Reads the hosts in config.toml. A missing file has none but `local`, which always exists
    and reaches this machine's socket unless the file gives it other routes."""
    path = path or default_config_path()
    try:
        with open(path, "rb") as f:
            config = tomllib.load(f)
    except FileNotFoundError:
        config = {}
    tables = dict(config.get("hosts") or {})
    tables.setdefault("local", {})
    hosts = []
    for name, table in tables.items():
        routes = _parse_routes(table["routes"], f"{path}: hosts.{name}.routes") if "routes" in table else []
        if not routes and name == "local":
            routes = [{"kind": "socket"}]
        if not routes:
            raise BotdError("invalid_config", f"{path}: hosts.{name}.routes is required.")
        hosts.append(Host(name, routes, table.get("default") is True))
    defaults = [h.name for h in hosts if h.default]
    if len(defaults) > 1:
        raise BotdError("invalid_config", f"{path}: {' and '.join(defaults)} are both the default host.")
    return hosts


def _parse_routes(value: Any, where: str) -> list[Route]:
    if not isinstance(value, list):
        raise BotdError("invalid_config", f"{where} must be an array of route tables.")
    routes = []
    for i, r in enumerate(value):
        kind = r.get("kind") if isinstance(r, dict) else None
        command = r.get("command") if isinstance(r, dict) else None
        if kind == "socket" and isinstance(r.get("path", ""), str):
            routes.append({"kind": "socket", "path": r["path"]} if r.get("path") else {"kind": "socket"})
        elif kind == "bridge" and isinstance(command, list) and command and all(isinstance(c, str) for c in command):
            routes.append({"kind": "bridge", "command": command})
        elif kind == "tcp" and isinstance(r.get("address"), str):
            routes.append({"kind": "tcp", "address": r["address"]})
        else:
            raise BotdError("invalid_config", f"{where}[{i}] is not a socket, bridge or tcp route.")
    return routes


def pick_host(hosts: list[Host], name: str | None = None) -> Host:
    """Picks the host named `name`, else the one marked `default`, else `local`."""
    if name:
        found = next((h for h in hosts if h.name == name), None)
    else:
        found = next((h for h in hosts if h.default), None) or next((h for h in hosts if h.name == "local"), None)
    if not found:
        names = ", ".join(h.name for h in hosts)
        raise BotdError("unreachable", f"No host named {name} in config.toml. It has {names}.")
    return found


async def dial(route: Route) -> Link:
    """Opens a route. Raises `unreachable` when nothing answers there."""
    kind = route.get("kind")
    if kind == "socket":
        path = route.get("path") or default_socket_path()
        try:
            reader, writer = await asyncio.open_unix_connection(path, limit=2**25)
        except (FileNotFoundError, ConnectionRefusedError):
            raise BotdError("unreachable", f"Nothing answers at {path}.") from None
        except OSError as e:
            raise BotdError("unreachable", f"{path}: {e}") from None
        return Link(reader, writer, path)
    if kind == "bridge":
        return await _dial_bridge(route["command"])
    if kind == "tcp":
        raise BotdError("unreachable", f"{route['address']}: tcp routes are not supported by this package yet.")
    raise BotdError("unreachable", f"Unknown route kind {kind}.")


async def _dial_bridge(command: list[str]) -> Link:
    """Runs the bridge command and uses its standard input and output. Its standard error is
    kept, so a bridge that fails can say why."""
    describe = " ".join(command)
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=2**25,
        )
    except OSError as e:
        raise BotdError("unreachable", f"Cannot run `{describe}`: {e}") from None
    assert process.stdin and process.stdout and process.stderr
    link = Link(process.stdout, process.stdin, describe, process)
    stderr = process.stderr

    async def drain() -> None:
        while chunk := await stderr.read(4096):
            link.stderr_tail = (link.stderr_tail + chunk.decode(errors="replace"))[-2000:]

    link._drain = asyncio.ensure_future(drain())
    return link


async def bridge_error(link: Link) -> str:
    """Why a bridge stopped: its last lines of standard error, or its exit status."""
    process = link.process
    if not process:
        return ""
    try:
        await asyncio.wait_for(process.wait(), 1)
        if link._drain:
            await asyncio.wait_for(link._drain, 1)
    except TimeoutError:
        pass
    return link.stderr_tail.strip() or f"exited with status {process.returncode}"
