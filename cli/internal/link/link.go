// Package link is the dial-out control channel to the server. It carries a flat
// stream of JSON messages in both directions and knows nothing about their
// meaning — session lifecycle, screen bytes, calls and exec are all just message
// types the host and the server agree on. cheese always dials out, so it works
// from behind NAT; the connection reconnects with backoff and heartbeats while
// up.
package link

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"sync"
	"time"

	"github.com/gorilla/websocket"

	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
)

// Version is the wire-protocol version this build speaks. Both ends announce it
// in the opening handshake (`hello` up, `welcome` down), so a mismatch is
// detectable and future revisions can negotiate capabilities without breaking
// older peers. Bump it only for a breaking change.
const Version = 1

// Msg is the union of every field any control message uses. Only the relevant
// ones are set per message type; the rest are omitted.
type Msg struct {
	T        string `json:"t"`
	V        int    `json:"v,omitempty"`        // protocol version (hello / welcome)
	Executor bool   `json:"executor,omitempty"` // resident executor socket calls
	// Profiles: this connector expands the enrollment's root
	// (place.RootPlaceholder) in the paths it resolves itself.
	Profiles bool `json:"profiles,omitempty"`
	// Machine: this connector listens on a session's platform socket and relays
	// what the sandbox sends there as machine.* streams (host/machine.go).
	Machine bool `json:"machine,omitempty"`
	// Streams: this connector opens the byte streams the server asks for
	// with stream.open and relays them with credit (host/stream.go).
	Streams bool `json:"streams,omitempty"`
	// Python: this connector runs an exec named `cheese-python` on the Python
	// it placed, by path (host.platformPython), and refuses it where it placed
	// none.
	Python bool `json:"python,omitempty"`
	// Runs: this connector answers an execution.run, a program whose standard
	// output comes back whole as execution.data frames, as an execution.call's
	// answer does, with no cap on its size (host/executor.go).
	Runs bool `json:"runs,omitempty"`
	// NoPython, in `hello`, is why this connector placed no Python of the
	// platform's (runtimepath.Unplaced): it starts no screen then, and the
	// server tells whoever asks for one this reason instead of sending it.
	NoPython string `json:"no_python,omitempty"`
	// Which binary is speaking, sent up in `hello`: Build is the sha256 of this
	// connector's own executable, Target its `<os>-<arch>`. V cannot carry this
	// — it moves only for a breaking change, so a build missing a compatibly
	// added capability announces the same version as one that has it, and the
	// server's frame is dropped here with no answer and no clue. Unknown to
	// older peers, which simply announce neither (see the server's
	// connector_build).
	Build   string            `json:"build,omitempty"`
	Target  string            `json:"target,omitempty"`
	Sid     string            `json:"sid,omitempty"`
	Name    string            `json:"name,omitempty"`
	Value   any               `json:"value,omitempty"`
	ID      string            `json:"id,omitempty"`
	Args    []any             `json:"args,omitempty"`
	Error   string            `json:"error,omitempty"`
	Command []string          `json:"command,omitempty"`
	Env     map[string]string `json:"env,omitempty"`
	Screen  string            `json:"screen,omitempty"`
	Cols    int               `json:"cols,omitempty"`
	Rows    int               `json:"rows,omitempty"`
	// Adopt marks a session.create that re-drives a screen whose tmux session
	// already survives on the device (after a server restart or a `cheese update`
	// re-exec): the host re-attaches to the existing tmux instead of spawning a
	// new session. Unknown to older peers (ignored).
	Adopt bool `json:"adopt,omitempty"`
	// Data carries base64-encoded raw terminal bytes for the direct screen
	// channel (screen.data downstream, screen.input upstream).
	Data string `json:"data,omitempty"`
	// Path is the state directory an execution.call names, as the backend
	// recorded it ("$HOME/..."): the connector derives the runner's socket
	// from it.
	Path string `json:"path,omitempty"`
	// Header is the first line a stream.open writes to the executor, which
	// says what the stream is for; Bytes is how much of a stream's output a
	// stream.ack says was taken.
	Header string `json:"header,omitempty"`
	Bytes  int64  `json:"bytes,omitempty"`
	// One-shot command execution: exec (request) / exec.cancel / exec.result,
	// and exec.output while it runs when the request set Stream.
	Cwd       string `json:"cwd,omitempty"`
	Stdin     string `json:"stdin,omitempty"`   // optional input fed to the command
	Timeout   int    `json:"timeout,omitempty"` // caller's max seconds (0 = host default)
	Stdout    string `json:"stdout,omitempty"`
	Stderr    string `json:"stderr,omitempty"`
	Exit      int    `json:"exit,omitempty"`
	Truncated bool   `json:"truncated,omitempty"` // output hit the size cap and was clipped
	// Stream asks for each line the command writes to stderr as it is written,
	// one exec.output frame per line, ahead of the exec.result that still
	// carries all of it. A connector built before this ignores the field and
	// answers with exec.result alone, which is what a caller of it gets.
	Stream bool `json:"stream,omitempty"`
}

