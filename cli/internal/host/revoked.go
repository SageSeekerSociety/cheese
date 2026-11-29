package host

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/auth"
)

// revokedCheckWithin bounds the question asked after a refused dial, which
// runs on the link's dial loop.
const revokedCheckWithin = 15 * time.Second

// onRefused runs after the server turned a dial away. It asks the server
// whether the platform revoked this connector's credential — a computer
// connected only for subscription logins, the last of which its owner
// removed — and, only on that answer, removes this connector (removeRevoked).
// Any other refusal (a token the server does not know, a proxy's error page)
// leaves the link dialling as before.
func (h *Host) onRefused(int) {
	if h.cfgPath == "" || h.revoking.Load() {
		return
	}
	ctx, cancel := context.WithTimeout(h.ctx, revokedCheckWithin)
	defer cancel()
	if !auth.Revoked(ctx, h.base, h.token) || !h.revoking.CompareAndSwap(false, true) {
		return
	}
	fmt.Fprintln(os.Stderr, "cheese: the platform revoked this connector's credential; stopping and removing its service")
	go func() {
		err := removeRevoked(h.cfgPath)
		if err != nil {
			// Asked again on the next refused dial.
			h.revoking.Store(false)
			fmt.Fprintf(os.Stderr, "cheese: could not remove this connector: %v\n", err)
			return
		}
		// The removal stops this process through its service manager. Still
		// here, it was started with no service behind it (`cheesehost run` by
		// hand), and nothing else will stop it.
		fmt.Fprintln(os.Stderr, "cheese: connector removed; exiting")
		exitRevoked()
	}()
}

// removeRevoked runs `cheesehost link revoked --detached` for the enrollment at
// cfgPath — already confirmed, so it forgets the credential, removes the
// autostart entry and stops the service — in a process of its own, which the
// service manager stopping this one does not take down, and waits for it. A
// variable so a test of the host can see it asked, without uninstalling the
// service of whoever runs the test.
var removeRevoked = func(cfgPath string) error {
	self, err := os.Executable()
	if err != nil {
		return err
	}
	cmd := exec.Command(self, "link", "revoked", "--detached", "--config", cfgPath)
	cmd.Stdout, cmd.Stderr = os.Stderr, os.Stderr
	detachProcess(cmd)
	return cmd.Run()
}

// exitRevoked ends this process once its removal is done; a variable for the
// same reason as removeRevoked.
var exitRevoked = func() { os.Exit(0) }
