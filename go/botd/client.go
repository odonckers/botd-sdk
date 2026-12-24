// Package botd is a client for botd's wire protocol: it connects to a
// local server or one across a bridge, sends requests and commands, and
// keeps live views of the shell and of threads.
//
// It runs no process of its own. A bridge route runs the command you
// wrote, and a server is started only when you pass Options.Autostart.
package botd

import (
	"bufio"
	"context"
	"encoding/json"
	"math/rand/v2"
	"slices"
	"strings"
	"sync"
	"time"
	"unicode"

	"github.com/odonckers/botlib/go/protocol"
)

// answers says what each request method is answered with.
var answers = map[string]string{
	"subscribe":            "subscribed",
	"unsubscribe":          "unsubscribed",
	"describe_server":      "server",
	"thread_command":       "outcome",
	"project_command":      "outcome",
	"bot_command":          "outcome",
	"submit_task":          "task_submitted",
	"read_task":            "task",
	"capture":              "capture_stored",
	"item_output":          "item_output",
	"curate_memory":        "memory",
	"query_activity":       "activity",
	"prune_activity":       "pruned",
	"configure":            "configured",
	"agent_command":        "command_result",
	"report_presence":      "presence_reported",
	"register_notifier":    "notifier_registered",
	"unregister_notifier":  "notifier_unregistered",
	"create_pairing_code":  "pairing_code",
	"list_devices":         "devices",
	"revoke_device":        "device_revoked",
	"revoke_peer_link":     "peer_link_revoked",
	"review_peer_restage":  "peer_send_review",
	"restage_peer_task":    "peer_restage_attempted",
	"review_peer_send":     "peer_send_review",
	"send_peer_task":       "peer_sent",
	"read_peer_decision":   "peer_decision_status",
	"review_peer_task":     "peer_task_review",
	"decide_peer_task":     "peer_task_decision",
	"read_bot_settings":    "bot_settings",
	"preview_bot_model":    "bot_model_impact",
	"save_bot_settings":    "bot_settings_saved",
	"list_contacts":        "contacts",
	"resolve_contact":      "contacts",
	"subscribe_management": "subscribed",
	"inspect_turn":         "turn_observation",
	"run_proposal":         "proposal",
	"release_proposal":     "proposal",
	"read_proposal_answer": "proposal_answer",
	"grant_proposal":       "proposal",
	"read_proposal":        "proposal",
	"revoke_proposal":      "proposal",
	"propose_task":         "proposal_received",
	"create_guest_code":    "pairing_code",
}

// Options says how to connect.
type Options struct {
	// The host to reach, a [hosts.<name>] table in config.toml. Default:
	// the host marked default, else local.
	Host string
	// Routes to try in order, instead of a host from config.toml.
	Routes []Route
	// The config.toml to read hosts from. Default: DefaultConfigPath().
	Config string
	// The client's name and version, for the server's log.
	Name string
	// The command that starts a server when a socket route finds none,
	// such as ["botd"]. Off by default: without it this package starts
	// nothing.
	Autostart []string
}

// State is the connection's state.
type State string

const (
	Connecting   State = "connecting"
	Connected    State = "connected"
	Disconnected State = "disconnected"
)

// Status is the connection's state, with the hello and route when
// connected and the reason when disconnected.
type Status struct {
	State  State
	Hello  *protocol.ServerHello
	Route  string
	Reason string
}

const (
	// How long the server has to answer the hello.
	helloTimeout = 30 * time.Second
	// How long an auto-started server has to open its socket.
	startupTimeout = 15 * time.Second
	// The longest pause between reconnect attempts.
	maxBackoff = 5 * time.Second
	// Delta credit granted per thread subscription, topped up at half.
	credit = 256
	// How long Command keeps trying a command whose outcome is unknown.
	retryFor = 30 * time.Second
	// Frames waiting to be written before the connection counts as stuck.
	outQueue = 4096
)

