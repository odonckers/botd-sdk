package botd

import (
	"bufio"
	"context"
	"encoding/json"
	"math/rand/v2"
	"os/exec"
	"strings"
	"syscall"
	"time"

	"github.com/odonckers/botlib/go/protocol"
)

// open tries each route in order, and says hello on the first that
// answers.
func (c *Client) open(ctx context.Context) (*conn, error) {
	var reasons []string
	for index, route := range c.routes {
		l, err := c.dial(ctx, route)
		if err == nil {
			var live *conn
			if live, err = c.hello(ctx, l); err == nil {
				live.route = index
				return live, nil
			}
		}
		if !IsCode(err, "unreachable") && !IsCode(err, "closed") {
			return nil, err
		}
		reasons = append(reasons, err.Error())
	}
	return nil, errorf("unreachable", "Could not reach botd. %s", strings.Join(reasons, " "))
}

func (c *Client) dial(ctx context.Context, route Route) (*link, error) {
	l, err := dial(ctx, route)
	autostart := c.options.Autostart
	if err == nil || route.Kind != "socket" || len(autostart) == 0 {
		return l, err
	}
	cmd := exec.Command(autostart[0], autostart[1:]...)
	cmd.Dir = "/"
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := cmd.Start(); err != nil {
		return nil, errorf("unreachable", "Cannot run `%s`: %v", strings.Join(autostart, " "), err)
	}
	go func() { _ = cmd.Wait() }()
	until := time.Now().Add(startupTimeout)
	for {
		select {
		case <-time.After(50 * time.Millisecond):
		case <-ctx.Done():
			return nil, ctx.Err()
		}
		if l, err := dial(ctx, route); err == nil {
			return l, nil
		}
		if time.Now().After(until) {
			path := route.Path
			if path == "" {
				path = DefaultSocketPath()
			}
			return nil, errorf("unreachable", "Started `%s`, but nothing answered at %s.", strings.Join(autostart, " "), path)
		}
	}
}

func (c *Client) hello(ctx context.Context, l *link) (*conn, error) {
	name := c.options.Name
	if name == "" {
		name = "botd-client-go"
	}
	proto := int64(Protocol)
	frame, err := encodeFrame(protocol.ClientFrame{Type: "hello", Protocol: &proto, Client: name})
	if err != nil {
		l.close()
		return nil, err
	}
	type first struct {
		frame protocol.ServerFrame
		err   error
	}
	reader := bufio.NewReader(l)
	got := make(chan first, 1)
	go func() {
		// A peer that refused or stopped may already have said why, so a
		// failed write still reads what it sent.
		_, _ = l.Write(frame)
		raw, err := readFrame(reader)
		if err != nil {
			if _, ok := err.(*Error); !ok {
				err = errorf("closed", "%s: botd closed the connection before its hello.", l.describe)
			}
			got <- first{err: err}
			return
		}
		var f protocol.ServerFrame
		if err := json.Unmarshal(raw, &f); err != nil {
			got <- first{err: errorf("malformed", "%s: %v", l.describe, err)}
			return
		}
		got <- first{frame: f}
	}()
	timer := time.NewTimer(helloTimeout)
	defer timer.Stop()
	var f first
	select {
	case f = <-got:
	case <-timer.C:
		f.err = errorf("unreachable", "%s: botd did not answer the hello.", l.describe)
	case <-ctx.Done():
		f.err = ctx.Err()
	}
	if f.err == nil && f.frame.Type == "error" {
		f.err = errorf(string(f.frame.Code), "%s", f.frame.Message)
	} else if f.err == nil && f.frame.Type != "hello" {
		f.err = errorf("malformed", "botd answered the hello with %s.", f.frame.Type)
	}
	if f.err != nil {
		l.close()
		return nil, f.err
	}
	hello := protocol.ServerHello{
		HighWater: f.frame.HighWater,
		LogID:     f.frame.LogID,
		Role:      f.frame.Role,
		Server:    f.frame.Server,
	}
	if f.frame.Protocol != nil {
		hello.Protocol = *f.frame.Protocol
	}
	if f.frame.HeartbeatMs != nil {
		hello.HeartbeatMs = *f.frame.HeartbeatMs
	}
	now := time.Now()
	return &conn{
		link: l, reader: reader, hello: hello, since: now, lastSent: now, lastHeard: now,
		out: make(chan []byte, outQueue), done: make(chan struct{}),
	}, nil
}

