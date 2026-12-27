package link

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// The Go half of the executor wire contract. backend/tests/fixtures/wire/*.json
// holds one committed frame per file and the backend reads the same files from
// backend/tests/contract/test_wire_frames.py — the two sides never import each
// other, so a fixture both of them are held to is the only thing that keeps
// link.Msg and the backend's device_link.py from drifting apart in silence.
//
// Each frame is asked the two questions that matter at a seam: does Msg read
// the bytes the backend writes, and does the code that writes this frame in
// production put out the bytes the backend expects to read. The second one is
// why the answer frames are built by link.ExecutionData / link.ExecutionResult,
// the constructors cli/internal/host/executor.go itself calls, rather than by
// Msg literals typed out again here. Nothing starts a process or opens a socket.

const fixtureDir = "../../../backend/tests/fixtures/wire"

type fixture struct {
	name    string
	Type    string         `json:"type"`
	Origin  string         `json:"origin"`
	Why     string         `json:"why"`
	Frame   map[string]any `json:"frame"`
	Meaning map[string]any `json:"meaning"`
}

func loadFixtures(t *testing.T) []fixture {
	t.Helper()
	paths, err := filepath.Glob(filepath.Join(fixtureDir, "*.json"))
	if err != nil {
		t.Fatalf("glob %s: %v", fixtureDir, err)
	}
	if len(paths) == 0 {
		t.Fatalf("no wire fixtures under %s — the contract has nothing to hold", fixtureDir)
	}
	out := make([]fixture, 0, len(paths))
	for _, path := range paths {
		data, err := os.ReadFile(path)
		if err != nil {
			t.Fatalf("read %s: %v", path, err)
		}
		var f fixture
		if err := json.Unmarshal(data, &f); err != nil {
			t.Fatalf("parse %s: %v", path, err)
		}
		f.name = filepath.Base(path)
		out = append(out, f)
	}
	return out
}

// A frame read into Msg and written back out must come out the same object.
// This is what a renamed or dropped json tag breaks: the field falls out on the
// way in and is missing on the way out.
func TestFixtureFramesSurviveMsg(t *testing.T) {
	for _, f := range loadFixtures(t) {
		t.Run(f.name, func(t *testing.T) {
			var m Msg
			decodeFrame(t, f.Frame, &m)
			if m.T != f.Type {
				t.Fatalf("type: got %q, fixture says %q", m.T, f.Type)
			}
			assertSameFrame(t, m, f.Frame)
		})
	}
}

// The call the backend writes, read the way host.go and executor.go read it.
func TestExecutionCallIsReadAsAMethodOnOneStateDir(t *testing.T) {
	f := only(t, "execution.call")
	var m Msg
	decodeFrame(t, f.Frame, &m)

	if want := f.Meaning["call_id"].(string); m.ID != want {
		t.Errorf("id: got %q, want %q", m.ID, want)
	}
	if want := f.Meaning["state"].(string); m.Path != want {
		t.Errorf("path: got %q, want %q", m.Path, want)
	}
	if want := int(f.Meaning["timeout_seconds"].(float64)); m.Timeout != want {
		t.Errorf("timeout: got %d, want %d", m.Timeout, want)
	}

	// Stdin goes into the executor socket verbatim (executor.go), so what the
	// runner reads is part of this contract.
	var request struct {
		Method string         `json:"method"`
		Params map[string]any `json:"params"`
	}
	if err := json.Unmarshal([]byte(m.Stdin), &request); err != nil {
		t.Fatalf("stdin is not the runner's request: %v", err)
	}
	if want := f.Meaning["method"].(string); request.Method != want {
		t.Errorf("method: got %q, want %q", request.Method, want)
	}
	if want := f.Meaning["params"].(map[string]any); !reflect.DeepEqual(request.Params, want) {
		t.Errorf("params: got %v, want %v", request.Params, want)
	}
}

// The answers the connector writes, through the very constructors
// cli/internal/host/executor.go calls. Rebuilding the Msg literals here instead
// would check this file against the fixture and leave executor.go unwatched: a
// renamed frame type, a dropped ID or a stray extra field there would keep
// every test on both sides green, while the backend's lookup of the call this
// answers missed and the call hung to its timeout.
func TestConnectorWritesTheAnswerFramesInTheFixtures(t *testing.T) {
	for _, f := range loadFixtures(t) {
		if f.Origin != "device" {
			continue
		}
		t.Run(f.name, func(t *testing.T) {
			var built Msg
			switch f.Type {
			case "execution.data":
				id := f.Meaning["call_id"].(string)
				built = ExecutionData(id, []byte(f.Meaning["payload"].(string)))
			case "execution.result":
				id := f.Meaning["call_id"].(string)
				var failure error
				if reason := f.Meaning["error"].(string); reason != "" {
					failure = errors.New(reason)
				}
				built = ExecutionResult(id, failure)
			case "heartbeat":
				built = Heartbeat()
			case "hello":
				noPython, _ := f.Meaning["no_python"].(string)
				built = Hello(f.Meaning["build"].(string), f.Meaning["target"].(string), noPython)
			case "exec.output":
				built = ExecOutput(f.Meaning["exec_id"].(string), f.Meaning["line"].(string))
			case "machine.open":
				built = MachineOpen(f.Meaning["stream_id"].(string), f.Meaning["state"].(string))
			case "machine.data":
				built = MachineData(f.Meaning["stream_id"].(string), []byte(f.Meaning["payload"].(string)))
			case "machine.end":
				built = MachineEnd(f.Meaning["stream_id"].(string))
			case "machine.close":
				var failure error
				if reason := f.Meaning["error"].(string); reason != "" {
					failure = errors.New(reason)
				}
				built = MachineClose(f.Meaning["stream_id"].(string), failure)
			case "stream.data":
				built = StreamData(f.Meaning["stream_id"].(string), []byte(f.Meaning["payload"].(string)))
			case "stream.close":
				var failure error
				if reason := f.Meaning["error"].(string); reason != "" {
					failure = errors.New(reason)
				}
				built = StreamClose(f.Meaning["stream_id"].(string), failure)
			default:
				t.Fatalf("no builder for %s", f.Type)
			}
			assertSameFrame(t, built, f.Frame)
		})
	}
}

