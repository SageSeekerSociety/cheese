//go:build !windows

package host

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/link"
	"github.com/SageSeekerSociety/cheese/cli/internal/runtimepath"
	"github.com/gorilla/websocket"
)

// A connector that could not place the platform's Python says why in its
// `hello`, and starts no screen whoever asks: a server that sends a launch
// anyway, fresh or as an adopt, is answered with the connector's reason, and
// the launch's program never runs.
func TestAConnectorWithoutItsPythonStartsNoScreen(t *testing.T) {
	m := isolatedManager(t)
	const why = "the connector could not place its Python on this machine (missing sqlite3)"
	t.Setenv(runtimepath.Python, "")
	os.Unsetenv(runtimepath.Python)
	t.Setenv(runtimepath.NoPython, why)

	frames := make(chan map[string]any, 16)
	down := make(chan link.Msg)
	up := websocket.Upgrader{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ws, err := up.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		go func() {
			for m := range down {
				_ = ws.WriteJSON(m)
			}
		}()
		for {
			var frame map[string]any
			if err := ws.ReadJSON(&frame); err != nil {
				return
			}
			frames <- frame
		}
	}))
	t.Cleanup(srv.Close)
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	h := &Host{
		tm:       tmuxScreens{m},
		base:     "https://backend.test",
		conn:     link.New("ws"+strings.TrimPrefix(srv.URL, "http"), "", "", ""),
		ctx:      ctx,
		sessions: map[string]*sess{},
		execs:    map[string]context.CancelFunc{},
	}
	go func() { _ = h.conn.Run(ctx, h.onMsg) }()

	next := func(want func(map[string]any) bool) map[string]any {
		t.Helper()
		deadline := time.After(10 * time.Second)
		for {
			select {
			case frame := <-frames:
				if want(frame) {
					return frame
				}
			case <-deadline:
				t.Fatal("the connector never said it")
			}
		}
	}
	hello := next(func(f map[string]any) bool { return f["t"] == "hello" })
	if hello["no_python"] != why {
		t.Fatalf("hello does not say why no Python was placed: %v", hello)
	}

	ran := filepath.Join(t.TempDir(), "ran")
	for _, adopt := range []bool{false, true} {
		sid := "fresh"
		if adopt {
			sid = "adopted"
		}
		down <- link.Msg{T: "session.create", Sid: sid, Adopt: adopt,
			Command: []string{"sh", "-c", "touch " + ran + "; sleep 60"}}
		answer := next(func(f map[string]any) bool {
			return f["sid"] == sid && (f["t"] == "session.error" || f["t"] == "session.ready")
		})
		if answer["t"] != "session.error" || !strings.Contains(answer["error"].(string), why) {
			t.Fatalf("the launch was not refused with the connector's reason: %v", answer)
		}
		if m.HasSession(sid) || h.session(sid) != nil {
			t.Fatalf("a screen was started for %s", sid)
		}
	}
	time.Sleep(200 * time.Millisecond)
	if _, err := os.Stat(ran); err == nil {
		t.Fatal("the launch's program ran")
	}
}
