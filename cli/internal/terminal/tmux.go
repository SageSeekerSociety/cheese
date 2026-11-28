// Package terminal hosts programs in a private tmux server and exposes each as
// a read/write surface with change notifications. It has no idea what runs
// inside — it spawns whatever argv it is handed, snapshots the screen, writes
// bytes, and reports when the screen changed.
package terminal

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/creack/pty"

	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
)

// Manager owns one private tmux server (a single unix socket). Every hosted
// program is a tmux session inside it, keyed by an opaque name.
type Manager struct {
	bin  string
	sock string
	conf string
}

// wellKnownTmuxDirs are the places tmux actually gets installed, searched after
// PATH fails.
//
// PATH is not enough for the way this binary usually RUNS. A macOS LaunchAgent
// (and a systemd unit, for the same reason) inherits the service manager's
// environment, not a login shell's: on macOS that PATH is
// /usr/bin:/bin:/usr/sbin:/sbin, which contains no tmux under any package
// manager. The connector then exits at startup, the machine simply never comes
// online, and the only evidence is one line in the plist's stderr file — while
// running the same binary by hand from a shell works perfectly.
//
// $HOME is expanded per entry rather than resolved once, so an empty HOME (also
// possible under a service manager) skips those entries instead of searching /.
var wellKnownTmuxDirs = []string{
	"/opt/homebrew/bin",                // homebrew, apple silicon
	"/usr/local/bin",                   // homebrew, intel — and the usual make-install target
	"/opt/local/bin",                   // macports
	"$HOME/.nix-profile/bin",           // nix, single-user
	"/etc/profiles/per-user/$USER/bin", // nix-darwin / home-manager
	"/run/current-system/sw/bin",       // nixos
	"/home/linuxbrew/.linuxbrew/bin",   // linuxbrew
}

// findTmux prefers a private tmux owned by this installation over whatever the
// host system happens to have: $CHEESE_TMUX, then <user-config>/cheese/bin/tmux
// (placed there by an installer), then PATH, then the well-known install dirs
// above. This keeps the CLI self-contained — a machine without tmux works once
// the installer drops one in, and a machine with a quirky system tmux is never
// at its mercy.
//
// The error names every place that was searched: the previous message stated
// one remedy and no evidence, which turned "which tmux is it not seeing?" into
// a support round-trip.
func findTmux() (string, error) {
	var searched []string

	if p := os.Getenv("CHEESE_TMUX"); p != "" {
		if _, err := os.Stat(p); err == nil {
			if real, ok := trusted(p); ok {
				return real, nil
			}
			p += " (in a place a room can write)"
		}
		searched = append(searched, p+" ($CHEESE_TMUX)")
	}
	if base, err := os.UserConfigDir(); err == nil {
		p := filepath.Join(base, "cheese", "bin", "tmux")
		if _, err := os.Stat(p); err == nil {
			if real, ok := trusted(p); ok {
				return real, nil
			}
			p += " (in a place a room can write)"
		}
		searched = append(searched, p)
	}
	// The PATH the connector was started with is only looked in here; what it
	// finds is run by the path it resolves to, and only outside the rooms.
	for _, dir := range filepath.SplitList(runtimepath.Inherited()) {
		if !filepath.IsAbs(dir) {
			continue
		}
		p := filepath.Join(dir, "tmux")
		if fi, err := os.Stat(p); err == nil && !fi.IsDir() && fi.Mode()&0o111 != 0 {
			if real, ok := trusted(p); ok {
				return real, nil
			}
			searched = append(searched, p+" (in a place a room can write)")
		}
	}
	searched = append(searched, "PATH="+runtimepath.Inherited())

	for _, dir := range wellKnownTmuxDirs {
		expanded := os.ExpandEnv(dir)
		// An unset HOME/USER leaves the variable empty, which would turn
		// "$HOME/.nix-profile/bin" into "/.nix-profile/bin" — a real path that
		// nobody installs into. Skip rather than search it.
		if expanded == dir && strings.Contains(dir, "$") {
			continue
		}
		if strings.HasPrefix(expanded, "/.") || strings.Contains(expanded, "//") {
			continue
		}
		p := filepath.Join(expanded, "tmux")
		if fi, err := os.Stat(p); err == nil && !fi.IsDir() {
			if real, ok := trusted(p); ok {
				return real, nil
			}
			p += " (in a place a room can write)"
		}
		searched = append(searched, p)
	}

	return "", fmt.Errorf(
		"terminal: no tmux found (install one, or place a private copy at "+
			"<config>/cheese/bin/tmux, or set $CHEESE_TMUX). Looked in: %s",
		strings.Join(searched, ", "))
}

