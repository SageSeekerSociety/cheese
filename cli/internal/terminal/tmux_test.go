package terminal

import (
	"bytes"
	"encoding/json"
	"fmt"
	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestCloseOwnsClaimedWarmTerminalWithoutKillingOtherSessions(t *testing.T) {
	isolate(t)
	owner, err := NewManager()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(owner.KillServer)
	isolate(t)
	warm, err := NewManager()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(warm.KillServer)
	for _, name := range []string{"claimed", "spare"} {
		if _, err := warm.Spawn(name, []string{"sleep", "60"}, nil, 80, 24); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := owner.Spawn("screen", []string{"sleep", "60"}, nil, 80, 24); err != nil {
		t.Fatal(err)
	}
	data, _ := json.Marshal(map[string]string{"socket": warm.sock, "session": "claimed"})
	if err := owner.tmux("set-option", "-t", "screen", "@cheese-terminal", string(data)).Run(); err != nil {
		t.Fatal(err)
	}
	if err := owner.Adopt("screen").Close(); err != nil {
		t.Fatal(err)
	}
	if owner.HasSession("screen") || warm.HasSession("claimed") {
		t.Fatal("closing a recovered owner left its claimed terminal alive")
	}
	if !warm.HasSession("spare") {
		t.Fatal("closing a screen killed an unclaimed spare")
	}
}

func TestCloseWaitsForPaneCleanup(t *testing.T) {
	isolate(t)
	manager, err := NewManager()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(manager.KillServer)
	directory := t.TempDir()
	ready := filepath.Join(directory, "ready")
	stopped := filepath.Join(directory, "stopped")
	script := fmt.Sprintf("trap 'sleep 0.3; touch %q; exit' HUP; touch %q; while :; do sleep 0.1; done", stopped, ready)
	session, err := manager.Spawn("cleanup", []string{"bash", "-c", script}, nil, 80, 24)
	if err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for {
		if _, err := os.Stat(ready); err == nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("pane never started")
		}
		time.Sleep(10 * time.Millisecond)
	}
	if err := session.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(stopped); err != nil {
		t.Fatal("close returned before the pane finished cleanup")
	}
}

// TestCloseKillsAPaneThatIgnoresTheHangup covers the pane that will not go,
// which is what takes a room's sessions with it: a runner left running keeps
// the state's socket bound, so the screen cannot be replaced and every later
// turn waits on a machine that will never answer. kill-session's hangup is one
// a program can ignore, so close has to be able to insist.
func TestCloseKillsAPaneThatIgnoresTheHangup(t *testing.T) {
	isolate(t)
	manager, err := NewManager()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(manager.KillServer)
	defer shrinkPaneGraces()()
	directory := t.TempDir()
	ready := filepath.Join(directory, "ready")
	// Ignored, not trapped: the shell and everything it starts are unmoved by
	// the hangup, which is what a pane that outlives its terminal looks like.
	script := fmt.Sprintf("trap '' HUP; touch %q; while :; do sleep 0.1; done", ready)
	session, err := manager.Spawn("stubborn", []string{"bash", "-c", script}, nil, 80, 24)
	if err != nil {
		t.Fatal(err)
	}
	pid := panePidOf(t, manager, "stubborn")
	deadline := time.Now().Add(5 * time.Second)
	for {
		if _, err := os.Stat(ready); err == nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("pane never started")
		}
		time.Sleep(10 * time.Millisecond)
	}
	if err := session.Close(); err != nil {
		t.Fatalf("close gave up on a pane it could have stopped: %v", err)
	}
	// Stopped, in either of the two shapes the wait accepts: reaped (the signal
	// fails) or exited and not yet collected (a zombie, which answers it). A
	// process in a state of its own is still the running one — which is what
	// this test finds if close never insists. Which of the two it is here is a
	// race against whoever collects the pane, so only those two pass.
	if process, err := os.FindProcess(pid); err == nil &&
		process.Signal(syscall.Signal(0)) == nil && paneState(pid) != "Z" {
		t.Fatalf("close left pane process %d in state %q", pid, paneState(pid))
	}
}

