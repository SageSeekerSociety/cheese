package daemoncmd

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"sync/atomic"
	"testing"

	"github.com/SageSeekerSociety/cheese/cli/internal/config"
	"github.com/spf13/cobra"
)

// subscriptionServer is a server on which the token "subscription" names a
// computer connected only for subscription logins (enrolled is what its
// `/device/me` adds about being an execution machine). A flow started with
// that token is approved on the same connection; any other start is a new
// machine.
func subscriptionServer(t *testing.T, enrolled string, carried *atomic.Value, starts *atomic.Int32) *httptest.Server {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		bearer := r.Header.Get("Authorization")
		switch r.URL.Path {
		case "/device/me":
			if bearer != "Bearer subscription" {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			fmt.Fprintf(w, `{"device_id":"computer","name":"laptop"%s}`, enrolled)
		case "/auth/device/start":
			starts.Add(1)
			carried.Store(bearer)
			fmt.Fprint(w, `{"device_code":"one","approve_url":"https://example.test/approve","interval":1}`)
		case "/auth/device/poll":
			if bearer == "Bearer subscription" {
				fmt.Fprint(w, `{"status":"approved","token_kept":true,"device_id":"computer"}`)
				return
			}
			fmt.Fprint(w, `{"status":"approved","token":"new-token","device_id":"new-machine"}`)
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	t.Cleanup(server.Close)
	return server
}

func isolatedProfiles(t *testing.T) {
	t.Setenv("CHEESE_PROFILE_ROOT", "")
	t.Setenv("HOME", t.TempDir())
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
}

// `auth login` on a computer that so far only stores subscription logins
// enrolls it on its own connection: still one profile, holding the same
// token and the same machine id.
func TestLoggingInASubscriptionComputerKeepsItsProfileAndToken(t *testing.T) {
	isolatedProfiles(t)
	var carried atomic.Value
	var starts atomic.Int32
	server := subscriptionServer(t, `,"enrolled":false`, &carried, &starts)
	if err := config.Save(config.DefaultPath(), &config.Config{Base: server.URL, Token: "subscription", DeviceID: "computer"}); err != nil {
		t.Fatal(err)
	}

	root := &cobra.Command{Use: "cheese", SilenceUsage: true, SilenceErrors: true}
	root.AddCommand(Commands()...)
	root.SetArgs([]string{"auth", "login"})
	if err := root.Execute(); err != nil {
		t.Fatal(err)
	}

	if got := carried.Load(); got != "Bearer subscription" {
		t.Fatalf("the device flow did not carry the computer's token: %v", got)
	}
	cfg, err := config.Load(config.DefaultPath())
	if err != nil || cfg.Token != "subscription" || cfg.DeviceID != "computer" {
		t.Fatalf("the computer's profile changed: %+v, %v", cfg, err)
	}
	if others, _ := filepath.Glob(filepath.Join(config.Dir(), "profiles", "*", "config.json")); len(others) != 0 {
		t.Fatalf("a second profile was made for the same computer: %v", others)
	}
}

// Connecting a computer that so far only stores subscription logins runs the
// approval instead of taking its token as an enrollment; one already an
// execution machine, or on a server that does not say, is not asked again.
func TestConnectingAsksForApprovalOnlyForASubscriptionComputer(t *testing.T) {
	for _, c := range []struct {
		name, enrolled string
		approves       bool
	}{
		{"subscriptions only", `,"enrolled":false`, true},
		{"execution machine", `,"enrolled":true`, false},
		{"server that does not say", ``, false},
	} {
		t.Run(c.name, func(t *testing.T) {
			isolatedProfiles(t)
			var carried atomic.Value
			var starts atomic.Int32
			server := subscriptionServer(t, c.enrolled, &carried, &starts)
			path := config.DefaultPath()
			if err := config.Save(path, &config.Config{Base: server.URL, Token: "subscription", DeviceID: "computer"}); err != nil {
				t.Fatal(err)
			}

			cfg, err := doLogin(path, "")
			if err != nil {
				t.Fatal(err)
			}

			if approved := starts.Load() == 1; approved != c.approves {
				t.Fatalf("approval started: %v, want %v", approved, c.approves)
			}
			if cfg.Token != "subscription" || cfg.DeviceID != "computer" {
				t.Fatalf("the computer's credential changed: %+v", cfg)
			}
		})
	}
}
