"""One authorized projection of a bot's saved settings."""

from dataclasses import dataclass, field
from typing import Literal

from .wire import BotdError


@dataclass(frozen=True, slots=True)
class AvatarSetting:
    value: str | None
    choices: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BotSettings:
    bot: str
    description: str | None
    avatar: AvatarSetting | None
    atomic_description_avatar: bool
    _revision: str = field(repr=False)
    _session: object = field(repr=False)


@dataclass(frozen=True, slots=True)
class BotSettingEdit:
    op: Literal["set_description", "clear_description", "set_avatar", "clear_avatar"]
    value: str | None = None

    def _operation(self, form: BotSettings) -> dict[str, str]:
        if (
            self.op in ("clear_description", "clear_avatar")
            and self.value is None
            and (self.op == "clear_description" or form.avatar is not None)
        ):
            return {"op": self.op}
        if isinstance(self.value, str) and (
            self.op == "set_description"
            or (self.op == "set_avatar" and form.avatar and self.value in form.avatar.choices)
        ):
            return {"op": self.op, "value": self.value}
        raise BotdError("invalid_config", "Unsupported bot setting.")


def snapshot(raw: dict, bot: str, session: object) -> BotSettings:
    invalid = BotdError("malformed", "Invalid bot settings response.")
    form = raw.get("settings")
    if raw.get("kind") != "bot_settings" or not isinstance(form, dict) or form.get("bot") != bot:
        raise invalid
    revision = form.get("revision")
    if not isinstance(revision, str) or not revision or not isinstance(form.get("description", False), str | None):
        raise invalid
    avatar = None
    control = form.get("avatar")
    if control is not None:
        if not isinstance(control, dict) or not isinstance(control.get("value", False), str | None):
            raise invalid
        choices = control.get("choices")
        if not isinstance(choices, list) or not all(isinstance(x, str) for x in choices):
            raise invalid
        avatar = AvatarSetting(control["value"], tuple(x for x in choices if x in ("orbit", "blink", "bounce")))
    atomic = avatar is not None and form.get("atomic_description_avatar") is True
    return BotSettings(bot, form["description"], avatar, atomic, revision, session)
