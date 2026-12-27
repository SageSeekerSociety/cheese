// Package runtimepath owns the search path of everything the connector runs on
// a Unix machine, and the part of it the connector hands its sessions.
//
// That path is built, never inherited: the PATH the connector was started with
// is its owner's (Homebrew, nix, pyenv, a `.venv/bin`, entries relative to the
// working directory), and any of it may lead into a place a room's sandbox can
// write, while what the connector runs (the commands the server sends, the
// programs devenv checks, a session's launch) runs as the machine's owner.
// First the directories the connector put there itself (`Put`), then those it
// places its programs in, then the system's own. The launch builds the same
// path from the same parts (`machine_launcher`), and takes the directories it
// is handed in CHEESE_RUNTIME_PATH only under the connector's `runtime`. The
// connector takes its tmux from these directories alone (`terminal.findTmux`).
//
// Windows has no sandbox for a room: there the connector's PATH is its own,
// and `Put` puts a directory first on it as it is.
package runtimepath

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"

	"github.com/SageSeekerSociety/cheese/cli/internal/place"
)

// Var names the directories, in order, for the launcher.
const Var = "CHEESE_RUNTIME_PATH"

// Python names, by absolute path, the Python the connector placed (`devenv`),
// which the platform's own programs on the machine run on whatever PATH says:
// the session's runner, the executor and its client, and the hooks. Unset
// where none could be placed, so that what needs it refuses to start rather
// than take whatever `python3` the owner's environment puts first.
const Python = "CHEESE_PYTHON"

// NoPython says, where Python is unset, why this connector could not place
// one: what a command of the server's that needs it stops with
// (`place.PLATFORM_PYTHON` on the server), so that a connector of this
// release is not taken for one from before it placed a Python.
const NoPython = "CHEESE_NO_PYTHON"

// Unplaced says why this connector has no Python of the platform's to run the
// platform's programs on, in the words a refusal of one of them gives: what
// NoPython says, or that none was placed at all. "" where Python names one.
func Unplaced() string {
	if os.Getenv(Python) != "" {
		return ""
	}
	if why := os.Getenv(NoPython); why != "" {
		return why
	}
	return "this machine has no Python of the platform's placed; restart the connector to place it"
}

// Put makes dir, one of the connector's own under its `runtime`, the first of
// the directories the connector hands its sessions, and rebuilds PATH.
func Put(dir string) {
	os.Setenv(Var, first(dir, os.Getenv(Var)))
	if runtime.GOOS == "windows" {
		os.Setenv("PATH", first(dir, os.Getenv("PATH")))
		return
	}
	Use()
}

// Use sets this process's PATH to `Path`, which every command it starts
// inherits. Nothing on Windows.
func Use() {
	if runtime.GOOS != "windows" {
		os.Setenv("PATH", Path())
	}
}

// Path is the search path the connector runs everything on: the directories
// in Var that are under its `runtime`, those it places programs in, NixOS's
// system profile where there is one, `/usr/local` where it exists outside
// macOS (Homebrew's there), and the system's own directories. The Python the
// connector places is not among them: the platform's programs run on it by
// path (`Python`), and it is on a search path only where `devenv` put its
// directory in Var, because the system's own `python3` is missing or too old.
func Path() string {
	root := Root()
	var dirs []string
	for _, dir := range filepath.SplitList(os.Getenv(Var)) {
		if Within(dir, root) {
			dirs = append(dirs, dir)
		}
	}
	for _, sub := range []string{"git/bin", "tmux/bin", "bubblewrap"} {
		dirs = append(dirs, filepath.Join(root, sub))
	}
	dirs = append(dirs, System()...)
	return strings.Join(dedupe(dirs), string(os.PathListSeparator))
}

// System is the system's own directories, as `Path` ends with. A variable so
// that a test can stand a directory of its own in for the machine's.
var System = func() []string {
	var dirs []string
	if isDir("/run/current-system/sw/bin") {
		dirs = append(dirs, "/run/current-system/sw/bin")
	}
	if runtime.GOOS != "darwin" {
		for _, dir := range []string{"/usr/local/sbin", "/usr/local/bin"} {
			if isDir(dir) {
				dirs = append(dirs, dir)
			}
		}
	}
	return append(dirs, "/usr/bin", "/bin", "/usr/sbin", "/sbin")
}

// Root is where the connector places its own programs: its root's `runtime`
// under the machine owner's home.
func Root() string {
	home, err := os.UserHomeDir()
	if err != nil {
		return ""
	}
	return filepath.Join(home, place.CurrentRoot(), place.Runtime)
}

// Within reports whether path, an absolute one, lies under dir once both are
// cleaned: a `..` that climbs out of dir is not under it.
func Within(path, dir string) bool {
	if dir == "" || !filepath.IsAbs(path) {
		return false
	}
	rel, err := filepath.Rel(dir, filepath.Clean(path))
	return err == nil && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

func isDir(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.IsDir()
}

func dedupe(dirs []string) []string {
	seen := map[string]bool{}
	kept := dirs[:0]
	for _, dir := range dirs {
		if !seen[dir] {
			seen[dir] = true
			kept = append(kept, dir)
		}
	}
	return kept
}

func first(dir, list string) string {
	entries := []string{dir}
	for _, entry := range filepath.SplitList(list) {
		if entry != "" && entry != dir {
			entries = append(entries, entry)
		}
	}
	return strings.Join(entries, string(os.PathListSeparator))
}
