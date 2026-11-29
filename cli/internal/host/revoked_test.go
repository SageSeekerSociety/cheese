package host

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/auth"
	"github.com/SageSeekerSociety/cheese/cli/internal/link"
)

// connectorRefusedBy runs a connector whose every dial the server refuses
// with 403 and whose `GET /device/me` it answers with status and body; each
// removal the connector asks for answers with the next of removalErrs (nil
// once they run out). It reports the enrollments the connector asked to
// remove within wait, and whether it exited.
func connectorRefusedBy(t *testing.T, status int, body string, wait time.Duration, removalErrs ...error) ([]string, bool) {
	t.Helper()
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
	originalRemove, originalExit := removeRevoked, exitRevoked
	removeRevoked = func(cfgPath string) error {
		removed <- cfgPath
		if len(removalErrs) == 0 {
			return nil
		}
		err := removalErrs[0]
		removalErrs = removalErrs[1:]
		return err
	}
	exitRevoked = func() { exited <- struct{}{} }
	t.Cleanup(func() { removeRevoked, exitRevoked = originalRemove, originalExit })

	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	h := &Host{
		conn:    link.New("ws"+strings.TrimPrefix(server.URL, "http")+"/agent", "host-token", "", ""),
		ctx:     ctx,
		cfgPath: "/profiles/models/config.json",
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
		case <-deadline:
			return asked, didExit
		}
	}
}

func TestARevokedCredentialRemovesTheConnectorOnce(t *testing.T) {
	// Three dials at the link's backoff (1 s, 2 s): the removal is asked for
	// after the first and not again, and the connector then exits.
	asked, exited := connectorRefusedBy(t, http.StatusGone, auth.RevokedBody, 3500*time.Millisecond)
	if len(asked) != 1 || asked[0] != "/profiles/models/config.json" {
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