// Present reports whether a tmux can be found where NewManager will look; the
// error names every place it searched.
func Present() error {
	_, err := findTmux()
	return err
}

// NewManager locates tmux and provisions a private, short-path socket dir. It
// writes a tiny config that keeps a pane after its program exits: read when the
// server first starts (via -f), so it applies before any command can run and a
// program that dies instantly still leaves its output and a dead marker on
// screen instead of tearing the server down. Kept for someone to read, not for
// good: the host closes a screen once it has been dead a while (`Exited`).
func NewManager() (*Manager, error) {
	// Everything the connector runs from here on runs on its own search path.
	runtimepath.Use()
	bin, err := findTmux()
	if err != nil {
		return nil, err
	}
	// What runs in a screen calls plain `tmux` — the launcher naming its own
	// screen, the cleanup ending a room's — and the copy the desktop app ships
	// on a Mac (`~/Library/Application Support/cheese/bin`) is on no PATH a
	// launchd service has.
	if err := exposeTmux(bin); err != nil {
		return nil, err
	}
	// A STABLE per-user runtime dir — NOT a fresh MkdirTemp each start. The tmux
	// server daemonizes and outlives the cheese process; a restarted or self-updated
	// (syscall.Exec) cheese must reconnect to the SAME socket to find and re-adopt the
	// surviving sessions. A random dir per process would strand them on an orphan
	// socket (which is exactly what broke in-place update before this).
	dir := filepath.Join(os.TempDir(), fmt.Sprintf("cheese-%d", os.Getuid()))
	if root := place.CurrentRoot(); root != place.Root {
		dir += fmt.Sprintf("-%x", sha256.Sum256([]byte(root)))[:13]
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, fmt.Errorf("terminal: runtime dir: %w", err)
	}
	conf := filepath.Join(dir, "tmux.conf")
	if err := os.WriteFile(conf, []byte("set -g remain-on-exit on\n"), 0o600); err != nil {
		return nil, fmt.Errorf("terminal: write config: %w", err)
	}
	return &Manager{bin: bin, sock: filepath.Join(dir, "t.sock"), conf: conf}, nil
}

// trusted is the path p resolves to, and whether the connector may run it as
// the machine's owner: not when it resolves into a place a room's sandbox can
// write (`place.RoomWritable`), where the room could replace it.
func trusted(p string) (string, bool) {
	real, err := filepath.EvalSymlinks(p)
	if err != nil {
		return "", false
	}
	if real, err = filepath.Abs(real); err != nil {
		return "", false
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", false
	}
	for _, sub := range place.RoomWritable {
		dir := filepath.Join(home, place.CurrentRoot(), sub)
		if runtimepath.Within(real, dir) {
			return "", false
		}
		if resolved, err := filepath.EvalSymlinks(dir); err == nil && runtimepath.Within(real, resolved) {
			return "", false
		}
	}
	return real, true
}

func resolved(path string) string {
	if real, err := filepath.EvalSymlinks(path); err == nil {
		return real
	}
	return path
}

// exposeTmux makes bin, the resolved path of the tmux the connector found and
// runs, the `tmux` the commands it runs and the sessions it starts find, and
// nothing else of where it was found. A tmux the connector placed itself is
// put there with its directory, under its own `runtime`. Any other (Homebrew's,
// the desktop app's, one a `$CHEESE_TMUX` names) is linked alone into
// `runtime/found-tmux`, by the path it resolves to, outside every room
// (`trusted`), and that directory is put there instead.
func exposeTmux(bin string) error {
	runtimeRoot := runtimepath.Root()
	// bin is resolved, and the root may sit under a link (macOS's /var): a tmux
	// the connector placed is named under the root as the launch spells it.
	for _, root := range []string{runtimeRoot, resolved(runtimeRoot)} {
		if rel, err := filepath.Rel(root, filepath.Dir(bin)); err == nil && runtimepath.Within(bin, root) {
			runtimepath.Put(filepath.Join(runtimeRoot, rel))
			return nil
		}
	}
	dir := filepath.Join(runtimeRoot, "found-tmux")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("terminal: %w", err)
	}
	link := filepath.Join(dir, "tmux")
	if current, err := os.Readlink(link); err != nil || current != bin {
		_ = os.Remove(link)
		if err := os.Symlink(bin, link); err != nil {
			return fmt.Errorf("terminal: link tmux: %w", err)
		}
	}
	runtimepath.Put(dir)
	return nil
}

