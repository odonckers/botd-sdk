package botd

import (
	"os"
	"strings"
	"testing"

	"github.com/odonckers/botd-sdk/go/protocol"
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
	fake := startFake(t)
	fake.onFrame = func(conn *fakeConn, f protocol.ClientFrame) {
		if f.Type != "request" {
			return
		}
		form := map[string]any{"bot": fixtureBot, "revision": "opaque", "description": nil, "avatar": map[string]any{"value": "future", "choices": []string{"orbit", "future"}}}
		conn.send(map[string]any{"type": "response", "id": f.ID, "body": map[string]any{"kind": "bot_settings", "settings": form}})
	}
	c := connectTo(t, fake.routes()...)
	defer c.Close()
	ctx := testContext(t)
	form, err := c.ReadBotSettings(ctx, fixtureBot)
	if err != nil || form.Avatar == nil || *form.Avatar.Value != "future" || strings.Join(form.Avatar.Choices, ",") != "orbit" {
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
