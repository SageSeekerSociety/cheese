// Package daemoncmd wires the human-facing lifecycle of `cheese`. The mental
// model has two halves, mirrored by two command groups:
//
//	cheese auth …   who this machine is (login / logout)
//	cheese link …   whether it is connected (connect / disconnect /
//	                auto-connect / no-auto-connect)
//
// plus the top-level `cheese status` (login + connection + screens at a
// glance), `cheese claude` (the owner's own Claude Code, logged in for the
// platform), `cheese api` (the server's generated API), `cheese update` and
// `cheese uninstall`. Every
// command tries to meet the user where they are: connect logs you in first if
// needed, disconnect warns when screens are still running, and each success
// message says what to do next.
package daemoncmd

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/spf13/cobra"
	"golang.org/x/term"

	"github.com/SageSeekerSociety/cheese/cli/internal/auth"
	"github.com/SageSeekerSociety/cheese/cli/internal/config"
	"github.com/SageSeekerSociety/cheese/cli/internal/devenv"
	"github.com/SageSeekerSociety/cheese/cli/internal/host"
	"github.com/SageSeekerSociety/cheese/cli/internal/place"
	"github.com/SageSeekerSociety/cheese/cli/internal/service"
	"github.com/SageSeekerSociety/cheese/cli/internal/state"
	"github.com/SageSeekerSociety/cheese/cli/internal/ui"
	"github.com/SageSeekerSociety/cheese/cli/internal/update"
)

// Commands returns every lifecycle command to add to the `cheese` root.
func Commands() []*cobra.Command {
	var cfgPath string
	withConfig := func(c *cobra.Command) *cobra.Command {
		c.Flags().StringVar(&cfgPath, "config", config.CommandPath(),
			"path to this machine's cheese config")
		c.Flags().String("profile", config.CLIProfile, "enrollment profile to use")
		c.MarkFlagsMutuallyExclusive("profile", "config")
		c.PreRunE = func(cmd *cobra.Command, _ []string) error {
			if config.CLIProfileSet && cmd.Flags().Changed("config") {
				return fmt.Errorf("--profile and --config cannot be used together")
			}
			if cmd.Flags().Changed("profile") {
				name, _ := cmd.Flags().GetString("profile")
				path, err := config.ProfilePath(name)
				if err != nil {
					return err
				}
				cfgPath = path
			}
			absolute, err := filepath.Abs(cfgPath)
			if err != nil {
				return err
			}
			cfgPath = absolute
			return config.Activate(cfgPath)
		}
		return c
	}
	return []*cobra.Command{
		machineCmd(),
		authCmd(&cfgPath, withConfig),
		linkCmd(&cfgPath, withConfig),
		statusCmd(&cfgPath, withConfig),
		claudeCmd(&cfgPath, withConfig),
		sandboxCmd(&cfgPath, withConfig),
		runCmd(&cfgPath, withConfig),
		updateCmd(&cfgPath, withConfig),
		uninstallCmd(&cfgPath, withConfig),
	}
}

func machineCmd() *cobra.Command {
	return &cobra.Command{
		Use:   "prevent-sleep [on|off]",
		Short: "Keep this computer awake while AI sessions run (shared by all profiles)",
		Args:  cobra.MaximumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			m, err := config.LoadMachine(config.MachinePath())
			if err != nil {
				return err
			}
			if len(args) == 1 {
				switch args[0] {
				case "on":
					m.PreventSleep = true
				case "off":
					m.PreventSleep = false
				default:
					return fmt.Errorf("use on or off")
				}
				if err := config.SaveMachine(config.MachinePath(), m); err != nil {
					return err
				}
			}
			return json.NewEncoder(cmd.OutOrStdout()).Encode(m)
		},
	}
}

// ---------------------------------------------------------------------------
// auth
// ---------------------------------------------------------------------------

