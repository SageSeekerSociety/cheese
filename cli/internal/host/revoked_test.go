package host

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/auth"
	"github.com/SageSeekerSociety/cheese/cli/internal/config"
	"github.com/SageSeekerSociety/cheese/cli/internal/link"
)

// connectorRefusedBy runs a connector whose every dial the server refuses
// with 403 and whose `GET /device/me` it answers with status and body; each
// removal the connector asks for answers with the next of removalErrs (nil
// once they run out). It reports the enrollments the connector asked to
// remove within wait, and whether it exited (or, with a new credential saved,
// restarted itself).
func connectorRefusedBy(t *testing.T, status int, body string, wait time.Duration, removalErrs ...error) ([]string, bool) {
	t.Helper()
	return connectorWithConfigRefusedBy(t, "host-token", status, body, wait, removalErrs...)
}

// connectorWithConfigRefusedBy is connectorRefusedBy for an enrollment whose
// config on disk holds saved (the connector dials with "host-token").
func connectorWithConfigRefusedBy(t *testing.T, saved string, status int, body string, wait time.Duration, removalErrs ...error) ([]string, bool) {
	t.Helper()
	cfgPath := filepath.Join(t.TempDir(), "config.json")
	if err := config.Save(cfgPath, &config.Config{Base: "http://unused", Token: saved}); err != nil {
		t.Fatal(err)
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/agent":
			http.Error(w, "unknown or missing device token", http.StatusForbidden)
		case "/device/me":
			w.WriteHeader(status)
			_, _ = w.Write([]byte(body))
		default:
			t.Errorf("unexpected request %s", r.URL.Path)
		}
	}))
	t.Cleanup(server.Close)
	removed := make(chan string, 8)
	exited := make(chan struct{}, 8)
	restarted := make(chan struct{}, 8)
	originalRemove, originalExit, originalRetry, originalRestart := removeRevoked, exitProcess, removalRetryAfter, restartFresh
	removeRevoked = func(cfgPath string) error {
		removed <- cfgPath
		if len(removalErrs) == 0 {
			return nil
		}
		err := removalErrs[0]
		removalErrs = removalErrs[1:]
		return err
	}
	exitProcess = func(int) { exited <- struct{}{} }
	restartFresh = func(*Host) error { restarted <- struct{}{}; return nil }
	removalRetryAfter = 0
	t.Cleanup(func() {
		removeRevoked, exitProcess, removalRetryAfter, restartFresh = originalRemove, originalExit, originalRetry, originalRestart
	})

	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	h := &Host{
		conn:    link.New("ws"+strings.TrimPrefix(server.URL, "http")+"/agent", "host-token", "", ""),
		ctx:     ctx,
		cfgPath: cfgPath,
		base:    server.URL,
		token:   "host-token",
	}
	h.conn.OnRefused = h.onRefused
	go func() { _ = h.conn.Run(ctx, h.onMsg) }()

	var asked []string
	didExit := false
	deadline := time.After(wait)
	for {
		select {
		case path := <-removed:
			asked = append(asked, path)
		case <-exited:
			didExit = true
		case <-restarted:
			didExit = true
		case <-deadline:
			return asked, didExit
		}
	}
}

func TestARevokedCredentialRemovesTheConnectorOnce(t *testing.T) {
	// Three dials at the link's backoff (1 s, 2 s): the removal is asked for
	// after the first and not again, and the connector then exits.
	asked, exited := connectorRefusedBy(t, http.StatusGone, auth.RevokedBody, 3500*time.Millisecond)
	if len(asked) != 1 || !strings.HasSuffix(asked[0], "config.json") {
		t.Fatalf("removals asked = %v, want exactly one for this enrollment", asked)
	}
	if !exited {
		t.Fatal("the connector kept running after its removal")
	}
}

func TestARemovalThatFailedIsAskedForAgainOnTheNextRefusal(t *testing.T) {
	asked, exited := connectorRefusedBy(t, http.StatusGone, auth.RevokedBody, 3500*time.Millisecond,
		errors.New("systemctl failed"))
	if len(asked) < 2 {
		t.Fatalf("removals asked = %v, want another after the first failed", asked)
	}
	if !exited {
		t.Fatal("the connector kept running after the second removal succeeded")
	}
}

func TestARefusalThatIsNotARevocationKeepsTheConnectorDialling(t *testing.T) {
	for _, answer := range []struct {
		status int
		body   string
	}{
		{http.StatusUnauthorized, "unknown or missing device token"},
		{http.StatusServiceUnavailable, ""},
		// A proxy's own 410 page is not the server's answer.
		{http.StatusGone, "<html>Gone</html>"},
	} {
		asked, exited := connectorRefusedBy(t, answer.status, answer.body, 1500*time.Millisecond)
		if len(asked) != 0 || exited {
			t.Fatalf("HTTP %d %q: removals asked = %v, exited = %v", answer.status, answer.body, asked, exited)
		}
	}
}

func TestARevokedConnectorWithANewCredentialSavedRestartsInsteadOfRemovingIt(t *testing.T) {
	// A subscription was added on this computer again: the config holds a new
	// credential, and the stale process only restarts itself with that one.
	asked, exited := connectorWithConfigRefusedBy(t, "new-token", http.StatusGone, auth.RevokedBody, 1500*time.Millisecond)
	if len(asked) != 0 {
		t.Fatalf("removals asked = %v, want none: the saved credential is a new one", asked)
	}
	if !exited {
		t.Fatal("the stale connector kept running on its revoked credential")
	}
}
