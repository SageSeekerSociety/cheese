package daemoncmd

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/ui"
)

// sandboxAnswer is what the server says this machine last answered when asked
// whether it can give a session a sandbox (`GET /device/sandbox`): the server
// asks it as it connects, and words the reason in English for this command.
type sandboxAnswer struct {
	Isolates  bool   `json:"isolates"`
	Reason    string `json:"reason"`
	Command   string `json:"command"`
	CheckedAt string `json:"checked_at"`
}

// How long `link connect` waits for the server to have asked the machine it
// just started, and how often it looks.
var (
	sandboxWait  = 60 * time.Second
	sandboxEvery = 2 * time.Second
)

// readSandbox reads the machine's last answer. ok is false when the server
// gave no usable reply; answer is nil while the machine has never answered.
func readSandbox(ctx context.Context, base, token string) (answer *sandboxAnswer, ok bool) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(base, "/")+"/device/sandbox", nil)
	if err != nil {
		return nil, false
	}
	req.Header.Set("Authorization", "Bearer "+token)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil, false
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, false
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 16<<10)).Decode(&answer); err != nil {
		return nil, false
	}
	return answer, true
}

// reportSandbox prints the machine's answer. When the service was already
// running (stillConnected) its connection's answer, before, is the current
// one; otherwise it waits for the answer the machine gives as the service
// just started connects — the first one whose time differs from before.
func reportSandbox(w io.Writer, base, token string, before *sandboxAnswer, stillConnected bool) {
	fmt.Fprintln(w, ui.Dim("Checking whether sandbox mode works on this machine…"))
	if stillConnected && before != nil {
		fmt.Fprint(w, sandboxReport(before, ui.Yellow))
		return
	}
	previous := ""
	if before != nil {
		previous = before.CheckedAt
	}
	deadline := time.Now().Add(sandboxWait)
	for {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		answer, _ := readSandbox(ctx, base, token)
		cancel()
		if answer != nil && answer.CheckedAt != previous {
			fmt.Fprint(w, sandboxReport(answer, ui.Yellow))
			return
		}
		if time.Now().Add(sandboxEvery).After(deadline) {
			fmt.Fprint(w, sandboxReport(nil, ui.Yellow))
			return
		}
		time.Sleep(sandboxEvery)
	}
}

// sandboxWidth is where the reason is wrapped, so each line keeps its bar.
const sandboxWidth = 76

// sandboxReport is what `link connect` prints about the answer; nil is no
// answer in time. The `!` and the bar beside every line of the block are
// painted with mark (ui.Yellow, which paints only on a terminal without
// NO_COLOR). The command line carries no bar, only indentation, so selecting
// the line copies the command alone.
func sandboxReport(answer *sandboxAnswer, mark func(string) string) string {
	var b strings.Builder
	bar := func(line string) {
		if line == "" {
			b.WriteString(mark("│") + "\n")
			return
		}
		b.WriteString(mark("│") + " " + line + "\n")
	}
	if answer == nil {
		b.WriteString(mark("!") + " No answer yet on whether sandbox mode works here.\n")
		bar("The team's Devices page shows it once this machine answers.")
		return b.String()
	}
	if answer.Isolates {
		return ""
	}
	b.WriteString(mark("!") + " Sandbox mode isn't available on this machine.\n")
	bar(`AI teammates won't work here by default; "Use a specific device" still runs them.`)
	for _, line := range wrap(answer.Reason, sandboxWidth) {
		bar(line)
	}
	if answer.Command != "" {
		bar("")
		b.WriteString("    " + answer.Command + "\n")
	}
	return b.String()
}

// wrap breaks text into lines of at most width characters at spaces; a word
// longer than width stays whole on its own line.
func wrap(text string, width int) []string {
	var lines []string
	line := ""
	for _, word := range strings.Fields(text) {
		switch {
		case line == "":
			line = word
		case len([]rune(line))+1+len([]rune(word)) <= width:
			line += " " + word
		default:
			lines = append(lines, line)
			line = word
		}
	}
	if line != "" {
		lines = append(lines, line)
	}
	return lines
}