func (m *Manager) tmux(args ...string) *exec.Cmd {
	full := append([]string{"-S", m.sock, "-f", m.conf}, args...)
	cmd := exec.Command(m.bin, full...)
	cmd.Env = append(os.Environ(), "LC_ALL=C.UTF-8", "LANG=C.UTF-8")
	return cmd
}

// KillServer tears down the whole private tmux server (and every session).
func (m *Manager) KillServer() { _ = m.tmux("kill-server").Run() }

// RemoveRuntime removes the selected enrollment's private terminal files.
func (m *Manager) RemoveRuntime() {
	_ = os.Remove(m.conf)
	_ = os.Remove(filepath.Dir(m.sock))
}

// HasSession reports whether a tmux session named `name` already exists in this
// private server — used to re-adopt a surviving session after the cheese process
// re-execs itself (e.g. `cheese update`) without ever tearing down tmux.
func (m *Manager) HasSession(name string) bool {
	return m.tmux("has-session", "-t", "="+name).Run() == nil
}

// Adopt wraps an already-existing tmux session (one that survived a process
// re-exec) as a Session, without spawning anything. The caller must have checked
// HasSession; the session's program keeps running untouched — only screen
// polling/relay is (re)established around it.
func (m *Manager) Adopt(name string) *Session {
	return &Session{m: m, name: name, stop: make(chan struct{})}
}

// SaveIdentity keeps recovery data with the session that owns the process.
//
// The data is the launch message, credentials included, so it reaches tmux on
// stdin as a command file rather than as an argument: an argument is on the
// tmux client's command line, which every local user can read in `ps`.
func (m *Manager) SaveIdentity(name, owner, data string) error {
	commands := fmt.Sprintf("set-option -t %s @cheese-owner %s\nset-option -t %s @cheese-screen %s\n",
		tmuxQuote(name), tmuxQuote(owner), tmuxQuote(name), tmuxQuote(data))
	cmd := m.tmux("source-file", "-")
	cmd.Stdin = strings.NewReader(commands)
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("terminal: save identity: %w: %s", err, out)
	}
	return nil
}

// tmuxQuote makes s one word of tmux's command syntax that tmux reads back as
// exactly s. Single quotes, because inside them tmux expands nothing (`$`, `~`
// and `\` are taken literally by every tmux with this parser, while what a
// backslash escape means inside double quotes differs between releases). The
// characters single quotes cannot hold — a single quote, and a line break,
// which would end the command — go in double-quoted pieces of the same word.
func tmuxQuote(s string) string {
	return "'" + strings.NewReplacer(
		"'", `'"'"'`, "\n", `'"\n"'`, "\r", `'"\r"'`,
	).Replace(s) + "'"
}

func (m *Manager) Identities(owner string) (map[string]string, error) {
	out, err := m.tmux("list-sessions", "-F", "#{session_name}\t#{@cheese-owner}\t#{@cheese-screen}").CombinedOutput()
	if err != nil {
		if strings.Contains(string(out), "no server running") || strings.Contains(string(out), "No such file or directory") {
			return map[string]string{}, nil
		}
		return nil, fmt.Errorf("terminal: list sessions: %w: %s", err, out)
	}
	identities := map[string]string{}
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		parts := strings.SplitN(line, "\t", 3)
		if len(parts) == 3 && parts[1] == owner && parts[2] != "" {
			identities[parts[0]] = parts[2]
		}
	}
	return identities, nil
}