// An empty error is not an error: omitempty drops the key, and the backend
// tells "the machine failed" from "the call finished" by whether it is there.
func TestACleanResultCarriesNoErrorKey(t *testing.T) {
	data, err := json.Marshal(ExecutionResult("execution-1", nil))
	if err != nil {
		t.Fatalf("marshal: %v", err)
	}
	var out map[string]any
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if _, present := out["error"]; present {
		t.Errorf("clean result carries an error key: %s", data)
	}
}

// The frames the server writes on a stream it opens, read the way host.go
// and stream.go read them.
func TestTheServersStreamFramesAreReadAsItMeantThem(t *testing.T) {
	for _, f := range loadFixtures(t) {
		if f.Origin != "server" || !strings.HasPrefix(f.Type, "stream.") {
			continue
		}
		t.Run(f.name, func(t *testing.T) {
			var m Msg
			decodeFrame(t, f.Frame, &m)
			if m.ID != f.Meaning["stream_id"].(string) {
				t.Errorf("id: got %q", m.ID)
			}
			if want, ok := f.Meaning["state"].(string); ok && m.Path != want {
				t.Errorf("path: got %q, want %q", m.Path, want)
			}
			if want, ok := f.Meaning["header"].(string); ok && m.Header != want {
				t.Errorf("header: got %q, want %q", m.Header, want)
			}
			if want, ok := f.Meaning["bytes"].(float64); ok && m.Bytes != int64(want) {
				t.Errorf("bytes: got %d, want %v", m.Bytes, want)
			}
			if want, ok := f.Meaning["payload"].(string); ok {
				got, err := base64.StdEncoding.DecodeString(m.Data)
				if err != nil || string(got) != want {
					t.Errorf("payload: got %q (%v), want %q", got, err, want)
				}
			}
		})
	}
}

func assertSameFrame(t *testing.T, m Msg, want map[string]any) {
	t.Helper()
	data, err := json.Marshal(m)
	if err != nil {
		t.Fatalf("marshal Msg: %v", err)
	}
	var got map[string]any
	if err := json.Unmarshal(data, &got); err != nil {
		t.Fatalf("unmarshal what Msg wrote: %v", err)
	}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("frame drifted\n Msg wrote: %v\n  fixture: %v", got, want)
	}
}

func decodeFrame(t *testing.T, frame map[string]any, m *Msg) {
	t.Helper()
	raw, err := json.Marshal(frame)
	if err != nil {
		t.Fatalf("re-encode fixture: %v", err)
	}
	if err := json.Unmarshal(raw, m); err != nil {
		t.Fatalf("unmarshal into Msg: %v", err)
	}
}

func only(t *testing.T, frameType string) fixture {
	t.Helper()
	var found []fixture
	for _, f := range loadFixtures(t) {
		if f.Type == frameType {
			found = append(found, f)
		}
	}
	if len(found) != 1 {
		t.Fatalf("%s: %d fixtures, want exactly one", frameType, len(found))
	}
	return found[0]
}

// The program the backend asks for, read the way host.go reads it: the
// program by name, what goes to its standard input, and how long it may take.
func TestExecutionRunIsReadAsOneProgramAndItsInput(t *testing.T) {
	f := only(t, "execution.run")
	var m Msg
	decodeFrame(t, f.Frame, &m)
	if want := f.Meaning["call_id"].(string); m.ID != want {
		t.Errorf("id: got %q, want %q", m.ID, want)
	}
	var command []string
	for _, word := range f.Meaning["command"].([]any) {
		command = append(command, word.(string))
	}
	if !reflect.DeepEqual(m.Command, command) {
		t.Errorf("command: got %v, want %v", m.Command, command)
	}
	if want := f.Meaning["input"].(string); m.Stdin != want {
		t.Errorf("stdin: got %q, want %q", m.Stdin, want)
	}
	if want := int(f.Meaning["timeout_seconds"].(float64)); m.Timeout != want {
		t.Errorf("timeout: got %d, want %d", m.Timeout, want)
	}
}

// The server sends an execution.run only to a connector whose hello says it
// answers one (backend `device_hub.calls.run`): the hello this connector
// writes says so.
func TestHelloSaysItRunsPrograms(t *testing.T) {
	if !Hello("b", "linux-amd64", "").Runs {
		t.Fatal("hello does not say the connector answers execution.run")
	}
}