// TestPaneGoneCountsAnExitedPaneAsStopped covers the other half of the same
// corner: a process that has exited and not been reaped is a zombie, and a
// zombie still answers signal 0. Waiting on that answer alone never lets the
// screen go, however long the wait is.
func TestPaneGoneCountsAnExitedPaneAsStopped(t *testing.T) {
	command := exec.Command("true")
	if err := command.Start(); err != nil {
		t.Skipf("cannot start a process to leave unreaped: %v", err)
	}
	pid := command.Process.Pid
	deadline := time.Now().Add(5 * time.Second)
	for paneState(pid) != "Z" {
		if time.Now().After(deadline) {
			_ = command.Wait()
			t.Skipf("pid %d did not become a zombie to test with", pid)
		}
		time.Sleep(5 * time.Millisecond)
	}
	gone := paneGone(command.Process)
	_ = command.Wait()
	if !gone {
		t.Fatalf("exited pane process %d still read as alive", pid)
	}
}

// panePidOf asks the server for the pid of a session's pane, the same way Close
// does.
func panePidOf(t *testing.T, manager *Manager, session string) int {
	t.Helper()
	out, err := manager.tmux("list-panes", "-t", "="+session, "-F", "#{pane_pid}").CombinedOutput()
	if err != nil {
		t.Fatalf("list panes: %v: %s", err, out)
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(out)))
	if err != nil {
		t.Fatalf("pane pid %q: %v", out, err)
	}
	return pid
}

// shrinkPaneGraces makes the two waits short enough for a test to sit through,
// and answers the function that puts them back.
func shrinkPaneGraces() func() {
	cleanup, kill := paneCleanupGrace, paneKillGrace
	paneCleanupGrace, paneKillGrace = 200*time.Millisecond, 2*time.Second
	return func() { paneCleanupGrace, paneKillGrace = cleanup, kill }
}

// isolate points NewManager at a runtime dir of this test's own. NewManager
// derives its socket from $TMPDIR, and on a machine that hosts agents the
// default one is the LIVE connector's server — which holds every running
// `claude` on the box, and which these tests kill on the way out. A short path
// on purpose: a unix socket path is capped near 104 bytes.
func isolate(t *testing.T) {
	t.Helper()
	// The machine's own tmux, found before anything here changes, is copied
	// where the connector places one in the test's own home: what NewManager
	// writes (its `runtime`, the PATH it sets) never reaches the real ones.
	real, findErr := findTmux()
	if findErr != nil {
		t.Skip("no tmux available")
	}
	dir, err := os.MkdirTemp("/tmp", "cheeseterm")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	t.Setenv("TMPDIR", dir)
	home := filepath.Join(dir, "home")
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(dir, "config"))
	t.Setenv("PATH", os.Getenv("PATH"))
	t.Setenv(runtimepath.Var, "")
	machineTmux = real
	placeTmux(t)
}

// machineTmux is the machine's own tmux, as `isolate` found it.
var machineTmux string

// placeTmux copies the machine's tmux where the connector of the enrollment
// now current (`CHEESE_PROFILE_ROOT`) places one, in the test's home.
func placeTmux(t *testing.T) {
	t.Helper()
	home, err := os.UserHomeDir()
	if err != nil {
		t.Fatal(err)
	}
	placed := filepath.Join(home, place.CurrentRoot(), "runtime", "tmux", "bin")
	if err := os.MkdirAll(placed, 0o700); err != nil {
		t.Fatal(err)
	}
	// A copy, as devenv places one: a link out of the test's home would lead
	// somewhere the connector does not take a tmux from.
	target := filepath.Join(placed, "tmux")
	if _, err := os.Stat(target); err == nil {
		return
	}
	body, err := os.ReadFile(machineTmux)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(target, body, 0o755); err != nil {
		t.Fatal(err)
	}
}

