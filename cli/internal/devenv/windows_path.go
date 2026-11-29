package devenv

import (
	"path/filepath"
	"strings"
)

// without is list, a Windows PATH, less the entries in dirs, compared as
// Windows compares paths. Every entry it keeps is spelled as it was: one in
// quotes may hold a ';' (`"C:\Tools;2026\Python"`), and unquoted it would be
// two entries the next time PATH is read. Kept in a file every system builds,
// so its tests run everywhere.
func without(list string, dirs []string) string {
	var kept []string
	for _, entry := range pathEntries(list) {
		bare := strings.ReplaceAll(entry, `"`, "")
		own := false
		for _, dir := range dirs {
			if strings.EqualFold(filepath.Clean(bare), filepath.Clean(dir)) {
				own = true
			}
		}
		if bare != "" && !own {
			kept = append(kept, entry)
		}
	}
	return strings.Join(kept, ";")
}

// pathEntries splits a Windows PATH at each ';' outside quotes, as Windows
// reads it, and leaves each entry as written, quotes included.
func pathEntries(list string) []string {
	var entries []string
	start, quoted := 0, false
	for i := 0; i < len(list); i++ {
		switch list[i] {
		case '"':
			quoted = !quoted
		case ';':
			if !quoted {
				entries = append(entries, list[start:i])
				start = i + 1
			}
		}
	}
	return append(entries, list[start:])
}