// Client is a connection to a botd server. It reconnects with capped,
// jittered backoff when the link drops or goes silent, and resubscribes
// every open view. It is safe for concurrent use.
type Client struct {
	routes  []Route
	options Options

	mu            sync.Mutex
	live          *conn
	status        Status
	statusChanged chan struct{}
	scope         *connectionScope
	scopeExpired  chan struct{}
	lastHello     *protocol.ServerHello
	nextCall      protocol.CallId
	nextWire      protocol.SubscriptionId
	failures      int
	retry         *time.Timer
	closed        bool
	pending       map[protocol.CallId]pending
	subs          map[*sub]struct{}
}

// pending is a request waiting for its answer: a caller's request, a
// view's subscribe, or one whose answer nobody needs.
type pending struct {
	projectSettings bool
	reply           chan reply
	sub             *sub
	wire            protocol.SubscriptionId
}

type reply struct {
	raw  json.RawMessage
	body protocol.ResponseBody
	err  error
}

// Each change allocates a new scope so a command cannot retry across a
// change and back, even if the final hello matches the original.
type connectionScope struct {
	route    int
	endpoint string
	server   string
	logID    protocol.LogId
	role     protocol.Role
}

// conn is one open link that has said hello.
type conn struct {
	link      *link
	route     int
	reader    *bufio.Reader
	hello     protocol.ServerHello
	since     time.Time
	lastSent  time.Time
	lastHeard time.Time
	out       chan []byte
	done      chan struct{}
}

// Connect connects to a botd server, and keeps the connection up from
// then on. It fails with unreachable when no route answers.
func Connect(ctx context.Context, options Options) (*Client, error) {
	routes := options.Routes
	if routes == nil {
		hosts, err := ReadHosts(options.Config)
		if err != nil {
			return nil, err
		}
		host, err := PickHost(hosts, options.Host)
		if err != nil {
			return nil, err
		}
		routes = host.Routes
	}
	if len(routes) == 0 {
		return nil, errorf("unreachable", "No routes to try.")
	}
	routes = slices.Clone(routes)
	for i := range routes {
		routes[i].Command = slices.Clone(routes[i].Command)
	}
	c := &Client{
		routes:        routes,
		options:       options,
		status:        Status{State: Connecting},
		statusChanged: make(chan struct{}),
		nextCall:      1,
		nextWire:      1,
		pending:       map[protocol.CallId]pending{},
		subs:          map[*sub]struct{}{},
	}
	live, err := c.open(ctx)
	if err != nil {
		return nil, err
	}
	c.mu.Lock()
	c.attach(live)
	c.mu.Unlock()
	return c, nil
}

// Status returns the connection's state.
func (c *Client) Status() Status {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.status
}

// StatusChanged returns a channel that closes on the next change of
// status.
func (c *Client) StatusChanged() <-chan struct{} {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.statusChanged
}

// Hello returns the server's hello on the current connection, or the last
// one.
func (c *Client) Hello() *protocol.ServerHello {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.lastHello
}

// Shell follows the shell: projects, thread summaries, bots, tasks and the
// decision queue.
func (c *Client) Shell() *View[protocol.ShellSnapshot] {
	return subscribe(c, mirror[protocol.ShellSnapshot]{
		target: protocol.Target{Kind: "shell"},
		snapshot: func(b protocol.SnapshotBody) (protocol.ShellSnapshot, bool) {
			return protocol.ShellSnapshot{
				AgentDecisions: b.AgentDecisions,
				Bots:           b.Bots,
				Decisions:      b.Decisions,
				Projects:       b.Projects,
				Tasks:          b.Tasks,
				Threads:        b.Threads,
			}, b.Kind == "shell"
		},
		event: func(v protocol.ShellSnapshot, b protocol.EventBody) (protocol.ShellSnapshot, bool) {
			if b.Kind != "shell" {
				return v, false
			}
			return ApplyShellChanges(v, b.Changes)
		},
	})
}

