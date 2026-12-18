package botd

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/odonckers/botd-sdk/go/protocol"
)

func TestFramesAreReadWholeOneAfterAnother(t *testing.T) {
	a, _ := encodeFrame(protocol.ClientFrame{Type: "heartbeat"})
	b, _ := encodeFrame(protocol.ClientFrame{Type: "request", Body: &protocol.RequestBody{Method: "describe_server"}})
	r := bytes.NewReader(append(a, b...))
	for _, want := range []string{`{"type":"heartbeat"}`, `{"type":"request","body":{"method":"describe_server"}}`} {
		got, err := readFrame(r)
		if err != nil || string(got) != want {
			t.Fatalf("read %s, %v; want %s", got, err, want)
		}
	}
}

func TestAFrameOver16MiBIsRefused(t *testing.T) {
	head := []byte{0x01, 0x00, 0x00, 0x01}
	_, err := readFrame(bytes.NewReader(head))
	wantCode(t, err, "malformed")
}

func TestCommandIDsAreVersion7AndSortByTime(t *testing.T) {
	early := commandIDAt(time.UnixMilli(1_700_000_000_000))
	late := commandIDAt(time.UnixMilli(1_700_000_000_001))
	if !regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`).MatchString(string(early)) {
		t.Fatalf("%s is not a version 7 UUID", early)
	}
	if early >= late {
		t.Fatalf("%s sorts after %s", early, late)
	}
}

func TestTheDefaultSocketFollowsXDGRuntimeDirThenXDGStateHome(t *testing.T) {
	t.Setenv("HOME", "/h")
	t.Setenv("XDG_RUNTIME_DIR", "/run/u")
	t.Setenv("XDG_STATE_HOME", "/s")
	if got := DefaultSocketPath(); got != "/run/u/botd/server.sock" {
		t.Fatal(got)
	}
	t.Setenv("XDG_RUNTIME_DIR", "relative")
	if got := DefaultSocketPath(); got != "/s/botd/run/server.sock" {
		t.Fatal(got)
	}
	t.Setenv("XDG_STATE_HOME", "")
	if got := DefaultSocketPath(); got != "/h/.local/state/botd/run/server.sock" {
		t.Fatal(got)
	}
}

func config(t *testing.T, text string) string {
	path := filepath.Join(t.TempDir(), "config.toml")
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestWithNoConfigTheOnlyHostIsLocalOnTheDefaultSocket(t *testing.T) {
	hosts, err := ReadHosts(filepath.Join(t.TempDir(), "none", "config.toml"))
	if err != nil {
		t.Fatal(err)
	}
	host, err := PickHost(hosts, "")
	if err != nil || len(hosts) != 1 || host.Name != "local" || !reflect.DeepEqual(host.Routes, []Route{{Kind: "socket"}}) {
		t.Fatalf("hosts %+v, %v", hosts, err)
	}
}

func TestHostsAndRoutesAreReadFromConfigAndTheDefaultIsPicked(t *testing.T) {
	hosts, err := ReadHosts(config(t, `
[hosts.home]
default = true
routes = [
  { kind = "bridge", command = ["ssh", "home-mac", "bot", "bridge"] },
  { kind = "tcp", address = "home-mac.tailnet.ts.net:7443" },
]

[hosts.local]
autostart = false
`))
	if err != nil {
		t.Fatal(err)
	}
	home, _ := PickHost(hosts, "")
	if home.Name != "home" || !slices.Equal(home.Routes[0].Command, []string{"ssh", "home-mac", "bot", "bridge"}) || home.Routes[1].Address != "home-mac.tailnet.ts.net:7443" {
		t.Fatalf("home %+v", home)
	}
	if local, _ := PickHost(hosts, "local"); !reflect.DeepEqual(local.Routes, []Route{{Kind: "socket"}}) {
		t.Fatalf("local %+v", local)
	}
	if _, err := PickHost(hosts, "nas"); err == nil || !strings.Contains(err.Error(), "No host named nas") {
		t.Fatal(err)
	}
}

func TestARouteThatIsNotOneOfTheThreeKindsIsAnError(t *testing.T) {
	_, err := ReadHosts(config(t, "[hosts.x]\nroutes = [{ kind = \"bridge\" }]\n"))
	if err == nil || !strings.Contains(err.Error(), "hosts.x.routes[0]") {
		t.Fatal(err)
	}
	_, err = ReadHosts(config(t, "[hosts.a]\ndefault = true\nroutes = [{ kind = \"socket\" }]\n[hosts.b]\ndefault = true\nroutes = [{ kind = \"socket\" }]\n"))
	if err == nil || !strings.Contains(err.Error(), "both the default host") {
		t.Fatal(err)
	}
}

func changes(t *testing.T, text string) []protocol.ShellChange {
	var out []protocol.ShellChange
	if err := json.Unmarshal([]byte(text), &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func TestShellRowsAreKeptInIDOrderReplacedAndRemovedByID(t *testing.T) {
	s, ok := ApplyShellChanges(protocol.ShellSnapshot{}, changes(t, `[
		{"kind": "project_upserted", "project": {"id": "b", "title": "b", "root": "/b", "created_at": 0}},
		{"kind": "project_upserted", "project": {"id": "a", "title": "a", "root": "/a", "created_at": 0}},
		{"kind": "project_upserted", "project": {"id": "c", "title": "c", "root": "/c", "created_at": 0}}
	]`))
	if got := titles(s); !ok || !slices.Equal(got, []string{"a", "b", "c"}) {
		t.Fatalf("projects %v", got)
	}
	before := s
	s, ok = ApplyShellChanges(s, changes(t, `[
		{"kind": "project_upserted", "project": {"id": "b", "title": "B", "root": "/b", "created_at": 0}},
		{"kind": "project_removed", "project": "a"}
	]`))
	if got := titles(s); !ok || !slices.Equal(got, []string{"B", "c"}) {
		t.Fatalf("projects %v", got)
	}
	if got := titles(before); !slices.Equal(got, []string{"a", "b", "c"}) {
		t.Fatalf("an earlier value changed to %v", got)
	}
}

func TestAShellChangeOfAnUnknownKindChangesNothing(t *testing.T) {
	s, ok := ApplyShellChanges(protocol.ShellSnapshot{}, changes(t, `[{"kind": "from_the_future"}]`))
	if !ok || len(s.Projects) != 0 {
		t.Fatalf("%+v", s)
	}
}

func record(version protocol.StreamVersion, event string) protocol.ThreadRecord {
	r := protocol.ThreadRecord{Version: version, Command: "c"}
	if event != "" {
		r.Event = &protocol.ThreadEvent{}
		if err := json.Unmarshal([]byte(event), r.Event); err != nil {
			panic(err)
		}
	}
	return r
}

func TestAThreadEventThatSkipsAVersionIsAGap(t *testing.T) {
	if _, ok := ApplyThreadRecord(ThreadFromSnapshot(protocol.ThreadStream{ID: "t", Version: 3}), record(5, "")); ok {
		t.Fatal("folded across a gap")
	}
}

func TestAnEventBotdCouldNotReadStillTakesItsVersion(t *testing.T) {
	s, ok := ApplyThreadRecord(ThreadFromSnapshot(protocol.ThreadStream{ID: "t", Version: 3}), record(4, ""))
	if !ok || s.Stream.Version != 4 {
		t.Fatalf("%+v", s.Stream)
	}
}

func TestInboxAndDecisionEventsAreLeftToAFreshSnapshot(t *testing.T) {
	created, ok := ApplyThreadRecord(ThreadFromSnapshot(protocol.ThreadStream{ID: "t"}),
		record(1, `{"type": "thread_created", "project": "p", "title": "t", "profile": "c", "model": {"model": "m"}, "permission_mode": "auto"}`))
	if !ok || created.Stream.Thread == nil || created.Stream.Thread.Title != "t" {
		t.Fatalf("%+v", created.Stream)
	}
	if _, ok := ApplyThreadRecord(created, record(2, `{"type": "inbox_queued", "item": "i", "source": {"kind": "person"}, "text": "hi"}`)); ok {
		t.Fatal("folded an inbox event")
	}
}
