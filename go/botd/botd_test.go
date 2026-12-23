package botd

// Runs the client against a real botd server and its CLI. Set BOT_BIN too
// for the split CLI at the pinned protocol revision.
//
//	BOTD_BIN=/path/to/botd go test -race ./...
//
// Skipped when BOTD_BIN is unset. The server runs in a temporary home,
// with ../../testing/claude standing in for Claude Code: it replays
// recorded turns, so each turn streams text, runs commands and edits files
// for nothing. botd runs its own PostgreSQL, so it needs PostgreSQL 16 or
// newer installed and refuses to run as root.

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// realBotd is the one server the tests share, started by the first test
// that needs it and stopped by TestMain.
var realBotd struct {
	once   sync.Once
	err    error
	home   string
	env    []string
	server *exec.Cmd
	cli    string
	args   []string
}

func socketPath() string { return filepath.Join(realBotd.home, "run", "botd", "server.sock") }

func needBotd(t *testing.T) {
	t.Helper()
	if os.Getenv("BOTD_BIN") == "" {
		t.Skip("BOTD_BIN is not set")
	}
	realBotd.once.Do(func() { realBotd.err = setUpBotd() })
	if realBotd.err != nil {
		t.Fatal(realBotd.err)
	}
}

func setUpBotd() error {
	home, err := os.MkdirTemp("", "botd-sdk-")
	if err != nil {
		return err
	}
	realBotd.home = home
	for _, dir := range []string{"config", "data", "state", "cache", "run"} {
		if err := os.Mkdir(filepath.Join(home, dir), 0o700); err != nil {
			return err
		}
	}
	claude, err := filepath.Abs(filepath.Join("..", "..", "testing", "claude"))
	if err != nil {
		return err
	}
	standin, err := os.Stat(filepath.Join(claude, "claude"))
	if err != nil || !standin.Mode().IsRegular() || standin.Mode().Perm()&0o111 == 0 {
		return fmt.Errorf("the test Claude executable must be available before starting botd")
	}
	realBotd.env = []string{
		"PATH=" + claude + ":" + os.Getenv("PATH"),
		"HOME=" + home,
		"XDG_CONFIG_HOME=" + filepath.Join(home, "config"),
		"XDG_DATA_HOME=" + filepath.Join(home, "data"),
		"XDG_STATE_HOME=" + filepath.Join(home, "state"),
		"XDG_CACHE_HOME=" + filepath.Join(home, "cache"),
		"XDG_RUNTIME_DIR=" + filepath.Join(home, "run"),
	}
	// A config.toml with a bridge host, the way `bot host add --ssh` writes
	// one. The test binary stands in for `bot bridge`.
	if err := os.Mkdir(filepath.Join(home, "config", "botd"), 0o700); err != nil {
		return err
	}
	bridge, _ := json.Marshal([]string{"env", "BOTD_TEST_BRIDGE=" + socketPath(), os.Args[0]})
	config := fmt.Sprintf("[hosts.far]\nroutes = [{ kind = \"bridge\", command = %s }]\n", bridge)
	if err := os.WriteFile(filepath.Join(home, "config", "botd", "config.toml"), []byte(config), 0o600); err != nil {
		return err
	}
	realBotd.cli = os.Getenv("BOT_BIN")
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	probe := exec.CommandContext(ctx, os.Getenv("BOTD_BIN"), "--help")
	probe.Env = realBotd.env
	usage, _ := probe.Output()
	for line := range strings.SplitSeq(string(usage), "\n") {
		if strings.HasPrefix(strings.TrimSpace(line), "serve ") {
			realBotd.args = []string{"serve"}
			realBotd.cli = os.Getenv("BOTD_BIN")
			break
		}
	}
	return startBotd()
}

