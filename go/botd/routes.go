package botd

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/BurntSushi/toml"
)

// Route is one way to reach a server, as `[hosts.<name>].routes` in botd's
// config.toml writes it. Kind is one of:
//
//   - "socket": a local socket at Path. No Path means this machine's
//     default socket.
//   - "bridge": Command, whose standard input and output become the
//     connection, such as ["ssh", "nas", "bot", "bridge"].
//   - "tcp": a server's TCP listener at Address, which needs pairing. Not
//     supported yet: this package skips it and tries the next route.
type Route struct {
	Kind    string   `toml:"kind"`
	Path    string   `toml:"path"`
	Command []string `toml:"command"`
	Address string   `toml:"address"`
}

// SocketRoute is the route to the socket at path, or to this machine's
// default socket when path is empty.
func SocketRoute(path string) Route { return Route{Kind: "socket", Path: path} }

// BridgeRoute is the route through a command's standard input and output.
func BridgeRoute(command ...string) Route { return Route{Kind: "bridge", Command: command} }

// Host is a server this client can reach, from `[hosts.<name>]`.
type Host struct {
	Name    string
	Routes  []Route
	Default bool
}

// DefaultSocketPath is the local socket, by the same rule botd uses:
// $XDG_RUNTIME_DIR/botd/server.sock, else
// $XDG_STATE_HOME/botd/run/server.sock, where XDG_STATE_HOME is
// ~/.local/state by default on every platform.
func DefaultSocketPath() string {
	if runtime := xdg("XDG_RUNTIME_DIR"); runtime != "" {
		return filepath.Join(runtime, "botd", "server.sock")
	}
	state := xdg("XDG_STATE_HOME")
	if state == "" {
		state = filepath.Join(home(), ".local", "state")
	}
	return filepath.Join(state, "botd", "run", "server.sock")
}

// DefaultConfigPath is where botd's config.toml is:
// $XDG_CONFIG_HOME/botd/, where XDG_CONFIG_HOME is ~/.config by default.
func DefaultConfigPath() string {
	config := xdg("XDG_CONFIG_HOME")
	if config == "" {
		config = filepath.Join(home(), ".config")
	}
	return filepath.Join(config, "botd", "config.toml")
}

// xdg reads an XDG directory variable, which counts only when it is an
// absolute path, as botd reads it.
func xdg(name string) string {
	if v := os.Getenv(name); filepath.IsAbs(v) {
		return v
	}
	return ""
}

func home() string {
	h, _ := os.UserHomeDir()
	return h
}

// ReadHosts reads the hosts in config.toml, or in DefaultConfigPath when
// path is empty. A missing file has none but `local`, which always exists
// and reaches this machine's socket unless the file gives it other routes.
func ReadHosts(path string) ([]Host, error) {
	if path == "" {
		path = DefaultConfigPath()
	}
	text, err := os.ReadFile(path)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return nil, err
	}
	var config struct {
		Hosts map[string]map[string]any `toml:"hosts"`
	}
	if _, err := toml.Decode(string(text), &config); err != nil {
		return nil, errorf("invalid_config", "%s: %v", path, err)
	}
	if config.Hosts == nil {
		config.Hosts = map[string]map[string]any{}
	}
	if _, ok := config.Hosts["local"]; !ok {
		config.Hosts["local"] = map[string]any{}
	}
	var hosts []Host
	var defaults []string
	for name, table := range config.Hosts {
		var routes []Route
		if raw, ok := table["routes"]; ok {
			if routes, err = parseRoutes(raw, fmt.Sprintf("%s: hosts.%s.routes", path, name)); err != nil {
				return nil, err
			}
		}
		if len(routes) == 0 && name == "local" {
			routes = []Route{{Kind: "socket"}}
		}
		if len(routes) == 0 {
			return nil, errorf("invalid_config", "%s: hosts.%s.routes is required.", path, name)
		}
		isDefault := table["default"] == true
		if isDefault {
			defaults = append(defaults, name)
		}
		hosts = append(hosts, Host{Name: name, Routes: routes, Default: isDefault})
	}
	if len(defaults) > 1 {
		return nil, errorf("invalid_config", "%s: %s are both the default host.", path, strings.Join(defaults, " and "))
	}
	return hosts, nil
}

func parseRoutes(raw any, where string) ([]Route, error) {
	list, ok := raw.([]map[string]any)
	if !ok {
		if anys, isList := raw.([]any); isList {
			for _, a := range anys {
				m, isMap := a.(map[string]any)
				if !isMap {
					return nil, errorf("invalid_config", "%s must be an array of route tables.", where)
				}
				list = append(list, m)
			}
		} else {
			return nil, errorf("invalid_config", "%s must be an array of route tables.", where)
		}
	}
	routes := make([]Route, 0, len(list))
	for i, r := range list {
		bad := errorf("invalid_config", "%s[%d] is not a socket, bridge or tcp route.", where, i)
		switch r["kind"] {
		case "socket":
			path, ok := r["path"].(string)
			if r["path"] != nil && !ok {
				return nil, bad
			}
			routes = append(routes, Route{Kind: "socket", Path: path})
		case "bridge":
			command, ok := stringList(r["command"])
			if !ok {
				return nil, bad
			}
			routes = append(routes, Route{Kind: "bridge", Command: command})
		case "tcp":
			address, ok := r["address"].(string)
			if !ok {
				return nil, bad
			}
			routes = append(routes, Route{Kind: "tcp", Address: address})
		default:
			return nil, bad
		}
	}
	return routes, nil
}

