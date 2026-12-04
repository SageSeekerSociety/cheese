//go:build !windows

package host

import (
	"os/exec"
	"syscall"
)

// ownGroup starts cmd in a process group of its own and has a cancel end the
// whole group: a program the server runs is often a shell around another
// program (`sh -c '… docker exec …'`), and killing only the shell would leave
// the program it started running with nobody to read it.
func ownGroup(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error {
		return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
	}
}
