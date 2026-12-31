// Package host is the composition root of `cheese run`: it dials the server and
// lets the server open any number of screens on this machine. Each screen is a
// program in a terminal, and the server reaches it two ways:
//
//   - as a raw byte stream to and from the terminal (what a browser viewer
//     rides),
//   - and by staging files under the platform's own footprint on this machine,
//     which is where a server-sent file goes and the only place it may go.
//
// A session's own program (a harness runner) is reached separately, on the
// socket its state directory names (executor.go).
//
// The host wires those together and ascribes no meaning to any of it; all
// behavior lives in the server.
package host

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/config"
	"github.com/SageSeekerSociety/cheese/cli/internal/link"
	"github.com/SageSeekerSociety/cheese/cli/internal/localfs"
	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
	"github.com/SageSeekerSociety/cheese/cli/internal/state"
	"github.com/SageSeekerSociety/cheese/cli/internal/update"
)

// LoadConfig reads this machine's config from path.
func LoadConfig(path string) (*config.Config, error) { return config.Load(path) }

// Host owns the connection, the tmux manager, and the live screens.
type Host struct {
	conn    *link.Conn
	tm      screens
	cfgPath string // for the shared screen-count state file ("" disables)
	base    string // server origin, for self-update downloads
	token   string

	ctx      context.Context
	mu       sync.Mutex
	sessions map[string]*sess

	execMu sync.Mutex
	execs  map[string]context.CancelFunc // in-flight exec id -> cancel

	// 本机目录授权: the folders on this machine the assistant has been granted, as
	// the platform last sent them, and the check that keeps an op inside them.
	// Held here rather than fetched per request so that an unreachable platform
	// does not turn every access into a failure — see localfs.LoadStore.
	localFSMu  sync.Mutex
	localFSSet *localfs.GrantSet

	machine machineRelay // streams a session's sandbox opened (machine.go)
	streams streamRelay  // streams the server opened to an executor (stream.go)

	updating atomic.Bool // guards against concurrent / re-entrant self-updates
	revoking atomic.Bool // its removal after a revocation has been started (revoked.go)
	// When a removal that failed may be tried again (revoked.go); read and
	// written only on the link's dial loop and the removal it starts, which
	// holds `revoking` meanwhile.
	retryRemovalAt time.Time
	sleepMu        sync.Mutex
	sleepCancel    context.CancelFunc
	sleepDone      chan struct{}
}

type sess struct {
	term     screen
	client   viewer // a terminal (a tmux client's pty) while a viewer is attached
	lastCols int
	lastRows int
}

// New builds a Host from cfg. cfgPath locates the shared state file that lets
// CLI commands see how many screens are live ("" disables that).
func New(cfg *config.Config, cfgPath string) (*Host, error) {
	if cfgPath != "" {
		if err := config.Activate(cfgPath); err != nil {
			return nil, err
		}
	}
	ctrlURL, err := cfg.ControlURL()
	if err != nil {
		return nil, err
	}
	tm, err := newTerminalManager()
	if err != nil {
		return nil, err
	}
	// Which binary this is, for the server's staleness check. Both are
	// best-effort: a connector that cannot hash itself or does not know its own
	// platform announces nothing for that field, and the server declines to act
	// on a half-answer rather than re-exec this machine on every reconnect.
	build, _ := update.SelfDigest()
	target, _ := update.PlatformDir()
	h := &Host{
		conn:     link.New(ctrlURL, cfg.Token, build, target),
		tm:       tm,
		cfgPath:  cfgPath,
		base:     cfg.Base,
		token:    cfg.Token,
		sessions: map[string]*sess{},
		execs:    map[string]context.CancelFunc{},
	}
	h.conn.OnRefused = h.onRefused
	return h, nil
}