// TestHasSessionAndAdopt spins up a private tmux server on a socket of its own,
// so it cannot touch any running screen. It verifies HasSession reflects an
// existing session and that Adopt wraps it without spawning. Skipped when no
// tmux binary is available.
func TestHasSessionAndAdopt(t *testing.T) {
	if _, err := findTmux(); err != nil {
		t.Skip("no tmux available")
	}
	isolate(t)
	m, err := NewManager()
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer m.KillServer()

	if m.HasSession("nope") {
		t.Error("HasSession returned true for a nonexistent session")
	}

	sess, err := m.Spawn("t1", []string{"sh", "-c", "sleep 30"}, nil, 80, 24)
	if err != nil {
		t.Fatalf("Spawn: %v", err)
	}
	if !m.HasSession("t1") {
		t.Error("HasSession returned false for a live session")
	}
	if err := m.SaveIdentity("t1", "https://backend.test", `{"sid":"t1"}`); err != nil {
		t.Fatalf("save identity: %v", err)
	}

	adopted := m.Adopt("t1")
	if adopted == nil || adopted.name != "t1" {
		t.Fatalf("Adopt returned %+v, want a Session named t1", adopted)
	}

	_ = sess.Close()
	if m.HasSession("t1") {
		t.Error("HasSession returned true after the session was closed")
	}
}

// TestSpawnRunsTheExactArgvItWasHanded pins the property #90 is about: the
// argv handed to Spawn must reach the process unchanged.
//
// #90 claims tmux joins multiple command arguments with spaces and re-parses
// them through /bin/sh, so a server-sent ["bash","-lc","<script>"] never runs
// under bash. Measured on tmux 3.5a that is NOT what happens — a multi-argument
// command is exec'd directly, and an argument containing spaces arrives whole.
// Older tmux did join; this test does not care which, because it asserts the
// PROPERTY rather than the mechanism, so it fails either way if argv is ever
// mangled — including by "fixing" this by joining the argv into one shell
// string, which would put a /bin/sh re-parse back in the path.
//
// It looks only at results, never at the command line: the two things that
// break first under re-parsing are an argument with a space in it, and a
// bash-only builtin.
func TestSpawnRunsTheExactArgvItWasHanded(t *testing.T) {
	if _, err := findTmux(); err != nil {
		t.Skip("no tmux available")
	}
	if _, err := exec.LookPath("bash"); err != nil {
		t.Skip("no bash available")
	}
	isolate(t)
	m, err := NewManager()
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer m.KillServer()

	dir := t.TempDir()
	out := filepath.Join(dir, "out.txt")
	// ${BASH_VERSION:-} 在 dash 下是空的 —— 证明它真的跑在 bash 里。
	// "$1" 带着空格 —— 证明参数边界没有被重新切词。
	script := `printf '%s|%s' "${BASH_VERSION:-NOT-BASH}" "$1" > ` + "'" + out + "'"
	argv := []string{"bash", "-lc", script, "bash", "a b c"}

	if _, err := m.Spawn("quoting", argv, nil, 80, 24); err != nil {
		t.Fatalf("Spawn: %v", err)
	}

	var data []byte
	for i := 0; i < 100; i++ {
		if data, err = os.ReadFile(out); err == nil && len(data) > 0 {
			break
		}
		time.Sleep(50 * time.Millisecond)
	}
	if err != nil || len(data) == 0 {
		t.Fatalf("脚本没有产出任何东西（多半是根本没跑起来）：%v", err)
	}
	parts := strings.SplitN(string(data), "|", 2)
	if len(parts) != 2 {
		t.Fatalf("产出的内容不对：%q", data)
	}
	if parts[0] == "NOT-BASH" || parts[0] == "" {
		t.Errorf("跑在了 bash 之外的壳里：BASH_VERSION=%q", parts[0])
	}
	if parts[1] != "a b c" {
		t.Errorf("带空格的参数被重新切词了：$1=%q，要的是 %q", parts[1], "a b c")
	}
}

