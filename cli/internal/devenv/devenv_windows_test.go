//go:build windows

package devenv

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// stubExit, set in a process this test binary starts as a runtime's
// python3.exe, is the status that process exits with: the binary stands in
// for a Python that starts, or one that does not.
const stubExit = "CHEESE_DEVENV_TEST_PYTHON_EXIT"

func TestMain(m *testing.M) {
	if code, ok := os.LookupEnv(stubExit); ok {
		n, _ := strconv.Atoi(code)
		os.Exit(n)
	}
	os.Exit(m.Run())
}

// A Windows machine whose own python3 exits as the version check would: 0
// for new enough, 1 for too old. Nothing else is on its PATH.
func windowsMachine(t *testing.T, systemPythonOK bool) (home, system string) {
	t.Helper()
	home, system = t.TempDir(), t.TempDir()
	code := "1"
	if systemPythonOK {
		code = "0"
	}
	if err := os.WriteFile(filepath.Join(system, "python3.bat"), []byte("@exit /b "+code+"\r\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("USERPROFILE", home)
	t.Setenv("HOME", home)
	t.Setenv("PATH", system)
	t.Setenv("CHEESE_PYTHON", "")
	t.Setenv("CHEESE_NO_PYTHON", "")
	return home, system
}

// The toolchain route, vouching for one body under every tool's name; the
// body is no archive, so a tool that has to be unpacked again fails to.
func windowsToolchain(t *testing.T) (base, checksum string) {
	t.Helper()
	body := []byte("not an archive")
	sum := sha256.Sum256(body)
	checksum = hex.EncodeToString(sum[:])
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-Checksum-SHA256", checksum)
		w.Write(body)
	}))
	t.Cleanup(srv.Close)
	return srv.URL + "/connector", checksum
}

// placedAlready puts files under the runtime's name directory with the
// checksum the server vouches for, as a copy placed by an earlier start.
func placedAlready(t *testing.T, home, name, checksum string, files map[string][]byte) {
	t.Helper()
	root := filepath.Join(home, ".cheese", "runtime")
	for file, data := range files {
		path := filepath.Join(root, name, file)
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, data, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(root, name+".sha256"), []byte(checksum+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
}

// A Git for Windows placed by an earlier start.
func placedGit(t *testing.T, home, checksum string) {
	placedAlready(t, home, "git", checksum, map[string][]byte{"bin/bash.exe": []byte("bash")})
}

// A Python placed by an earlier start that starts: this test binary, which
// exits 0 when started as one.
func placedPythonThatStarts(t *testing.T, home, checksum string) string {
	t.Helper()
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	program, err := os.ReadFile(self)
	if err != nil {
		t.Fatal(err)
	}
	placedAlready(t, home, "python", checksum, map[string][]byte{
		"python3.exe":   program,
		"python313.dll": []byte("dll"),
	})
	t.Setenv(stubExit, "0")
	return filepath.Join(home, ".cheese", "runtime", "python", "python3.exe")
}

// A Windows machine whose Python, placed again, still does not start opens
// its link all the same: the connector's start does not wait on it, it names
// no Python and says why, and the shell every command runs in is on PATH.
func TestOnWindowsAPythonThatDoesNotStartDoesNotHoldTheConnectorBack(t *testing.T) {
	home, _ := windowsMachine(t, false)
	base, checksum := windowsToolchain(t)
	placedGit(t, home, checksum)
	placedAlready(t, home, "python", checksum, map[string][]byte{
		"python3.exe":   []byte("not a program"),
		"python313.dll": []byte("dll"),
	})

	if err := Ensure(context.Background(), base, io.Discard); err != nil {
		t.Fatalf("the start failed for want of a Python: %v", err)
	}

	if got, set := os.LookupEnv("CHEESE_PYTHON"); set && got != "" {
		t.Errorf("CHEESE_PYTHON names %q, which does not start", got)
	}
	if why := os.Getenv("CHEESE_NO_PYTHON"); !strings.Contains(why, "could not place its Python") {
		t.Errorf("CHEESE_NO_PYTHON does not say why there is none: %q", why)
	}
	if bash := os.Getenv("CLAUDE_CODE_GIT_BASH_PATH"); bash != filepath.Join(home, ".cheese", "runtime", "git", "bin", "bash.exe") {
		t.Errorf("the shell is not handed on: %q", bash)
	}
}

// The platform's programs run on the Python it placed, by path, on Windows as
// elsewhere; a room's `python3`, run by name, stays the machine's wherever that
// one is new enough, and is the placed one only where it is not.
func TestOnWindowsTheMachinesOwnPython3NewEnoughStaysTheOneFoundByName(t *testing.T) {
	for _, systemsWillDo := range []bool{true, false} {
		home, system := windowsMachine(t, systemsWillDo)
		base, checksum := windowsToolchain(t)
		placedGit(t, home, checksum)
		placed := placedPythonThatStarts(t, home, checksum)

		if err := Ensure(context.Background(), base, io.Discard); err != nil {
			t.Fatal(err)
		}

		if got := os.Getenv("CHEESE_PYTHON"); got != filepath.ToSlash(placed) {
			t.Fatalf("CHEESE_PYTHON: %q, want %q", got, filepath.ToSlash(placed))
		}
		found, err := exec.LookPath("python3")
		want := filepath.Join(system, "python3.bat")
		if !systemsWillDo {
			want = placed
		}
		if err != nil || !strings.EqualFold(found, want) {
			t.Errorf("machine's python3 new enough: %v; python3 by name is %q (%v), want %q", systemsWillDo, found, err, want)
		}
	}
}
