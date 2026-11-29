package host

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"time"

	"github.com/SageSeekerSociety/cheese/cli/internal/auth"
	"github.com/SageSeekerSociety/cheese/cli/internal/config"
	"github.com/SageSeekerSociety/cheese/cli/internal/update"
)

// revokedCheckWithin bounds the question asked after a refused dial, which
// runs on the link's dial loop.
const revokedCheckWithin = 15 * time.Second

// removalRetryAfter is how long a removal that failed waits before the next
// refused dial tries it again: a service manager that refused once is
// unlikely to agree five seconds later.
var removalRetryAfter = 10 * time.Minute

// onRefused runs after the server turned a dial away. It asks the server
// whether the platform revoked this connector's credential — a computer
// connected only for subscription logins, the last of which its owner
// removed — and, only on that answer, removes this connector (removeRevoked).
// Any other refusal (a token the server does not know, a proxy's error page)
// leaves the link dialling as before.
func (h *Host) onRefused(int) {
	if h.cfgPath == "" || h.revoking.Load() || time.Now().Before(h.retryRemovalAt) {
		return
	}
	ctx, cancel := context.WithTimeout(h.ctx, revokedCheckWithin)
	defer cancel()
	if !auth.Revoked(ctx, h.base, h.token) || !h.revoking.CompareAndSwap(false, true) {
		return
	}
	// A subscription added on this computer again since this process started
	// saved a new credential for this enrollment: this process is the stale
	// one, and hands off to a fresh one of itself, which reads what is on disk
	// (on Windows nothing would start it again before the next login).
	if cfg, err := config.Load(h.cfgPath); err == nil && cfg.Token != "" && cfg.Token != h.token {
		fmt.Fprintln(os.Stderr, "cheese: this connector's credential was revoked and a new one is saved; restarting with it")
		if err := restartFresh(h); err != nil {
			h.retryRemovalAt = time.Now().Add(removalRetryAfter)
			h.revoking.Store(false)
			fmt.Fprintf(os.Stderr, "cheese: could not restart with the new credential: %v\n", err)
		}
		return
	}
	fmt.Fprintln(os.Stderr, "cheese: the platform revoked this connector's credential; stopping and removing its service")
	go func() {
		err := removeRevoked(h.cfgPath)
		if err != nil {
			h.retryRemovalAt = time.Now().Add(removalRetryAfter)
			h.revoking.Store(false)
			fmt.Fprintf(os.Stderr, "cheese: could not remove this connector (tried again in %s): %v\n", removalRetryAfter, err)
			return
		}
		// The removal stops this process through its service manager. Still
		// here, it was started with no service behind it (`cheesehost run` by
		// hand), and nothing else will stop it.
		fmt.Fprintln(os.Stderr, "cheese: connector removed; exiting")
		h.exitRevoked()
	}()
}

// exitRevoked lets go of what this process holds, as an ordinary stop does
// (Run's own exit path), and ends it.
func (h *Host) exitRevoked() {
	h.releaseAll()
	h.clearState()
	exitProcess(0)
}

// removeRevoked runs `cheesehost link revoked --detached` for the enrollment at
// cfgPath — it checks the credential on disk is the revoked one, removes the
// autostart entry, stops the service and forgets the credential — in a
// process of its own, which the service manager stopping this one does not
// take down, and waits for it. A variable so a test of the host can see it
// asked, without uninstalling the service of whoever runs the test.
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

// exitProcess is os.Exit, a variable for the same reason as removeRevoked.
var exitProcess = os.Exit

// restartFresh replaces this process with a fresh one of the same binary and
// arguments, as an update's hand-off does (performUpdate): the screens live
// on and the new process adopts them. A variable for the same reason as
// removeRevoked.
var restartFresh = func(h *Host) error {
	self, err := update.SelfPath()
	if err != nil {
		return err
	}
	h.closeViewerClients()
	h.clearState()
	h.stopSleep()
	if err := handOff(self); err != nil {
		h.startSleep(h.ctx)
		h.publishState()
		return err
	}
	return nil
}
