# cheese

`cheese` is a **generic terminal-hosting mechanism**. You install one small
binary on a machine, log it in to a server, and from then on the server can open
**screens** on that machine and drive them — with no further client updates,
ever. The CLI carries **zero** knowledge of what those screens are for; all the
meaning lives on the server and in the scripts the server sends down.

It is self-contained: this directory builds a single static binary that depends
on nothing but a system `tmux` and a POSIX pty.

## The model

A screen is a program running in a terminal. The server reaches each screen
three independent ways:

1. **The raw screen channel** — the server attaches to a screen's live byte
   stream and reads/writes it directly (the "现场"): full-fidelity terminal in,
   keystrokes and resizes out. This is what a browser terminal rides on.

2. **The screen's own socket** — a `prompt` call carries text the server wants
   the hosted program to receive as input, and the host hands it to the socket
   the program bound for itself. Nothing about that depends on the terminal:
   not pane width, not TUI state, not a screen scrape. A call that cannot be
   served is answered with an error, so the server never mistakes silence for
   delivery.

3. **File staging and one-shot exec** — bytes written into a screen's workspace
   before they are referred to, and commands run on the machine itself for
   setup and health checks.

The host binary is a dumb, safe sandbox that offers exactly these affordances
and ascribes meaning to none of it. Read the code in `internal/` and you cannot
tell what it is used for — that is the point.

## Commands

Two groups mirror the two ideas — who this machine is, and whether it is
connected:

```
cheese auth login [server-url]   log this machine in (device flow); first login names it
cheese auth logout               forget the credential (disconnects first)

cheese link connect [server-url] connect (runs login first if needed)
cheese link disconnect           disconnect (warns if screens are running)
cheese link auto-connect         connect now and reconnect on every boot
cheese link no-auto-connect      disconnect and stop reconnecting on boot

cheese status                    login, connection and screen count at a glance
cheese prevent-sleep [on|off]    show or change idle-sleep prevention during AI work
cheese claude login              add a login of your own Claude Code for the platform
                                 (--login <id> logs one of them in again)
cheese claude status             each login, and whether it is good
cheese claude logout [id]        log one out (your own ~/.claude is untouched)
cheese api <operation> [args]    the server's full request/response API
cheese update                    update the binary to the latest published build
cheese uninstall                 remove the CLI entirely (service, config, binary)
```

Commands meet the user where they are: `link connect` starts the login flow if
the machine isn't logged in yet; `link disconnect` warns (and asks) when live
screens would be killed; every success message says what to do next. The server
URL is remembered after the first login — installers can pre-seed it, after
which no command ever needs a URL.

Sleep prevention defaults on and applies to all enrollment profiles on this
computer. The connector reads `machine.json` beside the default config every
five seconds and holds an idle-sleep assertion while the platform reports active
AI turns here, as session host or execution host. It releases the assertion when
the last turn ends or the setting is turned off. A failed platform read retains
the last known activity until a successful read. Linux skips this where
`systemd-inhibit` is unavailable. A Mac still sleeps with its lid closed on battery.

**Login is a device flow.** `cheese auth login` registers the machine, prints a
link, and blocks until a human opens it and approves. On approval the server
hands back a durable credential representing this device (it does not expire —
revoke it server-side). The credential is stored at
`~/.config/cheese/config.json`; both the long-running host and `cheese api` read
it, so a machine is configured once. How the user authenticates on that link is
entirely the server's business. A profile that so far only holds subscription
logins (the server says `enrolled: false` for its credential) runs the same flow
carrying that credential, and on approval keeps it: the same profile, credential
and machine id, now also running work.

**Self-contained tmux.** The host takes its tmux only from places it trusts:
the copy it placed itself (`<root>/runtime/tmux/bin`, which it places on Linux
when the system has none new enough), on a Mac the copy the desktop app ships
(`~/Library/Application Support/cheese/bin`), then the system's own
directories; never from the PATH it was started with. A link there counts only
when the file it leads to is in one of those places or in the nix store.
Sockets live in a private per-run directory either way.

**`cheese api`** mounts the server's OpenAPI (fetched live from
`<base>/openapi.json`) as subcommands, rebuilt each run so it never goes stale.
It is hidden from the top-level help; run `cheese api` to list operations and
`cheese api <op> -h` for one operation's generated help. Inside a session the
session's credential (`CHEESE_TOKEN`) is attached as `Authorization: Bearer …`,
so a call acts as that session's teammate; the machine's own device token opens
only the connector's channel and is never sent.

## Build

```bash
go build -o cheese .
# cross-compile (CGO-free) for the supported targets:
GOOS=linux  GOARCH=amd64 CGO_ENABLED=0 go build -o cheese-linux-amd64 .
GOOS=darwin GOARCH=arm64 CGO_ENABLED=0 go build -o cheese-darwin-arm64 .
```

Runtime needs `tmux` and a pty on Linux and macOS. Windows has neither: the
screens it hosts there (a member's own Claude Code, #2991) are background
processes it keeps by a small file each (`internal/procscreen`), adopted again
after a restart or an update, with no terminal to watch. It fetches Git for
Windows from the server at `link connect` and keeps itself running with a
per-user login entry. On every system it fetches a pinned Python from the
server whatever the system has (the musl build on a musl Linux, the embeddable
build on Windows), checks that it runs the platform's programs, and exports its
path as `CHEESE_PYTHON`: every program of the platform's on the machine runs on
it by that path, never on a python3 found on PATH — the `cheese` CLI a room
runs by name and the end-of-turn checkpoint that runs it, and pi's helpers on
the room's machine, included (pi's helpers fall back to the room's `python3`
only in an executor started by an earlier release, which names none). When it cannot be fetched or does not run, the
connector still connects (on Windows too) and tries again at the service's
next start, but until then no session starts on the machine and the server's
programs are refused, saying why (`CHEESE_NO_PYTHON`), which the connector's
log also has. The connector says why in the `hello` of every connection, so a
server sends it no screen's launch, and it refuses one itself, answering with
that reason; a screen whose terminal is still running is taken back all the
same, and only one that would have to be launched again is refused. Only when the system's
python3 is missing or older than 3.11,
as on every Mac, whose /usr/bin/python3 is 3.9, or does not answer within ten
seconds, is that Python also put first on PATH, so a room's `python3` is it; on
Windows every other PATH entry is kept as written, quotes included. That is decided again at every start, an
update in place included, so a machine whose own python3 has become new enough
finds it by name again.
