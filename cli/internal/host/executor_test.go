package host

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/link"
)

func executorListener(t *testing.T) (string, net.Listener) {
	t.Helper()
	state, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	digest := sha256.Sum256([]byte(state))
	path := fmt.Sprintf("/tmp/cheese-execution-%d-%x.sock", os.Getuid(), digest[:12])
	listener, err := net.Listen("unix", path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { listener.Close() })
	return state, listener
}

func TestExecutorRepeatedCallsAndLargeUnicodeResult(t *testing.T) {
	state, listener := executorListener(t)
	want := "{\"result\":\"" + strings.Repeat("中文", 400000) + "\"}\n"
	go func() {
		for i := 0; i < 2; i++ {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			_, _ = bufio.NewReader(conn).ReadString('\n')
			_, _ = conn.Write([]byte(want))
			conn.Close()
		}
	}()
	// A working executor needs no shell or Python executable for these calls.
	t.Setenv("PATH", t.TempDir())
	for i := 0; i < 2; i++ {
		var got bytes.Buffer
		err := executorExchange(context.Background(), state, `{"method":"ping"}`, func(chunk []byte) error {
			if len(chunk) > 64*1024 {
				t.Errorf("oversized frame: %d", len(chunk))
			}
			_, err := got.Write(chunk)
			return err
		})
		if err != nil {
			t.Fatal(err)
		}
		if got.String() != want {
			t.Fatal("response corrupted or truncated")
		}
	}
}

func TestExecutorDisconnectDoesNotRetry(t *testing.T) {
	state, listener := executorListener(t)
	go func() {
		conn, _ := listener.Accept()
		if conn != nil {
			conn.Close()
		}
	}()
	err := executorExchange(context.Background(), state, `{"method":"invoke"}`, func([]byte) error { return nil })
	if err == nil {
		t.Fatal("lost response must report failure")
	}
}