// Run connects and serves screens until ctx is cancelled, then LETS GO of them:
// it releases what this process owns (viewer ptys) and leaves every tmux
// session running.
//
// Stopping the connector is not a decision to end anybody's work. The service
// manager stops this process to restart it, to apply an update, on a reboot —
// and a turn mid-flight on this machine has nothing to do with any of that. So
// the exit path releases and the sessions live on; the next run re-adopts them
// (createSession's HasSession branch), a runner keeps its journal for whoever
// reads it next, and the viewer reattaches to the pane it left. Ending a session is a
// separate, explicit act: the server closing a screen, or the operator running
// `cheese link disconnect` / `cheese uninstall`, which tear the server down.
func (h *Host) Run(ctx context.Context) error {
	h.ctx = ctx
	// Restore what this machine was last granted, before the connection is up, so
	// that an op arriving immediately after a reconnect is answered from the set
	// rather than from nothing.
	h.loadLocalFS()
	h.publishState()
	defer h.clearState()
	defer h.releaseAll()

	// A manual `cheese update` signals the running service with SIGUSR2 so the
	// update happens INSIDE this process (which then hands off via syscall.Exec,
	// preserving the private tmux + its tasks). Handle it here for the lifetime of
	// the run. Note: a successful update never returns from performUpdate — it
	// replaces the process image — so none of the deferred teardown above runs.
	sig := make(chan os.Signal, 1)
	if signals := updateSignals(); len(signals) > 0 {
		signal.Notify(sig, signals...)
		defer signal.Stop(sig)
	}
	go func() {
		for {
			select {
			case <-ctx.Done():
				return
			case <-sig:
				go h.performUpdate()
			}
		}
	}()

	go h.closeExitedScreens(ctx)
	h.startSleep(ctx)
	defer h.stopSleep()

	return h.conn.Run(ctx, h.onMsg)
}

// How long a screen whose program has ended is kept, and how often the host
// looks for ones kept longer. A pane outlives its program (`remain-on-exit`) so
// that whoever opens the screen can still read why it ended; nothing else reads
// it. But nothing closed one either unless the server came back to the same
// seat, which a finished task never does: on dev's session host on 2026-10-13
// that was 900 dead screens back to 09-28 beside 9 running ones, each holding
// its launch message, credentials included, in the tmux server's memory, and
// each adopted again by every restart of this connector. Variables so a test
// can reach the same behaviour in milliseconds.
var (
	exitedScreenGrace = time.Hour
	exitedScreenCheck = 10 * time.Minute
)

