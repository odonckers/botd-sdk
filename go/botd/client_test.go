package botd

import (
	"context"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/odonckers/botlib/go/protocol"
)

func testContext(t *testing.T) context.Context {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	t.Cleanup(cancel)
	return ctx
}

func connectTo(t *testing.T, routes ...Route) *Client {
	t.Helper()
	c, err := Connect(testContext(t), Options{Routes: routes})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(c.Close)
	return c
}

func project(id, title string) map[string]any {
	return map[string]any{"id": id, "title": title, "root": "/p/" + title, "created_at": 0}
}

func shellBody(projects ...map[string]any) map[string]any {
	if projects == nil {
		projects = []map[string]any{}
	}
	return map[string]any{"kind": "shell", "projects": projects, "threads": []any{}, "decisions": []any{}}
}

// serveShell answers subscribes with a snapshot of shell() at sequence().
func serveShell(f *fakeServer, shell func() map[string]any, sequence func() any) {
	f.set(func(f *fakeServer) {
		f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
			if frame.Type != "request" {
				return
			}
			switch frame.Body.Method {
			case "subscribe":
				c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "subscribed", "resumed": false}})
				c.send(map[string]any{"type": "snapshot", "subscription": frame.Body.Subscription, "sequence": sequence(), "body": shell()})
			case "unsubscribe":
				c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "unsubscribed"}})
			}
		}
	})
}

func titles(s protocol.ShellSnapshot) []string {
	var out []string
	for _, p := range s.Projects {
		out = append(out, p.Title)
	}
	return out
}

func wantCode(t *testing.T, err error, code string) *Error {
	t.Helper()
	e, ok := err.(*Error)
	if !ok || e.Code != code {
		t.Fatalf("want a %s error, got %v", code, err)
	}
	return e
}

func TestWorkerText(t *testing.T) {
	for _, bad := range []string{"\x1b[2J", strings.Repeat("é", 8193), "  "} {
		if workerText(bad, true) {
			t.Fatal("accepted invalid worker text")
		}
	}
	if !workerText("a\tb\nc", true) || workerText("a\tb\nc", false) {
		t.Fatal("wrong control rules")
	}
}

func TestWorkerRepliesMatchActionAndAssignment(t *testing.T) {
	f := startFake(t)
	f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
		if frame.Type != "request" {
			return
		}
		if frame.Body.Method == "review_peer_worker" {
			c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{
				"kind": "peer_worker_review", "parent": "p", "command": "c", "task": "t", "review": "show", "action": "present", "summary": "work",
			}})
			return
		}
		if frame.Body.Review == "show" {
			c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{
				"kind": "peer_worker_presented", "parent": "p", "command": "c", "task": "t",
			}})
			return
		}
		c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{
			"kind": "peer_worker_result", "parent": "p", "task": "t", "command": "c",
			"start": "s", "release": "r", "text": "summary",
		}})
	}
	client := connectTo(t, f.routes()...)
	call := protocol.RequestBody{Method: "confirm_peer_worker", Parent: "p", Task: "t", Review: "v", Command: []byte(`"c"`), Action: "receive"}
	preview := call
	preview.Method, preview.Review, preview.Action = "review_peer_worker", "", "present"
	review, err := client.Request(testContext(t), preview)
	if err != nil {
		t.Fatal(err)
	}
	preview.Action = "receive"
	_, err = client.Request(testContext(t), preview)
	wantCode(t, err, "unexpected")
	show := call
	show.Action, show.Review = "present", review.Review
	if shown, err := client.Request(testContext(t), show); err != nil || shown.Kind != "peer_worker_presented" {
		t.Fatalf("missing presentation receipt (%v)", err)
	}
	reply, err := client.Request(testContext(t), call)
	if err != nil || reply.Kind != "peer_worker_result" {
		t.Fatalf("expected a result, got %s (%v)", reply.Kind, err)
	}
	_, err = client.Command(testContext(t), call, CommandOptions{})
	wantCode(t, err, "unexpected")
	call.Action = "present"
	_, err = client.Request(testContext(t), call)
	wantCode(t, err, "unexpected")
	call.Action, call.Task = "receive", "different"
	_, err = client.Request(testContext(t), call)
	wantCode(t, err, "unexpected")
}

