"""A client for botd's wire protocol: connect to botd on this machine or another, keep live
views of its sessions, bots and tasks, and send commands."""

from .client import Client, Status, connect
from .contacts import Contact, ContactKey, list_contacts, resolve_contact, session_contacts
from .directory import DirectoryContact
from .discovery import DiscoveryCandidate, discovery_candidate
from .guest import Guest
from .ids import command_id
from .routes import Host, Route, default_config_path, default_socket_path, dial, pick_host, read_hosts
from .settings import AvatarSetting, BotSettingEdit, BotSettings
from .shell import apply_shell_changes
from .thread import Streaming, ThreadState, apply_delta, apply_thread_record, thread_from_snapshot
from .view import Sync, View
from .wire import MAX_FRAME, PROTOCOL, BotdError, FrameReader, encode_frame

__all__ = [
    "MAX_FRAME",
    "PROTOCOL",
    "AvatarSetting",
    "BotSettingEdit",
    "BotSettings",
    "BotdError",
    "Client",
    "Contact",
    "ContactKey",
    "DirectoryContact",
    "DiscoveryCandidate",
    "FrameReader",
    "Guest",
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
    "discovery_candidate",
    "encode_frame",
    "list_contacts",
    "pick_host",
    "read_hosts",
    "resolve_contact",
    "session_contacts",
    "thread_from_snapshot",
]