func authCmd(cfgPath *string, withConfig func(*cobra.Command) *cobra.Command) *cobra.Command {
	login := withConfig(&cobra.Command{
		Use:   "login [server-url]",
		Short: "Log this machine in and store its credential",
		Long: "Registers this machine with the server, prints a link for you to open and\n" +
			"approve in a browser, and on approval stores a durable credential.\n" +
			"The server URL is remembered (installers may pre-set it), so it only has to\n" +
			"be given once.",
		Args: cobra.MaximumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			if err := os.MkdirAll(filepath.Dir(*cfgPath), 0700); err != nil {
				return err
			}
			unlock, err := lockEnrollment(filepath.Join(filepath.Dir(*cfgPath), ".enrollment.lock"))
			if err != nil {
				return fmt.Errorf("cannot lock this profile for enrollment: %w", err)
			}
			defer unlock()
			serverArg := ""
			if len(args) == 1 {
				serverArg = args[0]
			}
			previous, err := config.Load(*cfgPath)
			if err != nil && !errors.Is(err, os.ErrNotExist) {
				return err
			}
			// A profile connected only for subscription logins is enrolled
			// on its own connection, keeping its token (`completeLogin`):
			// one computer, one profile.
			inPlace := subscriptionsOnly(previous, serverArg)
			if previous != nil && previous.Token != "" && !inPlace {
				if cmd.Flags().Changed("profile") || cmd.Flags().Changed("config") || config.CLIProfileSet {
					return fmt.Errorf("profile %s is already enrolled; choose a new --profile", config.Profile(*cfgPath))
				}
				if serverArg == "" {
					serverArg = previous.Base
				}
				*cfgPath, err = config.ReserveEnrollment()
				if err != nil {
					return err
				}
				if err := config.Activate(*cfgPath); err != nil {
					return err
				}
				profileUnlock, err := lockEnrollment(filepath.Join(filepath.Dir(*cfgPath), ".enrollment.lock"))
				if err != nil {
					return err
				}
				defer profileUnlock()
				seed := &config.Config{Base: serverArg}
				if serverArg == previous.Base {
					seed.WS = previous.WS
				}
				if err := config.Save(*cfgPath, seed); err != nil {
					return err
				}
			}
			if _, err := completeLogin(cfgPath, serverArg, inPlace); err != nil {
				return err
			}
			ui.OK("Logged in.")
			fmt.Printf("Profile: %s (use --profile %s for this enrollment).\n", config.Profile(*cfgPath), config.Profile(*cfgPath))
			prefix := "cheesehost"
			if name := config.Profile(*cfgPath); name != "default" {
				prefix += " --profile " + name
			}
			ui.Hint("`%s link connect` to connect · `%s link auto-connect` to also reconnect on boot", prefix, prefix)
			return nil
		},
	})

	logout := withConfig(&cobra.Command{
		Use:   "logout",
		Short: "Forget this machine's credential (disconnects first)",
		RunE: func(_ *cobra.Command, _ []string) error {
			cfg, err := config.Load(*cfgPath)
			if err != nil || cfg.Token == "" {
				fmt.Println("Already logged out.")
				return nil
			}
			warnScreens(*cfgPath)
			_ = service.Control(*cfgPath, "stop")
			_ = service.Control(*cfgPath, "uninstall")
			cfg.Token = ""
			cfg.DeviceID = ""
			if err := config.Save(*cfgPath, cfg); err != nil {
				return err
			}
			fmt.Println("Logged out and disconnected. `cheesehost auth login` to log in again.")
			return nil
		},
	})

	group := &cobra.Command{Use: "auth", Short: "Log this machine in or out"}
	group.AddCommand(login, logout)
	return group
}

// doLogin runs the device flow and persists the result. serverArg overrides the
// stored base; an empty serverArg requires a stored base (e.g. from install.sh).
//
// The token the profile holds is asked about again under the lock: another
// connect may have completed its browser approval before this call. A
// server that cannot say is an error, not the old credential: the caller
// would report connected a machine it set out to approve.
func doLogin(cfgPath *string, serverArg string) (*config.Config, error) {
	if err := os.MkdirAll(filepath.Dir(*cfgPath), 0700); err != nil {
		return nil, err
	}
	unlock, err := lockEnrollment(filepath.Join(filepath.Dir(*cfgPath), ".enrollment.lock"))
	if err != nil {
		return nil, fmt.Errorf("cannot lock this profile for enrollment: %w", err)
	}
	defer unlock()
	if cfg, err := config.Load(*cfgPath); err == nil && cfg.Token != "" && (serverArg == "" || cfg.Base == serverArg) {
		switch auth.Enrollment(context.Background(), cfg.Base, cfg.Token) {
		case auth.Enrolled:
			return cfg, nil
		case auth.SubscriptionsOnly:
			return completeLogin(cfgPath, serverArg, true)
		case auth.Unanswered:
			return nil, fmt.Errorf("could not ask %s about this machine's credential; nothing was changed — try again", cfg.Base)
		}
	}
	return completeLogin(cfgPath, serverArg, false)
}