// closeExitedScreens closes, now and then every exitedScreenCheck until ctx
// ends, every screen this backend launched whose program ended at least
// exitedScreenGrace ago. A screen whose program is still running is never one
// of them, whatever its age. Runs unattended for the life of the connector, so
// a failed look is logged and the next one tried.
func (h *Host) closeExitedScreens(ctx context.Context) {
	if h.tm == nil {
		return
	}
	ticker := time.NewTicker(exitedScreenCheck)
	defer ticker.Stop()
	for {
		names, err := h.tm.Exited(h.base, exitedScreenGrace)
		if err != nil {
			fmt.Fprintf(os.Stderr, "cheese: looking for ended screens: %v\n", err)
		}
		closed := 0
		for _, name := range names {
			if err := h.closeSession(name); err != nil {
				fmt.Fprintf(os.Stderr, "cheese: closing ended screen %s: %v\n", name, err)
				continue
			}
			closed++
		}
		if closed > 0 {
			fmt.Fprintf(os.Stderr, "cheese: closed %d screens whose program ended over %s ago\n", closed, exitedScreenGrace)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// performUpdate updates the `cheese` binary in place and hands this process off to
// it. It runs inside the live service process: download + verify + atomic
// replace, then syscall.Exec into the new binary — which REPLACES the process
// image, so even the release path below never runs; the new binary reconnects
// and re-adopts the surviving screens. Any failure keeps the current process
// running unchanged (a failed update must never kill live tasks).
func (h *Host) performUpdate() {
	if !h.updating.CompareAndSwap(false, true) {
		return // an update is already in flight
	}
	defer h.updating.Store(false)

	if h.base == "" {
		fmt.Fprintln(os.Stderr, "cheese: update requested but no server base is configured")
		return
	}
	self, err := update.SelfPath()
	if err != nil {
		fmt.Fprintf(os.Stderr, "cheese: update: cannot locate self: %v\n", err)
		return
	}
	tmp, err := update.Fetch(h.ctx, h.base)
	if errors.Is(err, update.ErrCurrent) {
		return
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "cheese: update aborted (kept running current build): %v\n", err)
		return
	}
	if err := update.Replace(tmp, self); err != nil {
		fmt.Fprintf(os.Stderr, "cheese: update aborted (kept running current build): %v\n", err)
		return
	}
	// Detach any live viewer pty clients (but NOT the tmux sessions) before the exec.
	// syscall.Exec skips the deferred releaseAll, so an attached viewer's tmux client
	// (a child process) would otherwise survive as an ORPHAN still attached to the
	// session — and with `window-size latest` it fights the fresh viewer the new
	// binary attaches, leaving 现场 garbled/unopenable. Closing the client here only
	// tears down the viewer relay; the program/task in the tmux session lives on and
	// the new binary re-adopts it, then a re-subscribe attaches a clean single viewer.
	h.closeViewerClients()
	fmt.Fprintln(os.Stderr, "cheese: binary updated in place; handing off to the new build (tasks preserved)…")
	// syscall.Exec replaces the process image, so the viewer relays this process
	// owns and its sleep assertion have to be let go by hand; the private tmux and
	// every hosted task survive as they do across an ordinary stop, and the new
	// image reconnects and re-adopts them. If exec fails we deliberately do NOT exit —
	// the tasks must live on; the already-replaced binary applies on next restart.
	//
	// The recorded pid is cleared first. Where the hand-off is a new process
	// (Windows), that process refuses to start beside a live connector, and
	// this one may not have exited by the time it looks.
	h.clearState()
	// Exec preserves the PID, so caffeinate -w would survive it. Release the
	// assertion explicitly before handing off, and resume monitoring on failure.
	h.stopSleep()
	if err := handOff(self); err != nil {
		h.startSleep(h.ctx)
		h.publishState()
		fmt.Fprintf(os.Stderr, "cheese: exec into new binary failed (applies on next restart): %v\n", err)
	}
}

func (h *Host) publishState() {
	if h.cfgPath == "" {
		return
	}
	h.mu.Lock()
	n := len(h.sessions)
	h.mu.Unlock()
	state.Write(h.cfgPath, n)
}

func (h *Host) clearState() {
	if h.cfgPath != "" {
		state.Clear(h.cfgPath)
	}
}

func (h *Host) onMsg(m link.Msg) {
	switch m.T {
	case "welcome":
		if m.V != 0 && m.V != link.Version {
			fmt.Fprintf(os.Stderr, "cheese: protocol version mismatch (server %d, client %d) — update cheese if things misbehave\n", m.V, link.Version)
		}
	case "session.create":
		h.createSession(m)
	case "session.close":
		err := h.closeSession(m.Sid)
		reply := link.Msg{T: "session.result", ID: m.ID, Sid: m.Sid}
		if err != nil {
			reply.Error = err.Error()
		}
		_ = h.conn.Send(reply)
	case "session.list":
		screens, err := h.restoreSessions()
		reply := link.Msg{T: "session.result", ID: m.ID, Value: screens}
		if err != nil {
			reply.Error = err.Error()
		}
		_ = h.conn.Send(reply)
	case "screen.subscribe": // attach a real tmux client sized to the viewer
		h.subscribeScreen(m.Sid, m.Cols, m.Rows)
	case "screen.unsubscribe":
		h.unsubscribeScreen(m.Sid)
	case "screen.input": // raw viewer keystrokes -> the client's pty
		if s := h.session(m.Sid); s != nil && s.client != nil {
			if b, err := base64.StdEncoding.DecodeString(m.Data); err == nil {
				_ = s.client.Write(b)
			}
		}
	case "exec": // run a one-shot command on this machine and return its output
		h.startExec(m)
	case "execution.call":
		go h.runExecutor(m)
	case "execution.run":
		go h.runProgram(m)
	case "machine.data", "machine.close":
		h.machineFrame(m)
	case "stream.open", "stream.data", "stream.ack", "stream.close":
		h.streamFrame(m)
	case "exec.cancel": // stop an in-flight exec (e.g. the caller's timeout fired)
		h.cancelExec(m.ID)
	case "localfs.grants": // the platform's copy of what this machine may touch
		// Synchronous, and deliberately so: this is the read loop, so applying the
		// set before the next message is read is what guarantees an op that
		// follows a revoke cannot be answered from the set that still had it.
		h.setLocalFSGrants(m)
	case "localfs.op": // read, write or list inside a granted directory
		go h.runLocalFSOp(m)
	case "update": // server-pushed forced update: update in place and re-exec
		go h.performUpdate()
	case "screen.resize":
		if s := h.session(m.Sid); s != nil {
			// Viewers re-send their size continuously (and on a timer) to keep the
			// real terminal matched to what they render. Resize only on an actual
			// change, so same-size pings don't make the program repaint.
			h.mu.Lock()
			changed := m.Cols != s.lastCols || m.Rows != s.lastRows
			s.lastCols, s.lastRows = m.Cols, m.Rows
			client := s.client
			h.mu.Unlock()
			if changed && client != nil {
				_ = client.Resize(m.Cols, m.Rows)
			}
		}
	}
}

func (h *Host) session(sid string) *sess {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.sessions[sid]
}

func (h *Host) createSession(m link.Msg) {
	if h.tm == nil {
		_ = h.conn.Send(link.Msg{T: "session.error", Sid: m.Sid, Error: errNoScreens.Error()})
		return
	}
	if h.session(m.Sid) != nil {
		// Same-process reconnect: the screen is already live locally, and every
		// way of reaching it is per-message, so there is nothing to re-establish.
		return
	}
	env := make([]string, 0, len(m.Env)+1)
	// The connector's own PATH, which carries the runtime it placed
	// (`devenv`): a terminal server already running from before would
	// otherwise hand the session the PATH it started with.
	if path := os.Getenv("PATH"); path != "" {
		env = append(env, "PATH="+path)
	}
	// The same directories again, for the launcher to put back in front after
	// its login shell has reordered PATH (`runtimepath`).
	if dirs := os.Getenv(runtimepath.Var); dirs != "" {
		env = append(env, runtimepath.Var+"="+dirs)
	}
	// The Python the launcher runs the platform's programs on, by path, for
	// the same reason (`runtimepath.Python`).
	if python := os.Getenv(runtimepath.Python); python != "" {
		env = append(env, runtimepath.Python+"="+python)
	}
	for k, v := range m.Env {
		env = append(env, k+"="+place.ExpandRoot(v))
	}
	env = append(env, place.ProfileRootEnv+"="+place.CurrentRoot())

	// If a tmux session for this sid already exists (it survived a `cheese update`
	// re-exec or a server restart), ADOPT it: re-attach to the still-running
	// program instead of spawning a new session. Otherwise spawn a fresh tmux
	// session + program as usual. The server sets m.Adopt on the re-provision
	// path; HasSession is the ground truth we act on.
	var term screen
	if h.tm.HasSession(m.Sid) {
		identities, err := h.tm.Identities(h.base)
		if err != nil {
			_ = h.conn.Send(link.Msg{T: "session.error", Sid: m.Sid, Error: err.Error()})
			return
		}
		var birth link.Msg
		data, exists := identities[m.Sid]
		if !exists || json.Unmarshal([]byte(data), &birth) != nil || birth.Sid != m.Sid {
			_ = h.conn.Send(link.Msg{T: "session.error", Sid: m.Sid, Error: "Cannot adopt session without its saved launch identity"})
			return
		}
		// The running session keeps the environment it was born with. A
		// reassertion can carry a fresh launch environment, which no process
		// has consumed.
		m = birth
		term = h.tm.Adopt(m.Sid)
	} else {
		// A launch runs the platform's programs on the Python this connector
		// placed, an adopt whose screen is gone included, since it starts the
		// launch again. Where none was placed, no launch starts here, whoever
		// asks: a server that read this connector's `hello`
		// (`link.Msg.NoPython`) does not send a fresh one, and one that did not
		// is answered with the reason. A screen whose program is still running
		// is adopted above all the same: keeping a terminal reachable runs
		// nothing of the platform's.
		if why := runtimepath.Unplaced(); why != "" {
			_ = h.conn.Send(link.Msg{T: "session.error", Sid: m.Sid, Error: "cheese: " + why})
			return
		}
		var err error
		term, err = h.tm.Spawn(m.Sid, m.Command, env, m.Cols, m.Rows)
		if err != nil {
			_ = h.conn.Send(link.Msg{T: "session.error", Sid: m.Sid, Error: err.Error()})
			return
		}
		data, err := json.Marshal(m)
		if err == nil {
			err = h.tm.SaveIdentity(m.Sid, h.base, string(data))
		}
		if err != nil {
			_ = term.Close()
			_ = h.conn.Send(link.Msg{T: "session.error", Sid: m.Sid, Error: err.Error()})
			return
		}
	}
	h.mu.Lock()
	h.sessions[m.Sid] = &sess{term: term}
	h.mu.Unlock()

	_ = h.conn.Send(link.Msg{T: "session.ready", Sid: m.Sid})
	h.publishState()
}

func (h *Host) subscribeScreen(sid string, cols, rows int) {
	s := h.session(sid)
	if s == nil || s.client != nil {
		return
	}
	client, err := s.term.Attach(cols, rows, func(b []byte) {
		_ = h.conn.Send(link.Msg{T: "screen.data", Sid: sid,
			Data: base64.StdEncoding.EncodeToString(b)})
	})
	if err != nil {
		_ = h.conn.Send(link.Msg{T: "session.error", Sid: sid, Error: err.Error()})
		return
	}
	h.mu.Lock()
	s.client = client
	s.lastCols, s.lastRows = cols, rows
	h.mu.Unlock()
}

func (h *Host) unsubscribeScreen(sid string) {
	h.mu.Lock()
	s := h.sessions[sid]
	var client viewer
	if s != nil {
		client, s.client = s.client, nil
		s.lastCols, s.lastRows = 0, 0
	}
	h.mu.Unlock()
	if client != nil {
		client.Close()
	}
}

func (h *Host) closeSession(sid string) error {
	if h.tm == nil {
		return nil
	}
	h.mu.Lock()
	s := h.sessions[sid]
	h.mu.Unlock()
	if s == nil {
		identities, err := h.tm.Identities(h.base)
		if err != nil {
			return err
		}
		if _, exists := identities[sid]; !exists {
			return nil
		}
		s = &sess{term: h.tm.Adopt(sid)}
	}
	h.release(s)
	if h.tm.HasSession(sid) {
		if err := s.term.Close(); err != nil {
			return err
		}
	}
	h.mu.Lock()
	delete(h.sessions, sid)
	h.mu.Unlock()
	h.publishState()
	return nil
}

func (h *Host) restoreSessions() ([]link.Msg, error) {
	if h.tm == nil {
		return nil, nil
	}
	identities, err := h.tm.Identities(h.base)
	if err != nil {
		return nil, err
	}
	screens := make([]link.Msg, 0, len(identities))
	for sid, data := range identities {
		var screen link.Msg
		if err := json.Unmarshal([]byte(data), &screen); err != nil {
			return nil, fmt.Errorf("screen %s identity: %w", sid, err)
		}
		screen.Sid = sid
		h.createSession(screen)
		screens = append(screens, screen)
	}
	return screens, nil
}

// closeViewerClients detaches every live viewer pty (s.client) WITHOUT touching the
// tmux sessions/tasks — used before a self-update exec so no viewer client orphans.
func (h *Host) closeViewerClients() {
	h.mu.Lock()
	clients := make([]viewer, 0, len(h.sessions))
	for _, s := range h.sessions {
		if s.client != nil {
			clients = append(clients, s.client)
			s.client, s.lastCols, s.lastRows = nil, 0, 0
		}
	}
	h.mu.Unlock()
	for _, c := range clients {
		c.Close()
	}
}

// releaseAll lets go of every screen without ending any of it: the tmux sessions
// (and the tmux server) keep running, so a stop/restart of this process is not a
// decision about anybody's in-flight turn.
func (h *Host) releaseAll() {
	h.mu.Lock()
	all := h.sessions
	h.sessions = map[string]*sess{}
	h.mu.Unlock()
	for _, s := range all {
		h.release(s)
	}
}

// release drops what this PROCESS owns for a screen — the viewer's pty client.
// Nothing here outlives the process anyway, and none of it is the screen's work.
func (h *Host) release(s *sess) {
	if s == nil {
		return
	}
	if s.client != nil {
		s.client.Close()
	}
}

func resolveScreenWorkDir(workDir string) (string, error) {
	workDir = place.ExpandRoot(workDir)
	if workDir == "" {
		return "", fmt.Errorf("screen has no work directory")
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	if workDir == "$HOME" {
		workDir = home
	} else if strings.HasPrefix(workDir, "$HOME/") {
		workDir = filepath.Join(home, strings.TrimPrefix(workDir, "$HOME/"))
	}
	if !filepath.IsAbs(workDir) {
		return "", fmt.Errorf("work directory is not absolute")
	}
	return filepath.Clean(workDir), nil
}

// execMaxOut caps each of stdout/stderr so a runaway command can't exhaust memory.
const execMaxOut = 1 << 20 // 1 MiB per stream

// startExec registers cancellation before returning to the wire reader, then
// starts a one-shot command on this machine.
func (h *Host) startExec(m link.Msg) {
	if len(m.Command) == 0 {
		_ = h.conn.Send(link.Msg{T: "exec.result", ID: m.ID, Stderr: "empty command", Exit: -1})
		return
	}
	timeout := time.Duration(m.Timeout) * time.Second
	if timeout <= 0 {
		timeout = 120 * time.Second
	}
	ctx, cancel := context.WithTimeout(h.ctx, timeout)
	if m.ID != "" {
		// Register before the reader accepts the next frame, which may cancel it.
		h.execMu.Lock()
		h.execs[m.ID] = cancel
		h.execMu.Unlock()
	}
	go h.runExec(ctx, cancel, m)
}

// runExec returns stdout, stderr and exit status to the server. Output beyond
// execMaxOut is dropped.
func (h *Host) runExec(ctx context.Context, cancel context.CancelFunc, m link.Msg) {
	defer cancel()
	if m.ID != "" {
		defer func() {
			h.execMu.Lock()
			delete(h.execs, m.ID)
			h.execMu.Unlock()
		}()
	}

	name, args, err := h.execArgv(m.Command)
	if err != nil {
		_ = h.conn.Send(link.Msg{T: "exec.result", ID: m.ID, Stderr: err.Error(), Exit: -1})
		return
	}
	cmd := exec.CommandContext(ctx, name, args...)
	if m.Cwd != "" {
		cmd.Dir = m.Cwd
	}
	env := os.Environ()
	for k, v := range m.Env {
		env = append(env, k+"="+place.ExpandRoot(v))
	}
	cmd.Env = append(env, place.ProfileRootEnv+"="+place.CurrentRoot())
	if m.Stdin != "" {
		cmd.Stdin = strings.NewReader(m.Stdin)
	}
	stdout := &cappedBuffer{limit: execMaxOut}
	stderr := &cappedBuffer{limit: execMaxOut}
	cmd.Stdout, cmd.Stderr = stdout, stderr
	if m.Stream {
		// cmd.Run returns only once its copy of stderr has drained into this
		// writer, so every line goes up before the exec.result below.
		cmd.Stderr = io.MultiWriter(stderr, &lineSender{send: func(line string) {
			_ = h.conn.Send(link.ExecOutput(m.ID, line))
		}})
	}

	exit := 0
	if err := cmd.Run(); err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			exit = ee.ExitCode()
		} else {
			exit = -1
			if stderr.Len() == 0 {
				stderr.buf.WriteString(err.Error())
			}
		}
	}
	_ = h.conn.Send(link.Msg{T: "exec.result", ID: m.ID,
		Stdout: stdout.String(), Stderr: stderr.String(), Exit: exit,
		Truncated: stdout.truncated || stderr.truncated})
}

// selfCommand is how the server names this connector in an exec: its owner's
// own Claude Code is logged out or pointed at a model service from a browser
// by running the connector's `claude` commands here (`owner_login` on the
// server). This process runs them as itself — wherever it was installed, which
// need not be on PATH — under the config it runs with.
const selfCommand = "cheesehost"

// platformPython is how the server names, in an exec, the Python its programs
// run on (`cheese-python -` with a program on stdin): the one this connector
// placed, run by path (`runtimepath.Python`), never a `python3` PATH finds,
// which on a person's machine is theirs. Where none could be placed the exec
// fails here and says so. It is a name of its own, announced in `hello`
// (`link.Msg.Python`), so that an exec of `python3` means what it always has —
// whatever PATH finds — and a server never sends this one to a connector that
// would look it up on PATH.
const platformPython = "cheese-python"

func (h *Host) execArgv(command []string) (string, []string, error) {
	switch command[0] {
	case platformPython:
		if why := runtimepath.Unplaced(); why != "" {
			return "", nil, errors.New("cheese: " + why)
		}
		return os.Getenv(runtimepath.Python), command[1:], nil
	case selfCommand:
		self, err := os.Executable()
		if err != nil {
			return command[0], command[1:], nil
		}
		args := append([]string{}, command[1:]...)
		if h.cfgPath != "" {
			args = append(args, "--config", h.cfgPath)
		}
		return self, args, nil
	}
	return command[0], command[1:], nil
}

func (h *Host) cancelExec(id string) {
	h.execMu.Lock()
	cancel := h.execs[id]
	h.execMu.Unlock()
	if cancel != nil {
		cancel()
	}
}

// cappedBuffer accumulates up to limit bytes and silently drops the rest, so a
// runaway command's output can never blow up memory. It always reports a full
// write, so the child process is never blocked by a full pipe.
type cappedBuffer struct {
	buf       bytes.Buffer
	limit     int
	truncated bool
}

func (c *cappedBuffer) Write(p []byte) (int, error) {
	if room := c.limit - c.buf.Len(); room > 0 {
		if len(p) > room {
			c.buf.Write(p[:room])
			c.truncated = true
		} else {
			c.buf.Write(p)
		}
	} else if len(p) > 0 {
		c.truncated = true
	}
	return len(p), nil
}

// execMaxLine bounds one streamed line: a command that writes a long run of
// bytes with no line end still has it sent, in pieces of this size.
const execMaxLine = 4 << 10

// lineSender hands each complete line written to it to send, without its line
// end. A last line with no line end is not sent: the exec.result carries it.
type lineSender struct {
	pending []byte
	send    func(string)
}

func (l *lineSender) Write(p []byte) (int, error) {
	l.pending = append(l.pending, p...)
	for {
		end := bytes.IndexByte(l.pending, '\n')
		if end < 0 || end >= execMaxLine {
			if len(l.pending) < execMaxLine {
				return len(p), nil
			}
			l.send(string(l.pending[:execMaxLine]))
			l.pending = l.pending[execMaxLine:]
			continue
		}
		l.send(strings.TrimSuffix(string(l.pending[:end]), "\r"))
		l.pending = l.pending[end+1:]
	}
}

func (c *cappedBuffer) String() string { return c.buf.String() }
func (c *cappedBuffer) Len() int       { return c.buf.Len() }
