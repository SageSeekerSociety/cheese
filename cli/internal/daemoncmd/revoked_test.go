package daemoncmd

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"

	"github.com/spf13/cobra"

	"github.com/SageSeekerSociety/cheese/cli/internal/auth"
	"github.com/SageSeekerSociety/cheese/cli/internal/config"
)

// runLinkRevoked runs `cheesehost link revoked <args>` for an enrollment
// whose server answers `GET /device/me` with status and body, with the service
// manager answering uninstall with uninstallErr, and returns the config path,
// what the removal asked of the service manager and the command's error.
func runLinkRevoked(t *testing.T, status int, body string, uninstallErr error, args ...string) (string, []string, error) {
	t.Helper()
	return runLinkRevokedAs(t, "running", status, body, uninstallErr, args...)
}

// runLinkRevokedAs is runLinkRevoked with the service manager saying status
// of the service (`not installed` for one already removed).
func runLinkRevokedAs(t *testing.T, serviceState string, status int, body string, uninstallErr error, args ...string) (string, []string, error) {
	t.Helper()
	originalStatus := serviceStatus
	serviceStatus = func(string) (string, error) { return serviceState, nil }
	t.Cleanup(func() { serviceStatus = originalStatus })
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", t.TempDir())
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/device/me" || r.Header.Get("Authorization") != "Bearer host-token" {
			t.Errorf("unexpected request %s %q", r.URL.Path, r.Header.Get("Authorization"))
		}
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(server.Close)
	path, err := config.ProfilePath("models")
	if err != nil {
		t.Fatal(err)
	}
	if err := config.Save(path, &config.Config{Base: server.URL, Token: "host-token", DeviceID: "host"}); err != nil {
		t.Fatal(err)
	}
	var asked []string
	original := controlService
	controlService = func(_, action string) error {
		asked = append(asked, action)
		if action == "uninstall" {
			return uninstallErr
		}
		return nil
	}
	t.Cleanup(func() { controlService = original })

	var link *cobra.Command
	for _, c := range Commands() {
		if c.Name() == "link" {
			link = c
		}
	}
	link.SetArgs(append([]string{"revoked", "--config", path}, args...))
	runErr := link.Execute()
	return path, asked, runErr
}

func savedToken(t *testing.T, path string) string {
	t.Helper()
	cfg, err := config.Load(path)
	if err != nil {
		t.Fatal(err)
	}
	return cfg.Token
}

func TestARevokedConnectorRemovesItsServiceAndForgetsItsCredential(t *testing.T) {
	path, asked, err := runLinkRevoked(t, http.StatusGone, auth.RevokedBody, nil, "--detached")
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(asked, []string{"uninstall", "stop"}) {
		t.Fatalf("service manager asked %v, want the autostart removed and the connector stopped", asked)
	}
	if got := savedToken(t, path); got != "" {
		t.Fatalf("credential kept after revocation: %q", got)
	}
}

func TestARemovalWhoseAutostartStayedKeepsTheCredentialToTryAgain(t *testing.T) {
	path, _, err := runLinkRevoked(t, http.StatusGone, auth.RevokedBody, errors.New("systemctl failed"), "--detached")
	if err == nil {
		t.Fatal("the removal reported success with its autostart entry still there")
	}
	if got := savedToken(t, path); got != "host-token" {
		t.Fatalf("credential = %q, want it kept for the next attempt", got)
	}
}

func TestAConnectorTheServerDidNotRevokeIsLeftAlone(t *testing.T) {
	for _, answer := range []struct {
		status int
		body   string
	}{
		{http.StatusUnauthorized, "unknown or missing device token"},
		{http.StatusBadGateway, ""},
		// A proxy's own 410 page is not the server's answer.
		{http.StatusGone, "<html>Gone</html>"},
	} {
		path, asked, err := runLinkRevoked(t, answer.status, answer.body, nil)
		if err == nil {
			t.Fatalf("HTTP %d %q: the command reported success", answer.status, answer.body)
		}
		if got := savedToken(t, path); got != "host-token" {
			t.Fatalf("HTTP %d: credential changed to %q", answer.status, got)
		}
		if len(asked) != 0 {
			t.Fatalf("HTTP %d: service manager asked %v", answer.status, asked)
		}
	}
}

func TestARemovalOfAnAlreadyRemovedServiceStillForgetsTheCredential(t *testing.T) {
	path, asked, err := runLinkRevokedAs(t, "not installed", http.StatusGone, auth.RevokedBody, errors.New("not installed"), "--detached")
	if err != nil {
		t.Fatal(err)
	}
	if slices.Contains(asked, "uninstall") {
		t.Fatalf("service manager asked %v: there was nothing to uninstall", asked)
	}
	if got := savedToken(t, path); got != "" {
		t.Fatalf("credential kept: %q", got)
	}
}

func TestARemovalLeavesACredentialTheServerDidNotRevoke(t *testing.T) {
	// The process that asked dialled with a revoked credential, but a new
	// subscription login saved another since: the server knows that one.
	path, asked, err := runLinkRevoked(t, http.StatusOK, `{"device_id":"host"}`, nil, "--detached")
	if err == nil {
		t.Fatal("the removal reported success over a credential still in use")
	}
	if got := savedToken(t, path); got != "host-token" {
		t.Fatalf("credential changed to %q", got)
	}
	if len(asked) != 0 {
		t.Fatalf("service manager asked %v", asked)
	}
}

func TestACredentialSavedWhileTheRemovalRunsIsKept(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", t.TempDir())
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusGone)
		_, _ = w.Write([]byte(auth.RevokedBody))
	}))
	t.Cleanup(server.Close)
	path, err := config.ProfilePath("models")
	if err != nil {
		t.Fatal(err)
	}
	if err := config.Save(path, &config.Config{Base: server.URL, Token: "host-token"}); err != nil {
		t.Fatal(err)
	}
	originalControl, originalStatus := controlService, serviceStatus
	serviceStatus = func(string) (string, error) { return "running", nil }
	controlService = func(cfgPath, action string) error {
		if action == "stop" {
			// A subscription login is added on this computer meanwhile.
			return config.Save(cfgPath, &config.Config{Base: server.URL, Token: "new-token"})
		}
		return nil
	}
	t.Cleanup(func() { controlService, serviceStatus = originalControl, originalStatus })

	if err := removeRevoked(path); err != nil {
		t.Fatal(err)
	}
	if got := savedToken(t, path); got != "new-token" {
		t.Fatalf("credential = %q, want the one saved meanwhile", got)
	}
}