// subscriptionsOnly reports whether cfg holds a token the server, at the
// server this command is for, accepts as a computer connected only for
// subscription logins: one to enroll on its own connection rather than skip
// or give a second profile. A server that does not say (one built before
// this) answers no, and the command goes on as it always did.
func subscriptionsOnly(cfg *config.Config, serverArg string) bool {
	return cfg != nil && cfg.Token != "" && (serverArg == "" || cfg.Base == serverArg) &&
		auth.Unenrolled(context.Background(), cfg.Base, cfg.Token)
}

// completeLogin runs the device flow for the profile at *cfgPath. inPlace:
// the profile holds a token the server accepts as a computer connected only
// for subscription logins, and the flow carries it, to enroll that computer
// on its own connection and keep the token. Should the server enroll a new
// machine instead (it does when that computer cannot be enrolled under its
// old id), the new credential goes to a profile of its own, *cfgPath is set
// to it, and the subscriptions keep theirs.
func completeLogin(cfgPath *string, serverArg string, inPlace bool) (*config.Config, error) {
	// A config outside the profiles is the default profile's: its workspace,
	// service and screens are the default's. A second credential there would
	// run as the same machine on the same files.
	if config.Profile(*cfgPath) == "default" && !samePath(*cfgPath, config.DefaultPath()) {
		if enrolled, err := config.Load(config.DefaultPath()); err == nil && enrolled.Token != "" {
			return nil, fmt.Errorf("the default profile is already enrolled (%s); enroll this one with --profile <name> instead of --config", config.DefaultPath())
		}
	}
	cfg, _ := config.Load(*cfgPath)
	if cfg == nil {
		cfg = &config.Config{}
	}
	if serverArg != "" {
		cfg.Base = serverArg
	}
	held := ""
	if inPlace {
		held = cfg.Token
	}
	if cfg.Base == "" {
		return nil, fmt.Errorf("no server known yet — run `cheesehost auth login <server-url>` once (installers can pre-set it)")
	}
	res, err := auth.Login(context.Background(), cfg.Base, held, func(approveURL string) {
		fmt.Println("Open this link and approve this machine:")
		fmt.Println("\n    " + approveURL + "\n")
		fmt.Println("Waiting for approval…")
	})
	if err != nil {
		return nil, err
	}
	if held != "" && res.Token != held {
		path, err := config.ReserveEnrollment()
		if err != nil {
			return nil, err
		}
		if err := config.Activate(path); err != nil {
			return nil, err
		}
		*cfgPath = path
		cfg = &config.Config{Base: cfg.Base, WS: cfg.WS}
		ui.Warn("This computer could not be enrolled on its subscription connection; it was enrolled as a new machine in profile %s.", config.Profile(path))
	}
	cfg.Token = res.Token
	cfg.DeviceID = res.DeviceID
	if err := config.Save(*cfgPath, cfg); err != nil {
		return nil, err
	}
	return cfg, nil
}

// endHostedSessions ends every screen this machine hosts — the private tmux
// server on Unix, the background processes on Windows — and the `claude` each
// one runs.
//
// The connector's exit path deliberately leaves them running, because a stop is
// usually a restart and a restart is nobody's decision to end a turn. The verbs
// below are the ones that DO mean it: disconnect, no-auto-connect, uninstall.
// They say so to the user and then have to be true, and uninstall in particular
// must leave nothing of ours behind on a machine we do not own.
//
// It addresses them as the running user, so it reaches them when the CLI runs
// as the account the service does — which it does, the service being installed
// into that account's own service manager.
func endHostedSessions() {
	host.EndScreens()
}

// ---------------------------------------------------------------------------
// link
// ---------------------------------------------------------------------------