// Ping cadence and liveness window. We ping every pingPeriod; the peer's pong
// (or any message) resets a pongWait read deadline. If nothing arrives within
// pongWait — e.g. a half-open connection where the server died but TCP never
// closed — ReadMessage fails and the Run loop reconnects. pingPeriod must be
// comfortably under pongWait. A Heartbeat goes up at the same cadence, and the
// backend's HEARTBEAT_S is this pingPeriod.
const (
	pingPeriod = 15 * time.Second
	pongWait   = 45 * time.Second
)

// Conn maintains the dial-out websocket to the server.
type Conn struct {
	url    string
	token  string
	build  string
	target string

	mu      sync.Mutex
	conn    *websocket.Conn
	writeMu sync.Mutex

	// OnRefused, when set before Run, is called with the HTTP status each time
	// the server answers a dial with a 4xx instead of opening the link, so the
	// caller can ask why (a revoked credential stops the connector). Run keeps
	// dialling either way.
	OnRefused func(status int)
}

// New builds a Conn dialing url, authenticating with token, announcing itself as
// binary build (a sha256) for platform target. Either may be empty when this
// build cannot say — the server then leaves it alone rather than guess.
func New(url, token, build, target string) *Conn {
	return &Conn{url: url, token: token, build: build, target: target}
}

// Run dials and pumps messages to onMsg until ctx is cancelled, reconnecting
// with capped backoff on any drop.
func (c *Conn) Run(ctx context.Context, onMsg func(Msg)) error {
	backoff := time.Second
	// Keep the cap low so a machine comes back quickly after a server restart —
	// screens survive the drop locally, so we want to reattach within seconds,
	// not tens of seconds.
	const maxBackoff = 5 * time.Second
	for {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		connected := c.runOnce(ctx, onMsg)
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if connected {
			backoff = time.Second
		} else if backoff < maxBackoff {
			if backoff *= 2; backoff > maxBackoff {
				backoff = maxBackoff
			}
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(backoff):
		}
	}
}

func (c *Conn) runOnce(ctx context.Context, onMsg func(Msg)) (connected bool) {
	header := http.Header{}
	if c.token != "" {
		header.Set("Authorization", "Bearer "+c.token)
	}
	conn, resp, err := websocket.DefaultDialer.DialContext(ctx, c.url, header)
	if err != nil {
		if resp != nil && resp.StatusCode/100 == 4 && c.OnRefused != nil {
			c.OnRefused(resp.StatusCode)
		}
		return false
	}
	defer conn.Close()

	c.mu.Lock()
	c.conn = conn
	c.mu.Unlock()
	defer func() {
		c.mu.Lock()
		if c.conn == conn {
			c.conn = nil
		}
		c.mu.Unlock()
	}()

	_ = c.Send(Hello(c.build, c.target, runtimepath.Unplaced()))
	// Say it heartbeats immediately, not at the first tick. The backend starts
	// its silence clock only after a heartbeat has been heard
	// (`DeviceHub.silence_allowed`), so until the first one a machine that went
	// to sleep right after dialling in was never timed out and calls to it
	// waited for the socket to close.
	_ = c.Send(Heartbeat())

	// Liveness: reset the read deadline on every pong (and every message below).
	_ = conn.SetReadDeadline(time.Now().Add(pongWait))
	conn.SetPongHandler(func(string) error {
		return conn.SetReadDeadline(time.Now().Add(pongWait))
	})

	hbCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	go c.pingLoop(hbCtx, conn)

	for {
		_, data, err := conn.ReadMessage()
		if err != nil {
			return true
		}
		_ = conn.SetReadDeadline(time.Now().Add(pongWait))
		var m Msg
		if json.Unmarshal(data, &m) == nil {
			onMsg(m)
		}
	}
}

// pingLoop keeps the connection provably alive: a ping every pingPeriod that the
// server auto-pongs, and a Heartbeat the backend itself reads. Writes go through
// writeMu so they never interleave with a Send. A failed write just ends the
// loop; the read side then errors and Run reconnects.
func (c *Conn) pingLoop(ctx context.Context, conn *websocket.Conn) {
	t := time.NewTicker(pingPeriod)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			c.writeMu.Lock()
			err := conn.WriteControl(websocket.PingMessage, nil, time.Now().Add(10*time.Second))
			if err == nil {
				err = conn.WriteJSON(Heartbeat())
			}
			c.writeMu.Unlock()
			if err != nil {
				return
			}
		}
	}
}

var errNotConnected = errors.New("link: not connected")

// Send marshals and writes one message to the server.
func (c *Conn) Send(m Msg) error {
	c.mu.Lock()
	conn := c.conn
	c.mu.Unlock()
	if conn == nil {
		return errNotConnected
	}
	data, err := json.Marshal(m)
	if err != nil {
		return fmt.Errorf("link: marshal: %w", err)
	}
	c.writeMu.Lock()
	defer c.writeMu.Unlock()
	return conn.WriteMessage(websocket.TextMessage, data)
}
