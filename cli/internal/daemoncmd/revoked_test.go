package daemoncmd

import (
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"

	"github.com/spf13/cobra"

	"github.com/SageSeekerSociety/cheese/cli/internal/config"
)

// runLinkRevoked runs `cheesehost link revoked <args>` for an enrollment
// whose server answers `GET /device/me` with status, and returns what the
// removal asked of the service manager and the error the command returned.
func runLinkRevoked(t *testing.T, status int, args ...string) (string, []string, error) {
	t.Helper()
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", t.TempDir())
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/device/me" || r.Header.Get("Authorization") != "Bearer host-token" {
			t.Errorf("unexpected request %s %q", r.URL.Path, r.Header.Get("Authorization"))
		}
		w.WriteHeader(status)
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

func TestARevokedConnectorForgetsItsCredentialAndRemovesItsService(t *testing.T) {
	path, asked, err := runLinkRevoked(t, http.StatusGone, "--detached")
	if err != nil {
		t.Fatal(err)
	}
	cfg, err := config.Load(path)
	if err != nil {
		t.Fatal(err)
	}
	if cfg.Token != "" || cfg.DeviceID != "" {
		t.Fatalf("credential kept after revocation: %+v", cfg)
	}
	if !slices.Equal(asked, []string{"uninstall", "stop"}) {
		t.Fatalf("service manager asked %v, want the autostart removed and the connector stopped", asked)
	}
}

func TestAConnectorTheServerMerelyDoesNotKnowIsLeftAlone(t *testing.T) {
	for _, status := range []int{http.StatusUnauthorized, http.StatusBadGateway} {
		path, asked, err := runLinkRevoked(t, status)
		if err == nil {
			t.Fatalf("HTTP %d: the command reported success", status)
		}
		cfg, loadErr := config.Load(path)
		if loadErr != nil || cfg.Token != "host-token" {
			t.Fatalf("HTTP %d: credential changed: %+v %v", status, cfg, loadErr)
		}
		if len(asked) != 0 {
			t.Fatalf("HTTP %d: service manager asked %v", status, asked)
		}
	}
}