func linkCmd(cfgPath *string, withConfig func(*cobra.Command) *cobra.Command) *cobra.Command {
	var force bool

	connect := withConfig(&cobra.Command{
		Use:   "connect [server-url]",
		Short: "Connect this machine to the server",
		Long: "Connects now (and, as a side effect of installing the background service,\n" +
			"also reconnects after a reboot — `cheesehost link no-auto-connect` turns that off).\n" +
			"If this machine is not logged in yet, the login flow runs first.\n\n" +
			"Never asks for root. The service is installed for your account only — a\n" +
			"systemd --user unit or a launchd LaunchAgent. On Linux it is then set to\n" +
			"linger, so it starts at boot and keeps running with nobody logged in. On\n" +
			"macOS a LaunchAgent starts at your login and stops at your logout.",
		Args: cobra.MaximumNArgs(1),
		RunE: func(_ *cobra.Command, args []string) error {
			serverArg := ""
			if len(args) == 1 {
				serverArg = args[0]
			}
			// The service does not start without somewhere to keep its screens,
			// and a service that exits at once would still be reported connected;
			// asked before the approval, which it would otherwise waste. On Linux
			// the platform places a tmux where the system has none new enough,
			// once logged in (`devenv`), and it is asked after that.
			if runtime.GOOS != "linux" {
				if err := host.CanHostScreens(); err != nil {
					return noScreens(err)
				}
			}
			cfg, _ := config.Load(*cfgPath)
			if cfg != nil && cfg.Token != "" && serverArg != "" && cfg.Base != serverArg {
				return fmt.Errorf("this profile is enrolled with %s; use auth login or a new --profile to enroll with another server", cfg.Base)
			}
			// A machine unbound since it was approved still holds its token,
			// and a connector installed with it would be turned away on every
			// dial while this command reported it connected.
			forgotten := cfg != nil && cfg.Token != "" && (serverArg == "" || cfg.Base == serverArg) &&
				auth.Forgotten(context.Background(), cfg.Base, cfg.Token)
			// A computer connected only for subscription logins is approved
			// as an execution machine on that same connection.
			subscriptions := !forgotten && subscriptionsOnly(cfg, serverArg)
			switch {
			case forgotten:
				fmt.Println("This machine's earlier approval is no longer valid — approving it again.")
			case subscriptions:
				fmt.Println("This computer is connected for subscriptions only — approving it to run work too.")
			}
			if forgotten || subscriptions || cfg == nil || cfg.Token == "" || serverArg != "" && cfg != nil && cfg.Base != serverArg {
				if !forgotten && !subscriptions {
					fmt.Println("Not logged in yet — starting login first.")
				}
				var err error
				if cfg, err = doLogin(cfgPath, serverArg); err != nil {
					return err
				}
				ui.OK("Logged in.")
			}
			// What the server's commands need (the platform's own Python; on
			// Windows a POSIX shell; on Linux tmux and git where the system's are
			// missing or too old, and what a sandbox is made with: `devenv`) is
			// placed now, so the first command sent to a
			// machine announced as ready finds it. Windows runs nothing without
			// its shell, the one thing it fails for there; elsewhere, and for a
			// Python that could not be placed, the service tries again when it
			// starts.
			if err := devenv.Ensure(context.Background(), cfg.Base, os.Stdout); err != nil {
				if runtime.GOOS == "windows" {
					return fmt.Errorf("prepare this machine: %w", err)
				}
				ui.Warn("Could not prepare this machine's runtime for sessions yet: %v", err)
			}
			if err := host.CanHostScreens(); err != nil {
				return noScreens(err)
			}
			// The install's own refusals (a binary it could never self-update,
			// #501; a machine-wide connector already installed) are the whole
			// point of running it, so they reach the user instead of turning
			// into whatever `start` says about a unit that was never written.
			if err := service.Control(*cfgPath, "install"); err != nil {
				return err
			}
			// What the machine answered before this start, so the answer it
			// gives as the service connects is told apart from an older one.
			// A server that cannot say is not asked again below.
			ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
			previous, sandboxKnown := readSandbox(ctx, cfg.Base, cfg.Token)
			cancel()
			// A service already running is left running by `start` (systemd
			// keeps an active unit as it is), so it does not connect again and
			// what it answered on its connection is the answer that stands.
			status, _ := serviceStatus(*cfgPath)
			if err := service.Control(*cfgPath, "start"); err != nil {
				return err
			}
			ui.OK("Connected. The server can now run work on this machine.")
			if sandboxKnown {
				reportSandbox(os.Stdout, cfg.Base, cfg.Token, previous, status == "running")
			}
			// Say what is true. Without linger this machine hosts until the
			// session that started it ends, and a success line promising boot
			// survival would be a lie the owner only catches after a reboot.
			if err := service.KeepRunningAfterLogout(); err != nil {
				ui.Warn("%v", err)
			}
			ui.Hint("`cheesehost status` to check · `cheesehost link disconnect` to disconnect")
			return nil
		},
	})

	disconnect := withConfig(&cobra.Command{
		Use:   "disconnect",
		Short: "Disconnect from the server",
		RunE: func(_ *cobra.Command, _ []string) error {
			if n := state.Screens(*cfgPath); n > 0 && !force {
				fmt.Printf("This machine is running %d session(s); disconnecting will stop them.\n", n)
				if !confirm("Disconnect anyway?") {
					fmt.Println("Aborted. (Use --force to skip this prompt.)")
					return nil
				}
			}
			if err := service.Control(*cfgPath, "stop"); err != nil {
				return err
			}
			endHostedSessions()
			fmt.Println("Disconnected. `cheesehost link connect` to reconnect.")
			fmt.Println("(Note: it will still reconnect after a reboot; `cheesehost link no-auto-connect` prevents that.)")
			return nil
		},
	})
	disconnect.Flags().BoolVar(&force, "force", false, "disconnect even if screens are running")

	autoConnect := withConfig(&cobra.Command{
		Use:   "auto-connect [server-url]",
		Short: "Connect now and reconnect automatically on every boot",
		Args:  cobra.MaximumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			return connect.RunE(cmd, args)
		},
	})

	noAutoConnect := withConfig(&cobra.Command{
		Use:   "no-auto-connect",
		Short: "Disconnect and stop reconnecting on boot",
		RunE: func(_ *cobra.Command, _ []string) error {
			if n := state.Screens(*cfgPath); n > 0 && !force {
				fmt.Printf("This machine is running %d session(s); this will stop them.\n", n)
				if !confirm("Continue?") {
					fmt.Println("Aborted. (Use --force to skip this prompt.)")
					return nil
				}
			}
			_ = service.Control(*cfgPath, "stop")
			endHostedSessions()
			if err := service.Control(*cfgPath, "uninstall"); err != nil {
				return err
			}
			fmt.Println("Disconnected and removed from boot. `cheesehost link connect` to connect again.")
			return nil
		},
	})
	noAutoConnect.Flags().BoolVar(&force, "force", false, "proceed even if screens are running")

	var detached bool
	revoked := withConfig(&cobra.Command{
		Use:    "revoked",
		Short:  "Stop and remove this connector once the platform has revoked its credential",
		Hidden: true,
		Long: "Run by the connector itself, and by the server, when the platform has revoked\n" +
			"this computer's credential: it held only subscription logins, and its owner\n" +
			"removed the last of them. Asks the server first and changes nothing unless the\n" +
			"server says the credential was revoked; then forgets the credential, removes\n" +
			"the background service and stops it. Files and logins on disk stay.",
		Args: cobra.NoArgs,
		RunE: func(_ *cobra.Command, _ []string) error {
			if detached {
				return removeRevoked(*cfgPath)
			}
			cfg, err := config.Load(*cfgPath)
			if err != nil || cfg.Token == "" {
				fmt.Println("This connector holds no credential; nothing to remove.")
				return nil
			}
			ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
			defer cancel()
			if !revokedCheck(ctx, cfg.Base, cfg.Token) {
				return fmt.Errorf("the server has not revoked this connector's credential; nothing was changed")
			}
			// Stopping the service may end whatever it started, this command
			// included, so the removal runs on in a process of its own.
			self, err := os.Executable()
			if err != nil {
				return err
			}
			cmd := exec.Command(self, "link", "revoked", "--detached", "--config", *cfgPath)
			detach(cmd)
			if err := cmd.Start(); err != nil {
				return err
			}
			fmt.Println("The platform revoked this connector's credential; stopping and removing its service.")
			return cmd.Process.Release()
		},
	})
	revoked.Flags().BoolVar(&detached, "detached", false, "already confirmed with the server; remove now")
	_ = revoked.Flags().MarkHidden("detached")

	group := &cobra.Command{Use: "link", Short: "Manage this machine's connection to the server"}
	group.AddCommand(connect, disconnect, autoConnect, noAutoConnect, revoked)
	return group
}