// Exited names the sessions owner launched whose every pane has been dead for
// at least `after`, as of now. A pane whose death time tmux does not report
// is never counted: what cannot be dated is not known to be finished.
func (m *Manager) Exited(owner string, after time.Duration, now time.Time) ([]string, error) {
	identities, err := m.Identities(owner)
	if err != nil || len(identities) == 0 {
		return nil, err
	}
	out, err := m.tmux("list-panes", "-a", "-F", "#{session_name}\t#{pane_dead}\t#{pane_dead_time}").CombinedOutput()
	if err != nil {
		return nil, fmt.Errorf("terminal: list panes: %w: %s", err, out)
	}
	finished := map[string]bool{}
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		parts := strings.SplitN(line, "\t", 3)
		if len(parts) != 3 {
			continue
		}
		name := parts[0]
		if _, ours := identities[name]; !ours {
			continue
		}
		died, err := strconv.ParseInt(parts[2], 10, 64)
		done := parts[1] == "1" && err == nil && now.Sub(time.Unix(died, 0)) >= after
		if previous, seen := finished[name]; seen {
			done = done && previous
		}
		finished[name] = done
	}
	var names []string
	for name, done := range finished {
		if done {
			names = append(names, name)
		}
	}
	return names, nil
}

// Session is one hosted program: a tmux session polled for screen changes.
type Session struct {
	m    *Manager
	name string

	mu    sync.Mutex
	last  string
	cbs   []func()
	stop  chan struct{}
	start sync.Once
}

// The smallest terminal a viewer may impose on a screen. tmux sizes a window to
// its most recently attached client (window-size latest), so one client's size
// is every client's size — a screen is shared, and a size is not private to the
// client that sent it. A browser terminal routinely reports something like 10x1
// in the moment before its container has been laid out, and that one frame
// repaints the program for everyone else attached, into a strip nothing can be
// read from. Measured on the dev box 2026-09-09: 125 of 181 live screens sat at
// a height below 10, one of them with a real viewer attached at 92x49 looking at
// a 10x1 window.
//
// Clamped up rather than refused: a size this small is never a real viewer, and
// dropping the frame would leave the previous size in place — the same failure
// whenever the previous size was the bad one.
const (
	minCols = 40
	minRows = 10
)

// atLeastUsable floors a terminal size to one a program can render into. It only
// raises: a caller that already passes a sane size gets it back unchanged.
func atLeastUsable(cols, rows int) (int, int) {
	if cols < minCols {
		cols = minCols
	}
	if rows < minRows {
		rows = minRows
	}
	return cols, rows
}

// Spawn launches argv in a fresh tmux session sized cols x rows, with env (a
// list of KEY=VALUE) present in the program's environment and inherited by
// every child process in the session.
//
// The environment carries the session's credentials, so none of it may be an
// argument: whatever is on a command line — the tmux client's, the tmux server
// it starts (which keeps that command line for as long as it runs), a wrapper
// like `env` — is readable by every local user in `ps`. It goes into a file
// only this user can read, which the session's shell loads, deletes and then
// replaces itself with argv; nothing is left on disk once the program runs.
func (m *Manager) Spawn(name string, argv, env []string, cols, rows int) (*Session, error) {
	if len(argv) == 0 {
		return nil, fmt.Errorf("terminal: empty command")
	}
	if cols <= 0 {
		cols = 200
	}
	if rows <= 0 {
		rows = 50
	}
	cols, rows = atLeastUsable(cols, rows)
	launch := argv
	envFile := ""
	if len(env) > 0 {
		var err error
		if envFile, err = m.writeEnvFile(env); err != nil {
			return nil, err
		}
		launch = append([]string{"/bin/sh", "-c", loadEnvAndExec, envFile}, argv...)
	}
	args := []string{"new-session", "-d", "-s", name,
		"-x", strconv.Itoa(cols), "-y", strconv.Itoa(rows)}
	args = append(args, launch...)
	var stderr bytes.Buffer
	cmd := m.tmux(args...)
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		if envFile != "" {
			_ = os.Remove(envFile)
		}
		return nil, fmt.Errorf("terminal: spawn %q: %w: %s", name, err, stderr.String())
	}
	return &Session{m: m, name: name, stop: make(chan struct{})}, nil
}

// loadEnvAndExec is the session's first program: $0 is the environment file,
// the rest is the command. The file is deleted whether or not it loaded.
const loadEnvAndExec = `. "$0"; loaded=$?; rm -f -- "$0"; [ "$loaded" -eq 0 ] || exit "$loaded"; exec "$@"`

// envName is what a shell accepts as a variable name.
var envName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)

