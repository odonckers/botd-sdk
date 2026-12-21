package botd

import (
	"encoding/json"
	"os"
	"strings"
	"testing"

	"github.com/odonckers/botd-sdk/go/protocol"
)

func TestDirectoryAvatars(t *testing.T) {
	data, err := os.ReadFile("../../testing/contacts/botline-avatar-cases.json")
	if err != nil {
		t.Fatal(err)
	}
	var fixture struct {
		Cases []struct {
			Request struct {
				Method  string
				Address *string
			}
			Response json.RawMessage
			Reduced  bool   `json:"reduced_motion"`
			Expected string `json:"expected_without_poster"`
		}
	}
	if err = json.Unmarshal(data, &fixture); err != nil {
		t.Fatal(err)
	}
	for _, tc := range fixture.Cases {
		fake := startFake(t)
		fake.onFrame = func(conn *fakeConn, f protocol.ClientFrame) {
			if f.Type != "request" {
				return
			}
			if f.Body.Method != tc.Request.Method {
				t.Errorf("unexpected %q", f.Body.Method)
			}
			conn.send(map[string]any{"type": "response", "id": f.ID, "body": tc.Response})
		}
		client := connectTo(t, fake.routes()...)
		address := tc.Request.Address
		if address != nil {
			changed := strings.Replace(*address, "@home", "@fake", 1)
			address = &changed
		}
		rows, err := client.ContactDirectory(testContext(t), address)
		if err != nil {
			t.Fatal(err)
		}
		icon := "unavailable"
		if len(rows) != 0 {
			icon = rows[0].Avatar
			if tc.Reduced || icon == "" {
				icon = "initials"
			}
		}
		if icon != tc.Expected {
			t.Fatalf("got %s, expected %s", icon, tc.Expected)
		}
		client.Close()
	}
}

func TestDisposableDirectory(t *testing.T) {
	path, version := os.Getenv("CONTACT_SOCKET"), os.Getenv("CONTACT_VERSION")
	if path == "" {
		t.Skip("requires disposable directory")
	}
	ctx := testContext(t)
	client, err := Connect(ctx, Options{Routes: []Route{SocketRoute(path)}})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	rows, err := client.ContactDirectory(ctx, nil)
	if version == "old" {
		if !IsCode(err, "unknown_method") {
			t.Fatalf("expected unsupported, got %v", err)
		}
		return
	}
	host := client.Hello().Server
	public, private := "", ""
	if version == "124" {
		public, private = "orbit", "blink"
	}
	if err != nil || len(rows) != 1 || rows[0].Address != "chief@"+host || rows[0].Avatar != public {
		t.Fatalf("list: %+v %v", rows, err)
	}
	partial := "hid@" + host
	if found, err := client.ContactDirectory(ctx, &partial); err != nil || len(found) != 0 {
		t.Fatalf("partial: %+v %v", found, err)
	}
	exact := "hidden@" + host
	found, err := client.ContactDirectory(ctx, &exact)
	if err != nil || len(found) != 1 || found[0].Avatar != private {
		t.Fatalf("exact: %+v %v", found, err)
	}
	target, err := client.ContactThread(ctx, found[0])
	if err != nil {
		t.Fatal(err)
	}
	view, err := client.SubscribeContact(ctx, found[0])
	if err != nil {
		t.Fatal(err)
	}
	opened, err := view.Until(ctx, func(s Snapshot[ThreadState]) bool { return s.Sync == Live })
	if err != nil || opened.Stream.Thread == nil || opened.Stream.Thread.ID != target {
		t.Fatalf("open: %v", err)
	}
}

func TestDirectoryObserverAndSession(t *testing.T) {
	f := startFake(t)
	f.mu.Lock()
	f.role = "observer"
	f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
		if frame.Type == "request" {
			entry := map[string]string{"id": "00000000-0000-4000-8000-000000000007", "name": "chief", "standing_thread": "00000000-0000-4000-8000-000000000017"}
			c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "contacts", "entries": []any{entry}}})
		}
	}
	f.mu.Unlock()
	client, other := connectTo(t, f.routes()...), connectTo(t, f.routes()...)
	ctx := testContext(t)
	rows, err := client.ContactDirectory(ctx, nil)
	if err != nil || len(rows) != 1 || rows[0].Role != protocol.RoleObserver {
		t.Fatalf("inventory: %+v %v", rows, err)
	}
	if _, err = client.ContactThread(ctx, rows[0]); !IsCode(err, "forbidden") {
		t.Fatalf("observer: %v", err)
	}
	if _, err = other.SubscribeContact(ctx, rows[0]); !IsCode(err, "unavailable") {
		t.Fatalf("session: %v", err)
	}
}
