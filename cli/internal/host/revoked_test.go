package host

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/link"
)

// connectorRefusedBy runs a connector whose every dial the server refuses
// with 403 and whose `GET /device/me` it answers with status, and reports the
// enrollments the connector asked to remove within wait.
func connectorRefusedBy(t *testing.T, status int, wait time.Duration) []string {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/agent":
			http.Error(w, "unknown or missing device token", http.StatusForbidden)
		case "/device/me":
			w.WriteHeader(status)
		default:
			t.Errorf("unexpected request %s", r.URL.Path)
		}
	}))
	t.Cleanup(server.Close)
	removed := make(chan string, 8)
	original := removeRevoked
	removeRevoked = func(cfgPath string) error {
		removed <- cfgPath
		return nil
	}
	t.Cleanup(func() { removeRevoked = original })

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
	deadline := time.After(wait)
	for {
		select {
		case path := <-removed:
			asked = append(asked, path)
		case <-deadline:
			return asked
		}
	}
}

func TestARevokedCredentialRemovesTheConnectorOnce(t *testing.T) {
	// Three dials at the link's backoff (1 s, 2 s): the removal is asked for
	// after the first and not again.
	asked := connectorRefusedBy(t, http.StatusGone, 3500*time.Millisecond)
	if len(asked) != 1 || asked[0] != "/profiles/models/config.json" {
		t.Fatalf("removals asked = %v, want exactly one for this enrollment", asked)
	}
}

func TestARefusalThatIsNotARevocationKeepsTheConnectorDialling(t *testing.T) {
	for _, status := range []int{http.StatusUnauthorized, http.StatusServiceUnavailable} {
		if asked := connectorRefusedBy(t, status, 1500*time.Millisecond); len(asked) != 0 {
			t.Fatalf("HTTP %d from /device/me: removals asked = %v", status, asked)
		}
	}
}