// setScope wakes retries even if the next connection matches the old one.
// The caller holds c.mu.
func (c *Client) setScope(scope *connectionScope) {
	if c.scopeExpired != nil {
		close(c.scopeExpired)
	}
	c.scope, c.scopeExpired = scope, make(chan struct{})
}

// attach makes live the current connection. The caller holds c.mu.
func (c *Client) attach(live *conn) {
	hello := live.hello
	c.live = live
	scope := connectionScope{live.route, live.link.describe, hello.Server, hello.LogID, hello.Role}
	known := hello.Role == protocol.RoleOperator || hello.Role == protocol.RoleObserver || hello.Role == protocol.RoleAgent
	changed := c.scope == nil || *c.scope != scope || !known
	if changed {
		c.setScope(&scope)
	}
	var high protocol.Sequence
	if hello.HighWater != nil {
		high = *hello.HighWater
	}
	for s := range c.subs {
		seq, _ := s.sequence()
		if changed || (seq != nil && *seq > high) {
			s.forget(true)
		}
	}
	c.lastHello = &hello
	c.setStatus(Status{State: Connected, Hello: &hello, Route: live.link.describe})
	go c.write(live)
	go c.read(live)
	go c.beat(live)
	for s := range c.subs {
		c.sendSubscribe(s)
	}
}

func (c *Client) write(live *conn) {
	for {
		select {
		case frame := <-live.out:
			if _, err := live.link.Write(frame); err != nil {
				c.lost(live, err.Error())
				return
			}
		case <-live.done:
			return
		}
	}
}

func (c *Client) read(live *conn) {
	for {
		raw, err := readFrame(live.reader)
		if err != nil {
			reason := "botd closed the connection."
			if e, ok := err.(*Error); ok {
				reason = e.Message
			}
			c.lost(live, reason)
			return
		}
		var frame protocol.ServerFrame
		if err := json.Unmarshal(raw, &frame); err != nil {
			c.lost(live, "botd sent a frame this package cannot read: "+err.Error())
			return
		}
		c.mu.Lock()
		if c.live != live {
			c.mu.Unlock()
			return
		}
		live.lastHeard = time.Now()
		c.receive(frame)
		c.mu.Unlock()
	}
}

// beat sends a heartbeat when the client has been quiet for an interval,
// and drops a connection the server left silent for three.
func (c *Client) beat(live *conn) {
	beat := time.Duration(max(live.hello.HeartbeatMs, 1)) * time.Millisecond
	ticker := time.NewTicker(max(beat/4, 10*time.Millisecond))
	defer ticker.Stop()
	for {
		select {
		case <-live.done:
			return
		case now := <-ticker.C:
			c.mu.Lock()
			if c.live != live {
				c.mu.Unlock()
				return
			}
			if now.Sub(live.lastHeard) > 3*beat {
				c.lostLocked(live, "botd went silent.")
			} else if now.Sub(live.lastSent) >= beat {
				c.send(protocol.ClientFrame{Type: "heartbeat"})
			}
			c.mu.Unlock()
		}
	}
}

func (c *Client) lost(live *conn, reason string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.lostLocked(live, reason)
}

func (c *Client) lostLocked(live *conn, reason string) {
	if live == nil || c.live != live {
		return
	}
	c.drop(reason)
	if c.closed {
		return
	}
	// Only a connection that held counts as a success, so a server that
	// drops every connection at once still gets backed off.
	if time.Since(live.since) >= time.Duration(live.hello.HeartbeatMs)*time.Millisecond {
		c.failures = 0
	}
	c.schedule()
}

// drop ends the current connection. The caller holds c.mu.
func (c *Client) drop(reason string) {
	if live := c.live; live != nil {
		c.live = nil
		close(live.done)
		live.link.close()
	}
	for id, p := range c.pending {
		if p.reply != nil {
			p.reply <- reply{err: errorf("outcome_unknown", "The connection dropped before botd answered: %s", reason)}
		}
		delete(c.pending, id)
	}
	for s := range c.subs {
		s.wire = 0
		s.setSync(Stale, "")
	}
	c.setStatus(Status{State: Disconnected, Reason: reason})
}

