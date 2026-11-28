// Package devenv places what the server's commands expect to find on a
// Windows machine: the Python the platform's own programs run on, and a POSIX
// shell with git, curl and coreutils (Git for Windows, which Claude Code on
// Windows needs anyway). Both come from the server's toolchain route, pinned
// and checksummed there, and live under the footprint root, so uninstall takes
// them with everything else. The connector puts the shell first on its own
// PATH, which every command it runs inherits — so the argv the server already
// sends (`sh -c …`, `git …`) resolves here unchanged. The Python is named by
// path in CHEESE_PYTHON (`runtimepath.Python`), which the platform's own
// programs run on, as on every other system; spelled with forward slashes,
// which both Windows and Git Bash's shell read as the same file. It is put on
// PATH, ahead of the machine's own, only where the machine's `python3` is
// missing or older than the platform's scripts a room runs by name take, so
// that a room's `python3` stays the machine's wherever that one runs them.
package devenv

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"

	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
)

const platform = "windows-x64"

var tools = []tool{
	{"python", suffix("python"), extractPython},
	{"git", suffix("git"), extractGit},
}

// Ensure makes the runtime current against the server at base (the
// connector's `<origin>/connector`) and puts it on this process's PATH.
//
// Only the shell fails it: every command the server sends runs in it. A
// Python that could not be placed, or does not start, is named nowhere and
// CHEESE_NO_PYTHON says why; the connector still opens its link, so what
// needs no Python keeps working and a call that needs one is refused saying
// why, until the connector next starts and tries again.
func Ensure(ctx context.Context, base string, log io.Writer) error {
	os.Unsetenv(runtimepath.Python)
	os.Unsetenv(runtimepath.NoPython)
	home, err := os.UserHomeDir()
	if err != nil {
		name("", err)
		return err
	}
	root := filepath.Join(home, place.CurrentRoot(), "runtime")
	python := filepath.Join(root, "python", "python3.exe")
	git := filepath.Join(root, "git")
	shell := []string{
		filepath.Join(git, "cmd"),
		filepath.Join(git, "usr", "bin"),
		filepath.Join(git, "mingw64", "bin"),
	}
	// The PATH this process was started with, without what a connector before
	// it put there: whether the machine's own python3 will do is asked of the
	// machine's, never of the one placed here.
	current := without(os.Getenv("PATH"), append([]string{filepath.Dir(python)}, shell...))
	os.Setenv("PATH", current)
	if err := os.MkdirAll(root, 0o700); err != nil {
		name("", err)
		return err
	}
	base = strings.TrimRight(base, "/")
	systemsWillDo := pythonRecentEnough()
	fetched, runs := placePython(ctx, base, root, platform, tools[0], python, pinPythonPath, log)
	name(filepath.ToSlash(python), unplaced(fetched, runs))
	if runs != nil {
		fmt.Fprintf(log, "python: the placed %s does not start: %v\n", python, unplaced(fetched, runs))
	}
	for _, t := range tools[1:] {
		if err := ensureTool(ctx, base, root, platform, t, log); err != nil {
			return fmt.Errorf("%s: %w", t.name, err)
		}
	}
	path := shell
	if runs == nil && !systemsWillDo {
		path = append([]string{filepath.Dir(python)}, shell...)
	}
	os.Setenv("PATH", strings.Join(append(path, current), ";"))
	os.Setenv("CLAUDE_CODE_GIT_BASH_PATH", filepath.Join(git, "bin", "bash.exe"))
	return nil
}

// pythonRecentEnough reports whether the python3 on PATH runs and is new
// enough. The Store's stand-in `python3.exe` that only offers to install
// Python does not run it.
func pythonRecentEnough() bool {
	return hidden("python3", "-c", recentEnough).Run() == nil
}

// without is list, a PATH, less the entries in dirs, compared as Windows
// compares paths.
func without(list string, dirs []string) string {
	var kept []string
	for _, entry := range filepath.SplitList(list) {
		own := false
		for _, dir := range dirs {
			if strings.EqualFold(filepath.Clean(entry), filepath.Clean(dir)) {
				own = true
			}
		}
		if entry != "" && !own {
			kept = append(kept, entry)
		}
	}
	return strings.Join(kept, ";")
}

func suffix(name string) string {
	if name == "git" {
		return ".exe" // a self-extracting archive, run to unpack
	}
	return ".zip"
}

// extractPython unpacks the embeddable distribution with Windows' own tar and
// names it the way the server's commands call it. Its ._pth is replaced on
// every start by pinPythonPath.
func extractPython(archive, dir string) error {
	if out, err := hidden("tar.exe", "-xf", archive, "-C", dir).CombinedOutput(); err != nil {
		return fmt.Errorf("unpack: %v: %s", err, out)
	}
	return copyFile(filepath.Join(dir, "python.exe"), filepath.Join(dir, "python3.exe"))
}

// extractGit runs PortableGit's self-extractor into dir.
func extractGit(archive, dir string) error {
	cmd := hidden(archive)
	// The extractor takes its destination as -o"<dir>", quote after the -o;
	// the default quoting would wrap the whole argument, and a profile path
	// with a space in it is ordinary.
	cmd.SysProcAttr.CmdLine = fmt.Sprintf(`"%s" -y -o"%s"`, archive, dir)
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("unpack: %v: %s", err, out)
	}
	if _, err := os.Stat(filepath.Join(dir, "bin", "bash.exe")); err != nil {
		return fmt.Errorf("unpacked, but no bash: %w", err)
	}
	return nil
}

func copyFile(from, to string) error {
	data, err := os.ReadFile(from)
	if err != nil {
		return err
	}
	return os.WriteFile(to, data, 0o755)
}

func hidden(name string, args ...string) *exec.Cmd {
	cmd := exec.Command(name, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	return cmd
}
