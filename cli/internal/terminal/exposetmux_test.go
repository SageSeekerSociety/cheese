//go:build !windows

package terminal

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
)

// A tmux found outside the connector's own `runtime` (here, beside a
// `python3`, as in a room's checkout) reaches PATH and what sessions are
// handed only as itself: the directory put there is the connector's, and
// holds that one program.
func TestATmuxFoundElsewhereReachesPathAloneNotWithItsDirectory(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("PATH", "/usr/bin:/bin")
	t.Setenv(runtimepath.Var, "")
	found := t.TempDir()
	bin := fakeTmuxIn(t, found)
	if err := os.WriteFile(filepath.Join(found, "python3"), []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}

	t.Setenv("CHEESE_TMUX", bin)
	t.Setenv("TMPDIR", t.TempDir())
	withWellKnown(t)
	if _, err := NewManager(); err != nil {
		t.Fatal(err)
	}

	dir := filepath.Join(home, place.CurrentRoot(), "runtime", "found-tmux")
	if got := os.Getenv(runtimepath.Var); got != dir {
		t.Fatalf("%s = %q, want only %q", runtimepath.Var, got, dir)
	}
	if got := filepath.SplitList(os.Getenv("PATH"))[0]; got != dir {
		t.Fatalf("PATH starts with %q, want %q", got, dir)
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	if len(entries) != 1 || entries[0].Name() != "tmux" {
		t.Fatalf("%s holds %v, want tmux alone", dir, entries)
	}
	if target, err := os.Readlink(filepath.Join(dir, "tmux")); err != nil || target != bin {
		t.Fatalf("tmux links to %q (%v), want %q", target, err, bin)
	}
	for _, entry := range filepath.SplitList(os.Getenv("PATH")) {
		if entry == found {
			t.Fatalf("PATH holds the directory tmux was found in: %s", os.Getenv("PATH"))
		}
	}
}

// One the connector placed itself, under its root's `runtime`, is put there
// as it is.
func TestATmuxTheConnectorPlacedIsPutThereAsItIs(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("PATH", "/usr/bin:/bin")
	t.Setenv(runtimepath.Var, "")
	placed := filepath.Join(home, place.CurrentRoot(), "runtime", "tmux", "bin")
	if err := os.MkdirAll(placed, 0o700); err != nil {
		t.Fatal(err)
	}
	bin := fakeTmuxIn(t, placed)
	t.Setenv("CHEESE_TMUX", bin)
	t.Setenv("TMPDIR", t.TempDir())
	withWellKnown(t)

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
