import json
import os
from pathlib import Path

import pytest

import botd


async def local(path):
    return await botd.connect(routes=[{"kind": "socket", "path": path}])


async def test_directory_avatars(fake):
    fixture = json.loads((Path(__file__).parents[2] / "testing/contacts/botline-avatar-cases.json").read_text())
    client = await local(fake.path)
    try:
        for case in fixture["cases"]:
            address = case["request"].get("address", "").replace("@home", "@fake") or None

            def answer(conn, frame, case=case, address=address):
                if frame["type"] == "request":
                    assert frame["body"] == (
                        {"method": "resolve_contact", "address": address} if address else {"method": "list_contacts"}
                    )
                    conn.send({"type": "response", "id": frame["id"], "body": case["response"]})

            fake.on_frame = answer
            rows = await client.contact_directory(address)
            assert rows is not None
            icon = "unavailable" if not rows else "initials" if case["reduced_motion"] else rows[0].avatar or "initials"
            assert icon == case["expected_without_poster"]
        row = (await client.contact_directory("chief@fake"))[0]
        fake.on_frame = lambda conn, f: conn.send(
            {"type": "response", "id": f["id"], "body": {"kind": "contacts", "entries": []}}
        )
        with pytest.raises(botd.BotdError) as failure:
            await client.contact_thread(row)
        assert failure.value.code == "unavailable"
        fake.on_frame = lambda conn, f: conn.send(
            {"type": "error", "id": f["id"], "code": "forbidden", "message": "denied"}
        )
        with pytest.raises(botd.BotdError) as failure:
            await client.contact_directory()
        assert failure.value.code == "forbidden"
    finally:
        client.close()


@pytest.mark.skipif(not os.getenv("CONTACT_SOCKET"), reason="requires disposable directory")
async def test_disposable_directory():
    client = await local(os.environ["CONTACT_SOCKET"])
    try:
        version = os.environ["CONTACT_VERSION"]
        rows = await client.contact_directory()
        if version == "old":
            assert rows is None
            return
        server = client.hello["server"]
        assert [r.address for r in rows] == ["chief@" + server]
        assert rows[0].avatar == ("orbit" if version == "123" else None)
        assert await client.contact_directory("hid@" + server) == []
        row = (await client.contact_directory("hidden@" + server))[0]
        assert row.avatar == ("blink" if version == "123" else None)
        target = await client.contact_thread(row)
        view = await client.subscribe_contact(row)
        opened = await view.until(lambda _: True, live=True)
        assert opened.thread["id"] == target
    finally:
        client.close()


async def test_observer_cannot_send_or_reuse_selection(fake):
    fake.role = "observer"
    response = json.loads((Path(__file__).parents[2] / "testing/contacts/botline-avatar-cases.json").read_text())[
        "cases"
    ][0]["response"]
    fake.on_frame = lambda conn, f: conn.send({"type": "response", "id": f["id"], "body": response})
    client, other = await local(fake.path), await local(fake.path)
    try:
        row = (await client.contact_directory())[0]
        assert row.role == "observer"
        with pytest.raises(botd.BotdError) as failure:
            await client.contact_thread(row)
        assert failure.value.code == "forbidden"
        with pytest.raises(botd.BotdError) as failure:
            await other.subscribe_contact(row)
        assert failure.value.code == "unavailable"
    finally:
        client.close()
        other.close()
