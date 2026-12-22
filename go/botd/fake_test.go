package botd

import (
	"bufio"
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"path/filepath"
	"sync"
	"testing"

	"github.com/odonckers/botd-sdk/go/protocol"
)

// fakeServer is a stand-in botd server on a temporary socket, for tests of
// what a real server rarely does on cue: dropping a connection
// mid-command, going silent, or changing its log.
type fakeServer struct {
	t    *testing.T
	dir  string
	path string
	ln   net.Listener

	mu          sync.Mutex
	conns       []*fakeConn
	server      string
	logID       string
	role        string
	refuseHello string
	highWater   any
	heartbeatMs int64
	// onFrame is called with each frame after the hello.
	onFrame func(*fakeConn, protocol.ClientFrame)
	arrived chan struct{}
}

type fakeConn struct {
	net.Conn
	mu     sync.Mutex
	paused chan struct{}
}

// send writes a frame. Frames are JSON objects, so a test can send what a
// newer server would.
func (c *fakeConn) send(frame map[string]any) {
	body, _ := json.Marshal(frame)
	out := make([]byte, 4+len(body))
	binary.BigEndian.PutUint32(out, uint32(len(body)))
	copy(out[4:], body)
	c.mu.Lock()
	defer c.mu.Unlock()
	_, _ = c.Write(out)
}

func startFake(t *testing.T) *fakeServer {
	t.Helper()
	dir, err := os.MkdirTemp("", "botd-sdk-fake-")
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "s.sock")
	ln, err := net.Listen("unix", path)
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeServer{
		t: t, dir: dir, path: path, ln: ln,
		server: "fake", role: "operator", logID: "0190a000-0000-7000-8000-000000000000",
		heartbeatMs: 10_000,
		onFrame:     func(*fakeConn, protocol.ClientFrame) {},
		arrived:     make(chan struct{}),
	}
	t.Cleanup(func() {
		ln.Close()
		f.mu.Lock()
		for _, c := range f.conns {
			c.Close()
		}
		f.mu.Unlock()
		os.RemoveAll(dir)
	})
	go func() {
		for {
			conn, err := ln.Accept()
			if err != nil {
				return
			}
			go f.serve(&fakeConn{Conn: conn})
		}
	}()
	return f
}

func (f *fakeServer) routes() []Route { return []Route{SocketRoute(f.path)} }

func (f *fakeServer) serve(c *fakeConn) {
	r := bufio.NewReader(c)
	greeted := false
	for {
		raw, err := readFrame(r)
		if err != nil {
			return
		}
		var frame protocol.ClientFrame
		if json.Unmarshal(raw, &frame) != nil {
			return
		}
		f.mu.Lock()
		if !greeted && frame.Type == "hello" {
			greeted = true
			f.conns = append(f.conns, c)
			hello := map[string]any{
				"type": "hello", "protocol": 1, "server": f.server, "log_id": f.logID,
				"high_water": f.highWater, "role": f.role, "heartbeat_ms": f.heartbeatMs,
			}
			if f.refuseHello != "" {
				hello = map[string]any{"type": "error", "code": f.refuseHello, "message": "Access revoked."}
			}
			close(f.arrived)
			f.arrived = make(chan struct{})
			f.mu.Unlock()
			c.send(hello)
			continue
		}
		onFrame := f.onFrame
		f.mu.Unlock()
		onFrame(c, frame)
	}
}

// set changes the server's settings under its lock.
func (f *fakeServer) set(change func(f *fakeServer)) {
	f.mu.Lock()
	defer f.mu.Unlock()
	change(f)
}

// conn waits until n connections have said hello, and returns the nth.
func (f *fakeServer) conn(n int) *fakeConn {
	for {
		f.mu.Lock()
		if len(f.conns) >= n {
			c := f.conns[n-1]
			f.mu.Unlock()
			return c
		}
		arrived := f.arrived
		f.mu.Unlock()
		<-arrived
	}
}

func (f *fakeServer) count() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.conns)
}

// TestMain lets the test binary stand in for a bridge command: with
// BOTD_TEST_BRIDGE set, it joins its standard input and output to that
// socket, as `bot bridge` does over SSH.
func TestMain(m *testing.M) {
	if path := os.Getenv("BOTD_TEST_BRIDGE"); path != "" {
		conn, err := net.Dial("unix", path)
		if err != nil {
			os.Exit(1)
		}
		go func() {
			_, _ = io.Copy(conn, os.Stdin)
			conn.(*net.UnixConn).CloseWrite()
		}()
		_, _ = io.Copy(os.Stdout, conn)
		os.Exit(0)
	}
	code := m.Run()
	tearDownBotd()
	os.Exit(code)
}