// Thread follows one thread: its latest turns, then every event, with
// streaming text.
func (c *Client) Thread(id protocol.ThreadId) *View[ThreadState] {
	return subscribe(c, threadMirror(id))
}

func threadMirror(id protocol.ThreadId) mirror[ThreadState] {
	return mirror[ThreadState]{
		target:  protocol.Target{Kind: "thread", Thread: id},
		resumes: true,
		snapshot: func(b protocol.SnapshotBody) (ThreadState, bool) {
			if b.Kind != "thread" || b.Stream == nil {
				return ThreadState{}, false
			}
			return ThreadFromSnapshot(*b.Stream), true
		},
		event: func(v ThreadState, b protocol.EventBody) (ThreadState, bool) {
			if b.Kind != "thread" || b.Version == nil || b.RecordedAt == nil {
				return v, false
			}
			return ApplyThreadRecord(v, protocol.ThreadRecord{
				Command:      b.Command,
				Event:        b.Event,
				Origin:       b.Origin,
				OutputElided: b.OutputElided,
				RecordedAt:   *b.RecordedAt,
				Version:      *b.Version,
			})
		},
		delta: ApplyDelta,
	}
}

// Request sends a request and returns its answer. A refusal is an *Error
// carrying the protocol's code. A request sent while disconnected fails
// with not_connected, and one whose connection dropped before the answer
// with outcome_unknown. Subscriptions belong to views: use Shell and
// Thread.
func (c *Client) Request(ctx context.Context, body protocol.RequestBody) (protocol.ResponseBody, error) {
	return c.request(ctx, body, nil)
}

func (c *Client) request(ctx context.Context, body protocol.RequestBody, scope *connectionScope) (protocol.ResponseBody, error) {
	if body.Method == "subscribe" || body.Method == "subscribe_management" || body.Method == "unsubscribe" {
		return protocol.ResponseBody{}, errorf("unexpected", "Views manage subscriptions: use Shell or Thread.")
	}
	reply, err := c.exchangeOn(ctx, body, nil, scope)
	answer := reply.body
	if err != nil {
		return answer, err
	}
	if body.Method == "review_peer_worker" || body.Method == "confirm_peer_worker" {
		var command protocol.CommandId
		var task protocol.TaskId
		matches := answer.Kind == "peer_worker_review" && answer.Action == body.Action &&
			answer.Review != "" && workerText(answer.Summary, false)
		if body.Method == "confirm_peer_worker" {
			matches = (body.Action == "present" && answer.Kind == "peer_worker_presented") ||
				(body.Action == "receive" && answer.Kind == "peer_worker_result" &&
					answer.Start != "" && answer.Release != "" && answer.Start != answer.Release &&
					workerText(answer.Text, true))
		}
		if !matches || (body.Action != "present" && body.Action != "receive") ||
			json.Unmarshal(body.Command, &command) != nil || command == "" || command != answer.Command ||
			body.Parent == "" || body.Parent != answer.Parent ||
			json.Unmarshal(answer.Task, &task) != nil || body.Task == "" || body.Task != task {
			return protocol.ResponseBody{}, errorf("unexpected", "Peer worker reply does not match the request.")
		}
		return answer, nil
	}
	if expected, known := answers[body.Method]; known && answer.Kind != expected {
		return answer, errorf("unexpected", "botd answered %s with %s, not %s.", body.Method, answer.Kind, expected)
	}
	return answer, nil
}

func workerText(text string, result bool) bool {
	if (result && len(text) > 16384) || strings.TrimSpace(text) == "" {
		return false
	}
	for _, r := range text {
		if unicode.IsControl(r) && r != '\n' && !(result && r == '\t') {
			return false
		}
	}
	return true
}

// CommandOptions changes how Command sends a command.
type CommandOptions struct {
	// The command id to send under. Default: a new version 7 id.
	ID protocol.CommandId
	// How long to keep trying. Default: 30 seconds.
	RetryFor time.Duration
}