// removeRevoked takes a connector whose credential the platform revoked off
// this machine: the autostart entry, then the running process, and once the
// autostart entry is gone the credential. It first asks the server about the
// credential on disk, not the one its caller dialled with: a subscription
// added on this computer again since then saved a new one there, and that
// one is left alone. The credential is kept until the autostart entry is
// gone, so a removal that failed partway is asked for again; repeated over a
// removal that already got that far, it finishes the rest. Files and the
// platform's model logins on disk are left; `cheesehost uninstall` removes
// those.
func removeRevoked(cfgPath string) error {
	cfg, err := config.Load(cfgPath)
	if err != nil || cfg.Token == "" {
		// Nothing to dial with: an earlier run already got this far.
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if !revokedCheck(ctx, cfg.Base, cfg.Token) {
		return fmt.Errorf("the server has not revoked the credential this connector holds; nothing was changed")
	}
	// One already removed (by hand, or by an earlier run) is not a failure,
	// and its service manager would refuse to remove it again.
	if status, _ := serviceStatus(cfgPath); status != "not installed" {
		if err := controlService(cfgPath, "uninstall"); err != nil {
			return fmt.Errorf("remove the autostart entry: %w", err)
		}
	}
	// launchd's uninstall has already unloaded the agent, and a connector run
	// by hand has no service to stop: either way the stop's error is no
	// reason to keep the credential.
	if err := controlService(cfgPath, "stop"); err != nil {
		fmt.Fprintf(os.Stderr, "stop the connector: %v\n", err)
	}
	// Read again: a subscription added meanwhile saved a new credential,
	// which stays.
	revoked := cfg.Token
	cfg, err = config.Load(cfgPath)
	if err != nil || cfg.Token != revoked {
		return nil
	}
	cfg.Token, cfg.DeviceID = "", ""
	return config.Save(cfgPath, cfg)
}

// revokedCheck and serviceStatus are auth.Revoked and service.Status,
// variables so a test can answer for the service manager.
var (
	revokedCheck  = auth.Revoked
	serviceStatus = service.Status
)

// controlService is service.Control, a variable so a test can see what the
// removal asked of the service manager without touching the real one.
var controlService = service.Control

// statusCmd is the top-level `cheese status`: a compact, colored overview of
// login, connection, and the screens this machine is hosting.
func statusCmd(cfgPath *string, withConfig func(*cobra.Command) *cobra.Command) *cobra.Command {
	return withConfig(&cobra.Command{
		Use:   "status",
		Short: "Show login, connection, and running sessions",
		RunE: func(_ *cobra.Command, _ []string) error {
			ui.Heading("cheese")
			ui.Field("profile", config.Profile(*cfgPath))
			cfg, err := config.Load(*cfgPath)
			if err != nil || cfg.Token == "" {
				ui.Field("login", ui.Red("not logged in"))
				ui.Hint("run `cheesehost auth login <server-url>` to get started")
				return nil
			}
			ui.Field("login", ui.Green("logged in"))
			ui.Field("device", ui.Dim(cfg.DeviceID))
			ui.Field("server", cfg.Base)

			st, serr := service.Status(*cfgPath)
			switch {
			case serr != nil:
				ui.Field("link", ui.Yellow("not connected"))
			case st == "running":
				ui.Field("link", ui.Green("connected"))
			default:
				ui.Field("link", ui.Yellow(st))
			}

			n := state.Screens(*cfgPath)
			screens := ui.Dim("none")
			if n > 0 {
				screens = ui.Bold(fmt.Sprintf("%d", n)) + " running"
			}
			ui.Field("screens", screens)

			if serr != nil {
				ui.Hint("run `cheesehost link connect` to connect")
			}
			return nil
		},
	})
}

// ---------------------------------------------------------------------------
// the rest
// ---------------------------------------------------------------------------

func runCmd(cfgPath *string, withConfig func(*cobra.Command) *cobra.Command) *cobra.Command {
	return withConfig(&cobra.Command{
		Use:    "run",
		Short:  "Stay connected in the foreground (used by the service manager)",
		Hidden: true,
		RunE: func(_ *cobra.Command, _ []string) error {
			return service.RunForeground(*cfgPath)
		},
	})
}

// updateCmd updates the `cheese` binary to the latest published build. If the
// background service is running it merely SIGNALS it (SIGUSR2): the update must
// happen inside that process so its private tmux — and the tasks running in it —
// survive the binary swap and the in-place hand-off (syscall.Exec). Only when no
// service is running (nothing to preserve) does it download + replace directly.
func updateCmd(cfgPath *string, withConfig func(*cobra.Command) *cobra.Command) *cobra.Command {
	return withConfig(&cobra.Command{
		Use:   "update",
		Short: "Update the cheese binary to the latest published build",
		RunE: func(_ *cobra.Command, _ []string) error {
			restart := false
			if pid := state.PID(*cfgPath); pid > 0 {
				// A live service owns the tmux + tasks: let it update itself in-process
				// and hand off, so nothing running is killed.
				err := signalUpdate(pid)
				if err == nil {
					ui.OK("Update signalled to the running service (pid %d).", pid)
					ui.Hint("it downloads, verifies and hands off in place — running screens are preserved")
					return nil
				}
				if !errors.Is(err, errNoInProcessUpdate) {
					return fmt.Errorf("signal running service (pid %d): %w", pid, err)
				}
				// Where a running service cannot be asked to update itself, it hosts
				// no screens either (Windows), so stopping it loses nothing.
				if err := stopProcess(pid); err != nil {
					return err
				}
				restart = true
			}
			// No running service: nothing to preserve — download + replace directly.
			cfg, err := config.Load(*cfgPath)
			if err != nil || cfg.Base == "" {
				return fmt.Errorf("no server configured — run `cheesehost auth login` first")
			}
			self, err := update.SelfPath()
			if err != nil {
				return err
			}
			fmt.Println("Downloading the latest cheese…")
			tmp, err := update.Fetch(context.Background(), cfg.Base)
			if errors.Is(err, update.ErrCurrent) {
				ui.OK("cheesehost is already the published build.")
				if restart {
					return service.Control(*cfgPath, "start")
				}
				return nil
			}
			if err != nil {
				return err
			}
			if err := update.Replace(tmp, self); err != nil {
				return err
			}
			if restart {
				if err := service.Control(*cfgPath, "start"); err != nil {
					return err
				}
				ui.OK("cheesehost updated and restarted.")
				return nil
			}
			ui.OK("cheesehost updated.")
			ui.Hint("no service was running; the new binary is in place and used from now on")
			return nil
		},
	})
}

func uninstallCmd(cfgPath *string, withConfig func(*cobra.Command) *cobra.Command) *cobra.Command {
	var force bool
	uninstall := withConfig(&cobra.Command{
		Use:   "uninstall",
		Short: "Remove this execution profile's service, config, and workspace",
		RunE: func(_ *cobra.Command, _ []string) error {
			// Resolved before anything is stopped: a home we cannot name is a
			// footprint we cannot remove, and finding that out after the service
			// is gone leaves the machine half-uninstalled.
			home, err := os.UserHomeDir()
			if err != nil {
				return fmt.Errorf("locate home directory: %w", err)
			}
			footprint := filepath.Join(home, place.CurrentRoot())
			// The last enrollment takes the whole installation with it, as a
			// single-enrollment machine always did; any other leaves what the
			// remaining enrollments share.
			last := !otherEnrollments(*cfgPath)
			warnScreens(*cfgPath)
			// Said before it happens, because it is the part nobody expects. The
			// service and the binary are ours and nobody misses them; the
			// footprint root is where every room's session home and worktree
			// live, so on a machine that is mid-task this line is the only
			// warning that unpushed work is about to go.
			if last {
				fmt.Printf(
					"This also deletes %s and everything in it: the session home and "+
						"worktree of every room that ran here, and the package caches "+
						"they share.\n",
					footprint)
			} else {
				fmt.Printf(
					"This deletes this profile's session homes, worktrees, and package caches under %s.\n"+
						"Other profiles and the shared model login remain.\n",
					footprint)
			}
			// And then waited on, for as long as there is something to lose:
			// rooms' files on disk, or sessions running right now. A stat that
			// fails for any other reason counts as something — the answer to
			// "cannot tell" is to ask. A machine with neither has nothing to
			// lose, and those runs go through untouched.
			//
			// The rooms are stopped a few lines down, so this is the owner's
			// last chance to push what one of them has not, and `link
			// disconnect` already asks before doing the much smaller thing of
			// stopping them. A terminal is where the question can be answered,
			// so over ssh without one `confirm` declines, and --force is how an
			// unattended uninstall says it meant it.
			_, footprintErr := os.Stat(footprint)
			atStake := !errors.Is(footprintErr, os.ErrNotExist) || state.Screens(*cfgPath) > 0
			if atStake && !force {
				if !confirm("Uninstall anyway?") {
					fmt.Println("Aborted. (Use --force to skip this prompt.)")
					return nil
				}
			}
			// Capture the live connector's pid (recorded by `cheese run`) BEFORE anything,
			// so we can guarantee it is actually stopped.
			pid := state.RawPID(*cfgPath)
			_ = service.Control(*cfgPath, "stop")
			_ = service.Control(*cfgPath, "uninstall")
			endHostedSessions()
			// A running connector whose config+binary were deleted is the worst possible
			// state: it keeps using stale in-memory credentials, can't be managed, and
			// looks "connected" while the server sees it offline. So guarantee the process
			// is gone before deleting anything — asking the service manager to stop it is
			// not the same as it being stopped. If we cannot, fail loudly and leave every
			// file intact so nothing is orphaned.
			if err := stopProcess(pid); err != nil {
				return fmt.Errorf(
					"the cheese connector is still running (pid %d) and could not be stopped; "+
						"nothing was removed — stop it and run this again", pid)
			}
			stopFootprintProcesses(footprint, !last)
			if err := removeFootprint(*cfgPath, home, last); err != nil {
				return err
			}
			if !last {
				fmt.Println("Execution profile removed. The shared connector binary and model login remain.")
				return nil
			}
			exe, err := os.Executable()
			if err != nil {
				return err
			}
			if err := removeSelf(exe); err != nil && !errors.Is(err, os.ErrNotExist) {
				return fmt.Errorf("remove binary %s: %w (delete it manually)", exe, err)
			}
			fmt.Println("cheesehost uninstalled — service, config, footprint, and binary removed.")
			return nil
		},
	})
	uninstall.Flags().BoolVar(&force, "force", false, "uninstall without asking, even with sessions running or rooms' work on disk")
	return uninstall
}

// removeFootprint deletes what one enrollment leaves on a machine: its config
// and the root its rooms were written under. With last set it is the machine's
// only enrollment, and the whole installation goes: the config directory and
// the footprint root, shared model files included.
//
// The footprint is the part that used to survive an uninstall. Nothing in the
// connector ever created it — the backend's launcher does, over the link — so
// removing the connector left gigabytes of session homes and package stores on
// a machine whose owner had just been told cheese was gone, with nothing left
// installed that knew how to find them.
func removeFootprint(cfgPath, home string, last bool) error {
	configDir := filepath.Dir(cfgPath)
	root := filepath.Join(home, config.Root(cfgPath))
	switch {
	case config.Profile(cfgPath) != "default":
		// A named profile owns both of its directories outright.
		for _, directory := range []string{configDir, root} {
			if err := removeTree(directory); err != nil {
				return fmt.Errorf("remove %s: %w", directory, err)
			}
		}
	case filepath.Clean(configDir) != filepath.Clean(config.Dir()):
		// --config can live beside files that belong to the machine's owner.
		for _, path := range []string{cfgPath, state.Path(cfgPath), filepath.Join(configDir, ".enrollment.lock"), filepath.Join(configDir, "localfs-grants.json"), filepath.Join(configDir, "cheese.log"), filepath.Join(configDir, "cheese.log.1")} {
			if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
				return err
			}
		}
		if err := removeEntries(root, sharedRootEntries); err != nil {
			return err
		}
	default:
		if err := removeEntries(configDir, sharedConfigEntries); err != nil {
			return err
		}
		if err := removeEntries(root, sharedRootEntries); err != nil {
			return err
		}
	}
	if !last {
		return nil
	}
	for _, directory := range []string{config.Dir(), filepath.Join(home, place.Root)} {
		if err := removeTree(directory); err != nil {
			return fmt.Errorf("remove %s: %w", directory, err)
		}
	}
	return nil
}

