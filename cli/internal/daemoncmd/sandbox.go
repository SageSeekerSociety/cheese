package daemoncmd

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"runtime"

	"github.com/spf13/cobra"

	"github.com/SageSeekerSociety/cheese/cli/internal/config"
	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/ui"
)

// apparmorDir is where the profiles AppArmor loads at boot live.
const apparmorDir = "/etc/apparmor.d"

// sandboxCmd is what only the machine's owner, as root, can do for the rooms'
// sandboxes. Ubuntu from 23.10 lets a program make a user namespace only when an
// AppArmor profile names it, and the profile Ubuntu ships names /usr/bin/bwrap,
// not the bwrap cheesehost places for its owner. `allow` writes the one that
// names it. The server asks the machine again when an administrator of its team
// opens the team's Devices page (frontend `teams/detail/Compute.vue`), so
// nothing has to restart.
//
// The profile is for the account the connector runs as. Under its owner's own
// sudo that is SUDO_USER; an administrator doing it for another account, or a
// root shell, names that account with --user.
func sandboxCmd(cfgPath *string, withConfig func(*cobra.Command) *cobra.Command) *cobra.Command {
	var forUser string
	allow := withConfig(&cobra.Command{
		Use:   "allow",
		Short: "Let this machine's AppArmor allow the rooms' sandboxes (run with sudo)",
		Long: "Writes an AppArmor profile that lets the bubblewrap cheesehost placed for\n" +
			"you make a user namespace, which it makes each room's sandbox in, and loads\n" +
			"it. Needs root, and the --profile the machine was connected with:\n" +
			"`sudo \"$(command -v cheesehost)\" --profile <profile> sandbox allow --user <account>`,\n" +
			"which the team's Devices page shows filled in.\n" +
			"An administrator doing it for the account the connector runs as runs it with a\n" +
			"cheesehost of their own.\n" +
			"Not that account's copy: it can rewrite it, and sudo would run what it wrote as root.",
		Args: cobra.NoArgs,
		RunE: func(_ *cobra.Command, _ []string) error {
			if runtime.GOOS != "linux" {
				return errors.New("sandbox allow: only Linux restricts this with AppArmor")
			}
			if os.Geteuid() != 0 {
				name := "<account>"
				if me, err := user.Current(); err == nil {
					name = me.Username
				}
				// The same profile, or root's run looks for the bwrap of another
				// enrollment (`place.CurrentRoot`).
				profile := ""
				if p := config.Profile(*cfgPath); p != "default" {
					profile = " --profile " + p
				}
				// The administrator is pointed at a cheesehost of their own, never at
				// this account's: a binary this account can rewrite, run under sudo,
				// would hand it root.
				return fmt.Errorf("sandbox allow: needs root. Run it with sudo, or, without sudo on this machine, "+
					"ask an administrator to run, with a cheesehost they installed themselves (not this account's copy):\n"+
					"  sudo \"$(command -v cheesehost)\"%s sandbox allow --user %s", profile, name)
			}
			owner, err := sandboxOwner(forUser, os.Getenv("SUDO_USER"), user.Lookup, user.Current)
			if err != nil {
				return fmt.Errorf("sandbox allow: %w", err)
			}
			bwrap := filepath.Join(owner.HomeDir, place.CurrentRoot(), "runtime", "bubblewrap", "bwrap")
			if _, err := os.Stat(bwrap); err != nil {
				return fmt.Errorf("sandbox allow: %s is not there, so %s's connector has not placed it. "+
					"If the connector runs as another account, name it with --user <account>; "+
					"if it was connected with --profile, pass the same --profile. "+
					"Otherwise start cheesehost so it places it, then run this again", bwrap, owner.Username)
			}
			name := "cheese-bwrap-" + owner.Username
			if profile := config.Profile(*cfgPath); profile != "default" {
				name += "-" + profile
			}
			path := filepath.Join(apparmorDir, name)
			if err := os.WriteFile(path, []byte(bwrapProfile(name, bwrap)), 0o644); err != nil {
				return fmt.Errorf("sandbox allow: %w", err)
			}
			if out, err := exec.Command("apparmor_parser", "-r", path).CombinedOutput(); err != nil {
				return fmt.Errorf("sandbox allow: loading %s: %v: %s", path, err, out)
			}
			ui.OK("AppArmor now lets %s make the rooms' sandboxes. "+
				"Open the team's Devices page as one of its administrators and the platform asks this machine again.", bwrap)
			return nil
		},
	})
	allow.Flags().StringVar(&forUser, "user", "", "the account the connector runs as (default: whoever ran sudo)")
	group := &cobra.Command{
		Use:   "sandbox",
		Short: "The sandboxes rooms run in on this machine",
	}
	group.AddCommand(allow)
	return group
}

// sandboxOwner is whose bwrap the profile names: the account named with
// --user, else the person who ran sudo, else root itself.
func sandboxOwner(named, sudoUser string, lookup func(string) (*user.User, error), current func() (*user.User, error)) (*user.User, error) {
	if named != "" {
		return lookup(named)
	}
	if sudoUser != "" && sudoUser != "root" {
		return lookup(sudoUser)
	}
	return current()
}

// bwrapProfile is the profile Ubuntu ships for /usr/bin/bwrap, naming bwrap.
func bwrapProfile(name, bwrap string) string {
	return "abi <abi/4.0>,\ninclude <tunables/global>\n\n" +
		"profile " + name + " " + bwrap + " flags=(unconfined) {\n  userns,\n}\n"
}