// Command sends a request that carries a command id, under a new version 7
// id or under options.ID. When the connection drops before the answer, or
// the server answers unavailable, it waits for the connection and sends
// the command again under the same id. A route, server, role or log
// change stops retries with outcome_unknown and the original CommandID,
// as does a refused reconnect or reaching RetryFor.
func (c *Client) Command(ctx context.Context, body protocol.RequestBody, options CommandOptions) (protocol.ResponseBody, error) {
	if body.Method == "review_peer_worker" || body.Method == "confirm_peer_worker" {
		return protocol.ResponseBody{}, errorf("unexpected", "Use a single request for peer worker operations.")
	}
	id := options.ID
	if id == "" {
		id = NewCommandID()
	}
	wait := options.RetryFor
	if wait == 0 {
		wait = retryFor
	}
	ctx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	body.CommandID = id
	unknown := func() error {
		return &Error{Code: "outcome_unknown", Message: "botd did not answer command " + string(id) + ". Check the outcome on the original server before retrying under the same id.", CommandID: id}
	}
	c.mu.Lock()
	scope, expired := c.scope, c.scopeExpired
	c.mu.Unlock()
	if scope == nil {
		return protocol.ResponseBody{}, errorf("not_connected", "Reconnect was refused, so nothing was sent.")
	}
	for attempt := 0; ; attempt++ {
		answer, err := c.request(ctx, body, scope)
		if err == nil {
			return answer, nil
		}
		if err == errScopeChanged || ctx.Err() != nil {
			return answer, unknown()
		}
		e, ok := err.(*Error)
		if !ok || e.CommandID == id || (e.Code != "outcome_unknown" && e.Code != "not_connected" && e.Code != "unavailable") {
			return answer, err
		}
		c.mu.Lock()
		closed := c.closed
		c.mu.Unlock()
		if closed {
			return answer, unknown()
		}
		base := min(100*time.Millisecond<<min(attempt, 5), maxBackoff)
		select {
		case <-time.After(base/2 + rand.N(base/2+1)):
		case <-expired:
			return answer, unknown()
		case <-ctx.Done():
			return answer, unknown()
		}
		c.waitConnected(ctx, expired)
	}
}

// Close closes the connection and every view.
func (c *Client) Close() {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return
	}
	c.closed = true
	if c.retry != nil {
		c.retry.Stop()
	}
	subs := make([]*sub, 0, len(c.subs))
	for s := range c.subs {
		subs = append(subs, s)
	}
	c.drop("The client closed.")
	c.mu.Unlock()
	for _, s := range subs {
		s.close()
	}
}

// ---- Views -----------------------------------------------------------------

// mirror says how a kind of subscription reads its frames.
type mirror[T any] struct {
	target protocol.Target
	// Whether to resume from the view's cursor after a reconnect, rather
	// than take a new snapshot.
	resumes  bool
	snapshot func(protocol.SnapshotBody) (T, bool)
	// The value after the event, or false to start again from a snapshot.
	event func(T, protocol.EventBody) (T, bool)
	delta func(T, protocol.Delta) T
}

// sub is one subscription the client keeps across connections. Its
// methods reach the typed view; the client calls them under its lock.
type sub struct {
	target  protocol.Target
	resumes bool
	streams bool
	wire    protocol.SubscriptionId
	spent   int64

	setSync  func(Sync, string)
	forget   func(clear bool)
	sequence func() (*protocol.Sequence, bool)
	snapshot func(protocol.SnapshotBody, *protocol.Sequence) bool
	event    func(protocol.EventBody, *protocol.Sequence, *protocol.Sequence) bool
	delta    func(protocol.Delta)
	close    func()
}

func subscribe[T any](c *Client, m mirror[T]) *View[T] {
	return subscribeOn(c, m, nil)
}