// What the default profile's directories hold on behalf of every enrollment:
// the other profiles, the connector binary, and the model installations
// and skill cache that no single enrollment owns.
var (
	sharedConfigEntries = map[string]bool{"profiles": true, "bin": true}
	sharedRootEntries   = map[string]bool{"profiles": true, "claude": true, "tools": true, "skill-bundles": true}
)

func removeEntries(directory string, keep map[string]bool) error {
	entries, err := os.ReadDir(directory)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if keep[entry.Name()] {
			continue
		}
		if err := removeTree(filepath.Join(directory, entry.Name())); err != nil {
			return fmt.Errorf("remove %s: %w", filepath.Join(directory, entry.Name()), err)
		}
	}
	return nil
}

func samePath(a, b string) bool {
	a, _ = filepath.Abs(a)
	b, _ = filepath.Abs(b)
	return a == b
}

// otherEnrollments reports whether an enrollment other than cfgPath's holds a
// credential on this machine.
func otherEnrollments(cfgPath string) bool {
	candidates, _ := filepath.Glob(filepath.Join(config.Dir(), "profiles", "*", "config.json"))
	candidates = append(candidates, config.DefaultPath())
	self, _ := filepath.Abs(cfgPath)
	for _, path := range candidates {
		if absolute, _ := filepath.Abs(path); absolute == self {
			continue
		}
		if cfg, err := config.Load(path); err == nil && cfg.Token != "" {
			return true
		}
	}
	return false
}

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

func warnScreens(cfgPath string) {
	if n := state.Screens(cfgPath); n > 0 {
		fmt.Printf("Note: %d running session(s) will be stopped.\n", n)
	}
}

func confirm(q string) bool {
	if !term.IsTerminal(int(os.Stdin.Fd())) {
		return false
	}
	fmt.Printf("%s [y/N]: ", q)
	line, _ := bufio.NewReader(os.Stdin).ReadString('\n')
	line = strings.ToLower(strings.TrimSpace(line))
	return line == "y" || line == "yes"
}

// noScreens is why `link connect` stops on a machine with no tmux to keep
// screens in.
func noScreens(err error) error {
	return fmt.Errorf("this machine cannot run the connector yet: %w\n"+
		"On Linux the connector places its own tmux when it starts; on a Mac, connect with the desktop app, which brings its own", err)
}