func stringList(v any) ([]string, bool) {
	list, ok := v.([]any)
	if !ok || len(list) == 0 {
		return nil, false
	}
	out := make([]string, len(list))
	for i, s := range list {
		if out[i], ok = s.(string); !ok {
			return nil, false
		}
	}
	return out, true
}

// PickHost picks the host named name, else the one marked default, else
// `local`.
func PickHost(hosts []Host, name string) (Host, error) {
	find := func(match func(Host) bool) (Host, bool) {
		for _, h := range hosts {
			if match(h) {
				return h, true
			}
		}
		return Host{}, false
	}
	if name != "" {
		if h, ok := find(func(h Host) bool { return h.Name == name }); ok {
			return h, nil
		}
	} else if h, ok := find(func(h Host) bool { return h.Default }); ok {
		return h, nil
	} else if h, ok := find(func(h Host) bool { return h.Name == "local" }); ok {
		return h, nil
	}
	names := make([]string, len(hosts))
	for i, h := range hosts {
		names[i] = h.Name
	}
	return Host{}, errorf("unreachable", "No host named %s in config.toml. It has %s.", name, strings.Join(names, ", "))
}

// link is the byte stream a route opened.
type link struct {
	io.Reader
	io.Writer
	close    func()
	describe string
}

// dial opens a route. It fails with unreachable when nothing answers there.
func dial(ctx context.Context, route Route) (*link, error) {
	switch route.Kind {
	case "socket":
		path := route.Path
		if path == "" {
			path = DefaultSocketPath()
		}
		return dialSocket(ctx, path)
	case "bridge":
		return dialBridge(route.Command)
	case "tcp":
		return nil, errorf("unreachable", "%s: tcp routes are not supported by this package yet.", route.Address)
	}
	return nil, errorf("unreachable", "%q is not a route this package knows.", route.Kind)
}

func dialSocket(ctx context.Context, path string) (*link, error) {
	var d net.Dialer
	conn, err := d.DialContext(ctx, "unix", path)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ECONNREFUSED) {
			return nil, errorf("unreachable", "Nothing answers at %s.", path)
		}
		return nil, errorf("unreachable", "%s: %v", path, err)
	}
	return &link{Reader: conn, Writer: conn, close: func() { conn.Close() }, describe: path}, nil
}

// dialBridge runs the bridge command and uses its standard input and
// output. Its standard error is kept, so a bridge that fails can say why.
func dialBridge(command []string) (*link, error) {
	describe := strings.Join(command, " ")
	if len(command) == 0 {
		return nil, errorf("unreachable", "A bridge route needs a command.")
	}
	cmd := exec.Command(command[0], command[1:]...)
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	stderr := &tail{}
	cmd.Stderr = stderr
	// A descendant that keeps standard error open must not hold up
	// noticing that the bridge stopped.
	cmd.WaitDelay = 500 * time.Millisecond
	if err := cmd.Start(); err != nil {
		return nil, errorf("unreachable", "Cannot run `%s`: %v", describe, err)
	}
	var once sync.Once
	var waitErr error
	wait := func() error {
		once.Do(func() { waitErr = cmd.Wait() })
		return waitErr
	}
	reader := &bridgeReader{stdout: stdout, stopped: func() error {
		err := wait()
		why := strings.TrimSpace(stderr.String())
		if why == "" {
			if err == nil {
				why = "exited with status 0"
			} else {
				why = err.Error()
			}
		}
		return errorf("closed", "The bridge `%s` stopped: %s", describe, why)
	}}
	return &link{
		Reader: reader,
		Writer: stdin,
		close: func() {
			stdin.Close()
			_ = cmd.Process.Kill()
			go wait()
		},
		describe: describe,
	}, nil
}

// bridgeReader turns the end of a bridge's output into an error that says
// why the bridge stopped.
type bridgeReader struct {
	stdout  io.Reader
	stopped func() error
}

func (r *bridgeReader) Read(p []byte) (int, error) {
	n, err := r.stdout.Read(p)
	if err != nil {
		return n, r.stopped()
	}
	return n, nil
}

// tail keeps the last 2000 bytes written to it.
type tail struct {
	mu  sync.Mutex
	buf []byte
}

func (t *tail) Write(p []byte) (int, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.buf = append(t.buf, p...)
	if len(t.buf) > 2000 {
		t.buf = t.buf[len(t.buf)-2000:]
	}
	return len(p), nil
}

func (t *tail) String() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return string(t.buf)
}
