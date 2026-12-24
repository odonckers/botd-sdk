package botd

import (
	"encoding/json"
	"os"
	"strings"
	"testing"

	"github.com/odonckers/botlib/go/protocol"
)

const fixtureBot protocol.BotId = "00000000-0000-4000-8000-000000000007"

func TestSettingsRoles(t *testing.T) {
	for _, role := range []string{"operator", "observer", "agent"} {
		fake := startFake(t)
		fake.role = role
		fake.onFrame = func(conn *fakeConn, f protocol.ClientFrame) {
			if f.Type != "request" {
				return
			}
			if role != "operator" {
				t.Error("unexpected request")
			}
			conn.send(map[string]any{"type": "error", "id": f.ID, "code": "invalid_config", "message": "private text"})
		}
		c := connectTo(t, fake.routes()...)
		_, err := c.ReadBotSettings(testContext(t), fixtureBot)
		expected := "forbidden"
		if role == "operator" {
			expected = "invalid_config"
		}
		if !IsCode(err, expected) || strings.Contains(err.Error(), "private") {
			t.Fatal("unexpected settings error")
		}
		c.Close()
	}
}

func TestSettingsChoices(t *testing.T) {
	data, err := os.ReadFile("../../testing/contacts/settings-unknown.json")
	if err != nil {
		t.Fatal(err)
	}
	fake := startFake(t)
	fake.onFrame = func(conn *fakeConn, f protocol.ClientFrame) {
		if f.Type != "request" {
			return
		}
		conn.send(map[string]any{"type": "response", "id": f.ID, "body": json.RawMessage(data)})

	}
	c := connectTo(t, fake.routes()...)
	defer c.Close()
	ctx := testContext(t)
	// Only the settings helper tolerates individual unknown controls.
	// A generated request still requires a correctly typed response.
	bot, err := json.Marshal(fixtureBot)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := c.Request(ctx, protocol.RequestBody{Method: "read_bot_settings", Bot: bot}); !IsCode(err, "malformed") {
		t.Fatal("typed request accepted a string in place of a boolean", err)
	}
	form, err := c.ReadBotSettings(ctx, fixtureBot)
	if err != nil || form.AtomicDescriptionAvatar() || form.Avatar == nil || *form.Avatar.Value != "future" || strings.Join(form.Avatar.Choices, ",") != "orbit" {
		t.Fatal("unexpected choices", err)
	}
	path := "file:///private"
	for _, op := range []string{"set_avatar", "set_id", "set_tools"} {
		if !IsCode(c.SaveBotSettings(ctx, form, BotSettingEdit{op, &path}), "invalid_config") {
			t.Fatal(op)
		}
	}
	if !IsCode(c.SaveBotSettings(ctx, form, BotSettingEdit{Op: "clear_description"}), "malformed") {
		t.Fatal("missing acknowledgment")
	}
}

func TestDisposableSettings(t *testing.T) {
	if os.Getenv("SETTINGS_BOT") == "" {
		t.Skip("run live.py --settings")
	}
	version := os.Getenv("CONTACT_VERSION")
	ctx := testContext(t)
	c, err := Connect(ctx, Options{Routes: []Route{SocketRoute(os.Getenv("CONTACT_SOCKET"))}})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	if version == "old" || version == "124" {
		if _, err = c.ReadBotSettings(ctx, fixtureBot); !IsCode(err, "unknown_method") {
			t.Fatal(err)
		}
		return
	}
	read := func() BotSettings {
		f, err := c.ReadBotSettings(ctx, fixtureBot)
		if err != nil {
			t.Fatal(err)
		}
		return f
	}
	if _, err = c.ReadBotSettings(ctx, "00000000-0000-4000-8000-000000000008"); !IsCode(err, "config_conflict") {
		t.Fatal(err)
	}
	form := read()
	save := func(op string, value *string) {
		if err := c.SaveBotSettings(ctx, form, BotSettingEdit{op, value}); err != nil {
			t.Fatal(err)
		}
	}
	if form.Description != nil {
		t.Fatal("expected inherited description")
	}
	empty := ""
	save("set_description", &empty)
	if !IsCode(c.SaveBotSettings(ctx, form, BotSettingEdit{Op: "clear_description"}), "config_conflict") {
		t.Fatal("accepted stale form")
	}
	form = read()
	if form.Description == nil || *form.Description != "" {
		t.Fatal("expected explicit empty")
	}
	save("clear_description", nil)
	form = read()
	if form.Description != nil {
		t.Fatal("expected inherited description")
	}
	if form.AtomicDescriptionAvatar() != (version == "132") {
		t.Fatal("wrong capability")
	}
	text, icon := "Plan the day", "orbit"
	pair := []BotSettingEdit{{"set_avatar", &icon}, {"set_description", &text}}
	if form.AtomicDescriptionAvatar() {
		clear := []BotSettingEdit{{Op: "clear_description"}, {Op: "clear_avatar"}}
		if !IsCode(c.SaveBotSettings(ctx, form, clear[1], pair[0]), "invalid_config") {
			t.Fatal("duplicate accepted")
		}
		if err := c.SaveBotSettings(ctx, form, pair...); err != nil {
			t.Fatal(err)
		}
		if !IsCode(c.SaveBotSettings(ctx, form, clear...), "config_conflict") {
			t.Fatal("stale pair accepted")
		}
		check := func() {
			form = read()
			if form.Description == nil || *form.Description != text || form.Avatar == nil || form.Avatar.Value == nil || *form.Avatar.Value != icon {
				t.Fatal("expected complete pair")
			}
		}
		check()
		long := strings.Repeat("x", 9000)
		if !IsCode(c.SaveBotSettings(ctx, form, clear[1], BotSettingEdit{"set_description", &long}), "invalid_config") {
			t.Fatal("invalid pair accepted")
		}
		check()
		if err := c.SaveBotSettings(ctx, form, clear...); err != nil {
			t.Fatal(err)
		}
		form = read()
		if form.Description != nil || form.Avatar.Value != nil {
			t.Fatal("failed to clear pair")
		}
	} else if !IsCode(c.SaveBotSettings(ctx, form, pair...), "invalid_config") {
		t.Fatal("unsupported batch accepted")
	}
	if version == "127" {
		if form.Avatar != nil {
			t.Fatal("avatar on older server")
		}
		return
	}
	orbit := "orbit"
	save("set_avatar", &orbit)
	form = read()
	if form.Avatar == nil || form.Avatar.Value == nil || *form.Avatar.Value != orbit {
		t.Fatal("wrong avatar")
	}
	save("clear_avatar", nil)
	if read().Avatar.Value != nil {
		t.Fatal("avatar not cleared")
	}
}