func subscribeOn[T any](c *Client, m mirror[T], session <-chan struct{}) *View[T] {
	s := &sub{target: m.target, resumes: m.resumes, streams: m.delta != nil}
	view := newView[T](func() {
		c.mu.Lock()
		defer c.mu.Unlock()
		delete(c.subs, s)
		if s.wire != 0 {
			c.unsubscribe(s.wire)
		}
	})
	s.close = view.Close
	s.setSync = func(sync Sync, err string) {
		view.set(func(n *Snapshot[T]) {
			n.Sync, n.Err = sync, err
			if sync == Failed {
				n.Value, n.Sequence = nil, nil
			}
		})
	}
	// forget drops the view's cursor, and its value too when clear is set.
	s.forget = func(clear bool) {
		view.set(func(n *Snapshot[T]) {
			n.Sequence = nil
			if clear {
				n.Value = nil
			}
		})
	}
	s.sequence = func() (*protocol.Sequence, bool) {
		now := view.Get()
		return now.Sequence, now.Value != nil
	}
	s.snapshot = func(b protocol.SnapshotBody, seq *protocol.Sequence) bool {
		value, ok := m.snapshot(b)
		if ok {
			view.set(func(n *Snapshot[T]) {
				n.Value, n.Sequence, n.Sync, n.Err = &value, seq, Live, ""
			})
		}
		return ok
	}
	s.event = func(b protocol.EventBody, seq, previous *protocol.Sequence) bool {
		ok := false
		view.set(func(n *Snapshot[T]) {
			if n.Value == nil || !sameSequence(n.Sequence, previous) {
				return
			}
			var value T
			if value, ok = m.event(*n.Value, b); ok {
				n.Value, n.Sequence = &value, seq
			}
		})
		return ok
	}
	s.delta = func(d protocol.Delta) {
		if m.delta == nil {
			return
		}
		view.set(func(n *Snapshot[T]) {
			if n.Value != nil {
				value := m.delta(*n.Value, d)
				n.Value = &value
			}
		})
	}

	c.mu.Lock()
	defer c.mu.Unlock()
	if session != nil && (c.live == nil || c.live.done != session) {
		return nil
	}
	if c.closed {
		view.set(func(n *Snapshot[T]) { n.Sync, n.Err = Failed, "The client is closed." })
		return view
	}
	c.subs[s] = struct{}{}
	if c.live != nil {
		c.sendSubscribe(s)
	} else {
		view.set(func(n *Snapshot[T]) { n.Sync = Stale })
	}
	return view
}

func sameSequence(a, b *protocol.Sequence) bool {
	if a == nil || b == nil {
		return a == nil && b == nil
	}
	return *a == *b
}

// sendSubscribe subscribes under a new wire id, resuming from the view's
// cursor where its kind allows.
func (c *Client) sendSubscribe(s *sub) {
	if c.live == nil {
		// The connection dropped on the way here; the next one resubscribes.
		s.wire = 0
		s.setSync(Stale, "")
		return
	}
	wire := c.nextWire
	c.nextWire++
	s.wire = wire
	s.spent = 0
	s.setSync(Syncing, "")
	body := protocol.RequestBody{Method: "subscribe", Subscription: &wire, Target: &s.target}
	if seq, has := s.sequence(); s.resumes && has && seq != nil {
		// after is a sequence here; other methods give it another type, so
		// the merged body carries it raw.
		body.After, _ = json.Marshal(*seq)
	}
	id := c.nextCall
	c.nextCall++
	c.pending[id] = pending{sub: s, wire: wire}
	c.send(protocol.ClientFrame{Type: "request", ID: &id, Body: &body})
	if s.streams {
		frames := int64(credit)
		c.send(protocol.ClientFrame{Type: "credit", Subscription: &wire, Frames: &frames})
	}
}

