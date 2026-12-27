package host

import "os/exec"

// ownGroup leaves cmd as it is on Windows, which has no POSIX process group:
// a cancel ends the program itself, and WaitDelay stops waiting on whatever
// it started that still holds its output.
func ownGroup(cmd *exec.Cmd) {}
