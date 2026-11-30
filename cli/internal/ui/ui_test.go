package ui

import "testing"

// Output is painted only on a terminal without NO_COLOR: piped output and a
// reader who asked for none get the plain text.
func TestColorOnlyOnATerminalWithoutNoColor(t *testing.T) {
	for _, c := range []struct {
		terminal bool
		noColor  string
		want     bool
	}{
		{true, "", true},
		{true, "1", false},
		{false, "", false},
		{false, "1", false},
	} {
		if got := colorOn(c.terminal, c.noColor); got != c.want {
			t.Errorf("colorOn(terminal=%v, NO_COLOR=%q) = %v, want %v", c.terminal, c.noColor, got, c.want)
		}
	}
}

func TestYellowPaintsOnlyWhenEnabled(t *testing.T) {
	original := enabled
	t.Cleanup(func() { enabled = original })
	enabled = true
	if got := Yellow("│"); got != "\x1b[33m│\x1b[0m" {
		t.Errorf("Yellow with color = %q", got)
	}
	enabled = false
	if got := Yellow("│"); got != "│" {
		t.Errorf("Yellow without color = %q", got)
	}
}
