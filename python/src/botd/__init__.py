"""A client for botd's wire protocol: connect to botd on this machine or another, keep live
views of its sessions, bots and tasks, and send commands."""

from .client import Client, Status, connect
from .ids import command_id
from .routes import Host, Route, default_config_path, default_socket_path, dial, pick_host, read_hosts
from .shell import apply_shell_changes
from .thread import Streaming, ThreadState, apply_delta, apply_thread_record, thread_from_snapshot
from .view import Sync, View
from .wire import MAX_FRAME, PROTOCOL, BotdError, FrameReader, encode_frame

__all__ = [
    "MAX_FRAME",
    "PROTOCOL",
    "BotdError",
    "Client",
    "FrameReader",
    "Host",
    "Route",
    "Status",
    "Streaming",
    "Sync",
    "ThreadState",
    "View",
    "apply_delta",
    "apply_shell_changes",
    "apply_thread_record",
    "command_id",
    "connect",
    "default_config_path",
    "default_socket_path",
    "dial",
    "encode_frame",
    "pick_host",
    "read_hosts",
    "thread_from_snapshot",
]
