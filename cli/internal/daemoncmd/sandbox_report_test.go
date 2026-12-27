package daemoncmd

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

const appArmorCommand = `sudo "$(command -v cheesehost)" --profile team-12 sandbox allow --user alice`

func appArmor() *sandboxAnswer {
	return &sandboxAnswer{
		Reason:    "The system's AppArmor policy blocks sandbox mode. Run this once on this machine, as an account with sudo:",
		Command:   appArmorCommand,
		CheckedAt: "2026-11-30T08:00:00+00:00",
	}
}

func yellow(s string) string { return "\x1b[33m" + s + "\x1b[0m" }
func plain(s string) string  { return s }

// On a terminal the `!` and every bar of the block are yellow; the command line
// has no bar and no color, so selecting the line copies the command alone.
func TestSandboxReportMarksTheBlockButNotTheCommand(t *testing.T) {
	report := sandboxReport(appArmor(), yellow)
	lines := strings.Split(strings.TrimRight(report, "\n"), "\n")
	if lines[0] != yellow("!")+" Sandbox mode isn't available on this machine." {
		t.Errorf("first line = %q", lines[0])
	}
	if last := lines[len(lines)-1]; last != "    "+appArmorCommand {
		t.Errorf("command line = %q, want the command with indentation only", last)
	}
	for _, line := range lines[1 : len(lines)-1] {
		if !strings.HasPrefix(line, yellow("│")) {
			t.Errorf("block line %q does not start with a yellow bar", line)
		}
	}
	if !strings.Contains(report, `"Use a specific device" still runs them.`) {
		t.Errorf("report does not say what still runs on the machine:\n%s", report)
	}
}

// Piped or with NO_COLOR, the same lines with plain bars and no escape codes.
func TestSandboxReportWithoutColorHasPlainBars(t *testing.T) {
	report := sandboxReport(appArmor(), plain)
	if strings.Contains(report, "\x1b[") {
		t.Errorf("report has escape codes:\n%q", report)
	}
	lines := strings.Split(strings.TrimRight(report, "\n"), "\n")
	for _, line := range lines[1 : len(lines)-1] {
		if line != "│" && !strings.HasPrefix(line, "│ ") {
			t.Errorf("block line %q does not start with a plain bar", line)
		}
	}
	if lines[len(lines)-1] != "    "+appArmorCommand {
		t.Errorf("command line = %q", lines[len(lines)-1])
	}
}

// Windows has no command that fixes it: the reason, and no command line.
func TestSandboxReportWithoutACommandEndsAtTheReason(t *testing.T) {
	report := sandboxReport(&sandboxAnswer{
		Reason:    "Windows doesn't support sandbox mode yet. Install WSL and connect the Linux inside it as another device.",
		CheckedAt: "t",
	}, plain)
	for _, line := range strings.Split(strings.TrimRight(report, "\n"), "\n")[1:] {
		if !strings.HasPrefix(line, "│ ") {
			t.Errorf("line %q is not part of the barred block", line)
		}
	}
	if !strings.Contains(report, "as another device.") {
		t.Errorf("report lost the reason:\n%s", report)
	}
}

func TestSandboxReportSaysNothingMoreWhenTheMachineCan(t *testing.T) {
	if report := sandboxReport(&sandboxAnswer{Isolates: true, CheckedAt: "t"}, plain); report != "" {
		t.Errorf("report = %q, want nothing", report)
	}
}

// The answer printed is the one the machine gives as the service just started
// connects, not the one it gave before.
func TestReportSandboxWaitsForTheAnswerAfterThisStart(t *testing.T) {
	var reads atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/device/sandbox" || r.Header.Get("Authorization") != "Bearer host-token" {
			t.Errorf("unexpected request %s %q", r.URL.Path, r.Header.Get("Authorization"))
		}
		if reads.Add(1) < 3 {
			_, _ = w.Write([]byte(`{"isolates": false, "reason": "old", "command": null, "checked_at": "before"}`))
			return
		}
		_, _ = w.Write([]byte(`{"isolates": false, "reason": "new", "command": "fix", "checked_at": "after"}`))
	}))
	t.Cleanup(server.Close)
	setSandboxTiming(t, time.Second, time.Millisecond)

	previous, ok := readSandbox(t.Context(), server.URL, "host-token")
	if !ok || previous == nil || previous.CheckedAt != "before" {
		t.Fatalf("readSandbox = %+v, %v", previous, ok)
	}
	var out bytes.Buffer
	reportSandbox(&out, server.URL, "host-token", previous, false)
	if !strings.Contains(out.String(), "│ new") || strings.Contains(out.String(), "old") {
		t.Errorf("report:\n%s", out.String())
	}
}

// A service that was already running is not restarted, so it does not connect
// again: what it answered on its connection is printed at once, not "no answer".
func TestReportSandboxOfAServiceStillConnectedPrintsItsAnswer(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		t.Error("the server was asked again")
	}))
	t.Cleanup(server.Close)
	setSandboxTiming(t, time.Hour, time.Hour)

	var out bytes.Buffer
	reportSandbox(&out, server.URL, "host-token", appArmor(), true)
	if !strings.Contains(out.String(), "    "+appArmorCommand) || strings.Contains(out.String(), "No answer yet") {
		t.Errorf("report:\n%s", out.String())
	}
}

func TestReportSandboxSaysSoWhenNoAnswerComes(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`null`))
	}))
	t.Cleanup(server.Close)
	setSandboxTiming(t, 20*time.Millisecond, time.Millisecond)

	var out bytes.Buffer
	reportSandbox(&out, server.URL, "host-token", nil, false)
	if !strings.Contains(out.String(), "No answer yet on whether sandbox mode works here.") {
		t.Errorf("report:\n%s", out.String())
	}
}

func setSandboxTiming(t *testing.T, wait, every time.Duration) {
	t.Helper()
	originalWait, originalEvery := sandboxWait, sandboxEvery
	sandboxWait, sandboxEvery = wait, every
	t.Cleanup(func() { sandboxWait, sandboxEvery = originalWait, originalEvery })
}