// writeEnvFile writes env as shell exports into a new file in the manager's
// private runtime dir (0700), readable by this user alone.
func (m *Manager) writeEnvFile(env []string) (string, error) {
	var script strings.Builder
	for _, kv := range env {
		key, value, _ := strings.Cut(kv, "=")
		if !envName.MatchString(key) {
			return "", fmt.Errorf("terminal: environment variable name %q is not one a shell accepts", key)
		}
		script.WriteString("export " + key + "='" + strings.ReplaceAll(value, "'", `'\''`) + "'\n")
	}
	f, err := os.CreateTemp(filepath.Dir(m.sock), "env-*") // created 0600
	if err != nil {
		return "", fmt.Errorf("terminal: environment file: %w", err)
	}
	_, err = f.WriteString(script.String())
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		_ = os.Remove(f.Name())
		return "", fmt.Errorf("terminal: environment file: %w", err)
	}
	return f.Name(), nil
}

// Snapshot returns the last polled screen contents.
func (s *Session) Snapshot() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.last
}

func (s *Session) capture() string {
	var out, stderr bytes.Buffer
	cmd := s.m.tmux("capture-pane", "-t", s.name, "-p")
	cmd.Stdout = &out
	cmd.Stderr = &stderr
	if cmd.Run() != nil {
		return ""
	}
	return out.String()
}

// Attach opens a real tmux client for this session inside a pty sized exactly to
// the viewer, and streams that client's output to onData. Because it is a true
// terminal client — not a reconstruction — the bytes carry correct wrapping,
// height, cursor position and a full repaint on connect. tmux's window follows
// the client's size (window-size latest), so the program renders at exactly the
// viewer's dimensions: what the viewer sees IS the real terminal.
func (s *Session) Attach(cols, rows int, onData func([]byte)) (*Client, error) {
	if cols <= 0 {
		cols = 80
	}
	if rows <= 0 {
		rows = 24
	}
	cols, rows = atLeastUsable(cols, rows)
	cmd := exec.Command(s.m.bin, "-S", s.m.sock, "-f", s.m.conf, "attach-session", "-t", s.name)
	cmd.Env = append(os.Environ(), "LC_ALL=C.UTF-8", "LANG=C.UTF-8", "TERM=xterm-256color")
	ptmx, err := pty.StartWithSize(cmd, &pty.Winsize{Cols: uint16(cols), Rows: uint16(rows)})
	if err != nil {
		return nil, fmt.Errorf("terminal: attach %q: %w", s.name, err)
	}
	c := &Client{ptmx: ptmx, cmd: cmd}
	go func() {
		buf := make([]byte, 8192)
		for {
			n, err := ptmx.Read(buf)
			if n > 0 {
				chunk := make([]byte, n)
				copy(chunk, buf[:n])
				onData(chunk)
			}
			if err != nil {
				return
			}
		}
	}()
	return c, nil
}

// Client is one attached viewer: a tmux client process on its own pty.
type Client struct {
	ptmx *os.File
	cmd  *exec.Cmd
	once sync.Once
}

// Write sends raw viewer keystrokes to the client's pty (hence to the program).
func (c *Client) Write(p []byte) error {
	_, err := c.ptmx.Write(p)
	return err
}

// Resize changes the viewer's pty size; tmux resizes the window to match and the
// program repaints — no synthetic repaint needed.
func (c *Client) Resize(cols, rows int) error {
	if cols <= 0 || rows <= 0 {
		return nil
	}
	cols, rows = atLeastUsable(cols, rows)
	return pty.Setsize(c.ptmx, &pty.Winsize{Cols: uint16(cols), Rows: uint16(rows)})
}

// Close detaches this viewer (the session itself stays alive for reattachment).
func (c *Client) Close() {
	c.once.Do(func() {
		_ = c.ptmx.Close()
		if c.cmd.Process != nil {
			_ = c.cmd.Process.Kill()
		}
		_ = c.cmd.Wait()
	})
}

// writeChunk is how much of a write goes into one `send-keys`. tmux rejects a
// command whose arguments are too long ("command too long") well before this is
// a lot of data, so a long message has to arrive in pieces. Kept comfortably
// under any tmux build's limit — the cost of a smaller value is one more
// subprocess per few kilobytes, which is nothing next to losing the message.
// (Ported from upstream micro-connector, which learned this as T-058.)
const writeChunk = 4096

