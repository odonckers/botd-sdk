import json
from dataclasses import asdict
from pathlib import Path

import botd


def test_contacts():
    data = json.loads((Path(__file__).parents[2] / "testing/contacts/cases.json").read_text())
    saved = botd.ContactKey(**data["saved"])
    for case in data["cases"]:
        bot = dict(data["bot"], id=case.get("id", data["bot"]["id"]), name=case.get("name", "chief"))
        if case.get("noThread"):
            del bot["standing_thread"]
        thread = dict(data["thread"], archived=case.get("archived", False))
        if case.get("worker"):
            thread["parent"] = thread["id"]
        if case.get("task"):
            thread["task"] = thread["id"]
        bots = [] if case.get("missing") else [bot]
        if case.get("duplicate"):
            bots.append(dict(bot, name="other") if case["duplicate"] == "id" else dict(bot, id=thread["id"]))
        rows = botd.list_contacts(
            case.get("fingerprint", saved.fingerprint),
            case["server"],
            {
                "bots": bots,
                "threads": [] if case.get("absent") else [thread],
                "projects": [],
                "decisions": [],
            },
            case.get("sync", "live"),
            case.get("role", "operator"),
        )
        assert [r.address for r in rows] == ([case["address"]] if "address" in case else []), case
        match = botd.resolve_contact(saved, rows)
        assert bool(match) == case.get("found", False), case
        if match:
            assert asdict(match.key) == data["saved"]
        for row in rows:
            assert row.standing_thread == (thread["id"] if case.get("read") else None)
            assert row.role == case.get("role", "operator")
            assert row.directory_policy == "unknown"


def test_rust_contacts_v1():
    root = Path(__file__).parents[2] / "testing/contacts"
    fixture = json.loads((root / "contacts-v1.json").read_text())
    thread = json.loads((root / "cases.json").read_text())["thread"]
    hosts = {}
    for d in fixture["daemons"]:
        a = d["authenticated"]
        shell = {
            "bots": [{"id": a["bot"], "name": a["name"], "standing_thread": thread["id"]}],
            "threads": [dict(thread, bot=a["bot"])],
            "projects": [],
            "decisions": [],
        }
        rows = botd.list_contacts(a["fingerprint"], a["server"], shell, "live", a["role"])
        assert rows[0].address == d["address"]
        assert rows[0].standing_thread == thread["id"]
        assert (rows[0].role == "operator") == d["may_send"]
        hosts[a["server"]] = rows
    for check in fixture["checks"]:
        row = botd.resolve_contact(hosts[check["saved"]][0].key, hosts[check["connected"]])
        assert ("wrong_daemon" if not row else "resolve" if row.role == "operator" else "forbidden") == check["expect"]


def test_private_discovery_hints():
    data = json.loads((Path(__file__).parents[2] / "testing/contacts/discovery.json").read_text())
    for raw in data["valid"]:
        hint = botd.discovery_candidate(raw.encode(), data["now"])
        assert asdict(hint) == json.loads(raw)
        assert botd.discovery_candidate(raw.encode(), hint.expires_at) is None
    for raw in data["invalid"]:
        assert botd.discovery_candidate(raw.encode(), data["now"]) is None, raw