func TestALostAnswerIsSentAgainUnderTheSameIDAndAnsweredOnce(t *testing.T) {
	f := startFake(t)
	var mu sync.Mutex
	var ids []protocol.CommandId
	f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
		if frame.Type != "request" || frame.Body.Method != "thread_command" {
			return
		}
		mu.Lock()
		ids = append(ids, frame.Body.CommandID)
		first := len(ids) == 1
		mu.Unlock()
		// The first connection dies with the command in flight.
		if first {
			c.Close()
			return
		}
		c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "outcome", "result": "accepted", "events": 1, "through": 7}})
	}
	client := connectTo(t, f.routes()...)
	answer, err := client.Command(testContext(t), protocol.RequestBody{
		Method: "thread_command", Thread: "t", Command: []byte(`{"type":"set_archived","archived":true}`),
	}, CommandOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if string(answer.Result) != `"accepted"` {
		t.Fatalf("result %s", answer.Result)
	}
	mu.Lock()
	defer mu.Unlock()
	if len(ids) != 2 || ids[0] != ids[1] {
		t.Fatalf("sent under %v", ids)
	}
	if !regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-7`).MatchString(string(ids[0])) {
		t.Fatalf("%s is not a version 7 id", ids[0])
	}
}

func TestACommandThatCannotBeDeliveredInTimeReportsItsID(t *testing.T) {
	f := startFake(t)
	f.onFrame = func(c *fakeConn, _ protocol.ClientFrame) { c.Close() }
	client := connectTo(t, f.routes()...)
	id := protocol.CommandId("0193a000-0000-7000-8000-000000000001")
	_, err := client.Command(testContext(t), protocol.RequestBody{Method: "capture", Text: "x"}, CommandOptions{ID: id, RetryFor: 300 * time.Millisecond})
	if e := wantCode(t, err, "outcome_unknown"); e.CommandID != id {
		t.Fatalf("command id %q", e.CommandID)
	}
}

func TestARefusalIsAnErrorWithTheProtocolsCode(t *testing.T) {
	f := startFake(t)
	f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
		c.send(map[string]any{"type": "error", "id": frame.ID, "code": "forbidden", "message": "No."})
	}
	client := connectTo(t, f.routes()...)
	_, err := client.Request(testContext(t), protocol.RequestBody{Method: "describe_server"})
	wantCode(t, err, "forbidden")
}

func TestAViewGoesStaleWhenTheLinkDropsThenLiveFromAFreshSnapshot(t *testing.T) {
	f := startFake(t)
	ctx := testContext(t)
	// Hold the replacement snapshot until the stale state has been observed.
	resume := make(chan struct{})
	var snapshots atomic.Int32
	serveShell(f, func() map[string]any {
		if snapshots.Load() == 1 {
			return shellBody(project("01", "one"))
		}
		return shellBody(project("01", "one"), project("02", "two"))
	}, func() any {
		if snapshots.Add(1) == 1 {
			return 3
		}
		select {
		case <-resume:
		case <-ctx.Done():
		}
		return 5
	})
	client := connectTo(t, f.routes()...)
	view := client.Shell()
	if _, err := view.Until(ctx, func(s Snapshot[protocol.ShellSnapshot]) bool { return len(s.Value.Projects) == 1 }); err != nil {
		t.Fatal(err)
	}
	f.conn(1).Close()
	_, err := view.Until(ctx, func(s Snapshot[protocol.ShellSnapshot]) bool {
		return s.Sync == Stale && len(s.Value.Projects) == 1
	})
	close(resume)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := view.Until(ctx, func(s Snapshot[protocol.ShellSnapshot]) bool {
		return s.Sync == Live && len(s.Value.Projects) == 2
	}); err != nil {
		t.Fatal(err)
	}
	if s := view.Get().Sequence; s == nil || *s != 5 {
		t.Fatalf("sequence %v", s)
	}
}

func TestAnEventThatSkipsOneTakesTheViewAgainFromASnapshot(t *testing.T) {
	f := startFake(t)
	var snapshots atomic.Int32
	f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
		if frame.Type != "request" || frame.Body.Method != "subscribe" {
			return
		}
		n := snapshots.Add(1)
		sub := frame.Body.Subscription
		c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "subscribed", "resumed": false}})
		c.send(map[string]any{"type": "snapshot", "subscription": sub, "sequence": 10, "body": shellBody()})
		if n == 1 {
			// 11 is missing.
			c.send(map[string]any{"type": "event", "subscription": sub, "sequence": 12, "previous": 11, "body": map[string]any{"kind": "shell", "changes": []any{}}})
		}
	}
	client := connectTo(t, f.routes()...)
	view := client.Shell()
	if _, err := view.Until(testContext(t), func(Snapshot[protocol.ShellSnapshot]) bool { return snapshots.Load() == 2 }); err != nil {
		t.Fatal(err)
	}
	if _, err := view.Reached(testContext(t), nil); err != nil {
		t.Fatal(err)
	}
	if s := view.Get().Sequence; s == nil || *s != 10 {
		t.Fatalf("sequence %v", s)
	}
}

func TestEventsFoldIntoTheViewInOrder(t *testing.T) {
	f := startFake(t)
	f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
		if frame.Type != "request" || frame.Body.Method != "subscribe" {
			return
		}
		sub := frame.Body.Subscription
		event := func(seq int, previous any, changes ...map[string]any) {
			c.send(map[string]any{"type": "event", "subscription": sub, "sequence": seq, "previous": previous, "body": map[string]any{"kind": "shell", "changes": changes}})
		}
		c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "subscribed", "resumed": false}})
		c.send(map[string]any{"type": "snapshot", "subscription": sub, "sequence": nil, "body": shellBody()})
		event(1, nil, map[string]any{"kind": "project_upserted", "project": project("02", "b")})
		event(2, 1, map[string]any{"kind": "project_upserted", "project": project("01", "a")})
		event(3, 2, map[string]any{"kind": "something_new"})
	}
	client := connectTo(t, f.routes()...)
	three := protocol.Sequence(3)
	shell, err := client.Shell().Reached(testContext(t), &three)
	if err != nil {
		t.Fatal(err)
	}
	if got := titles(shell); !slices.Equal(got, []string{"a", "b"}) {
		t.Fatalf("projects %v", got)
	}
}

func TestAServerThatGoesSilentIsLeftAndTheClientReconnects(t *testing.T) {
	f := startFake(t)
	f.heartbeatMs = 50
	client := connectTo(t, f.routes()...)
	// The fake never sends a heartbeat, so the client leaves it.
	f.conn(2)
	ctx := testContext(t)
	for client.Status().State != Connected {
		select {
		case <-client.StatusChanged():
		case <-ctx.Done():
			t.Fatal("never reconnected")
		}
	}
}

func TestAViewOfAnotherLogIsDropped(t *testing.T) {
	f := startFake(t)
	serveShell(f, func() map[string]any { return shellBody(project("01", "old")) }, func() any { return 4 })
	client := connectTo(t, f.routes()...)
	view := client.Shell()
	ctx := testContext(t)
	if _, err := view.Until(ctx, func(s Snapshot[protocol.ShellSnapshot]) bool { return len(s.Value.Projects) == 1 }); err != nil {
		t.Fatal(err)
	}
	cleared := make(chan struct{})
	go func() {
		for {
			<-view.Changed()
			if now := view.Get(); now.Value == nil || now.Closed {
				close(cleared)
				return
			}
		}
	}()
	f.set(func(f *fakeServer) { f.logID = "0190a000-0000-7000-8000-000000000099" })
	serveShell(f, func() map[string]any { return shellBody() }, func() any { return nil })
	f.conn(1).Close()
	if _, err := view.Until(ctx, func(s Snapshot[protocol.ShellSnapshot]) bool {
		return s.Sync == Live && len(s.Value.Projects) == 0
	}); err != nil {
		t.Fatal(err)
	}
	select {
	case <-cleared:
	case <-ctx.Done():
		t.Fatal("the old log's value was never cleared")
	}
}

func TestABridgeRouteUsesACommandsStandardInputAndOutput(t *testing.T) {
	f := startFake(t)
	client := connectTo(t, BridgeRoute("env", "BOTD_TEST_BRIDGE="+f.path, os.Args[0]))
	if h := client.Hello(); h == nil || h.Server != "fake" {
		t.Fatalf("hello %+v", h)
	}
	if s := client.Status(); s.State != Connected || !strings.Contains(s.Route, "BOTD_TEST_BRIDGE") {
		t.Fatalf("status %+v", s)
	}
}

func TestABridgeThatFailsSaysWhy(t *testing.T) {
	_, err := Connect(testContext(t), Options{Routes: []Route{BridgeRoute("sh", "-c", "echo no route to host >&2; exit 255")}})
	if e := wantCode(t, err, "unreachable"); !strings.Contains(e.Message, "no route to host") {
		t.Fatalf("message %q", e.Message)
	}
}

func TestRoutesAreTriedInOrder(t *testing.T) {
	f := startFake(t)
	nothing := SocketRoute(filepath.Join(f.dir, "nothing.sock"))
	client := connectTo(t, nothing, Route{Kind: "tcp", Address: "example:7443"}, SocketRoute(f.path))
	if h := client.Hello(); h == nil || h.Server != "fake" {
		t.Fatalf("hello %+v", h)
	}
	_, err := Connect(testContext(t), Options{Routes: []Route{nothing}})
	wantCode(t, err, "unreachable")
}

func TestAServerThatRefusesTheHelloIsNotRetriedOnAnotherRoute(t *testing.T) {
	f := startFake(t)
	path := filepath.Join(f.dir, "refuse.sock")
	ln, err := net.Listen("unix", path)
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	go func() {
		for {
			conn, err := ln.Accept()
			if err != nil {
				return
			}
			(&fakeConn{Conn: conn}).send(map[string]any{"type": "error", "code": "version_mismatch", "message": "Update botd."})
			conn.Close()
		}
	}()
	_, err = Connect(testContext(t), Options{Routes: []Route{SocketRoute(path), SocketRoute(f.path)}})
	wantCode(t, err, "version_mismatch")
}

func TestAnAutostartCommandThatCannotRunIsUnreachable(t *testing.T) {
	dir := t.TempDir()
	_, err := Connect(testContext(t), Options{
		Routes:    []Route{SocketRoute(filepath.Join(dir, "none.sock"))},
		Autostart: []string{filepath.Join(dir, "no-such-botd")},
	})
	if e := wantCode(t, err, "unreachable"); !strings.Contains(e.Message, "Cannot run") {
		t.Fatalf("message %q", e.Message)
	}
}

func TestACommandAnsweredUnavailableIsSentAgainAfterAPause(t *testing.T) {
	f := startFake(t)
	var sent atomic.Int32
	f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
		if frame.Type != "request" {
			return
		}
		if sent.Add(1) < 4 {
			c.send(map[string]any{"type": "error", "id": frame.ID, "code": "unavailable", "message": "Not yet."})
			return
		}
		c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "capture_stored", "capture": "c", "bot": "b"}})
	}
	client := connectTo(t, f.routes()...)
	start := time.Now()
	answer, err := client.Command(testContext(t), protocol.RequestBody{Method: "capture", Text: "x"}, CommandOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if answer.Capture != "c" || sent.Load() != 4 {
		t.Fatalf("capture %q after %d sends", answer.Capture, sent.Load())
	}
	if took := time.Since(start); took < 100*time.Millisecond {
		t.Fatalf("three retries took only %v", took)
	}
}

func TestAServerThatNeverAnswersACommandGivesUpAfterRetryFor(t *testing.T) {
	f := startFake(t)
	client := connectTo(t, f.routes()...)
	_, err := client.Command(testContext(t), protocol.RequestBody{Method: "capture", Text: "x"}, CommandOptions{RetryFor: 200 * time.Millisecond})
	if e := wantCode(t, err, "outcome_unknown"); e.CommandID == "" {
		t.Fatal("no command id")
	}
}

func TestAnAnswerToAReplacedSubscribeDoesNotMarkTheViewLive(t *testing.T) {
	f := startFake(t)
	f.highWater = 9
	var subs atomic.Int32
	f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
		if frame.Type != "request" || frame.Body.Method != "subscribe" {
			return
		}
		n := subs.Add(1)
		sub := frame.Body.Subscription
		if frame.Body.After != nil {
			// As botd does when it cannot replay: a resync, then an answer that says resumed.
			c.send(map[string]any{"type": "resync", "subscription": sub, "reason": "behind"})
			c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "subscribed", "resumed": true}})
			return
		}
		c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "subscribed", "resumed": false}})
		seq, wait := 5, time.Duration(0)
		if n > 1 {
			seq, wait = 9, 200*time.Millisecond
		}
		time.AfterFunc(wait, func() {
			c.send(map[string]any{"type": "snapshot", "subscription": sub, "sequence": seq, "body": map[string]any{"kind": "thread", "stream": map[string]any{"id": "t", "version": 0}}})
		})
	}
	client := connectTo(t, f.routes()...)
	view := client.Thread("t")
	ctx := testContext(t)
	five := protocol.Sequence(5)
	if _, err := view.Reached(ctx, &five); err != nil {
		t.Fatal(err)
	}
	f.conn(1).Close()
	if _, err := view.Until(ctx, func(s Snapshot[ThreadState]) bool { return s.Sync == Live && f.count() == 2 }); err != nil {
		t.Fatal(err)
	}
	if s := view.Get().Sequence; s == nil || *s != 9 {
		t.Fatalf("live at %v, before the new snapshot arrived", s)
	}
}

func TestThreadResumeRequiresTheSameScope(t *testing.T) {
	for _, scenario := range []string{"same", "role changed", "log changed", "server changed", "route changed", "unknown role"} {
		t.Run(scenario, func(t *testing.T) {
			f := startFake(t)
			f.highWater = 7
			if scenario == "unknown role" {
				f.role = "future"
			}
			f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
				if frame.Type != "request" || frame.Body.Method != "subscribe" {
					return
				}
				c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "subscribed", "resumed": false}})
				c.send(map[string]any{"type": "snapshot", "subscription": frame.Body.Subscription, "sequence": 7, "body": map[string]any{"kind": "thread", "stream": map[string]any{"id": "t", "version": 1}}})
			}
			next := f
			routes := f.routes()
			if scenario == "route changed" {
				next = startFake(t)
				next.highWater = 7
				routes = append(routes, next.routes()...)
			}
			view := connectTo(t, routes...).Thread("t")
			ctx := testContext(t)
			if _, err := view.Reached(ctx, nil); err != nil {
				t.Fatal(err)
			}
			after := make(chan string, 1)
			if next != f {
				f.ln.Close()
			}
			next.set(func(f *fakeServer) {
				switch scenario {
				case "server changed":
					f.server = "other"
				case "role changed":
					f.role = "observer"
				case "log changed":
					f.logID = "0190a000-0000-7000-8000-000000000099"
				}
				f.onFrame = func(_ *fakeConn, frame protocol.ClientFrame) {
					if frame.Type == "request" && frame.Body.Method == "subscribe" {
						after <- string(frame.Body.After)
					}
				}
			})
			f.conn(1).Close()
			select {
			case cursor := <-after:
				s := view.Get()
				if scenario == "same" {
					if cursor != "7" || s.Value == nil || s.Sequence == nil || *s.Sequence != 7 {
						t.Fatalf("lost resumable view: after=%q snapshot=%+v", cursor, s)
					}
				} else if cursor != "" || s.Value != nil || s.Sequence != nil {
					t.Fatalf("reused old view: after=%q snapshot=%+v", cursor, s)
				}
			case <-ctx.Done():
				t.Fatal(ctx.Err())
			}
		})
	}
}

func TestRefusedResubscriptionDiscardsTheCachedView(t *testing.T) {
	f := startFake(t)
	f.highWater = 4
	serveShell(f, func() map[string]any { return shellBody(project("01", "private")) }, func() any { return 4 })
	view := connectTo(t, f.routes()...).Shell()
	ctx := testContext(t)
	if _, err := view.Reached(ctx, nil); err != nil {
		t.Fatal(err)
	}
	f.set(func(f *fakeServer) {
		f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
			if frame.Type == "request" && frame.Body.Method == "subscribe" {
				c.send(map[string]any{"type": "error", "id": frame.ID, "code": "forbidden", "message": "Access revoked."})
			}
		}
	})
	f.conn(1).Close()
	_, err := view.Until(ctx, func(Snapshot[protocol.ShellSnapshot]) bool { return false })
	wantCode(t, err, "failed")
	if s := view.Get(); s.Value != nil || s.Sequence != nil || s.Err != "Access revoked." {
		t.Fatalf("refused view: %+v", s)
	}
	_, err = view.Until(ctx, func(Snapshot[protocol.ShellSnapshot]) bool { return true })
	wantCode(t, err, "failed")
}

func TestLostCommandIsNotRetriedAfterScopeChange(t *testing.T) {
	for _, change := range []string{"role", "server", "log", "route", "unknown role"} {
		t.Run(change, func(t *testing.T) {
			first, fallback := startFake(t), startFake(t)
			if change == "unknown role" {
				first.role = "future"
			}
			var sent atomic.Int32
			receive := func(c *fakeConn, frame protocol.ClientFrame) {
				if frame.Type != "request" {
					return
				}
				if sent.Add(1) == 1 {
					first.set(func(f *fakeServer) {
						switch change {
						case "role":
							f.role = "observer"
						case "server":
							f.server = "other"
						case "log":
							f.logID = "0190a000-0000-7000-8000-000000000099"
						case "route":
							f.ln.Close()
						}
					})
					c.Close()
					return
				}
				c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "capture_stored", "capture": "c", "bot": "b"}})
			}
			first.onFrame, fallback.onFrame = receive, receive
			client := connectTo(t, SocketRoute(first.path), SocketRoute(fallback.path))
			id := NewCommandID()
			_, err := client.Command(testContext(t), protocol.RequestBody{Method: "capture", Text: "private"}, CommandOptions{ID: id})
			if seen := sent.Load(); seen != 1 {
				t.Fatalf("command sent %d times", seen)
			}
			if e := wantCode(t, err, "outcome_unknown"); e.CommandID != id {
				t.Fatalf("command id %q", e.CommandID)
			}
		})
	}
}

func TestRefusedHelloEndsCommandRetriesAndDiscardsViews(t *testing.T) {
	for _, code := range []string{"forbidden", "unauthenticated"} {
		t.Run(code, func(t *testing.T) {
			f := startFake(t)
			f.highWater = 7
			var sent atomic.Int32
			cursors := make(chan string, 2)
			f.onFrame = func(c *fakeConn, frame protocol.ClientFrame) {
				if frame.Type != "request" {
					return
				}
				switch frame.Body.Method {
				case "subscribe":
					cursors <- string(frame.Body.After)
					c.send(map[string]any{"type": "response", "id": frame.ID, "body": map[string]any{"kind": "subscribed", "resumed": false}})
					c.send(map[string]any{"type": "snapshot", "subscription": frame.Body.Subscription, "sequence": 7, "body": map[string]any{"kind": "thread", "stream": map[string]any{"id": "t", "version": 1}}})
				case "capture":
					sent.Add(1)
					f.set(func(f *fakeServer) { f.refuseHello = code })
					c.Close()
				}
			}
			client := connectTo(t, f.routes()...)
			ctx := testContext(t)
			view := client.Thread("t")
			if _, err := view.Reached(ctx, nil); err != nil {
				t.Fatal(err)
			}
			<-cursors
			id := NewCommandID()
			result := make(chan error, 1)
			go func() {
				_, err := client.Command(ctx, protocol.RequestBody{Method: "capture", Text: "private"}, CommandOptions{ID: id})
				result <- err
			}()
			for {
				changed := client.StatusChanged()
				if client.Status().Reason == "Access revoked." {
					break
				}
				select {
				case <-changed:
				case <-ctx.Done():
					t.Fatal(ctx.Err())
				}
			}
			if s := view.Get(); s.Value != nil || s.Sequence != nil {
				t.Fatalf("view retained after refused hello: %+v", s)
			}
			select {
			case err := <-result:
				if e := wantCode(t, err, "outcome_unknown"); e.CommandID != id {
					t.Fatalf("command id %q", e.CommandID)
				}
			case <-time.After(2 * time.Second):
				t.Fatal("command still waiting for a connection after refusal")
			}
			_, err := client.Command(ctx, protocol.RequestBody{Method: "capture", Text: "new"}, CommandOptions{})
			wantCode(t, err, "not_connected")
			f.set(func(f *fakeServer) { f.refuseHello = "" })
			if _, err := view.Reached(ctx, nil); err != nil {
				t.Fatal(err)
			}
			if cursor := <-cursors; cursor != "" || sent.Load() != 1 {
				t.Fatalf("after=%q, sent=%d", cursor, sent.Load())
			}
		})
	}
}
