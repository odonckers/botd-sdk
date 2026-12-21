package botd

import (
	"context"
	"encoding/json"
	"slices"
	"strings"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// BotSettings holds one operator's saved projection. Nil Description means inherited.
// A nil Avatar means the server did not offer the control.
type BotSettings struct {
	Bot         protocol.BotId
	Description *string
	Avatar      *AvatarSetting
	session     <-chan struct{}
	revision    string
	owner       protocol.BotId
	offered     []string
	atomic      bool
}

// AtomicDescriptionAvatar reports whether both controls can share a single save.
func (s BotSettings) AtomicDescriptionAvatar() bool { return s.atomic }

type AvatarSetting struct {
	Value   *string
	Choices []string
}

// BotSettingEdit contains exactly one operation. Use nil Value for clear operations.
type BotSettingEdit struct {
	Op    string  `json:"op"`
	Value *string `json:"value,omitempty"`
}

func (c *Client) settingsRequest(ctx context.Context, request any, form *BotSettings) (reply, <-chan struct{}, error) {
	c.mu.Lock()
	live := c.live
	c.mu.Unlock()
	if live == nil {
		return reply{}, nil, errorf("not_connected", "No active daemon.")
	}
	if live.hello.Role != protocol.RoleOperator {
		return reply{}, nil, errorf("forbidden", "Operator required.")
	}
	if form != nil && (form.session != live.done || form.Bot != form.owner) {
		return reply{}, nil, errorf("config_conflict", "Read the settings again.")
	}
	response, err := c.exchange(ctx, request, live.done)
	if err != nil {
		if ctx.Err() != nil {
			return reply{}, nil, ctx.Err()
		}
		for _, code := range []string{"unknown_method", "config_conflict", "invalid_config", "forbidden", "unauthenticated", "malformed", "not_found", "too_large"} {
			if IsCode(err, code) {
				return reply{}, nil, errorf(code, "Could not confirm bot settings.")
			}
		}
		return reply{}, nil, errorf("unavailable", "Could not confirm bot settings.")
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.live != live {
		return reply{}, nil, errorf("unavailable", "Connection changed.")
	}
	return response, live.done, nil
}

// ReadBotSettings reads a managed bot by UUID. Older servers return unknown_method.
func (c *Client) ReadBotSettings(ctx context.Context, bot protocol.BotId) (BotSettings, error) {
	response, session, err := c.settingsRequest(ctx, map[string]any{"method": "read_bot_settings", "bot": bot}, nil)
	if err != nil {
		return BotSettings{}, err
	}
	var envelope map[string]json.RawMessage
	var s map[string]json.RawMessage
	invalid := errorf("malformed", "Invalid bot settings response.")
	if response.body.Kind != "bot_settings" || json.Unmarshal(response.raw, &envelope) != nil || json.Unmarshal(envelope["settings"], &s) != nil {
		return BotSettings{}, invalid
	}
	form := BotSettings{owner: bot, session: session}
	if json.Unmarshal(s["bot"], &form.Bot) != nil || form.Bot != bot || json.Unmarshal(s["revision"], &form.revision) != nil || form.revision == "" || json.Unmarshal(s["description"], &form.Description) != nil {
		return BotSettings{}, invalid
	}
	if raw := s["avatar"]; raw != nil && string(raw) != "null" {
		var avatar map[string]json.RawMessage
		var choices []json.RawMessage
		form.Avatar = &AvatarSetting{}
		if json.Unmarshal(raw, &avatar) != nil || json.Unmarshal(avatar["choices"], &choices) != nil || choices == nil || json.Unmarshal(avatar["value"], &form.Avatar.Value) != nil {
			return BotSettings{}, invalid
		}
		form.atomic = string(s["atomic_description_avatar"]) == "true"
		form.offered = []string{}
		for _, raw := range choices {
			var choice *string
			if json.Unmarshal(raw, &choice) != nil || choice == nil {
				return BotSettings{}, invalid
			}
			switch *choice {
			case "orbit", "blink", "bounce":
				form.offered = append(form.offered, *choice)
			}
		}
		form.Avatar.Choices = slices.Clone(form.offered)
	}
	return form, nil
}

// SaveBotSettings confirms persistence only. Read again after any save attempt.
func (c *Client) SaveBotSettings(ctx context.Context, form BotSettings, edits ...BotSettingEdit) error {
	if len(edits) != 1 && !(len(edits) == 2 && form.atomic) {
		return errorf("invalid_config", "Unsupported bot settings combination.")
	}
	seen := map[string]bool{}
	for _, edit := range edits {
		switch {
		case edit.Op == "set_description" && edit.Value != nil:
		case edit.Op == "clear_description" && edit.Value == nil:
		case edit.Op == "set_avatar" && edit.Value != nil && slices.Contains(form.offered, *edit.Value):
		case edit.Op == "clear_avatar" && edit.Value == nil && form.offered != nil:
		default:
			return errorf("invalid_config", "Unsupported bot setting.")
		}
		_, field, _ := strings.Cut(edit.Op, "_")
		if seen[field] {
			return errorf("invalid_config", "Duplicate field.")
		}
		seen[field] = true
	}
	response, _, err := c.settingsRequest(ctx, map[string]any{"method": "save_bot_settings", "bot": form.Bot, "expected_revision": form.revision, "edits": edits}, &form)
	if err != nil {
		return err
	}
	if response.body.Kind != "bot_settings_saved" {
		return errorf("malformed", "Invalid bot settings response.")
	}
	return nil
}