func (c *Client) schedule() {
	c.failures++
	base := min(100*time.Millisecond<<min(c.failures, 6), maxBackoff)
	pause := base/2 + rand.N(base/2+1)
	c.retry = time.AfterFunc(pause, func() {
		c.mu.Lock()
		if c.closed {
			c.mu.Unlock()
			return
		}
		c.setStatus(Status{State: Connecting})
		c.mu.Unlock()
		live, err := c.open(context.Background())
		c.mu.Lock()
		defer c.mu.Unlock()
		switch {
		case c.closed:
			if live != nil {
				live.link.close()
			}
		case err != nil:
			if IsCode(err, "forbidden") || IsCode(err, "unauthenticated") {
				c.setScope(nil)
				for s := range c.subs {
					s.forget(true)
				}
			}
			c.setStatus(Status{State: Disconnected, Reason: err.Error()})
			c.schedule()
		default:
			c.attach(live)
		}
	})
}

// waitConnected stops waiting if the command's scope expires.
func (c *Client) waitConnected(ctx context.Context, expired <-chan struct{}) {
	for {
		c.mu.Lock()
		connected, changed := c.live != nil, c.statusChanged
		c.mu.Unlock()
		if connected {
			return
		}
		select {
		case <-changed:
		case <-expired:
			return
		case <-ctx.Done():
			return
		}
	}
}

func (c *Client) setStatus(status Status) {
	c.status = status
	close(c.statusChanged)
	c.statusChanged = make(chan struct{})
}

// send queues a frame on the current connection. The caller holds c.mu.
func (c *Client) send(frame protocol.ClientFrame) {
	live := c.live
	if live == nil {
		return
	}
	if data, err := encodeFrame(frame); err == nil {
		c.queue(data)
	}
}

// queue queues an encoded frame on the current connection. The caller
// holds c.mu.
func (c *Client) queue(data []byte) {
	live := c.live
	if live == nil {
		return
	}
	live.lastSent = time.Now()
	select {
	case live.out <- data:
	default:
		c.lostLocked(live, "botd stopped reading.")
	}
}

// exchange keeps the original reply for methods newer than the generated schema.
func (c *Client) exchange(ctx context.Context, body any, session <-chan struct{}) (reply, error) {
	return c.exchangeOn(ctx, body, session, nil)
}

var errScopeChanged = errorf("outcome_unknown", "Connection changed before retry.")

func (c *Client) exchangeOn(ctx context.Context, body any, session <-chan struct{}, scope *connectionScope) (reply, error) {
	c.mu.Lock()
	if scope != nil && c.scope != scope {
		c.mu.Unlock()
		return reply{}, errScopeChanged
	}
	if c.closed {
		c.mu.Unlock()
		return reply{}, errorf("not_connected", "The client is closed.")
	}
	if c.live == nil {
		c.mu.Unlock()
		return reply{}, errorf("not_connected", "Not connected to botd, so nothing was sent.")
	}
	if err := ctx.Err(); err != nil {
		c.mu.Unlock()
		return reply{}, err
	}
	id := c.nextCall
	if session != nil && session != c.live.done {
		c.mu.Unlock()
		return reply{}, errorf("unavailable", "Connection changed.")
	}
	data, err := encodeFrame(map[string]any{"type": "request", "id": id, "body": body})
	if err != nil {
		c.mu.Unlock()
		return reply{}, err
	}
	c.nextCall++
	answer := make(chan reply, 1)
	// ReadBotSettings validates the original JSON one control at a time.
	// A typed Request must still decode the entire generated response.
	projected, _ := body.(map[string]any)
	c.pending[id] = pending{reply: answer, projectSettings: projected["method"] == "read_bot_settings"}
	c.queue(data)
	c.mu.Unlock()
	select {
	case r := <-answer:
		return r, r.err
	case <-ctx.Done():
		c.mu.Lock()
		delete(c.pending, id)
		c.mu.Unlock()
		// Sent, so botd may have run it.
		return reply{}, errorf("outcome_unknown", "Stopped waiting for botd's answer: %v", ctx.Err())
	}
}
