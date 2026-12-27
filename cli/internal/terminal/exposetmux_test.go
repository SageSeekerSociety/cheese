//go:build !windows

package terminal

import (
	"os"
	"path/filepath"
	"runtime"
	"testing"

	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
)

// The copy of tmux the desktop app ships on a Mac sits in a directory of the
// app's: it reaches PATH and what sessions are handed only as itself, linked
// into a directory of the connector's own.
func TestTheDesktopAppsTmuxReachesPathAloneNotWithItsDirectory(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("the desktop app ships tmux on macOS")
	}
	home := machine(t, t.TempDir())
	shipped, err := os.UserConfigDir()
	if err != nil {
		t.Fatal(err)
	}
	bin := fakeTmuxIn(t, filepath.Join(shipped, "cheese", "bin"))
	if err := os.WriteFile(filepath.Join(filepath.Dir(bin), "python3"), []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}

	m, err := NewManager()
	if err != nil {
		t.Fatal(err)
	}

	dir := filepath.Join(home, place.CurrentRoot(), "runtime", "found-tmux")
	if got := os.Getenv(runtimepath.Var); got != dir {
		t.Fatalf("%s = %q, want only %q", runtimepath.Var, got, dir)
	}
	if m.bin != realPath(bin) {
		t.Fatalf("the connector runs %q, want %q", m.bin, realPath(bin))
	}
	entries, err := os.ReadDir(dir)
	if err != nil || len(entries) != 1 || entries[0].Name() != "tmux" {
		t.Fatalf("%s holds %v (%v), want tmux alone", dir, entries, err)
	}
	for _, entry := range filepath.SplitList(os.Getenv("PATH")) {
		if entry == filepath.Dir(bin) {
			t.Fatalf("PATH holds the directory tmux was found in: %s", os.Getenv("PATH"))
		}
	}
}

// One the connector placed itself, under its root's `runtime`, is put there
// as it is.
func TestATmuxTheConnectorPlacedIsPutThereAsItIs(t *testing.T) {
	home := machine(t, t.TempDir())
	placed := filepath.Join(home, place.CurrentRoot(), "runtime", "tmux", "bin")
	fakeTmuxIn(t, placed)

	if _, err := NewManager(); err != nil {
		t.Fatal(err)
	}

	if got := os.Getenv(runtimepath.Var); got != placed {
		t.Fatalf("%s = %q, want %q", runtimepath.Var, got, placed)
	}
	if _, err := os.Stat(filepath.Join(home, place.CurrentRoot(), "runtime", "found-tmux")); err == nil {
		t.Fatal("a placed tmux was linked as well")
	}
}

// What the connector runs after it has found its tmux (the commands the
// server sends, a session's launch) runs on its own search path: a directory
// of the PATH it inherited, holding a tmux and other programs, is not on it.
func TestNothingRunsOnTheInheritedPath(t *testing.T) {
	system := t.TempDir()
	machine(t, system)
	fakeTmuxIn(t, system)
	inherited := t.TempDir()
	fakeTmuxIn(t, inherited)
	if err := os.WriteFile(filepath.Join(inherited, "python3"), []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", inherited+":/usr/bin:/bin")

	if _, err := NewManager(); err != nil {
		t.Fatal(err)
	}

	for _, entry := range filepath.SplitList(os.Getenv("PATH")) {
		if entry == inherited {
			t.Fatalf("PATH holds an inherited directory: %s", os.Getenv("PATH"))
		}
	}
}
