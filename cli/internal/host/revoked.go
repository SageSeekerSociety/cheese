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
// removed — and, only on that answer, hands this connector's removal to
// `cheesehost link revoked`, which stops this process and uninstalls its
// service. Any other refusal (a token the server does not know, a proxy's
// error page) leaves the link dialling as before.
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
	if err := removeRevoked(h.cfgPath); err != nil {
		h.revoking.Store(false)
		fmt.Fprintf(os.Stderr, "cheese: could not remove this connector: %v\n", err)
	}
}

// removeRevoked starts `cheesehost link revoked` for the enrollment at
// cfgPath. A variable so a test of the host can see it asked, without
// uninstalling the service of whoever runs the test.
var removeRevoked = func(cfgPath string) error {
	self, err := os.Executable()
	if err != nil {
		return err
	}
	cmd := exec.Command(self, "link", "revoked", "--config", cfgPath)
	if err := cmd.Start(); err != nil {
		return err
	}
	go func() { _ = cmd.Wait() }()
	return nil
}
