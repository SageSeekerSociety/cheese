//go:build !windows

package service

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// An install that fails, followed by a removal that fails because there was
// nothing to remove, has to be reported as the install's failure: the removal's
// error says nothing about why the connector is not on the machine (#5470).
func TestAFailedInstallIsReportedAsTheInstallsFailure(t *testing.T) {
	installErr := errors.New("Failed to install Cheese: no user session")
	err := reinstall(
		func() error { return installErr },
		func() error { return errors.New("Failed to uninstall Cheese: exit status 1") },
	)
	if !errors.Is(err, installErr) {
		t.Fatalf("the install's failure was replaced by the removal's: %v", err)
	}
}

// A replaced unit still installs: the removal clears the old one and the second
// install's result is what the caller sees.
func TestAnOldUnitIsReplaced(t *testing.T) {
	installs := 0
	err := reinstall(
		func() error {
			installs++
			if installs == 1 {
				return errors.New("Init already exists")
			}
			return nil
		},
		func() error { return nil },
	)
	if err != nil {
		t.Fatalf("an old unit that could be removed did not get replaced: %v", err)
	}
}

// With no user manager to install into, the person is told why, in systemctl's
// own words, and how to get one (#5470).
func TestNoUserManagerSaysWhyAndHowToFixIt(t *testing.T) {
	bin := t.TempDir()
	script := "#!/bin/sh\necho 'Failed to connect to bus: No medium found' >&2\nexit 1\n"
	if err := os.WriteFile(filepath.Join(bin, "systemctl"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	t.Setenv("XDG_RUNTIME_DIR", "")

	err := userManagerReachable()
	if err == nil {
		t.Fatal("an unreachable user manager was taken as ready")
	}
	msg := err.Error()
	for _, want := range []string{"No medium found", "enable-linger", "XDG_RUNTIME_DIR"} {
		if !strings.Contains(msg, want) {
			t.Fatalf("the refusal does not mention %q:\n%s", want, msg)
		}
	}
}

func TestAReachableUserManagerLetsTheInstallGoAhead(t *testing.T) {
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "systemctl"), []byte("#!/bin/sh\nexit 0\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	if err := userManagerReachable(); err != nil {
		t.Fatalf("a reachable user manager was refused: %v", err)
	}
}
