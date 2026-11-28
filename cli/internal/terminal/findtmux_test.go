package terminal

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
)

// fakeTmuxIn drops an executable named tmux into dir and returns its path.
func fakeTmuxIn(t *testing.T, dir string) string {
	t.Helper()
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	p := filepath.Join(dir, "tmux")
	if err := os.WriteFile(p, []byte("#!/bin/sh\nexit 0\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	return p
}

// machine is a machine whose own home, config directory and system
// directories are the test's: `system` stands in for /usr/bin and the rest
// (`runtimepath.System`). It returns the home.
func machine(t *testing.T, system ...string) string {
	t.Helper()
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	t.Setenv("PATH", filepath.Join(t.TempDir(), "empty-bin"))
	t.Setenv("CHEESE_TMUX", "")
	t.Setenv(runtimepath.Var, "")
	t.Setenv("TMPDIR", t.TempDir())
	old := runtimepath.System
	runtimepath.System = func() []string { return system }
	t.Cleanup(func() { runtimepath.System = old })
	return home
}

// A LaunchAgent and a systemd unit start the connector with the service
// manager's PATH, where no package manager puts tmux: the system's own tmux is
// found whatever PATH the connector was given.
func TestTheSystemsTmuxIsFoundWhateverPathTheConnectorWasGiven(t *testing.T) {
	system := t.TempDir()
	machine(t, system)
	want := fakeTmuxIn(t, system)

	got, err := findTmux()
	if err != nil || got != want {
		t.Fatalf("findTmux = %q, %v; want %q", got, err, want)
	}
}

// The tmux the connector placed comes before the system's, which may be too
// old for it (a placed one exists because the system's was).
func TestTheTmuxTheConnectorPlacedComesFirst(t *testing.T) {
	system := t.TempDir()
	home := machine(t, system)
	fakeTmuxIn(t, system)
	want := fakeTmuxIn(t, filepath.Join(home, place.CurrentRoot(), "runtime", "tmux", "bin"))

	got, err := findTmux()
	if err != nil || got != want {
		t.Fatalf("findTmux = %q, %v; want the placed %q", got, err, want)
	}
}

// Every tmux the connector runs runs as the machine's owner. A tmux anywhere
// but the directories it trusts is never taken, however it is offered: on
// the PATH it inherited, named by $CHEESE_TMUX, in a room's home or a
// project's package store of this enrollment or another one, or in an
// executor's socket directory.
func TestATmuxOutsideTheDirectoriesTheConnectorTrustsIsNeverTaken(t *testing.T) {
	system := t.TempDir()
	home := machine(t, system)
	want := fakeTmuxIn(t, system)
	offered := []string{
		fakeTmuxIn(t, filepath.Join(home, place.CurrentRoot(), "store", "project", "bin")),
		fakeTmuxIn(t, filepath.Join(home, place.CurrentRoot(), "home", "project", "room", ".cheese")),
		fakeTmuxIn(t, filepath.Join(home, ".cheese-other-enrollment", "store", "project", "bin")),
		fakeTmuxIn(t, filepath.Join(t.TempDir(), "executor-sockets")),
	}
	inherited := filepath.Join(t.TempDir(), "owner-bin")
	offered = append(offered, fakeTmuxIn(t, inherited))
	t.Setenv("PATH", inherited)

	for _, named := range offered {
		t.Setenv("CHEESE_TMUX", named)
		got, err := findTmux()
		if err != nil || got != want {
			t.Fatalf("offered %s: findTmux = %q, %v; want the system's %q", named, got, err, want)
		}
	}
}

// $CHEESE_TMUX picks one of the directories the connector trusts outright,
// ahead of the order it would otherwise take them in.
func TestCheeseTmuxNamesOneOfTheTrustedDirectories(t *testing.T) {
	first, second := t.TempDir(), t.TempDir()
	machine(t, first, second)
	fakeTmuxIn(t, first)
	want := fakeTmuxIn(t, second)
	t.Setenv("CHEESE_TMUX", want)

	got, err := findTmux()
	if err != nil || got != want {
		t.Fatalf("findTmux = %q, %v; want the named %q", got, err, want)
	}
}

// The old message named one remedy and no evidence, which made "which tmux is
// it not seeing?" a support round-trip.
func TestFailureNamesWhatWasSearched(t *testing.T) {
	missing := filepath.Join(t.TempDir(), "nowhere")
	machine(t, missing)
	t.Setenv("CHEESE_TMUX", "/elsewhere/tmux")

	_, err := findTmux()
	if err == nil {
		t.Fatal("expected failure")
	}
	msg := err.Error()
	for _, want := range []string{"Looked in:", missing, "/elsewhere/tmux"} {
		if !strings.Contains(msg, want) {
			t.Fatalf("error should mention %q, got: %v", want, err)
		}
	}
}

// A directory named `tmux` is not a tmux.
func TestADirectoryNamedTmuxIsNotAccepted(t *testing.T) {
	dir := t.TempDir()
	machine(t, dir)
	if err := os.MkdirAll(filepath.Join(dir, "tmux"), 0o755); err != nil {
		t.Fatal(err)
	}

	if got, err := findTmux(); err == nil {
		t.Fatalf("accepted a directory as the tmux binary: %q", got)
	}
}

// What a screen runs calls plain `tmux`, so the copy the connector found must be
// the one a command started with the connector's environment finds too.
func TestTheTmuxTheConnectorUsesIsTheOneItsCommandsFind(t *testing.T) {
	system := t.TempDir()
	machine(t, system)
	want := fakeTmuxIn(t, system)

	m, err := NewManager()
	if err != nil {
		t.Fatal(err)
	}
	got, err := exec.LookPath("tmux")
	if err != nil || got != want || m.bin != want {
		t.Fatalf("a command finds tmux at %q (%v), the connector uses %q, want %q", got, err, m.bin, want)
	}
}
