package botd

import (
	"encoding/json"
	"os"
	"testing"

	"github.com/odonckers/botd-sdk/go/protocol"
)

func TestContacts(t *testing.T) {
	data, err := os.ReadFile("../../testing/contacts/cases.json")
	if err != nil {
		t.Fatal(err)
	}
	var fixture struct {
		Saved  ContactKey
		Bot    protocol.BotSummary
		Thread protocol.ThreadSummary
		Cases  []struct {
			Duplicate, Server, Address           string
			ID, Name, Fingerprint                *string
			Archived, Worker, Task, Absent, Read bool
			Missing, NoThread, Found             bool
			Role                                 protocol.Role
			Sync                                 Sync
		}
	}
	if err = json.Unmarshal(data, &fixture); err != nil {
		t.Fatal(err)
	}
	for i, c := range fixture.Cases {
		fingerprint, bot := fixture.Saved.Fingerprint, fixture.Bot
		if c.Fingerprint != nil {
			fingerprint = *c.Fingerprint
		}
		if c.ID != nil {
			bot.ID = protocol.BotId(*c.ID)
		}
		if c.Name != nil {
			bot.Name = *c.Name
		}
		if c.NoThread {
			bot.StandingThread = ""
		}
		if c.Role == "" {
			c.Role = protocol.RoleOperator
		}
		if c.Sync == "" {
			c.Sync = Live
		}
		bots := []protocol.BotSummary{bot}
		if c.Missing {
			bots = nil
		}
		if c.Duplicate != "" {
			other := bot
			if c.Duplicate == "id" {
				other.Name = "other"
			} else {
				other.ID = protocol.BotId(fixture.Thread.ID)
			}
			bots = append(bots, other)
		}
		thread := fixture.Thread
		thread.Archived = c.Archived
		if c.Worker {
			thread.Parent = thread.ID
		}
		if c.Task {
			thread.Task = protocol.TaskId(thread.ID)
		}
		shell := protocol.ShellSnapshot{Bots: bots}
		if !c.Absent {
			shell.Threads = []protocol.ThreadSummary{thread}
		}
		rows := ListContacts(fingerprint, c.Server, &shell, c.Sync, c.Role)
		if c.Address == "" && len(rows) != 0 || c.Address != "" && (len(rows) != 1 || rows[0].Address != c.Address) {
			t.Errorf("case %d: rows %+v", i, rows)
		}
		_, ok := ResolveContact(fixture.Saved, rows)
		if ok != c.Found {
			t.Errorf("case %d: found %t", i, ok)
		}
		for _, row := range rows {
			if (row.StandingThread != "") != c.Read {
				t.Errorf("case %d: standing thread %q", i, row.StandingThread)
			}
			if row.Role != c.Role || row.DirectoryPolicy != "unknown" {
				t.Errorf("case %d: unexpected policy %+v", i, row)
			}

		}
	}
}

func TestRustContactsV1(t *testing.T) {
	var fixture struct {
		Daemons []struct {
			Authenticated struct {
				Fingerprint, Server, Name string
				Bot                       protocol.BotId
				Role                      protocol.Role
			}
			Address string
			MaySend bool `json:"may_send"`
		}
		Checks []struct{ Saved, Connected, Expect string }
	}
	data, err := os.ReadFile("../../testing/contacts/contacts-v1.json")
	if err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(data, &fixture); err != nil {
		t.Fatal(err)
	}
	hosts := make(map[string][]Contact)
	const thread protocol.ThreadId = "0190a000-0000-7000-8000-000000000002"
	for _, d := range fixture.Daemons {
		a := d.Authenticated
		shell := protocol.ShellSnapshot{Bots: []protocol.BotSummary{{ID: a.Bot, Name: a.Name, StandingThread: thread}}, Threads: []protocol.ThreadSummary{{ID: thread, Bot: a.Bot}}}
		rows := ListContacts(a.Fingerprint, a.Server, &shell, Live, a.Role)
		if len(rows) != 1 || rows[0].Address != d.Address || rows[0].StandingThread != thread || (rows[0].Role == protocol.RoleOperator) != d.MaySend {
			t.Fatalf("unexpected contacts: %+v", rows)
		}
		hosts[a.Server] = rows
	}
	for _, c := range fixture.Checks {
		row, ok := ResolveContact(*hosts[c.Saved][0].Key, hosts[c.Connected])
		got := "resolve"
		if !ok {
			got = "wrong_daemon"
		} else if row.Role != protocol.RoleOperator {
			got = "forbidden"
		}
		if got != c.Expect {
			t.Errorf("%+v: %s", c, got)
		}
	}
}

func TestPrivateDiscoveryHints(t *testing.T) {
	var cases struct {
		Now            int64
		Valid, Invalid []string
	}
	data, err := os.ReadFile("../../testing/contacts/discovery.json")
	if err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	for _, raw := range cases.Valid {
		hint, ok := ParseDiscoveryCandidate([]byte(raw), cases.Now)
		if !ok {
			t.Errorf("rejected %q", raw)
		}
		if _, ok := ParseDiscoveryCandidate([]byte(raw), hint.ExpiresAt); ok {
			t.Error("accepted expired hint")
		}
	}
	for _, raw := range cases.Invalid {
		if _, ok := ParseDiscoveryCandidate([]byte(raw), cases.Now); ok {
			t.Errorf("accepted %q", raw)
		}
	}
}