func (c *Client) unsubscribe(wire protocol.SubscriptionId) {
	if c.live == nil {
		return
	}
	id := c.nextCall
	c.nextCall++
	c.pending[id] = pending{}
	c.send(protocol.ClientFrame{Type: "request", ID: &id, Body: &protocol.RequestBody{Method: "unsubscribe", Subscription: &wire}})
}

// restart drops a view's cursor and takes it again from a snapshot. Its
// last value stays readable meanwhile.
func (c *Client) restart(s *sub) {
	if s.wire != 0 {
		c.unsubscribe(s.wire)
	}
	s.forget(false)
	c.sendSubscribe(s)
}

func (c *Client) subOf(wire *protocol.SubscriptionId) *sub {
	if wire == nil {
		return nil
	}
	for s := range c.subs {
		if s.wire == *wire {
			return s
		}
	}
	return nil
}

// ---- Frames from the server ----------------------------------------------------

// receive handles one frame. The caller holds c.mu.
func (c *Client) receive(frame protocol.ServerFrame) {
	switch frame.Type {
	case "response":
		if frame.ID == nil {
			return
		}
		p, ok := c.pending[*frame.ID]
		delete(c.pending, *frame.ID)
		var body protocol.ResponseBody
		var err error
		if p.projectSettings {
			var header struct {
				Kind string `json:"kind"`
			}
			err = json.Unmarshal(frame.Body, &header)
			body.Kind = header.Kind
		} else {
			err = json.Unmarshal(frame.Body, &body)
		}
		if err != nil {
			why := "botd sent an answer this package cannot read: " + err.Error()
			if p.reply != nil {
				p.reply <- reply{err: errorf("malformed", "%s", why)}
			}
			if current(p) {
				p.sub.wire = 0
				p.sub.setSync(Failed, why)
			}
			return
		}
		if p.reply != nil {
			p.reply <- reply{body: body, raw: frame.Body}
		}
		// A resumed subscription gets no snapshot: it is live as it stands.
		if ok && current(p) && body.Kind == "subscribed" && body.Resumed != nil && *body.Resumed {
			p.sub.setSync(Live, "")
		}
	case "error":
		if frame.ID == nil {
			c.lostLocked(c.live, frame.Message)
			return
		}
		p := c.pending[*frame.ID]
		delete(c.pending, *frame.ID)
		if p.reply != nil {
			p.reply <- reply{err: errorf(string(frame.Code), "%s", frame.Message)}
		}
		if current(p) {
			p.sub.wire = 0
			p.sub.setSync(Failed, frame.Message)
		}
	case "snapshot":
		s := c.subOf(frame.Subscription)
		if s == nil {
			return
		}
		var body protocol.SnapshotBody
		if json.Unmarshal(frame.Body, &body) != nil || !s.snapshot(body, frame.Sequence) {
			c.restart(s)
		}
	case "event":
		s := c.subOf(frame.Subscription)
		if s == nil {
			return
		}
		var body protocol.EventBody
		if json.Unmarshal(frame.Body, &body) != nil || !s.event(body, frame.Sequence, frame.Previous) {
			c.restart(s)
		}
	case "delta":
		s := c.subOf(frame.Subscription)
		if s == nil || !s.streams || frame.Delta == nil {
			return
		}
		s.delta(*frame.Delta)
		if s.spent++; s.spent >= credit/2 {
			frames := s.spent
			s.spent = 0
			c.send(protocol.ClientFrame{Type: "credit", Subscription: frame.Subscription, Frames: &frames})
		}
	case "resync":
		// The server already ended it: subscribe afresh, from a snapshot.
		s := c.subOf(frame.Subscription)
		if s == nil {
			return
		}
		s.wire = 0
		s.forget(false)
		c.sendSubscribe(s)
	default:
		// Heartbeats, and frame types a newer server added.
	}
}

// current reports whether a subscribe was answered on the wire id its view
// still uses: a view resubscribed since ignores the old answer.
func current(p pending) bool {
	return p.sub != nil && p.sub.wire == p.wire
}
