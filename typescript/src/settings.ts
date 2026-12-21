import { BotdError } from "./wire.ts";

type Avatar = "orbit" | "blink" | "bounce";

export interface BotSettings {
  readonly atomicDescriptionAvatar: boolean;
  readonly bot: string;
  readonly description: string | null;
  readonly avatar?: { readonly value: string | null; readonly choices: readonly Avatar[] };
}

export type BotSettingEdit =
  | { op: "clear_description" | "clear_avatar" }
  | { op: "set_description"; value: string }
  | { op: "set_avatar"; value: Avatar };

export function operation(form: BotSettings, edit: BotSettingEdit) {
  switch (edit?.op) {
    case "set_description":
      if (typeof edit.value === "string") return { op: edit.op, value: edit.value };
      break;
    case "set_avatar":
      if (form.avatar?.choices.includes(edit.value)) return { op: edit.op, value: edit.value };
      break;
    case "clear_description":
      if (!("value" in edit)) return { op: edit.op };
      break;
    case "clear_avatar":
      if (form.avatar && !("value" in edit)) return { op: edit.op };
  }
  throw new BotdError("invalid_config", "Unsupported bot setting.");
}

export function settingsSnapshot(raw: unknown, bot: string) {
  const invalid = new BotdError("malformed", "Invalid bot settings response.");
  if (
    !raw ||
    typeof raw !== "object" ||
    !("kind" in raw) ||
    raw.kind !== "bot_settings" ||
    !("settings" in raw) ||
    !raw.settings ||
    typeof raw.settings !== "object"
  )
    throw invalid;
  const { bot: id, description, revision, avatar } = raw.settings as Record<string, unknown>;
  if (
    bot !== id ||
    typeof revision !== "string" ||
    !revision ||
    (description !== null && typeof description !== "string")
  )
    throw invalid;
  if (avatar == null) return { form: Object.freeze({ bot, description, atomicDescriptionAvatar: false }), revision };
  if (typeof avatar !== "object" || !("value" in avatar) || !("choices" in avatar)) throw invalid;
  const { value, choices } = avatar;
  if (
    (value !== null && typeof value !== "string") ||
    !Array.isArray(choices) ||
    !choices.every((v) => typeof v === "string")
  )
    throw invalid;
  const offered = choices.filter((v): v is Avatar => v === "orbit" || v === "blink" || v === "bounce");
  return {
    form: Object.freeze({
      bot,
      description,
      atomicDescriptionAvatar:
        "atomic_description_avatar" in raw.settings && raw.settings.atomic_description_avatar === true,
      avatar: Object.freeze({ value, choices: Object.freeze(offered) }),
    }),
    revision,
  };
}
