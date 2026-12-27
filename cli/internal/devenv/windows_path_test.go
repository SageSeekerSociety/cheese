package devenv

import "testing"

// A Windows PATH is rebuilt on every start without what a connector before
// put there. Every entry it keeps reads back as the one directory it was:
// one in quotes holding a ';' stays one entry, and one the connector placed
// goes however it is spelled.
func TestARebuiltWindowsPathKeepsEachDirectoryWhole(t *testing.T) {
	placed := `C:\Users\a\.cheese\runtime\python`
	for _, c := range []struct{ name, list, want string }{
		{"a quoted entry with a semicolon", `"C:\Tools;2026\Python";C:\Windows`, `"C:\Tools;2026\Python";C:\Windows`},
		{"what the connector placed", `C:\Users\A\.cheese\runtime\python;"C:\Tools;2026\Python";;C:\Windows`, `"C:\Tools;2026\Python";C:\Windows`},
		{"what the connector placed, in quotes", `"C:\Users\a\.cheese\runtime\python";C:\Windows`, `C:\Windows`},
		{"nothing", ``, ``},
	} {
		t.Run(c.name, func(t *testing.T) {
			got := without(c.list, []string{placed})
			if got != c.want {
				t.Fatalf("without(%q) = %q, want %q", c.list, got, c.want)
			}
			if again := without(got, []string{placed}); again != got {
				t.Fatalf("read again, %q became %q", got, again)
			}
		})
	}
}