// TestWriteLongMessage is upstream micro-connector's T-058: a long message is
// never delivered to the agent. The applet hands the whole message to
// `tmux send-keys -l -- <text>` in one go, and tmux caps how long a single
// command may be ("command too long"). Nothing upstream is told — the error
// goes to the connector's log, which nobody reads — so the agent simply never
// hears what was said to it. That silence is the bug; the length limit is only
// how it starts. Asserts both halves: the write must not fail, and the bytes
// must actually arrive. The program runs with `stty raw` because the tty line
// discipline has a ~4KB/line limit of its own in canonical mode that would
// otherwise be mistaken for this one.
func TestWriteLongMessage(t *testing.T) {
	if _, err := findTmux(); err != nil {
		t.Skip("no tmux available")
	}
	isolate(t)
	m, err := NewManager()
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer m.KillServer()

	out := t.TempDir() + "/heard.txt"
	s, err := m.Spawn("long1", []string{"sh", "-c", "stty raw -echo; cat > " + out + "; sleep 30"},
		nil, 80, 24)
	if err != nil {
		t.Fatalf("Spawn: %v", err)
	}
	defer s.Close()
	time.Sleep(500 * time.Millisecond) // let `stty raw` take effect before typing

	// Comfortably past tmux's limit; half Chinese, because multi-byte runes are
	// what a naive split corrupts and most messages here are Chinese.
	body := strings.Repeat("The quick brown fox jumps over the lazy dog. ", 250) +
		strings.Repeat("这是一条很长的中文消息，用来确认分片不会把一个字劈成两半。", 250)
	if err := s.Write([]byte(body)); err != nil {
		t.Fatalf("Write of a %d-byte message failed: %v", len(body), err)
	}

	deadline := time.Now().Add(10 * time.Second)
	for {
		got, err := os.ReadFile(out)
		if err == nil && len(got) >= len(body) {
			if string(got[:len(body)]) != body {
				t.Fatalf("the program received %d bytes but they are not what was sent", len(got))
			}
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("the program received %d of %d bytes", len(got), len(body))
		}
		time.Sleep(100 * time.Millisecond)
	}
}

// TestChunkEnd covers the boundary the long-message fix turns on: a chunk must
// never end mid-rune, because the halves become arguments to two separate tmux
// commands and neither is valid text.
func TestChunkEnd(t *testing.T) {
	han := []byte("中")            // 3 bytes
	body := bytes.Repeat(han, 10) // 30 bytes
	for max := 1; max <= len(body); max++ {
		n := chunkEnd(body, max)
		if max >= 3 && n%3 != 0 {
			t.Errorf("chunkEnd(max=%d) = %d, which splits a rune", max, n)
		}
		if n > max {
			t.Errorf("chunkEnd(max=%d) = %d, longer than asked", max, n)
		}
		if max >= 3 && n == 0 {
			t.Errorf("chunkEnd(max=%d) made no progress", max)
		}
	}
	if got := chunkEnd([]byte("ab"), 8); got != 2 {
		t.Errorf("chunkEnd of a short input = %d, want 2", got)
	}
	if got := chunkEnd([]byte{0x80, 0x80, 0x80, 0x80}, 2); got != 2 {
		t.Errorf("chunkEnd of invalid UTF-8 = %d, want 2 (no stall)", got)
	}
}

// windowSize reads what tmux thinks the session's window measures right now —
// the size the hosted program is actually rendering into, and the one every
// attached viewer sees.
func windowSize(t *testing.T, m *Manager, session string) (int, int) {
	t.Helper()
	var out bytes.Buffer
	cmd := m.tmux("display-message", "-p", "-t", session, "#{window_width} #{window_height}")
	cmd.Stdout = &out
	if err := cmd.Run(); err != nil {
		t.Fatalf("display-message: %v", err)
	}
	var cols, rows int
	if _, err := fmt.Sscanf(strings.TrimSpace(out.String()), "%d %d", &cols, &rows); err != nil {
		t.Fatalf("看不懂 tmux 报的窗口尺寸 %q: %v", out.String(), err)
	}
	return cols, rows
}

// requireUsable fails when the window is too small for a program to render
// anything readable into. 10x1 is not a hypothetical: it is what a browser
// terminal reports in the moment before its container has been laid out.
func requireUsable(t *testing.T, what string, cols, rows int) {
	t.Helper()
	if cols < 20 || rows < 5 {
		t.Errorf("%s：窗口被压成 %dx%d，程序没法在里面渲染出任何能读的东西", what, cols, rows)
	}
}