func TestExecutorRecordedHomePath(t *testing.T) {
	state, listener := executorListener(t)
	t.Setenv("HOME", filepath.Dir(state))
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		_, _ = bufio.NewReader(conn).ReadString('\n')
		_, _ = conn.Write([]byte("{\"result\":{\"ok\":true}}\n"))
	}()
	var got bytes.Buffer
	err := executorExchange(context.Background(), "$HOME/"+filepath.Base(state), `{"method":"ping"}`, func(data []byte) error {
		_, err := got.Write(data)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	if got.String() != "{\"result\":{\"ok\":true}}\n" {
		t.Fatal(got.String())
	}
}

func TestExecutorCancellationClosesWaitingSocket(t *testing.T) {
	state, listener := executorListener(t)
	closed := make(chan struct{})
	go func() {
		conn, _ := listener.Accept()
		if conn == nil {
			return
		}
		defer conn.Close()
		reader := bufio.NewReader(conn)
		_, _ = reader.ReadString('\n')
		_, _ = reader.ReadByte()
		close(closed)
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	if executorExchange(ctx, state, `{"method":"ping"}`, func([]byte) error { return nil }) == nil {
		t.Fatal("expected cancellation")
	}
	select {
	case <-closed:
	case <-time.After(time.Second):
		t.Fatal("socket remained open")
	}
}

// The dispatch itself. `host.go`'s `case "execution.call"` is a hand-typed
// string that nothing else in this package drives, so misspelling it leaves
// every test on both sides of the seam green while the connector silently drops
// every call the backend makes and each one hangs to its timeout. The frame fed
// in here is therefore the committed fixture's, byte for byte, with only the
// state directory swapped for one that exists on this machine.
func TestTheFixturesExecutionCallReachesTheExecutor(t *testing.T) {
	state, listener := executorListener(t)
	m := executionCallFixture(t)
	m.Path = state

	got := make(chan string, 1)
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		line, _ := bufio.NewReader(conn).ReadString('\n')
		got <- line
	}()

	h := &Host{
		ctx:   context.Background(),
		conn:  link.New("", "", "", ""),
		execs: map[string]context.CancelFunc{},
	}
	h.onMsg(m)

	select {
	case line := <-got:
		// Verbatim, because the runner on the other end parses these bytes.
		if want := m.Stdin + "\n"; line != want {
			t.Fatalf("executor read %q, want the call's stdin %q", line, want)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the executor was never dialed — execution.call was not dispatched")
	}
}

// The one frame, read from the file both languages are held to. The Go contract
// test over in cli/internal/link reads the whole directory; here only this frame
// matters, and reading it straight keeps host from depending on that test file.
func executionCallFixture(t *testing.T) link.Msg {
	t.Helper()
	const path = "../../../backend/tests/fixtures/wire/execution-call.json"
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read %s: %v", path, err)
	}
	var fixture struct {
		Frame json.RawMessage `json:"frame"`
	}
	if err := json.Unmarshal(data, &fixture); err != nil {
		t.Fatalf("parse %s: %v", path, err)
	}
	var m link.Msg
	if err := json.Unmarshal(fixture.Frame, &m); err != nil {
		t.Fatalf("%s is not a link.Msg: %v", path, err)
	}
	return m
}

// runOverTheLink sends one execution.run to a connector and gathers its
// answer: the bytes of every execution.data frame, the frames' largest size,
// and the execution.result's error.
func runOverTheLink(t *testing.T, id string, command []string, input string) (string, int, string) {
	t.Helper()
	server := hostOnAFakeServer(t, nil)
	server.send(t, link.Msg{T: "execution.run", ID: id, Command: command, Stdin: input, Timeout: 30})
	var got bytes.Buffer
	largest := 0
	deadline := time.After(20 * time.Second)
	for {
		select {
		case message := <-server.in:
			if message.ID != id {
				continue
			}
			switch message.T {
			case "execution.data":
				chunk, err := base64.StdEncoding.DecodeString(message.Data)
				if err != nil {
					t.Fatal(err)
				}
				if len(chunk) > largest {
					largest = len(chunk)
				}
				got.Write(chunk)
			case "execution.result":
				return got.String(), largest, message.Error
			}
		case <-deadline:
			t.Fatalf("no execution.result for %q", id)
		}
	}
}

// A program the server runs (execution.run) answers with everything it
// printed, however large: a private chat's executor read through `docker
// exec` hands back a file of several MiB, which the one-shot exec's 1 MiB cap
// would clip.
func TestProgramAnswerArrivesWholeAndInBoundedFrames(t *testing.T) {
	// Echo the request back, then three MiB more.
	script := `cat; head -c 3145728 /dev/zero | tr '\0' x`
	got, largest, failure := runOverTheLink(t, "whole", []string{"sh", "-c", script}, `{"method":"ping"}`)
	if failure != "" {
		t.Fatal(failure)
	}
	if largest > programChunk {
		t.Errorf("oversized frame: %d", largest)
	}
	want := `{"method":"ping"}` + strings.Repeat("x", 3<<20)
	if got != want {
		t.Fatalf("answer corrupted or truncated: %d bytes, want %d", len(got), len(want))
	}
}

// A program that fails says why, by its exit status and the end of its
// stderr, however much it printed first.
func TestProgramFailureCarriesItsStatusAndTheEndOfItsStderr(t *testing.T) {
	script := `echo partial; head -c 10000 /dev/zero | tr '\0' e >&2; echo "the reason" >&2; exit 75`
	_, _, failure := runOverTheLink(t, "failing", []string{"sh", "-c", script}, "")
	if !strings.HasPrefix(failure, "exit status 75: ") {
		t.Fatalf("the exit status is lost: %q", failure)
	}
	if !strings.HasSuffix(failure, "the reason") {
		t.Fatalf("the reason is lost: %q", failure)
	}
	if len(failure) > programStderrTail+64 {
		t.Fatalf("stderr is not bounded: %d bytes", len(failure))
	}
}

// A cancelled program ends with everything it started: a call the server gave
// up on (`exec.cancel`) leaves no process of it behind on the machine.
func TestACancelledProgramLeavesNothingRunning(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "survived")
	server := hostOnAFakeServer(t, nil)
	// A shell around a child, as `sh -c '… docker exec …'` is.
	server.send(t, link.Msg{
		T:       "execution.run",
		ID:      "cancelled",
		Command: []string{"sh", "-c", `sh -c 'sleep 2; touch "$1"' sh "$1"; true`, "sh", marker},
		Timeout: 30,
	})
	time.Sleep(300 * time.Millisecond)
	server.send(t, link.Msg{T: "exec.cancel", ID: "cancelled"})
	deadline := time.After(10 * time.Second)
	for done := false; !done; {
		select {
		case message := <-server.in:
			done = message.T == "execution.result" && message.ID == "cancelled"
		case <-deadline:
			t.Fatal("no execution.result after the cancel")
		}
	}
	time.Sleep(3 * time.Second)
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("a process the cancelled program started ran on after the cancel")
	}
}
