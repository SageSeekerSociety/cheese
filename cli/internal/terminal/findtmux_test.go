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
	if err != nil || got != realPath(want) {
		t.Fatalf("findTmux = %q, %v; want %q", got, err, realPath(want))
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
	if err != nil || got != realPath(want) {
		t.Fatalf("findTmux = %q, %v; want the placed %q", got, err, realPath(want))
	}
}

// Every tmux the connector runs runs as the machine's owner. A tmux anywhere
// but the directories it trusts is never taken, however it is offered: on the
// PATH it inherited, named by $CHEESE_TMUX, or as a link in a trusted
// directory that leads into a room's home or a project's package store of
// this enrollment or another one, or into an executor's socket directory.
func TestATmuxOutsideTheDirectoriesTheConnectorTrustsIsNeverTaken(t *testing.T) {
	linked, system := t.TempDir(), t.TempDir()
	home := machine(t, linked, system)
	want := fakeTmuxIn(t, system)
	targets := []string{
		fakeTmuxIn(t, filepath.Join(home, place.CurrentRoot(), "store", "project", "bin")),
		fakeTmuxIn(t, filepath.Join(home, place.CurrentRoot(), "home", "project", "room", ".cheese")),
		fakeTmuxIn(t, filepath.Join(home, ".cheese-other-enrollment", "store", "project", "bin")),
		fakeTmuxIn(t, filepath.Join(t.TempDir(), "executor-sockets")),
	}
	inherited := filepath.Join(t.TempDir(), "owner-bin")
	t.Setenv("PATH", inherited)
	t.Setenv("CHEESE_TMUX", fakeTmuxIn(t, inherited))

	for _, target := range targets {
		link := filepath.Join(linked, "tmux")
		_ = os.Remove(link)
		if err := os.Symlink(target, link); err != nil {
			t.Fatal(err)
		}
		got, err := findTmux()
		if err != nil || got != realPath(want) {
			t.Fatalf("a link to %s offered: findTmux = %q, %v; want the system's %q", target, got, err, realPath(want))
		}
	}
}

// A system profile of nix's (NixOS, nix-darwin) holds links into the nix
// store, which nothing changes once it is built: a tmux reached that way is
// taken, and run as the file it leads to.
func TestALinkIntoAnImmutableStoreIsTakenAsTheFileItLeadsTo(t *testing.T) {
	profile, store := t.TempDir(), t.TempDir()
	machine(t, profile)
	old := immutableStores
	immutableStores = []string{realPath(store)}
	t.Cleanup(func() { immutableStores = old })
	built := fakeTmuxIn(t, filepath.Join(store, "abc-tmux-3.5a", "bin"))
	if err := os.Symlink(built, filepath.Join(profile, "tmux")); err != nil {
		t.Fatal(err)
	}

	got, err := findTmux()
	if err != nil || got != realPath(built) {
		t.Fatalf("findTmux = %q, %v; want %q", got, err, realPath(built))
	}
}

// A trusted directory that is itself a link to another directory makes
// nothing in that other directory trusted: the tmux there is not taken, and
// one in a directory that is what it says is.
func TestATrustedDirectoryThatIsALinkTrustsNothingItLeadsTo(t *testing.T) {
	elsewhere := filepath.Join(t.TempDir(), "elsewhere")
	fakeTmuxIn(t, elsewhere)
	alias := filepath.Join(t.TempDir(), "bin")
	if err := os.Symlink(elsewhere, alias); err != nil {
		t.Fatal(err)
	}
	system := t.TempDir()
	machine(t, alias, system)
	want := fakeTmuxIn(t, system)

	got, err := findTmux()
	if err != nil || got != realPath(want) {
		t.Fatalf("findTmux = %q, %v; want %q, not the one through %s", got, err, realPath(want), alias)
	}
}

// Without a home there is no placed or shipped copy to look for: no directory
// relative to the working directory, which may be a room's checkout, is
// searched instead.
func TestWithoutAHomeNoRelativeDirectoryIsSearched(t *testing.T) {
	machine(t, t.TempDir())
	t.Setenv("HOME", "")
	t.Setenv("XDG_CONFIG_HOME", "")

	for _, dir := range tmuxDirs() {
		if !filepath.IsAbs(dir) {
			t.Fatalf("searched %q, relative to the working directory: %v", dir, tmuxDirs())
		}
	}
}

// The old message named one remedy and no evidence, which made "which tmux is
// it not seeing?" a support round-trip.
func TestFailureNamesWhatWasSearched(t *testing.T) {
	missing := filepath.Join(t.TempDir(), "nowhere")
	machine(t, missing)

	_, err := findTmux()
	if err == nil {
		t.Fatal("expected failure")
	}
	msg := err.Error()
	for _, want := range []string{"Looked in:", missing, "desktop app"} {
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

// What a screen runs calls plain `tmux`, so the file the connector runs must
// be the one a command started with the connector's environment finds too,
// even where a system directory ahead of it holds a tmux the connector would
// not take.
func TestTheTmuxTheConnectorUsesIsTheOneItsCommandsFind(t *testing.T) {
	refused, system := t.TempDir(), t.TempDir()
	machine(t, refused, system)
	elsewhere := fakeTmuxIn(t, filepath.Join(t.TempDir(), "elsewhere"))
	if err := os.Symlink(elsewhere, filepath.Join(refused, "tmux")); err != nil {
		t.Fatal(err)
	}
	want := realPath(fakeTmuxIn(t, system))

	m, err := NewManager()
	if err != nil {
		t.Fatal(err)
	}
	got, err := exec.LookPath("tmux")
	if err != nil || realPath(got) != want || m.bin != want {
		t.Fatalf("a command finds tmux at %q (%v), the connector uses %q, want %q", got, err, m.bin, want)
	}
}

// realPath is p with every link in it followed, as the connector names the
// tmux it runs.
func realPath(p string) string {
	if real, err := filepath.EvalSymlinks(p); err == nil {
		return real
	}
	return p
}
