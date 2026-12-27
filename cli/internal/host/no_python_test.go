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
// anyway, fresh or as an adopt of a screen that is gone, is answered with the
// connector's reason, and the launch's program never runs.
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

// A screen still running when the connector restarts stays reachable after a
// restart that could not place the platform's Python: keeping a terminal that
// is already running starts nothing of the platform's. The connector takes it
// back, both when it lists its screens for the server and when the server
// asserts it again, and a viewer subscribed to it is attached to it.
func TestARunningScreenIsKeptByAConnectorWithoutItsPython(t *testing.T) {
	m := isolatedManager(t)
	newHost := func() *Host {
		return &Host{tm: tmuxScreens{m}, base: "https://backend.test", conn: link.New("", "", "", ""),
			ctx: context.Background(), sessions: map[string]*sess{}}
	}
	t.Setenv(runtimepath.Python, "/placed/python3")
	first := newHost()
	const sid = "still-running"
	first.createSession(link.Msg{T: "session.create", Sid: sid, Command: []string{"sh", "-c", "sleep 60"}})
	if first.session(sid) == nil {
		t.Fatal("screen creation failed")
	}
	first.releaseAll()

	os.Unsetenv(runtimepath.Python)
	t.Setenv(runtimepath.NoPython, "the connector could not place its Python on this machine (missing sqlite3)")

	listed := newHost()
	screens, err := listed.restoreSessions()
	if err != nil || len(screens) != 1 || screens[0].Sid != sid {
		t.Fatalf("restore: %v, %v", screens, err)
	}
	listed.subscribeScreen(sid, 80, 24)
	if s := listed.session(sid); s == nil || s.client == nil {
		t.Fatal("a listed running screen is not reachable after the restart")
	}
	listed.releaseAll()

	asserted := newHost()
	asserted.createSession(link.Msg{T: "session.create", Sid: sid, Adopt: true, Command: []string{"false"}})
	if asserted.session(sid) == nil {
		t.Fatal("the server's assertion of a running screen was refused")
	}
	if !m.HasSession(sid) {
		t.Fatal("the running screen was ended")
	}
	asserted.releaseAll()
}