func startBotd() error {
	cmd := exec.Command(os.Getenv("BOTD_BIN"), realBotd.args...)
	cmd.Env = realBotd.env
	cmd.Stderr = os.Stderr
	if err := cmd.Start(); err != nil {
		return err
	}
	realBotd.server = cmd
	for range 300 {
		if _, err := os.Stat(socketPath()); err == nil {
			return nil
		}
		time.Sleep(100 * time.Millisecond)
	}
	return fmt.Errorf("botd did not open its socket")
}

func stopBotd() {
	if s := realBotd.server; s != nil && s.ProcessState == nil {
		_ = s.Process.Signal(syscall.SIGTERM)
		_ = s.Wait()
	}
}

func tearDownBotd() {
	stopBotd()
	if realBotd.home != "" {
		os.RemoveAll(realBotd.home)
	}
}

func local(t *testing.T) *Client {
	t.Helper()
	c, err := Connect(testContext(t), Options{Routes: []Route{SocketRoute(socketPath())}, Name: "botd-sdk test"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(c.Close)
	return c
}

func raw(v any) json.RawMessage {
	data, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return data
}

func mustCommand(t *testing.T, c *Client, body protocol.RequestBody) protocol.ResponseBody {
	t.Helper()
	answer, err := c.Command(testContext(t), body, CommandOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if string(answer.Result) != `"accepted"` {
		t.Fatalf("%s: %s %+v", body.Method, answer.Result, answer.Rejection)
	}
	return answer
}

func newProject(t *testing.T, c *Client, name string) protocol.ProjectId {
	root := filepath.Join(realBotd.home, name)
	if err := os.Mkdir(root, 0o755); err != nil {
		t.Fatal(err)
	}
	project := NewCommandID()
	mustCommand(t, c, protocol.RequestBody{
		Method: "project_command", Project: raw(project),
		Command: raw(map[string]any{"type": "create", "root": root, "title": name}),
	})
	return protocol.ProjectId(project)
}

func defaults(t *testing.T, c *Client) protocol.ThreadDefaults {
	info, err := c.Request(testContext(t), protocol.RequestBody{Method: "describe_server"})
	if err != nil {
		t.Fatal(err)
	}
	d := *info.Defaults
	if d.Profile == "" {
		d.Profile = info.Profiles[0].Profile
	}
	return d
}

func createThread(t *testing.T, c *Client, thread protocol.ThreadId, project protocol.ProjectId, title string, mode protocol.PermissionMode) {
	d := defaults(t, c)
	if mode == "" {
		mode = d.PermissionMode
	}
	mustCommand(t, c, protocol.RequestBody{Method: "thread_command", Thread: thread, Command: raw(map[string]any{
		"type": "create", "project": project, "title": title, "profile": d.Profile, "model": d.Model, "permission_mode": mode,
	})})
}

func sendMessage(t *testing.T, c *Client, thread protocol.ThreadId, text string) protocol.TurnId {
	turn := protocol.TurnId(NewCommandID())
	mustCommand(t, c, protocol.RequestBody{Method: "thread_command", Thread: thread, Command: raw(map[string]any{
		"type": "send_message", "turn": turn, "item": NewCommandID(), "message": map[string]any{"text": text},
	})})
	return turn
}

func newSession(t *testing.T, c *Client, project protocol.ProjectId, title, text string) (protocol.ThreadId, protocol.TurnId) {
	thread := protocol.ThreadId(NewCommandID())
	createThread(t, c, thread, project, title, "")
	return thread, sendMessage(t, c, thread, text)
}

func settled(turn protocol.TurnId) func(Snapshot[ThreadState]) bool {
	return func(s Snapshot[ThreadState]) bool {
		if s.Value.Stream.Thread == nil {
			return false
		}
		i := slices.IndexFunc(s.Value.Stream.Thread.Turns, func(x protocol.Turn) bool { return x.ID == turn })
		return i >= 0 && s.Value.Stream.Thread.Turns[i].State.Phase == "settled"
	}
}

// normal drops what a snapshot and a fold may spell differently but mean
// the same: absent, null and empty values, and output, which a snapshot
// leaves out and events carry.
func normal(v any) any {
	var tree any
	_ = json.Unmarshal(raw(v), &tree)
	var walk func(any) any
	walk = func(v any) any {
		switch v := v.(type) {
		case []any:
			for i := range v {
				v[i] = walk(v[i])
			}
		case map[string]any:
			for k, x := range v {
				if l, ok := x.([]any); x == nil || k == "output" || (ok && len(l) == 0) {
					delete(v, k)
				} else {
					v[k] = walk(x)
				}
			}
		}
		return v
	}
	return walk(tree)
}

func sameStream(t *testing.T, folded, fresh protocol.ThreadStream) {
	t.Helper()
	if a, b := normal(folded), normal(fresh); !reflect.DeepEqual(a, b) {
		t.Fatalf("the folded view differs from a fresh snapshot\nfolded: %s\nfresh:  %s", raw(a), raw(b))
	}
}

func TestBotdALocalClientIsAnOperator(t *testing.T) {
	needBotd(t)
	c := local(t)
	if h := c.Hello(); h.Protocol != 1 || h.Role != "operator" {
		t.Fatalf("hello %+v", h)
	}
	if info, err := c.Request(testContext(t), protocol.RequestBody{Method: "describe_server"}); err != nil || info.Kind != "server" {
		t.Fatalf("%+v %v", info, err)
	}
}

func TestBotdAHostFromConfigReachesBotdOverABridge(t *testing.T) {
	needBotd(t)
	c, err := Connect(testContext(t), Options{Host: "far", Config: filepath.Join(realBotd.home, "config", "botd", "config.toml")})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	if s := c.Status(); c.Hello().Role != "operator" || !strings.Contains(s.Route, "BOTD_TEST_BRIDGE") {
		t.Fatalf("status %+v", s)
	}
}

func TestBotdAThreadViewFoldedFromEventsMatchesAFreshSnapshot(t *testing.T) {
	needBotd(t)
	c := local(t)
	ctx := testContext(t)
	project := newProject(t, c, "fold")
	thread := protocol.ThreadId(NewCommandID())
	// Follow the thread from before it exists, so every event folds in.
	view := c.Thread(thread)
	defer view.Close()
	if _, err := view.Until(ctx, func(s Snapshot[ThreadState]) bool { return s.Sync == Live && s.Value.Stream.Thread == nil }); err != nil {
		t.Fatal(err)
	}
	createThread(t, c, thread, project, "Fold", "")
	turn := sendMessage(t, c, thread, "fix the test")
	folded, err := view.Until(ctx, settled(turn))
	if err != nil {
		t.Fatal(err)
	}
	var kinds []string
	for _, i := range folded.Stream.Thread.Items {
		if i.Content.Harness != nil {
			kinds = append(kinds, i.Content.Harness.Kind)
		}
	}
	if !slices.Contains(kinds, "command") || !slices.Contains(kinds, "file_change") {
		t.Fatalf("items: %v", kinds)
	}
	if folded.Stream.Thread.Turns[0].Usage == nil {
		t.Fatal("usage not folded in")
	}
	// A second view starts from a snapshot taken now.
	fresh := c.Thread(thread)
	defer fresh.Close()
	snapshot, err := fresh.Until(ctx, settled(turn))
	if err != nil {
		t.Fatal(err)
	}
	if folded.Stream.Version != snapshot.Stream.Version {
		t.Fatalf("version %d, snapshot %d", folded.Stream.Version, snapshot.Stream.Version)
	}
	sameStream(t, folded.Stream, snapshot.Stream)
	if len(folded.Streaming) != 0 {
		t.Fatalf("streamed text kept after its item was recorded: %+v", folded.Streaming)
	}
}

func TestBotdAnApprovalOpensOnTheThreadViewAndAnsweringItSettlesTheTurn(t *testing.T) {
	needBotd(t)
	c := local(t)
	ctx := testContext(t)
	project := newProject(t, c, "approval")
	thread := protocol.ThreadId(NewCommandID())
	view := c.Thread(thread)
	if _, err := view.Reached(ctx, nil); err != nil {
		t.Fatal(err)
	}
	createThread(t, c, thread, project, "Approve", "approval_required")
	turn := sendMessage(t, c, thread, "approval: clean up")
	open := func(r protocol.Request) bool { return r.Resolution == nil }
	waiting, err := view.Until(ctx, func(s Snapshot[ThreadState]) bool {
		return s.Value.Stream.Thread != nil && slices.ContainsFunc(s.Value.Stream.Thread.Requests, open)
	})
	if err != nil {
		t.Fatal(err)
	}
	requests := waiting.Stream.Thread.Requests
	request := requests[slices.IndexFunc(requests, open)]
	if request.Details.Kind != "approval" {
		t.Fatalf("details %+v", request.Details)
	}
	mustCommand(t, c, protocol.RequestBody{Method: "thread_command", Thread: thread, Command: raw(map[string]any{
		"type": "answer_request", "request": request.ID, "answer": map[string]any{"kind": "choose", "option": request.Details.Options[0].ID},
	})})
	folded, err := view.Until(ctx, settled(turn))
	if err != nil {
		t.Fatal(err)
	}
	if slices.ContainsFunc(folded.Stream.Thread.Requests, open) {
		t.Fatal("a request is still open")
	}
	snapshot, err := c.Thread(thread).Until(ctx, settled(turn))
	if err != nil {
		t.Fatal(err)
	}
	sameStream(t, folded.Stream, snapshot.Stream)
}

func TestBotdTwoClientsSeeEachOthersSessionsLive(t *testing.T) {
	needBotd(t)
	watcher, driver := local(t), local(t)
	ctx := testContext(t)
	shell := watcher.Shell()
	if _, err := shell.Reached(ctx, nil); err != nil {
		t.Fatal(err)
	}
	thread, _ := newSession(t, driver, newProject(t, driver, "live"), "From the SDK", "hello")
	seen, err := shell.Until(ctx, func(s Snapshot[protocol.ShellSnapshot]) bool {
		return slices.ContainsFunc(s.Value.Threads, func(x protocol.ThreadSummary) bool { return x.ID == thread })
	})
	if err != nil {
		t.Fatal(err)
	}
	if i := slices.IndexFunc(seen.Threads, func(x protocol.ThreadSummary) bool { return x.ID == thread }); seen.Threads[i].Title != "From the SDK" {
		t.Fatalf("title %q", seen.Threads[i].Title)
	}
}

func TestBotdASessionStartedByTheBotCLIShowsUpInTheShellView(t *testing.T) {
	needBotd(t)
	bot := realBotd.cli
	if bot == "" {
		t.Skip("BOT_BIN is not set")
	}
	c := local(t)
	shell := c.Shell()
	root := filepath.Join(realBotd.home, "cli-project")
	if err := os.Mkdir(root, 0o755); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(bot, "new", "--project", root, "--title", "From the CLI", "hello")
	cmd.Env = realBotd.env
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("bot new: %v", err)
	}
	fields := strings.Fields(string(out))
	id := protocol.ThreadId(fields[len(fields)-1])
	seen, err := shell.Until(testContext(t), func(s Snapshot[protocol.ShellSnapshot]) bool {
		return slices.ContainsFunc(s.Value.Threads, func(x protocol.ThreadSummary) bool { return x.ID == id })
	})
	if err != nil {
		t.Fatal(err)
	}
	if i := slices.IndexFunc(seen.Threads, func(x protocol.ThreadSummary) bool { return x.ID == id }); seen.Threads[i].Title != "From the CLI" {
		t.Fatalf("title %q", seen.Threads[i].Title)
	}
}

func TestBotdACommandSentTwiceUnderOneIDRunsOnce(t *testing.T) {
	needBotd(t)
	c := local(t)
	root := filepath.Join(realBotd.home, "twice")
	if err := os.Mkdir(root, 0o755); err != nil {
		t.Fatal(err)
	}
	body := protocol.RequestBody{
		Method: "project_command", Project: raw(NewCommandID()),
		Command: raw(map[string]any{"type": "create", "root": root, "title": "twice"}),
	}
	id := NewCommandID()
	first, err := c.Command(testContext(t), body, CommandOptions{ID: id})
	if err != nil {
		t.Fatal(err)
	}
	again, err := c.Command(testContext(t), body, CommandOptions{ID: id})
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(normal(first), normal(again)) {
		t.Fatalf("first %s, again %s", raw(first), raw(again))
	}
}

func TestBotdViewsGoStaleWhenBotdStopsAndComeBackLive(t *testing.T) {
	needBotd(t)
	c := local(t)
	ctx := testContext(t)
	thread, turn := newSession(t, c, newProject(t, c, "restart"), "Restart", "hello")
	shell := c.Shell()
	transcript := c.Thread(thread)
	if _, err := transcript.Until(ctx, settled(turn)); err != nil {
		t.Fatal(err)
	}
	if _, err := shell.Reached(ctx, nil); err != nil {
		t.Fatal(err)
	}
	stopBotd()
	if _, err := shell.Until(ctx, func(s Snapshot[protocol.ShellSnapshot]) bool { return s.Sync == Stale }); err != nil {
		t.Fatal(err)
	}
	if now := transcript.Get(); now.Sync != Stale || now.Value.Stream.Thread == nil {
		t.Fatalf("a stale view stays readable: %+v", now)
	}
	if err := startBotd(); err != nil {
		t.Fatal(err)
	}
	if _, err := shell.Until(ctx, func(s Snapshot[protocol.ShellSnapshot]) bool {
		return s.Sync == Live && slices.ContainsFunc(s.Value.Threads, func(x protocol.ThreadSummary) bool { return x.ID == thread })
	}); err != nil {
		t.Fatal(err)
	}
	// Sent after the restart, on the same client.
	again := sendMessage(t, c, thread, "again")
	after, err := transcript.Until(ctx, settled(again))
	if err != nil {
		t.Fatal(err)
	}
	if n := len(after.Stream.Thread.Turns); n != 2 {
		t.Fatalf("%d turns", n)
	}
}

func TestBotdResolveChiefFromTheLiveShell(t *testing.T) {
	needBotd(t)
	c := local(t)
	shell := c.Shell()
	now, err := shell.Until(testContext(t), func(s Snapshot[protocol.ShellSnapshot]) bool {
		return s.Sync == Live && slices.ContainsFunc(s.Value.Bots, func(b protocol.BotSummary) bool { return b.Name == "chief" && b.StandingThread != "" })
	})
	if err != nil {
		t.Fatal(err)
	}
	hello := c.Hello()
	rows := SessionContacts(hello.Server, &now, shell.Get().Sync, hello.Role)
	for _, match := range rows {
		if match.Address == "chief@"+hello.Server {
			if match.Key != nil || match.StandingThread == "" || !slices.ContainsFunc(now.Bots, func(b protocol.BotSummary) bool {
				return b.Name == "chief" && b.ID == match.Bot && b.StandingThread == match.StandingThread
			}) {
				t.Fatal("chief did not resolve")
			}
			opened, err := c.Thread(match.StandingThread).Until(testContext(t), func(s Snapshot[ThreadState]) bool { return s.Sync == Live })
			if err != nil || opened.Stream.Thread == nil || opened.Stream.Thread.ID != match.StandingThread {
				t.Fatalf("open chief: %v", err)
			}
			return
		}
	}
	t.Fatal("missing chief")
}