// TestDegenerateViewerSizeDoesNotSquashTheScreen covers the failure the whole
// screen relay exists to avoid: a viewer that reports a nonsense size makes the
// screen unreadable FOR EVERYONE, because tmux sizes a window to its most
// recently attached client (window-size latest) and a screen is shared. Measured
// on the dev box 2026-09-09: 125 of 181 live screens sat below 10 rows, one with
// a real viewer attached at 92x49 looking at a 10x1 window and reporting the
// agent as dead.
//
// Three ways a size enters the connector, one assertion each: the size a screen
// is created with, the size a viewer attaches with, and the size a viewer
// resizes to mid-session.
func TestDegenerateViewerSizeDoesNotSquashTheScreen(t *testing.T) {
	if _, err := findTmux(); err != nil {
		t.Skip("no tmux available")
	}
	isolate(t)
	m, err := NewManager()
	if err != nil {
		t.Fatalf("NewManager: %v", err)
	}
	defer m.KillServer()

	t.Run("创建时给的尺寸是退化的", func(t *testing.T) {
		if _, err := m.Spawn("born-tiny", []string{"sleep", "60"}, nil, 10, 1); err != nil {
			t.Fatalf("Spawn: %v", err)
		}
		cols, rows := windowSize(t, m, "born-tiny")
		requireUsable(t, "用 10x1 创建的屏", cols, rows)
	})

	t.Run("观看者以退化尺寸接上来", func(t *testing.T) {
		s, err := m.Spawn("viewer-tiny", []string{"sleep", "60"}, nil, 120, 40)
		if err != nil {
			t.Fatalf("Spawn: %v", err)
		}
		c, err := s.Attach(10, 1, func([]byte) {})
		if err != nil {
			t.Fatalf("Attach: %v", err)
		}
		defer c.Close()
		// tmux 把窗口调到新客户端的尺寸是异步的，给它一点时间落定。
		var cols, rows int
		for i := 0; i < 40; i++ {
			cols, rows = windowSize(t, m, "viewer-tiny")
			if cols < 20 || rows < 5 {
				break // 已经坏了，不用再等
			}
			time.Sleep(25 * time.Millisecond)
		}
		requireUsable(t, "有观看者以 10x1 接上来之后", cols, rows)
	})

	t.Run("观看者中途缩到退化尺寸", func(t *testing.T) {
		s, err := m.Spawn("resize-tiny", []string{"sleep", "60"}, nil, 120, 40)
		if err != nil {
			t.Fatalf("Spawn: %v", err)
		}
		c, err := s.Attach(100, 30, func([]byte) {})
		if err != nil {
			t.Fatalf("Attach: %v", err)
		}
		defer c.Close()
		if err := c.Resize(10, 1); err != nil {
			t.Fatalf("Resize: %v", err)
		}
		var cols, rows int
		for i := 0; i < 40; i++ {
			cols, rows = windowSize(t, m, "resize-tiny")
			if cols < 20 || rows < 5 {
				break
			}
			time.Sleep(25 * time.Millisecond)
		}
		requireUsable(t, "观看者中途缩到 10x1 之后", cols, rows)
	})
}

// TestExitedNamesOnlyScreensThatEndedLongEnoughAgo: a screen whose program
// ended is kept for a while so someone can read why, and named once that while
// is over. A running screen is never named, however old, and neither is a
// screen another backend launched.
func TestExitedNamesOnlyScreensThatEndedLongEnoughAgo(t *testing.T) {
	isolate(t)
	m, err := NewManager()
	if err != nil {
		t.Skipf("no tmux available: %v", err)
	}
	t.Cleanup(m.KillServer)
	const owner = "https://backend.test"
	for name, argv := range map[string][]string{
		"running": {"sleep", "60"},
		"ended":   {"true"},
		"foreign": {"true"},
	} {
		if _, err := m.Spawn(name, argv, nil, 80, 24); err != nil {
			t.Fatal(err)
		}
		launcher := owner
		if name == "foreign" {
			launcher = "https://other.test"
		}
		if err := m.SaveIdentity(name, launcher, `{"sid":"`+name+`"}`); err != nil {
			t.Fatal(err)
		}
	}
	deadline := time.Now().Add(5 * time.Second)
	for {
		out, _ := m.tmux("list-panes", "-t", "=ended", "-F", "#{pane_dead}").Output()
		if strings.TrimSpace(string(out)) == "1" {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the ended screen's program never ended")
		}
		time.Sleep(20 * time.Millisecond)
	}

	soon, err := m.Exited(owner, time.Hour, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	if len(soon) != 0 {
		t.Fatalf("screens named before their hour was up: %v", soon)
	}
	later, err := m.Exited(owner, time.Hour, time.Now().Add(2*time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	if len(later) != 1 || later[0] != "ended" {
		t.Fatalf("named %v two hours on, want only the ended screen", later)
	}
}
