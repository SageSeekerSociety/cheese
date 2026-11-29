package devenv

import (
	"context"
	"debug/elf"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
)

// minimum is the oldest Python the platform's scripts run on (they use
// StrEnum).
const minimum = "(3, 11)"

var recentEnough = fmt.Sprintf("import sys; sys.exit(0 if sys.version_info >= %s else 1)", minimum)

// runsThePlatform is what the platform's programs need of a Python beyond its
// starting: new enough, and the standard library's compiled modules they load
// as they start (the runner's journal is sqlite3, the namespace code is
// ctypes, the runner ships zipped, the client speaks TLS). A copy missing one
// of them, a partial unpack whose program survived, starts and then fails
// every runner on import.
var runsThePlatform = "import asyncio, ctypes, hashlib, json, sqlite3, ssl, zlib; " + recentEnough

// probeDeadline is how long a machine's own python3 is given to say whether
// it is new enough. The probe runs before the connector opens its link, and a
// python3 that hangs as it starts (a sitecustomize waiting on something, a
// shim prompting) would otherwise keep the machine away for as long as it
// hangs. A variable so a test need not wait it out.
var probeDeadline = 10 * time.Second

// answersInTime reports whether cmd, a probe, exits 0 within probeDeadline.
// One still running then is stopped and counts as a no.
func answersInTime(cmd *exec.Cmd) bool {
	if err := cmd.Start(); err != nil {
		return false
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	select {
	case err := <-done:
		return err == nil
	case <-time.After(probeDeadline):
		_ = cmd.Process.Kill()
		<-done
		return false
	}
}

// starts reports why python cannot run the platform's scripts, or nil if it
// can: it starts, and has what they import (`runsThePlatform`). A Linux
// program whose loader is missing fails to start with "no such file or
// directory" although the file is there, so the error says which loader it
// is: the one its build was linked for.
func starts(python string) error {
	out, err := exec.Command(python, "-I", "-c", runsThePlatform).CombinedOutput()
	if err == nil {
		return nil
	}
	// What failed is the last thing it printed: a traceback ends with the
	// error it is about (`ModuleNotFoundError: No module named '_sqlite3'`).
	if lines := strings.Split(strings.TrimSpace(string(out)), "\n"); lines[len(lines)-1] != "" {
		err = fmt.Errorf("%w: %s", err, strings.TrimSpace(lines[len(lines)-1]))
	}
	if interp := interpreter(python); interp != "" {
		if _, missing := os.Stat(interp); missing != nil {
			err = fmt.Errorf("%w (its loader %s is not on this machine)", err, interp)
		}
	}
	return err
}

// interpreter is the loader an ELF program names, or "" for one that names
// none or is not ELF.
func interpreter(program string) string {
	file, err := elf.Open(program)
	if err != nil {
		return ""
	}
	defer file.Close()
	for _, prog := range file.Progs {
		if prog.Type == elf.PT_INTERP {
			named, err := io.ReadAll(prog.Open())
			if err != nil {
				return ""
			}
			return strings.TrimRight(string(named), "\x00")
		}
	}
	return ""
}

// placePython places the Python t is and reports, apart, why it could not be
// fetched and why python, as placed, does not start; nil and nil is a Python
// that runs. A copy that does not start is placed again once, from nothing:
// the fetch trusts a directory whose checksum it holds (`placeTool`), so a
// copy that lost its program, or never unpacked whole, would otherwise stay
// broken across every restart. prepare, when given, readies the placed copy
// before it is started (on Windows, its ._pth).
func placePython(ctx context.Context, base, root, platform string, t tool, python string, prepare func(dir string) error, log io.Writer) (fetched, runs error) {
	dir := filepath.Join(root, t.name)
	try := func() error {
		if prepare != nil {
			if err := prepare(dir); err != nil {
				return err
			}
		}
		return starts(python)
	}
	fetched = ensureTool(ctx, base, root, platform, t, log)
	if runs = try(); runs == nil {
		return fetched, nil
	}
	fmt.Fprintf(log, "cheese: the placed Python at %s does not start (%v); placing it again\n", python, runs)
	_ = os.Remove(filepath.Join(root, t.name+".sha256"))
	_ = os.RemoveAll(dir)
	fetched = ensureTool(ctx, base, root, platform, t, log)
	return fetched, try()
}

// unplaced is why the placed Python does not run (runs, from `placePython`),
// nil where it does: the fetch's failure first where there was one, since a
// Python that could not be fetched is then missing or the one from before.
func unplaced(fetched, runs error) error {
	if runs == nil || fetched == nil {
		return runs
	}
	return fmt.Errorf("fetching it failed: %w; and %w", fetched, runs)
}

// name names python as the one the platform's programs run on
// (`runtimepath.Python`), or, where why says it cannot be, names none and
// says why on one line (`runtimepath.NoPython`): a command of the server's
// that needs it then stops saying so, and is not taken for one sent to a
// connector from before it placed a Python.
func name(python string, why error) {
	if why == nil {
		os.Setenv(runtimepath.Python, python)
		os.Unsetenv(runtimepath.NoPython)
		return
	}
	said := []rune(strings.Join(strings.Fields(why.Error()), " "))
	if len(said) > 300 {
		said = said[:300]
	}
	os.Unsetenv(runtimepath.Python)
	os.Setenv(runtimepath.NoPython, fmt.Sprintf(
		"the connector could not place its Python on this machine (%s); it tries again when the connector restarts", string(said)))
}