// Write sends raw bytes to the session as literal input (used by the hosted
// script; viewer keystrokes go through a Client's pty instead).
func (s *Session) Write(p []byte) error {
	if len(p) == 0 {
		return nil
	}
	// A pane sitting in copy-mode (a viewer scrolled back) eats literal input;
	// leave it first so the write reaches the live program. Harmless no-op when
	// the pane is not in copy-mode.
	_ = s.m.tmux("send-keys", "-t", s.name, "-X", "cancel").Run()
	// One write becomes as many send-keys as it takes. Sending the whole thing
	// in one command is what silently dropped long messages to agents (upstream
	// T-058): tmux refused the command, the error reached only the connector's
	// log, and the agent never heard what was said to it. The pieces arrive in
	// order, so a bracketed paste stays intact — start marker in the first
	// piece, end marker in the last, one paste to the TUI.
	for len(p) > 0 {
		n := chunkEnd(p, writeChunk)
		var stderr bytes.Buffer
		cmd := s.m.tmux("send-keys", "-t", s.name, "-l", "--", string(p[:n]))
		cmd.Stderr = &stderr
		if err := cmd.Run(); err != nil {
			return fmt.Errorf("terminal: write %q: %w: %s", s.name, err, stderr.String())
		}
		p = p[n:]
	}
	return nil
}

// chunkEnd returns how many bytes of p to send next: at most max, and never
// splitting a UTF-8 sequence. A half-delivered rune is not cosmetic — the two
// halves are separate arguments to separate tmux commands, and neither is valid
// text — and any Chinese message long enough to be chunked would hit it.
func chunkEnd(p []byte, max int) int {
	if len(p) <= max {
		return len(p)
	}
	n := max
	// Back off to the start of the rune straddling the boundary. A UTF-8
	// continuation byte is 10xxxxxx; at most three precede their leading byte.
	for n > 0 && p[n]&0xC0 == 0x80 {
		n--
	}
	if n == 0 { // not valid UTF-8 at all: send the raw bytes rather than stall
		return max
	}
	return n
}

// OnChange registers fn and starts the poller on first use.
func (s *Session) OnChange(fn func()) {
	s.mu.Lock()
	s.cbs = append(s.cbs, fn)
	s.mu.Unlock()
	s.start.Do(func() { go s.poll() })
}

func (s *Session) poll() {
	ticker := time.NewTicker(400 * time.Millisecond)
	defer ticker.Stop()
	ticks := 0
	for {
		select {
		case <-s.stop:
			return
		case <-ticker.C:
			ticks++
			cur := s.capture()
			s.mu.Lock()
			changed := cur != s.last
			s.last = cur
			cbs := append([]func(){}, s.cbs...)
			s.mu.Unlock()
			// Fire on change, plus a periodic heartbeat (~every 1.2s) so a hosted
			// script can act on and retry against a *static* screen — e.g. an
			// unattended prompt waiting for a keypress that nothing else will emit.
			if changed || ticks%3 == 0 {
				for _, cb := range cbs {
					cb()
				}
			}
		}
	}
}

