import re

import pytest

from botd import (
    BotdError,
    FrameReader,
    apply_shell_changes,
    apply_thread_record,
    command_id,
    default_socket_path,
    encode_frame,
    pick_host,
    read_hosts,
    thread_from_snapshot,
)


def test_frames_split_across_chunks_and_joined_in_one_are_read_whole():
    a = encode_frame({"type": "heartbeat"})
    b = encode_frame({"type": "request", "id": 1, "body": {"method": "describe_server"}})
    both = a + b
    reader = FrameReader()
    assert reader.push(both[:3]) == []
    assert reader.push(both[3 : len(a) + 5]) == [{"type": "heartbeat"}]
    assert reader.push(both[len(a) + 5 :]) == [{"type": "request", "id": 1, "body": {"method": "describe_server"}}]


def test_a_frame_over_16_mib_is_refused():
    with pytest.raises(BotdError) as error:
        FrameReader().push((16 * 1024 * 1024 + 1).to_bytes(4, "big"))
    assert error.value.code == "malformed"


def test_command_ids_are_version_7_and_sort_by_time():
    early, late = command_id(1_700_000_000_000), command_id(1_700_000_000_001)
    assert re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", early)
    assert early < late


def test_the_default_socket_follows_xdg_and_ignores_relative_paths():
    assert default_socket_path({"XDG_RUNTIME_DIR": "/run/u"}, "/h") == "/run/u/botd/server.sock"
    assert default_socket_path({"XDG_STATE_HOME": "/s"}, "/h") == "/s/botd/run/server.sock"
    assert default_socket_path({"XDG_RUNTIME_DIR": "rel"}, "/h") == "/h/.local/state/botd/run/server.sock"


def config(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    return str(path)


def test_with_no_config_the_only_host_is_local(tmp_path):
    hosts = read_hosts(str(tmp_path / "none.toml"))
    assert [(h.name, h.routes) for h in hosts] == [("local", [{"kind": "socket"}])]
    assert pick_host(hosts).name == "local"


def test_hosts_and_routes_are_read_and_the_default_host_is_picked(tmp_path):
    hosts = read_hosts(
        config(
            tmp_path,
            """
[hosts.home]
default = true
routes = [
  { kind = "bridge", command = ["ssh", "home-mac", "bot", "bridge"] },
  { kind = "tcp", address = "home-mac.tailnet.ts.net:7443" },
]

[hosts.local]
autostart = false
""",
        )
    )
    home = pick_host(hosts)
    assert home.name == "home"
    assert home.routes[0] == {"kind": "bridge", "command": ["ssh", "home-mac", "bot", "bridge"]}
    assert pick_host(hosts, "local").routes == [{"kind": "socket"}]
    with pytest.raises(BotdError, match="No host named nas"):
        pick_host(hosts, "nas")


def test_a_route_that_is_not_one_of_the_three_kinds_is_an_error(tmp_path):
    with pytest.raises(BotdError, match=r"hosts.x.routes\[0\]"):
        read_hosts(config(tmp_path, '[hosts.x]\nroutes = [{ kind = "bridge" }]\n'))
    two = '[hosts.a]\ndefault = true\nroutes = [{ kind = "socket" }]\n[hosts.b]\ndefault = true\nroutes = [{ kind = "socket" }]\n'
    with pytest.raises(BotdError, match="both the default host"):
        read_hosts(config(tmp_path, two))


def project(id):
    return {"id": id, "title": id, "root": f"/{id}", "created_at": 0}


def test_shell_rows_are_kept_in_id_order_replaced_and_removed_by_id():
    shell = {"projects": [], "threads": [], "decisions": []}
    shell = apply_shell_changes(shell, [{"kind": "project_upserted", "project": project(i)} for i in "bac"])
    assert [p["id"] for p in shell["projects"]] == ["a", "b", "c"]
    shell = apply_shell_changes(
        shell,
        [
            {"kind": "project_upserted", "project": {**project("b"), "title": "B"}},
            {"kind": "project_removed", "project": "a"},
        ],
    )
    assert [p["title"] for p in shell["projects"]] == ["B", "c"]
    assert apply_shell_changes(shell, [{"kind": "from_the_future"}]) == shell


def record(version, event=None):
    return {"version": version, "command": "c", "recorded_at": 0, "event": event}


def test_thread_gaps_unreadable_events_and_inbox_events():
    state = thread_from_snapshot({"id": "t", "version": 3})
    assert apply_thread_record(state, record(5)) is None
    assert apply_thread_record(state, record(4)).stream["version"] == 4
    created = apply_thread_record(
        thread_from_snapshot({"id": "t", "version": 0}),
        record(
            1,
            {
                "type": "thread_created",
                "project": "p",
                "title": "t",
                "profile": "c",
                "model": {"model": "m"},
                "permission_mode": "auto",
            },
        ),
    )
    assert created.thread["title"] == "t"
    inbox = record(2, {"type": "inbox_queued", "item": "i", "source": {"kind": "person"}, "text": "hi"})
    assert apply_thread_record(created, inbox) is None
    newer = apply_thread_record(created, record(2, {"type": "from_the_future"}))
    assert newer.stream["version"] == 2 and newer.thread == {**created.thread, "last_activity_at": 0}
