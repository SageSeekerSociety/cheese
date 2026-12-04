package host

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/link"
	"github.com/SageSeekerSociety/cheese/cli/internal/place"
)

// The authenticated server supplies the recorded executor state directory.
// Requests use the existing device WebSocket and the resident executor socket.
func executorExchange(ctx context.Context, state, input string, send func([]byte) error) error {
	resolved, err := resolveState(state)
	if err != nil {
		return err
	}
	conn, err := dialExecutor(ctx, resolved)
	if err != nil {
		return err
	}
	defer conn.Close()
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	if _, err = io.WriteString(conn, input+"\n"); err != nil {
		return err
	}
	reader := bufio.NewReaderSize(conn, 64*1024)
	for {
		chunk, err := reader.ReadSlice('\n')
		if len(chunk) > 0 {
			if sendErr := send(chunk); sendErr != nil {
				return sendErr
			}
		}
		if err == nil {
			return nil
		}
		if err != bufio.ErrBufferFull {
			return fmt.Errorf("executor response interrupted: %w", err)
		}
	}
}

// resolveState is the state directory the backend named, as this machine
// holds it: expanded, its links followed, absolute.
func resolveState(state string) (string, error) {
	expanded, err := resolveScreenWorkDir(state)
	if err != nil {
		return "", err
	}
	resolved, err := filepath.EvalSymlinks(expanded)
	if err != nil {
		return "", err
	}
	return filepath.Abs(resolved)
}

func (h *Host) runExecutor(m link.Msg) {
	if resolved, err := resolveState(m.Path); err == nil {
		h.listenMachine(m.Path, resolved)
	}
	timeout := time.Duration(m.Timeout) * time.Second
	if timeout <= 0 {
		timeout = 660 * time.Second
	}
	ctx, cancel := context.WithTimeout(h.ctx, timeout)
	defer cancel()
	h.execMu.Lock()
	h.execs[m.ID] = cancel
	h.execMu.Unlock()
	defer func() { h.execMu.Lock(); delete(h.execs, m.ID); h.execMu.Unlock() }()
	err := executorExchange(ctx, m.Path, m.Stdin, func(data []byte) error {
		return h.conn.Send(link.ExecutionData(m.ID, data))
	})
	_ = h.conn.Send(link.ExecutionResult(m.ID, err))
}

// programChunk bounds one execution.data frame of a program's output, as the
// executor socket's reader bounds an execution.call's.
const programChunk = 64 * 1024

// programStderrTail is how much of a failed program's stderr says why: the
// end of it, where a program says what went wrong.
const programStderrTail = 4 << 10

// programExchange runs one program the authenticated server named, writes
// input to its standard input and closes it, and hands its standard output to
// send as it comes, in pieces of at most programChunk, with no cap on the
// whole: an answer is only as large as what the program printed, as an
// execution.call's is what its executor wrote. A program that exits non-zero
// fails the exchange with the end of its stderr.
func programExchange(ctx context.Context, name string, args []string, input string, send func([]byte) error) error {
	cmd := exec.CommandContext(ctx, name, args...)
	ownGroup(cmd)
	// Once cancelled, the answer is not waited for longer than this, whatever
	// still holds the program's output open.
	cmd.WaitDelay = 5 * time.Second
	cmd.Env = append(os.Environ(), place.ProfileRootEnv+"="+place.CurrentRoot())
	cmd.Stdin = strings.NewReader(input)
	stderr := &tailBuffer{limit: programStderrTail}
	cmd.Stderr = stderr
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return err
	}
	buffer := make([]byte, programChunk)
	var sendErr error
	for {
		n, readErr := stdout.Read(buffer)
		if n > 0 && sendErr == nil {
			// Once the link refuses a frame the rest is read and dropped, so
			// the program is never left blocked on a full pipe.
			sendErr = send(append([]byte(nil), buffer[:n]...))
		}
		if readErr != nil {
			break
		}
	}
	waitErr := cmd.Wait()
	if sendErr != nil {
		return sendErr
	}
	if waitErr != nil {
		return fmt.Errorf("%v: %s", waitErr, strings.TrimSpace(stderr.String()))
	}
	return nil
}

// runProgram answers an execution.run: the program's output as execution.data
// frames, then the execution.result an execution.call ends with.
func (h *Host) runProgram(m link.Msg) {
	timeout := time.Duration(m.Timeout) * time.Second
	if timeout <= 0 {
		timeout = 660 * time.Second
	}
	ctx, cancel := context.WithTimeout(h.ctx, timeout)
	defer cancel()
	h.execMu.Lock()
	h.execs[m.ID] = cancel
	h.execMu.Unlock()
	defer func() { h.execMu.Lock(); delete(h.execs, m.ID); h.execMu.Unlock() }()
	var err error
	if len(m.Command) == 0 {
		err = fmt.Errorf("empty command")
	} else if name, args, argvErr := h.execArgv(m.Command); argvErr != nil {
		err = argvErr
	} else {
		err = programExchange(ctx, name, args, m.Stdin, func(data []byte) error {
			return h.conn.Send(link.ExecutionData(m.ID, data))
		})
	}
	_ = h.conn.Send(link.ExecutionResult(m.ID, err))
}

// tailBuffer keeps the last limit bytes written to it.
type tailBuffer struct {
	buf   []byte
	limit int
}

func (t *tailBuffer) Write(p []byte) (int, error) {
	t.buf = append(t.buf, p...)
	if over := len(t.buf) - t.limit; over > 0 {
		t.buf = append([]byte(nil), t.buf[over:]...)
	}
	return len(p), nil
}

func (t *tailBuffer) String() string { return string(t.buf) }