// Close kills the session and stops its poller.
func (s *Session) Close() error {
	// kill-session closes the PTY before the pane's supervisor has reaped its
	// children. Wait for that supervisor so a replacement cannot connect to
	// the retiring agent's still-live prompt socket.
	killAndWait := func(socket, session string) error {
		args := []string{"-S", socket}
		out, err := exec.Command(s.m.bin, append(args, "list-panes", "-t", "="+session, "-F", "#{pane_dead} #{pane_pid}")...).CombinedOutput()
		if err != nil {
			return fmt.Errorf("terminal: list pane processes: %w: %s", err, out)
		}
		var processes []*os.Process
		for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
			dead, value, _ := strings.Cut(line, " ")
			// A dead pane's pid is a number the kernel has already handed
			// back, and may have handed to anything since: waiting on it and
			// then killing its group would take down whatever holds it now —
			// another screen's helper, after the weeks a dead pane can sit.
			if dead != "0" {
				continue
			}
			pid, err := strconv.Atoi(value)
			if err != nil {
				return err
			}
			process, err := os.FindProcess(pid)
			if err != nil {
				return err
			}
			processes = append(processes, process)
		}
		if err := exec.Command(s.m.bin, append(args, "kill-session", "-t", "="+session)...).Run(); err != nil {
			return err
		}
		// The pane is given its own cleanup first — a launcher that traps the
		// hangup to write state is why this wait exists at all. A pane still
		// there afterwards is not finishing: kill-session's hangup is one a
		// program can ignore, and a runner left running keeps the state's
		// socket bound, so the replacement the caller is about to open finds it
		// taken. That is why the room stops being able to start a session at
		// all once one pane refuses to go, and why the second ask is one it
		// cannot decline.
		if alive := waitForPanes(processes, paneCleanupGrace); len(alive) != 0 {
			for _, process := range alive {
				killPane(process)
			}
			if alive = waitForPanes(alive, paneKillGrace); len(alive) != 0 {
				return fmt.Errorf(
					"terminal: pane process %d did not stop (still %s)",
					alive[0].Pid, paneState(alive[0].Pid),
				)
			}
		}
		return nil
	}
	// A claimed warm process keeps its original PTY. Its launcher records that
	// terminal here, transferring ownership to this screen before attaching.
	data, err := s.m.tmux("show-option", "-qv", "-t", s.name, "@cheese-terminal").Output()
	if err != nil {
		return err
	}
	if len(bytes.TrimSpace(data)) != 0 {
		var target struct {
			Socket  string `json:"socket"`
			Session string `json:"session"`
		}
		if err := json.Unmarshal(data, &target); err != nil {
			return err
		}
		if target.Socket == "" || target.Session == "" {
			return fmt.Errorf("terminal: incomplete owned terminal")
		}
		if err := killAndWait(target.Socket, target.Session); err != nil &&
			!strings.Contains(err.Error(), "can't find session") &&
			!strings.Contains(err.Error(), "no server running") &&
			!strings.Contains(err.Error(), "No such file or directory") {
			return fmt.Errorf("terminal: close owned terminal: %w", err)
		}
	}
	select {
	case <-s.stop:
	default:
		close(s.stop)
	}
	return killAndWait(s.m.sock, s.name)
}

// How long a retired pane is given to finish what it does on the way out, and
// then how long it is given to die once asked with a signal it cannot decline.
// Both are waits, not deadlines for the session: what happens after them is in
// `Close`. Variables rather than constants so a test can reach the same
// behaviour in milliseconds instead of minutes.
var (
	paneCleanupGrace = 10 * time.Second
	paneKillGrace    = 2 * time.Second
)

// waitForPanes waits up to grace for every pane process to stop, and answers
// the ones that did not.
func waitForPanes(processes []*os.Process, grace time.Duration) []*os.Process {
	deadline := time.Now().Add(grace)
	for {
		var alive []*os.Process
		for _, process := range processes {
			if !paneGone(process) {
				alive = append(alive, process)
			}
		}
		if len(alive) == 0 || time.Now().After(deadline) {
			return alive
		}
		time.Sleep(20 * time.Millisecond)
	}
}

// paneGone reports whether a pane process has stopped.
//
// A process that has exited but not yet been reaped is a zombie, and a zombie
// still answers signal 0 — the only question this used to ask. So a pane whose
// parent never collects it read as alive for as long as it was left, and a
// screen that could not be retired held its room.
func paneGone(process *os.Process) bool {
	return process.Signal(syscall.Signal(0)) != nil || paneState(process.Pid) == "Z"
}

// paneState is one letter from the process's own record of itself, or "" when
// there is none to read — a platform without `/proc`, a process already
// reaped, a pid never ours to look at.
func paneState(pid int) string {
	data, err := os.ReadFile(filepath.Join("/proc", strconv.Itoa(pid), "stat"))
	if err != nil {
		return ""
	}
	// The second field is the state, but the first is the executable's name in
	// parentheses and may contain spaces and parentheses of its own, so the
	// fields are counted from the last ')' in the line.
	closing := bytes.LastIndexByte(data, ')')
	if closing < 0 || closing+2 >= len(data) {
		return ""
	}
	return string(data[closing+2])
}

// killPane stops a pane process and everything it started: the group first —
// which reaches the launcher shell, the runner under it, and whatever the
// runner started — then the pane itself. The screen is already rid of the pane
// (`kill-session` took it out), so what this signal is for is the state socket
// the runner still holds.
func killPane(process *os.Process) {
	killPaneGroup(process.Pid)
	_ = process.Kill()
}
