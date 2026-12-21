import json
import os
from pathlib import Path

import pytest

import botd

BOT = "00000000-0000-4000-8000-000000000007"


async def local(path):
    return await botd.connect(routes=[{"kind": "socket", "path": path}])


@pytest.mark.parametrize("role", ["operator", "observer", "agent"])
async def test_settings_policy(fake, role):
    fake.role = role
    client = await local(fake.path)

    def answer(conn, frame):
        assert role == "operator"
        conn.send({"type": "error", "id": frame["id"], "code": "invalid_config", "message": "private text"})

    fake.on_frame = answer
    try:
        with pytest.raises(botd.BotdError) as error:
            await client.read_bot_settings(BOT)
        assert error.value.code == ("invalid_config" if role == "operator" else "forbidden")
        assert "private" not in str(error.value)
    finally:
        client.close()


async def test_settings_choices(fake):
    client = await local(fake.path)
    body = json.loads((Path(__file__).parents[2] / "testing/contacts/settings-unknown.json").read_text())
    fake.on_frame = lambda conn, f: conn.send({"type": "response", "id": f["id"], "body": body})
    try:
        saved = await client.read_bot_settings(BOT)
        assert not saved.atomic_description_avatar
        assert saved.avatar == botd.AvatarSetting("future", ("orbit",))
        for op in ("set_avatar", "set_id", "set_tools"):
            with pytest.raises(botd.BotdError) as error:
                await client.save_bot_settings(saved, botd.BotSettingEdit(op, "file:///private"))
            assert error.value.code == "invalid_config"
        with pytest.raises(botd.BotdError) as error:
            await client.save_bot_settings(saved, botd.BotSettingEdit("clear_description"))
        assert error.value.code == "malformed"
    finally:
        client.close()


@pytest.mark.skipif(not os.getenv("SETTINGS_BOT"), reason="run live.py --settings")
async def test_disposable_settings():
    client = await local(os.environ["CONTACT_SOCKET"])
    version = os.environ["CONTACT_VERSION"]
    try:
        if version in ("old", "124"):
            with pytest.raises(botd.BotdError) as error:
                await client.read_bot_settings(BOT)
            assert error.value.code == "unknown_method"
            return
        with pytest.raises(botd.BotdError) as error:
            await client.read_bot_settings("00000000-0000-4000-8000-000000000008")
        assert error.value.code == "config_conflict"
        form = await client.read_bot_settings(BOT)
        assert form.description is None
        await client.save_bot_settings(form, botd.BotSettingEdit("set_description", ""))
        with pytest.raises(botd.BotdError) as error:
            await client.save_bot_settings(form, botd.BotSettingEdit("clear_description"))
        assert error.value.code == "config_conflict"
        form = await client.read_bot_settings(BOT)
        assert form.description == ""
        await client.save_bot_settings(form, botd.BotSettingEdit("clear_description"))
        form = await client.read_bot_settings(BOT)
        assert form.description is None
        assert form.atomic_description_avatar == (version == "132")
        edit = botd.BotSettingEdit
        pair = [edit("set_avatar", "orbit"), edit("set_description", "Plan the day")]
        if form.atomic_description_avatar:
            with pytest.raises(botd.BotdError) as error:
                await client.save_bot_settings(form, [edit("clear_avatar"), pair[0]])
            assert error.value.code == "invalid_config"
            await client.save_bot_settings(form, pair)
            clear = [edit("clear_description"), edit("clear_avatar")]
            with pytest.raises(botd.BotdError) as error:
                await client.save_bot_settings(form, clear)
            assert error.value.code == "config_conflict"
            form = await client.read_bot_settings(BOT)
            assert (form.description, form.avatar.value) == ("Plan the day", "orbit")
            with pytest.raises(botd.BotdError) as error:
                await client.save_bot_settings(form, [edit("clear_avatar"), edit("set_description", "x" * 9000)])
            assert error.value.code == "invalid_config"
            form = await client.read_bot_settings(BOT)
            assert (form.description, form.avatar.value) == ("Plan the day", "orbit")
            await client.save_bot_settings(form, clear)
            form = await client.read_bot_settings(BOT)
            assert (form.description, form.avatar.value) == (None, None)
        else:
            with pytest.raises(botd.BotdError) as error:
                await client.save_bot_settings(form, pair)
            assert error.value.code == "invalid_config"
        if version == "127":
            assert form.avatar is None
            return
        await client.save_bot_settings(form, botd.BotSettingEdit("set_avatar", "orbit"))
        form = await client.read_bot_settings(BOT)
        assert form.avatar.value == "orbit"
        await client.save_bot_settings(form, botd.BotSettingEdit("clear_avatar"))
        assert (await client.read_bot_settings(BOT)).avatar.value is None
    finally:
        client.close()
