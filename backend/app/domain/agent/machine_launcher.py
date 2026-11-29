"""设备启动脚本里平台那一半：换哪个 harness 都一样的部分。

A device launcher is one shell script, and two different things are written in
it. One is this platform on somebody else's machine — where the session's home
and workdir are, the ``cheese`` CLI in it, the tunnel and the preview helper,
and the supervisor that owns them and the agent process. The other is one harness: which
binary, which version, which config files, how a conversation resumes.

Only the second changes with the harness, and until this module existed the two
were the same 559-line f-string inside ``harness/claude_code``. A second harness
could only start by copying it, and the copy would drift the way four native
tool lists drifted.

So the skeleton lives here and the harness fills four holes. They are named for
WHEN they run, because that is the only thing this side knows about them:

``configure``   after ``cheese-environment.py`` is on disk: the harness's own
                config files, written before anything can read them.
``credentials`` after the platform CLI is on disk. Like everything else the
                launch runs, and the session it starts, it runs on the
                machine's own search path, never on the room's ``.cheese``.
``prepare``     after ``cd`` into the workdir: find the binary, check its
                version, decide what resuming means, and leave the command in a
                shell variable.
``command``     that variable, named — ``"$AGENT"``. It is substituted into
                the supervisor's ``eval`` inside double quotes, so it has to
                be one shell word; a command spelled out here with quotes of
                its own would end the string it lands in.

The environment runner wraps whatever runs here (``CHEESE_ENVIRONMENT``), which
is why it is the supervisor's line and not a harness's: a project's setup and
startup scripts are the platform's promise about the machine, and they hold
whichever agent the room asked for.
"""

import hashlib
import json
from functools import cache
from pathlib import Path

from app.core.config import settings
from app.domain.agent import (
    environment_runner,
    forge_cli,
    machine_tunnel,
    package_mirrors,
    preview_tunnel,
    toolchain,
)
from app.domain.agent.launch import MachineLaunch, MachinePlace
from app.domain.agent.place import PLATFORM_PYTHON, machine_root, seat_name
from app.domain.agent.resource_cleanup import SESSION_TMP

# The launcher below spells the platform's own directory literally, because the
# script is one long shell string and a name threaded through sixty paths would
# be harder to read than the paths it stands for. The name is
# `place.footprint_root()`, and `test_the_launcher_installs_only_inside_the_footprint`
# reads every write point out of the rendered script and holds it to that name.

# Starts the tunnel helper, and does NOT return until the helper it started has
# bound a port. Prints that port and the helper's pid on stdout and nothing
# else; the caller exports the port as HTTPS_PROXY for the agent it is about to
# start, and stops that pid when it ends.
#
# The port belongs to the machine. Only its kernel knows which ports are free,
# so the helper binds port 0 and reports what it got. The
# backend used to derive one by hashing the room into a 2000-port window, and
# with ~50 rooms on one host two of them landed on the same number: the second
# helper died on EADDRINUSE, the first one answered the readiness check in its
# place, and the second room's `claude` sent everything it had — its model calls
# included — through the first room's helper, on the
# first room's credential. That is why "ready" here means the helper THIS run
# started wrote its port file while still alive, and never that something
# answers on a port.
#
# The wait is the point. `claude` reads HTTPS_PROXY once at startup and makes its
# first request (the login/profile check) immediately, so a helper that is merely
# "starting" loses that race and the screen boots looking unauthenticated. Bounded
# rather than unbounded: if it cannot bind in five seconds it is not going to, and
# hanging the launch would be a worse failure than a loud one.
#
# Every launch starts a helper of its own, and the launch that started it stops
# it when it ends (the launcher's `cleanup`): a helper lives exactly as long as
# the `claude` that dials it. A helper left to outlive its launch for a later
# one to take over was never stopped when no later launch came, and a session
# host collected them by the dozen — 67 on dev on 2026-10-06, 59 of them
# dialling an address that had stopped answering a day before. A start costs
# about 70 ms, measured on that host, once per launch rather than per turn.
#
# `nohup` is what makes the helper outlive this script, which returns as soon
# as the helper is up. Measured 2026-08-30 on the dev box: fifteen topics whose
# helper was gone and whose `claude` had been dialling a dead port for days.
# Their `cheese-tunnel.log` said `tunnel listening` at the timestamp of the
# last launch, so this script HAD started a helper; it simply did not outlive
# the tmux window that ran the script, whose process group is torn down —
# SIGHUP — the moment the script returns.
CHEESE_TUNNEL_UP = (
    """#!/bin/sh
# $1: this seat's directory, as the launcher builds it. Everything that says
# WHICH teammate the traffic is (--token-file below) or which process is this
# seat's is per seat, because a room may seat more than one agent. One shared
# helper carries one token: it stamps that token on every CONNECT it relays, so
# two seats behind it were both billed as whichever of them wrote the token
# file last — the other one's model silently replaced by that teammate's.
# The helper's CODE stays one file in the room's `.cheese`: it holds nothing.
SEATD="${1:-$HOME/.cheese}"
: """
    + PLATFORM_PYTHON
    + """
PIDF="$SEATD/cheese-tunnel.pid"
PORTF="$SEATD/cheese-tunnel.port"
LOG="$SEATD/cheese-tunnel.log"
NEWF="$PORTF.new.$$"
# Start a helper on port $1 and wait for it. Exit 0: it is alive and wrote its
# port file. 3: it exited, which is how a failed bind looks. 1: timed out.
# The wait runs in Python, NOT with bash's /dev/tcp: this script is invoked as
# `sh`, and dash has no /dev/tcp. Python is not an extra dependency here; the
# helper itself is written in it. Both run on the platform's (above).
start_helper() {
  rm -f "$NEWF"
  nohup "$CHEESE_PYTHON" "$HOME/.cheese/cheese-tunnel.py" \\
    --port "$1" --port-file "$NEWF" --url "$CHEESE_TUNNEL_URL" \\
    --token-file "$SEATD/cheese-tunnel.token" \\
    >>"$LOG" 2>&1 &
  NEWPID=$!
  "$CHEESE_PYTHON" - "$NEWPID" "$NEWF" <<'WAITPY'
import os, sys, time

pid, path = int(sys.argv[1]), sys.argv[2]


def alive():
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # An exited child the shell has not reaped yet still answers kill -0.
    try:
        with open("/proc/%d/stat" % pid) as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


deadline = time.monotonic() + 5.0
while time.monotonic() < deadline:
    if not alive():
        raise SystemExit(3)
    if os.path.exists(path):
        raise SystemExit(0)
    time.sleep(0.02)
raise SystemExit(1)
WAITPY
}
: >"$LOG"
start_helper 0
RC=$?
if [ "$RC" != 0 ]; then
  kill "$NEWPID" 2>/dev/null || true
  rm -f "$NEWF" "$PIDF"
  echo "cheese-tunnel-up: the tunnel helper did not come up; $LOG ends:" >&2
  tail -n 5 "$LOG" >&2
  exit 1
fi
# Printed from what THIS run started, never read back from the seat's files:
# every task the room's agent runs shares this seat's directory, and two of
# them launching in the same moment overwrite each other's files. A launch that
# read the pid back took the other's, stopped that helper under the other's
# running `claude` when it ended, and left its own running for good (dev,
# 2026-10-06: two launches at 19:21:55, one helper still running a week on).
PORT="$(cat "$NEWF")"
mv "$NEWF" "$PORTF"
echo "$NEWPID" > "$PIDF"
echo "$PORT $NEWPID"
"""
)


# Brings 运行环境预览's helper up, and does nothing at all until an agent has asked
# for a preview. The port file is that ask: `cheese serve` writes it and then runs
# this script, and every later launch re-runs it so a preview that was declared
# once survives a helper's death (a machine reboot, a killed process) without the
# agent having to declare it again.
#
# Adopt-if-alive only on the same cksum: the launcher rewrites cheese-preview.py
# on every launch, so a shipped fix would otherwise never reach a machine whose
# helper is still running — it would keep serving the old code indefinitely
# with nothing looking wrong.
#
# No readiness wait here (unlike the tunnel's): nothing on this machine is
# blocked on the tunnel being up. The one caller that needs it up — `cheese serve`
# declaring the preview — waits on the BACKEND side, where the helper's arrival is
# actually observable.
CHEESE_PREVIEW_UP = (
    """#!/bin/sh
# $1, optional: the port.
# `cheese serve`
# passes it and nothing else does, which is what keeps the file layout of the
# preview helper entirely inside the launcher — the CLI knows only this script.
PORTF="$HOME/.cheese/cheese-preview.port"
PIDF="$HOME/.cheese/cheese-preview.pid"
STAMPF="$HOME/.cheese/cheese-preview.stamp"
if [ -n "$1" ]; then
  printf '%s\\n' "$1" > "$PORTF.tmp" && mv "$PORTF.tmp" "$PORTF"
fi
[ -s "$PORTF" ] || exit 0
[ -n "${CHEESE_PREVIEW_URL:-}" ] || exit 0
WANT="$(cksum "$HOME/.cheese/cheese-preview.py" 2>/dev/null | cut -d" " -f1)"
HAVE="$(cat "$STAMPF" 2>/dev/null || true)"
PID="$(cat "$PIDF" 2>/dev/null || true)"
if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
  if [ -n "$WANT" ] && [ "$WANT" = "$HAVE" ]; then
    exit 0
  fi
  kill "$PID" 2>/dev/null || true
fi
# The helper is the platform's, on its Python, checked here before it is
# started in the background, where a missing one would go unsaid.
: """
    + PLATFORM_PYTHON
    + """
"$CHEESE_PYTHON" "$HOME/.cheese/cheese-preview.py" \\
  --url "$CHEESE_PREVIEW_URL" \\
  --token-file "$HOME/.cheese/cheese-preview.token" \\
  --port-file "$PORTF" \\
  >"$HOME/.cheese/cheese-preview.log" 2>&1 &
echo $! > "$PIDF"
printf '%s\\n' "$WANT" > "$STAMPF"
"""
)


def toolchain_fetcher() -> str:
    """Place the room's toolchain (`toolchain.PLACEMENTS`) on this machine, once
    per machine.

    These are capabilities, not dependencies — a room that never writes a
    document needs none of the document tools, and a search without ripgrep
    falls back to git — so nothing here may fail a launch or delay one. It runs
    detached behind a directory lock, and a room that asks for pandoc while the
    fetch is still running finds it missing and says so, which is the honest
    answer and the one `skills/documents` now gives.

    Under $REAL_HOME, not the session home: the tools belong to the MACHINE.
    Every room on it shares one copy, and the copy outlives any of them. The
    version is in the path for the same reason claude's pin is — a bump lands
    beside the old one and is fetched on the next launch, with no
    re-provisioning and nothing to uninstall.

    TYPST_FONT_PATHS, and deliberately NOT TYPST_IGNORE_SYSTEM_FONTS. Ours are
    found first either way (typst resolves --font-path before system fonts), so
    ignoring the machine's own fonts would only take away faces a user
    legitimately has. Which family a document names is the skill's business,
    not an environment variable's.
    """
    fonts_pin = toolchain.fonts_pin()
    places = "\n".join(
        f"cheese_place {tool} {version} {kind} {name}"
        for tool, version, kind, name in toolchain.PLACEMENTS
    )
    fetcher = f"""#!/bin/sh
  case "$(uname -m)" in
    x86_64|amd64) _tarch=x64 ;;
    aarch64|arm64) _tarch=arm64 ;;
    *) exit 0 ;;
  esac
  # Git Bash on Windows reports MINGW64_NT-<version>. There a binary is found
  # and linked by its .exe name, and `ln` is a hard link: an MSYS symlink is a
  # copy unless the machine allows real ones, and a copy of pandoc is 230MB.
  _exe=""
  _ln="ln -sf"
  case "$(uname -s)" in
    Darwin) _tos=darwin ;;
    MINGW*|MSYS*|CYGWIN*) _tos=windows; _exe=.exe; _ln="ln -f" ;;
    *) _tos=linux ;;
  esac
  _tplat="$_tos-$_tarch"
  mkdir -p "$CHEESE_TOOLCHAIN/bin" || exit 0
  # `mkdir` is the lock: it is atomic on every filesystem a machine might use,
  # and two rooms starting at once must not both pull 111MB. A stale lock costs
  # the next launch a retry, never a wedged room, because nothing waits on this.
  mkdir "$CHEESE_TOOLCHAIN/.fetching" 2>/dev/null || exit 0
  trap 'rmdir "$CHEESE_TOOLCHAIN/.fetching" 2>/dev/null' EXIT INT TERM

  cheese_place() {{
    # tool version kind name
    _dest="$CHEESE_TOOLCHAIN/$1/$2"
    if [ "$3" = font ]; then
      _dest="$CHEESE_TOOLCHAIN/fonts/{fonts_pin}"
      [ -s "$_dest/$4" ] && return 0
    elif [ "$3" = tree ]; then
      {{ [ -x "$_dest/bin/$4" ] || [ -x "$_dest/$4$_exe" ]; }} && return 0
    else
      if [ -x "$_dest/$4$_exe" ]; then
        $_ln "$_dest/$4$_exe" "$CHEESE_TOOLCHAIN/bin/$4$_exe"
        return 0
      fi
    fi
    _work="$CHEESE_TOOLCHAIN/.part.$1"
    rm -rf "$_work"
    mkdir -p "$_work" || return 0
    if ! curl -fsSL --retry 3 --retry-delay 2 -m 900 \\
        "${{CHEESE_API%/}}/connector/toolchain/$1/$_tplat/artifact" \\
        -o "$_work/a"; then
      rm -rf "$_work"
      return 0
    fi
    mkdir -p "$_dest" || {{ rm -rf "$_work"; return 0; }}
    if [ "$3" = font ]; then
      mv "$_work/a" "$_dest/$4"
      rm -rf "$_work"
      return 0
    fi
    # A tree is kept whole, minus the archive's one top directory, and found
    # through PATH (`toolchain_block`) rather than linked: node's npm and npx
    # reach their modules by a path relative to themselves. The rename is one
    # step, so a half-unpacked tree is never what a room sees.
    if [ "$3" = tree ]; then
      mkdir "$_work/x" || {{ rm -rf "$_work"; return 0; }}
      ( cd "$_work/x" \\
        && {{ tar -xf ../a 2>/dev/null || unzip -q ../a 2>/dev/null; }} ) \\
        || {{ rm -rf "$_work"; return 0; }}
      _top="$(find "$_work/x" -mindepth 1 -maxdepth 1 -type d 2>/dev/null \\
        | head -n 1)"
      if [ -z "$_top" ]; then
        rm -rf "$_work"
        return 0
      fi
      rm -rf "$_dest"
      mv "$_top" "$_dest" || {{ rm -rf "$_work"; return 0; }}
      rm -rf "$_work"
      return 0
    fi
    # A raw artifact is the binary itself (agent-browser ships one per
    # platform), so there is nothing to unpack.
    if [ "$3" = raw ]; then
      chmod +x "$_work/a" 2>/dev/null || true
      mv "$_work/a" "$_dest/$4$_exe" || {{ rm -rf "$_work"; return 0; }}
      rm -rf "$_work"
      $_ln "$_dest/$4$_exe" "$CHEESE_TOOLCHAIN/bin/$4$_exe"
      return 0
    fi
    # The archive's inside is the vendor's business and it changes between
    # releases, so the binary is found by name rather than by a path spelled
    # out here. tar reads .tar.gz and .tar.xz; macOS pandoc ships a zip.
    ( cd "$_work" && tar -xf a 2>/dev/null ) \\
      || ( cd "$_work" && unzip -q a 2>/dev/null ) \\
      || {{ rm -rf "$_work"; return 0; }}
    _found="$(find "$_work" -type f -name "$4$_exe" 2>/dev/null | head -n 1)"
    if [ -z "$_found" ]; then
      rm -rf "$_work"
      return 0
    fi
    chmod +x "$_found" 2>/dev/null || true
    mv "$_found" "$_dest/$4$_exe" || {{ rm -rf "$_work"; return 0; }}
    rm -rf "$_work"
    $_ln "$_dest/$4$_exe" "$CHEESE_TOOLCHAIN/bin/$4$_exe"
  }}

{places}
"""
    return fetcher


def toolchain_block() -> str:
    fonts_pin = toolchain.fonts_pin()
    fetcher = toolchain_fetcher()
    return f"""CHEESE_TOOLCHAIN="$REAL_HOME/${{CHEESE_PROFILE_ROOT:-.cheese}}/toolchain"
export CHEESE_TOOLCHAIN
export PATH="$CHEESE_TOOLCHAIN/bin:$PATH"
# Node goes AFTER the machine's own PATH: a member's computer that has a node
# keeps using it, and ours is only there for a machine that has none.
export PATH="$PATH:{toolchain.node_path()}"
export TYPST_FONT_PATHS="$CHEESE_TOOLCHAIN/fonts/{fonts_pin}"
# The fetch runs as the machine's owner, so it is written to, and run from, the
# machine's toolchain directory, which no room's sandbox can write (it is shown
# read-only there), never the room's `$HOME/.cheese`. Written aside and moved
# into place, so a launch beside this one runs the whole of one or the other.
if [ -n "${{CHEESE_API:-}}" ] && mkdir -p "$CHEESE_TOOLCHAIN" 2>/dev/null; then
  cat > "$CHEESE_TOOLCHAIN/.fetch.$$" <<'TOOLCHAIN'
{fetcher}TOOLCHAIN
  chmod +x "$CHEESE_TOOLCHAIN/.fetch.$$"
  mv -f "$CHEESE_TOOLCHAIN/.fetch.$$" "$CHEESE_TOOLCHAIN/.fetch"
  # `( cmd & )` — a double fork, and the parentheses are the whole point.
  # The fetch belongs to the machine rather than the session that first needed it.
  # The inner `&` runs it beyond the short-lived subshell, and `nohup` keeps it
  # independent of the terminal. It can finish or stop with the machine without
  # sending either outcome to a room.
  ( nohup "$CHEESE_TOOLCHAIN/.fetch" </dev/null >/dev/null 2>&1 & )
fi
"""


def state_dir(project_id, resource_id, harness: str, agent_handle: str) -> str:
    """一个 harness 在那台机器上放 state 的地方，写成连接器认的那种路径。

    The literal ``$HOME`` is the connector's to expand, to the MACHINE OWNER's
    home: a session's own home is rebuilt whenever its screen is, and what lives
    here — the journal, the record of which inputs were already accepted, the
    identity of the socket derived from this very string — has to outlive that.

    One formula, because two ends read it: the channel writes it down, and
    whatever reaches the session later derives the socket from the same string.
    Two copies of this is how four native-tool lists happened.
    """
    return (
        f"{machine_root()}/harness/{project_id}/{resource_id}/{harness}/"
        + hashlib.sha256(agent_handle.encode()).hexdigest()
    )


def screen_launch(
    place: MachinePlace,
    spec: MachineLaunch,
    *,
    token: str,
) -> tuple[list[str], dict[str, str]]:
    """一次设备启动的两半，合到一起：``(command, env)``。

    The channel says where, the harness said what, and this is the one place
    the two meet — so that a test can reach the same result a device gets
    without standing one up, rather than re-deriving the composition and then
    agreeing with itself.
    """
    return (
        [
            "bash",
            "-lc",
            launch_script(
                configure=spec.configure,
                credentials=spec.credentials,
                prepare=spec.prepare,
                command=spec.command,
            ),
        ],
        {**screen_env(place, token=token), **spec.env},
    )


def screen_env(
    place: MachinePlace,
    *,
    token: str,
) -> dict[str, str]:
    """一个会话环境里平台那一半：换哪个 harness 都一样的那些变量。

    The session takes ONE environment and both halves have to be in it, so a
    channel merges what the harness answered onto this. Everything here is read
    by the script above or by the ``cheese`` CLI — never by a particular agent
    binary.
    """
    env = {
        "CHEESE_TOKEN": token,
        "CHEESE_HOME": place.home,
        "CHEESE_WORK": place.workdir,
    }
    if place.homes:
        # Where the machine's rooms are: the session is kept to its own
        # (`remote_execution/namespace._keep_only`).
        env["CHEESE_HOMES"] = place.homes
    if place.store:
        # Absent rather than empty, for the reason spelled out below: a screen
        # with no project (a probe, a fixture) has no project store, and the
        # launcher must not point a package manager at `.cheese/store/`.
        env["CHEESE_STORE"] = place.store
    # `CHEESE_API` is the backend root as-is: it maps 1:1 onto it (see
    # settings.connector_public_base) and every route is bare since #370 step 2,
    # so the CLI's base IS that base. Appending another `/api` was right only
    # while the 2.0 routes carried their own prefix; afterwards it injected
    # `<origin>/api/api` and every `cheese` command in a sandbox 404'd.
    #
    # Absent rather than empty. A screen with no topic (a probe, a fixture) has
    # no `cheese` CLI context to give, and an empty value is not the same answer
    # as no value: the launcher and the CLI both branch on whether the variable
    # is set at all.
    for name, value in (
        ("CHEESE_API", place.api_base),
        ("CHEESE_PROJECT", place.project_id),
        ("CHEESE_TOPIC", place.topic_id),
        ("CHEESE_AUTHOR", place.agent_handle),
    ):
        if value:
            env[name] = value
    # This seat's name inside the session home: the same one `place.seat_dir`,
    # the launcher file, the runner's state directory and the harness's own
    # seat directory are named by, all derived from the seat's key
    # (`place.seat_key`). The launcher puts the seat's own files — the tunnel
    # helper's credential above all — under it, because one credential cannot
    # serve two sessions. A task's session is a seat of its own beside its
    # room's: keyed by the handle alone, every task the room's agent ran wrote
    # its credential into one file, and each running task's helper then
    # stamped whichever task launched last on its CONNECTs (dev, 2026-10-13:
    # five running sessions of one room on another task's credential).
    # Not gated on truth: an empty handle hashes to a name of its own, which is
    # what keeps the room's own seat out of a teammate's directory.
    env["CHEESE_SEAT"] = seat_name(place.seat or place.agent_handle)
    if place.execution_target is not None:
        env["CHEESE_EXECUTION_TARGET"] = json.dumps(place.execution_target)
    if place.project_id:
        # The platform commits; who a commit is BY is not fixed here. A task's
        # checkout sets its own author (`cheese worktree`, from the git route's
        # `author`), and an author in the environment would override it; the
        # launch script gives the seat the teammate as the default beneath it.
        env["GIT_COMMITTER_NAME"] = "芝士"
        env["GIT_COMMITTER_EMAIL"] = "cheese@zhishi.local"
    return env


@cache
def _shipped_sources() -> tuple[str, str, str, str, str]:
    """The five programs the launcher carries, read from disk once per process.

    They are shipped by reading each module's own bytes rather than by keeping a
    second copy here: they are real, linted, unit-tested modules precisely so
    there is only one version of them to be wrong. What was wrong was doing it
    on every launch: `sandbox/cheese` alone is 376 KiB, and reading it lands on
    the request that happens to start a screen — production's stall board has
    two 130-140 ms stalls whose whole stack is `read_text` under
    `machine_launcher.screen_launch`, one in `open` and one in `decode`.

    A file on disk does not change under a running process: these are the
    image's own code, baked at build time. A test that edits one has to start a
    new process to be testing the new bytes, which is what shipping it means.
    """
    return (
        (Path(__file__).resolve().parents[3] / "sandbox" / "cheese").read_text(
            encoding="utf-8"
        ),
        Path(forge_cli.__file__).read_text(),
        Path(environment_runner.__file__).read_text().rstrip("\n") + "\n",
        Path(machine_tunnel.__file__).read_text().rstrip("\n") + "\n",
        Path(preview_tunnel.__file__).read_text().rstrip("\n") + "\n",
    )


def launch_script(
    *,
    configure: str = "",
    credentials: str = "",
    prepare: str = "",
    command: str,
) -> str:
    """The launcher a device runs, with this harness's four holes filled.

    Every value the harness needs beyond these reaches it as environment: the
    channel builds one environment for the session and both halves read it.
    """
    cli_source, forge_source, environment_helper, tunnel_helper, preview_helper = (
        _shipped_sources()
    )
    tunnel_up = CHEESE_TUNNEL_UP
    preview_up = CHEESE_PREVIEW_UP
    toolchain = toolchain_block()
    # What this script itself downloads — the toolchain, and the project's own
    # dependencies when `prepare` runs them — goes to a domestic mirror where one
    # answers. The room's agent inherits a different environment, built on the
    # machine by the executor (`bootstrap.prepared`), which applies the same
    # policy there; this one is the launch's own share of it.
    #
    # The store is named only once it exists (`CSLIVE`): until then the
    # variable still holds the backend's literal `$HOME`, a path no program
    # should make.
    mirror_env = package_mirrors.shell(
        package_mirrors.configuration(settings), '"${CSLIVE:+$CS}"'
    )
    return f"""set -e
# The search path this script and the session it starts run on, built here
# and never inherited: the PATH a connector is started with is its owner's
# (Homebrew, nix, pyenv, a `.venv/bin`, entries relative to the working
# directory), and any of it may lead into a place a room's sandbox can write,
# while all of this runs outside that sandbox as the machine's owner. First the
# directories the connector names (`CHEESE_RUNTIME_PATH`), kept only where they
# are under its own `runtime` (it links a tmux it found elsewhere into one of
# those, `terminal.exposeTmux`, and its Python where the system has none new
# enough, `devenv`), and those it places its other programs in (git, tmux,
# bubblewrap); then the system's own. Those are NixOS's system
# profile where there is one, `/usr/local` where it exists outside macOS
# (root's, by the FHS; Homebrew's on a Mac), and `/usr/bin`, `/bin`,
# `/usr/sbin`, `/sbin`. Nothing is looked up until this path is whole: whether
# this is a Mac is read off its files. The connector runs on the same path
# (`runtimepath.Path`). Windows has no sandbox for a room, so nothing there is kept
# apart and its launch keeps the connector's PATH, where the connector put the
# Python and the Git Bash it placed.
if [ "${{OS:-}}" != Windows_NT ]; then
  _cheese_runtime="$HOME/${{CHEESE_PROFILE_ROOT:-.cheese}}/runtime"
  PATH=/usr/bin:/bin:/usr/sbin:/sbin
  if [ ! -d /System/Library/CoreServices ] && [ ! -x /usr/bin/sw_vers ]; then
    [ ! -d /usr/local/bin ] || PATH="/usr/local/bin:$PATH"
    [ ! -d /usr/local/sbin ] || PATH="/usr/local/sbin:$PATH"
  fi
  [ ! -d /run/current-system/sw/bin ] || PATH="/run/current-system/sw/bin:$PATH"
  PATH="$_cheese_runtime/git/bin:$_cheese_runtime/tmux/bin:$_cheese_runtime/bubblewrap:$PATH"
  _cheese_front=""
  _cheese_ifs="$IFS"
  IFS=:
  set -f
  for _cheese_dir in ${{CHEESE_RUNTIME_PATH:-}}; do
    case "$_cheese_dir" in
      */../* | */..) ;;
      "$_cheese_runtime"/*) _cheese_front="${{_cheese_front:+$_cheese_front:}}$_cheese_dir" ;;
    esac
  done
  set +f
  IFS="$_cheese_ifs"
  PATH="${{_cheese_front:+$_cheese_front:}}$PATH"
  export PATH
  unset _cheese_runtime _cheese_front _cheese_ifs _cheese_dir
fi
# A session the platform capped runs in a systemd scope of its own, under that
# cap (#1544). tmux puts each pane in a scope under the user manager, outside
# the connector's unit, so a limit on the connector reaches no session; without
# this, one session filling the machine took every other room into swap with
# it. The script re-runs itself inside the scope once, which the marker says.
# A machine that cannot make a user scope runs the session as before, and says
# so in its log. Either way the session is the kernel's first choice when
# memory runs out: a process that inherited an exempt score is never killed at
# its cap, it only stalls there (measured under a -1000 parent, 2026-10-01).
if [ -n "${{CHEESE_SESSION_MEMORY_MAX:-}}" ] && [ -z "${{CHEESE_SESSION_SCOPE:-}}" ] \\
  && [ -f "$0" ]; then
  export CHEESE_SESSION_SCOPE=1
  {{ echo 500 > /proc/self/oom_score_adj; }} 2>/dev/null || :
  if command -v systemd-run >/dev/null 2>&1 \\
    && systemd-run --user --scope --quiet true >/dev/null 2>&1; then
    exec systemd-run --user --scope --quiet \\
      -p MemoryMax="$CHEESE_SESSION_MEMORY_MAX" -p MemorySwapMax=0 -- bash "$0"
  fi
  echo "cheese: no user systemd scope here; the session runs without its memory cap" >&2
fi
# CHEESE_HOME/CHEESE_WORK arrive with a LITERAL "$HOME/..." placeholder (the
# server cannot know the device user's home). Substitute the REAL home first —
# treating it as a relative path only worked by accident from a writable cwd
# (a fresh service cwd of / made mkdir die with "cannot create '$HOME'").
# POSIX-only from here: the connector's tmux joins argv with spaces and
# re-parses through /bin/sh (dash on Debian/Ubuntu) — bashisms die silently.
REAL_HOME="$HOME"
# The search path built above, before anything is put in front of it: the
# Keychain lookup (`device_launch._OWN_LOGIN_CREDENTIALS`) runs on it alone.
REAL_PATH="$PATH"
# The platform's own programs here (the runner, the executor's client, the
# hooks, the helpers below) run on the Python the connector placed, by path:
# the `python3` a search path finds is the owner's, may sit in a home this
# session is kept from, or in the room's home. A machine with none placed
# starts nothing.
: {PLATFORM_PYTHON}
# The commands that start on it name the variable, not its value: they are
# read as shell again (the supervisor's `eval`, the runner's `sh -c`), and a
# path holding a `$` or a quote would otherwise be read as more than a path.
export CHEESE_PYTHON
# The machine's own search path, before anything is put in front of it: the
# Keychain lookup (`device_launch._OWN_LOGIN_CREDENTIALS`) runs on it alone.
REAL_PATH="$PATH"
# Bash exposes this clock without spawning date. Other shells skip diagnostics.
# Append across relaunches; only phase names and timestamps enter this file.
# The same marks of THIS launch also travel to the runner in its environment
# (`CHEESE_LAUNCH_MARKS`), which reports them to the platform's log with its own
# (`claude_code.runner.Runner.launch_timing`): the file is the room's and keeps
# every launch, this variable is reset here and holds only this one.
CHEESE_LAUNCH_MARKS=""
cheese_launch_phase() {{
  [ -n "${{EPOCHREALTIME:-}}" ] || return 0
  export CHEESE_LAUNCH_MARKS="${{CHEESE_LAUNCH_MARKS:-}}$EPOCHREALTIME $1;"
  [ -d "$REAL_HOME/${{CHEESE_PROFILE_ROOT:-.cheese}}/launch" ] || return 0
  printf '%s %s\\n' "$EPOCHREALTIME" "$1" \\
    >> "$REAL_HOME/${{CHEESE_PROFILE_ROOT:-.cheese}}/launch/$CHEESE_TOPIC.timing" 2>/dev/null || :
}}
cheese_launch_phase started
CH="${{CHEESE_HOME:?Cheese session home is required}}"
CW="${{CHEESE_WORK:?Cheese work directory is required}}"
case "$CH" in "\\$HOME"*) CH="$REAL_HOME${{CH#\\$HOME}}";; esac
case "$CW" in "\\$HOME"*) CW="$REAL_HOME${{CW#\\$HOME}}";; esac
# Every room of this project on this machine installs the same lockfile, so
# point the package managers at one store outside any room's HOME. uv and pnpm
# then HARDLINK out of it instead of copying, which they can only do while the
# store and the tree share a filesystem — `.cheese/store` and `.cheese/work`
# both hang off the machine's own home, so they do by construction and there is
# nothing to check at runtime. The last two hardlink nothing and are here for
# the plainer half of the saving: not downloading the same archive again.
#
# `uv-python` is the exception in this list and the one a cleanup must not
# touch: it is not a cache but the INTERPRETER a venv points at. `.venv/bin/python`
# is an absolute symlink into it and `pyvenv.cfg`'s `home =` names it, so
# deleting it leaves every venv in the project pointing at nothing until a plain
# `uv run` rebuilds them. Sweeping `uv-cache` costs a download; sweeping
# `uv-python` breaks rooms until they repair themselves.
#
# Nothing here needs HOME to have been swapped yet, only REAL_HOME.
#
# `mkdir` guarded because `set -e` is in force and nothing here is worth failing
# a launch over — a store that cannot be made leaves every tool on its own
# default, which is exactly where they were before this existed. A project that
# sets any of these itself still wins: `cheese-environment.py` layers the room's
# configured variables over the inherited environment, not under it.
CS="${{CHEESE_STORE:-}}"
case "$CS" in "\\$HOME"*) CS="$REAL_HOME${{CS#\\$HOME}}";; esac
if [ -n "$CS" ] && mkdir -p "$CS" 2>/dev/null; then
  export UV_CACHE_DIR="$CS/uv-cache"
  export UV_PYTHON_INSTALL_DIR="$CS/uv-python"
  # pnpm 11 and later read only `pnpm_config_*`; pnpm 10 and older only
  # `npm_config_*`. Both name the one store, so either version lands in it.
  export npm_config_store_dir="$CS/pnpm-store"
  export pnpm_config_store_dir="$CS/pnpm-store"
  export npm_config_cache="$CS/npm-cache"
  export PIP_CACHE_DIR="$CS/pip-cache"
  # Re-export it RESOLVED. What arrived carries a literal `$HOME` the backend
  # could not expand, and `cheese-environment.py` reads this variable to find
  # the prefix it installs the project's tools into — a program that gets
  # "$HOME/.cheese/store/..." as a path would make a directory called `$HOME`.
  export CHEESE_STORE="$CS"
  CSLIVE=1
fi
{mirror_env}
export HOME="$CH" CHEESE_WORK="$CW"
mkdir -p "$HOME" "$CHEESE_WORK"
# Canonicalize to absolutes (resolve symlinks) so nothing depends on cwd —
# a tmux-hosted agent runs from a fresh server with a cwd of its own.
export HOME="$(cd "$HOME" && pwd -P)"
export CHEESE_WORK="$(cd "$CHEESE_WORK" && pwd -P)"
# Where the machine's rooms are, as the platform says (`MachinePlace.homes`):
# the session is kept to its own room among them
# (`remote_execution/namespace._keep_only`), and only when its home is one of
# them. A home outside it (a probe, a fixture) is kept apart from its room's
# other seats only.
unset CHEESE_HOMES_ROOT
CHS="${{CHEESE_HOMES:-}}"
case "$CHS" in "\$HOME"*) CHS="$REAL_HOME${{CHS#\$HOME}}";; esac
if [ -n "$CHS" ] && [ -d "$CHS" ]; then
  CHS="$(cd "$CHS" && pwd -P)"
  case "$HOME/" in "$CHS"/*) export CHEESE_HOMES_ROOT="$CHS" ;; esac
fi
# The session's temporary files go where the system keeps those it keeps on
# disk (`/var/tmp`), one directory per room that its cleanup removes with it.
# The machine's `/tmp` is often a tmpfs: what a session leaves there is memory
# nothing can reclaim, and a room that ends leaves it behind. `/var/tmp` is
# every account's, so the rooms sit under a directory only this one owns;
# one somebody else made, or a link, leaves the session on the system default.
# Short, because programs make sockets in TMPDIR and a path stops at 108 bytes.
# The session is kept to its own room's among them, as to its own room
# (`remote_execution/namespace._keep_only`, `CHEESE_TMPS_ROOT`).
unset CHEESE_TMPS_ROOT
TB="{SESSION_TMP}/cheese-$(id -u)"
TD="$TB/${{CH##*/}}"
# Not on Windows, where Git Bash's `/var/tmp` sits inside its own install and
# the system's temporary directory is already the account's.
if [ "${{OS:-}}" != Windows_NT ] \
    && mkdir -p -m 700 "$TB" 2>/dev/null && [ ! -L "$TB" ] && [ -O "$TB" ] \
    && mkdir -p "$TD" 2>/dev/null; then
  export TMPDIR="$TD" CHEESE_TMPS_ROOT="$TB"
fi
# With the stores redirected above, the copies these tools left in the room's
# own HOME are read by nothing. Reclaim them — a room created before the store
# existed holds them until it is retired, and nothing retires an idle room.
#
# What that is worth is not uniform, measured 2026-09-17:
#
#   ~/.npm/_cacache   792MiB   100% reclaimed
#   ~/.cache/pip      240MiB   100% reclaimed
#   ~/.cache/uv       1.5GiB    12% reclaimed
#   pnpm store        3.0GiB     2% reclaimed
#
# The first two are download caches that nothing links to, so every byte comes
# back. uv's and pnpm's are content-addressed stores the install HARDLINKS out
# of: 98% of their bytes are also in a `.venv`/`node_modules` that stays, so
# deleting them drops a link count and frees nothing. Swept anyway — the
# remainder is real and nothing can break — but not free either: the next
# install in that room re-resolves and re-fetches whatever the shared store has
# not seen. Once per room.
#
# NOT `$HOME/.local/share/uv`, nor its Darwin twin. That holds the managed
# INTERPRETER, which a venv reaches by absolute symlink with `pyvenv.cfg`'s
# `home =` naming it; deleting it leaves every venv in the room pointing at
# nothing until a plain `uv run` rebuilds them.
#
# Two guards, and the second is the load-bearing one. CSLIVE says the redirect
# above actually happened — without it these directories are still the live
# ones. `$HOME != $REAL_HOME` says we are in a room at all, and not standing in
# the machine owner's own home, which is whose `~/.cache` this would be.
#
# Detach this cleanup for the same reason as the toolchain fetch below: it
# belongs to the machine rather than the session that triggered it.
if [ -n "${{CSLIVE:-}}" ] && [ "$HOME" != "$REAL_HOME" ]; then
  if [ "$(uname -s)" = Darwin ]; then
    ( nohup rm -rf "$HOME/Library/Caches/uv" "$HOME/Library/Caches/pip" \\
        "$HOME/.npm/_cacache" "$HOME/Library/pnpm/store" \\
        </dev/null >/dev/null 2>&1 & )
  else
    ( nohup rm -rf "$HOME/.cache/uv" "$HOME/.cache/pip" \\
        "$HOME/.npm/_cacache" "$HOME/.local/share/pnpm/store" \\
        </dev/null >/dev/null 2>&1 & )
  fi
fi
# The platform's own directory inside the session home. It used to be
# $HOME/.claude — the platform squatting in one harness's directory, which
# read as deliberate to everyone who came after it. A harness that wants a
# directory of its own makes it in `configure`.
mkdir -p "$HOME/.cheese"
# This seat's own directory, the one `place.seat_dir` names: a room may seat
# several agents, and the tunnel helper is a CREDENTIAL, not a room amenity. It
# stamps the scoped token from `--token-file` onto every CONNECT it relays, and
# the meter reads the seat — and therefore the model — off that token. One
# helper for a room that seats two teammates was therefore one credential for
# both: whichever launched last overwrote the token file, and BOTH seats' turns
# ran as that teammate, on that teammate's model.
# CHEESE_SEAT is the seat's name — the same one the launcher file, the runner's
# state directory and `seat_dir` are named by. `shared` is only for a launch
# environment from before this variable existed, where the room seats what the
# old shape could serve: one agent.
SEATD="$HOME/.cheese/seats/${{CHEESE_SEAT:-shared}}"
mkdir -p "$SEATD"
# Who this seat's commits are by when nothing closer says: the teammate. A
# task's checkout names its own author in its own config, which this file sits
# under; an author in the environment would sit over it. Per seat, because the
# seats of a room share one HOME. The session's own ~/.gitconfig still applies.
if [ -n "${{CHEESE_PROJECT:-}}" ] && [ -n "${{CHEESE_AUTHOR:-}}" ]; then
  printf '[include]\\n\\tpath = %s/.gitconfig\\n[user]\\n\\tname = %s\\n\\temail = %s@agent.cheese.local\\n' \\
    "$HOME" "$CHEESE_AUTHOR" "$CHEESE_AUTHOR" > "$SEATD/gitconfig"
  export GIT_CONFIG_GLOBAL="$SEATD/gitconfig"
fi
cat > "$HOME/.cheese/cheese-environment.py" <<'CHEESE_ENV_PY'
{environment_helper}CHEESE_ENV_PY
{configure}# Ship the platform CLI with the launcher over the existing device
# connection. A separate public HTTP download added 0.39-1.24s to measured
# launches and could block each launch for its 10s timeout.
cat > "$HOME/.cheese/cheese" <<'CHEESE_PLATFORM_CLI'
{cli_source}CHEESE_PLATFORM_CLI
chmod +x "$HOME/.cheese/cheese"
cat > "$HOME/.cheese/gh" <<'CHEESE_FORGE_CLI'
{forge_source}CHEESE_FORGE_CLI
cp "$HOME/.cheese/gh" "$HOME/.cheese/fj"
chmod +x "$HOME/.cheese/gh" "$HOME/.cheese/fj"
cat > "$HOME/.cheese/cheese-tunnel.py" <<'TUNNELPY'
{tunnel_helper}TUNNELPY
# Nothing that runs outside the room's sandbox — this script, which runs as the
# machine's owner, and the session it starts, Claude Code and whatever it runs
# on the host — looks a program up in the room's `$HOME/.cheese`: the sandbox
# can write it, and a `cat`, `git` or `python3` put there would run as the
# owner. The room's commands find the platform's CLIs in the executor's release
# (`bootstrap.prepared`), inside the sandbox. A hole that puts a directory in
# front of the session's PATH alone, one no room can write, adds it to
# `SESSION_PATH`.
SESSION_PATH=""
{toolchain}cheese_launch_phase files_written
{credentials}\
# The tunnel helper, the one way a launch that rides the meter reaches it.
# Written on EVERY launch, token included: the helper re-reads the
# token per connection, so replacing this file is how a refreshed credential
# reaches a still-running helper (#385's shape, one layer down).
if [ -n "${{CHEESE_TUNNEL_URL:-}}" ]; then
  # Use the place-scoped CONNECT credential. CHEESE_TOKEN can have project
  # scope; the machine OAuth ticket is never a tunnel credential. A missing
  # CONNECT token must not fall back to either one.
  # Into THIS SEAT's directory: the token names the teammate, and the meter
  # reads the model off it (see $SEATD above).
  cat > "$SEATD/cheese-tunnel.token.tmp" <<TUNNELTOK
$CHEESE_CONNECT_TOKEN
TUNNELTOK
  chmod 600 "$SEATD/cheese-tunnel.token.tmp"
  mv "$SEATD/cheese-tunnel.token.tmp" "$SEATD/cheese-tunnel.token"
  cat > "$HOME/.cheese/cheese-tunnel-up" <<'TUNNELUP'
{tunnel_up}TUNNELUP
  chmod +x "$HOME/.cheese/cheese-tunnel-up"
fi
# 运行环境预览's helper. Written on EVERY launch, token included and for the same
# reason as the tunnel's: the helper re-reads the token per connection, so
# replacing this file is how a refreshed credential reaches a still-running one.
# Nothing is STARTED here — the up script is a no-op until an agent has declared
# a port with `cheese serve`, so a machine that never previews anything pays for
# no process.
if [ -n "${{CHEESE_PREVIEW_URL:-}}" ]; then
  cat > "$HOME/.cheese/cheese-preview.py" <<'PREVIEWPY'
{preview_helper}PREVIEWPY
  cat > "$HOME/.cheese/cheese-preview.token.tmp" <<PREVIEWTOK
$CHEESE_TOKEN
PREVIEWTOK
  chmod 600 "$HOME/.cheese/cheese-preview.token.tmp"
  mv "$HOME/.cheese/cheese-preview.token.tmp" "$HOME/.cheese/cheese-preview.token"
  cat > "$HOME/.cheese/cheese-preview-up" <<'PREVIEWUP'
{preview_up}PREVIEWUP
  chmod +x "$HOME/.cheese/cheese-preview-up"
  # The ONE thing `cheese serve` needs to know about the preview helper. Exported
  # rather than reconstructed on the CLI's side: the server cannot know the
  # device user's home, and a path written down twice is a path that drifts.
  export CHEESE_PREVIEW_UP="$HOME/.cheese/cheese-preview-up"
fi
cd "$CHEESE_WORK"
{prepare}# The connector owns the terminal session. This shell owns its children.
if [ -n "${{TMUX:-}}" ]; then
  CHEESE_TMUX_SOCK="${{TMUX%%,*}}"
  SESSION="$(tmux -S "$CHEESE_TMUX_SOCK" display-message -p -t "$TMUX_PANE" '#S')"
  "$CHEESE_PYTHON" -c 'import json,sys; json.dump(sys.argv[1:], open(sys.argv[3], "w"))' \\
    "$CHEESE_TMUX_SOCK" "$SESSION" "$HOME/.cheese/environment-session.json"
fi
ENVIRONMENT_CMD=""
if [ -n "${{CHEESE_ENVIRONMENT:-}}" ]; then
  ENVIRONMENT_CMD="\\"\\$CHEESE_PYTHON\\" \\"$HOME/.cheese/cheese-environment.py\\" "
fi
AGENT_PID=""
TUNNEL_PID=""
cleanup() {{
  trap '' HUP INT TERM
  [ -z "$AGENT_PID" ] || kill "$AGENT_PID" 2>/dev/null || true
  [ -z "$AGENT_PID" ] || wait "$AGENT_PID" 2>/dev/null || true
  # The helper this launch started goes with it (see CHEESE_TUNNEL_UP).
  [ -z "$TUNNEL_PID" ] || kill "$TUNNEL_PID" 2>/dev/null || true
}}
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup EXIT
if [ -n "${{CHEESE_TUNNEL_URL:-}}" ]; then
  # The machine chose the port, so only this line can tell the agent which.
  # The seat's directory goes in: this seat gets its own helper, on its own
  # port, holding its own token — the whole point of $SEATD above.
  TUNNEL="$(sh "$HOME/.cheese/cheese-tunnel-up" "$SEATD")" || exit 1
  TUNNEL_PORT="${{TUNNEL% *}}"
  TUNNEL_PID="${{TUNNEL#* }}"
  export HTTPS_PROXY="http://127.0.0.1:$TUNNEL_PORT"
fi
if [ -n "${{CHEESE_PREVIEW_URL:-}}" ]; then
  sh "$HOME/.cheese/cheese-preview-up" || exit 1
fi
# Preserve input before POSIX sh redirects an asynchronous command's fd 0.
exec 3<&0
# What remains here runs only built-ins, so from now on PATH is the session's.
export PATH="${{SESSION_PATH:+$SESSION_PATH:}}$PATH"
eval "exec $ENVIRONMENT_CMD{command}" <&3 3<&- &
AGENT_PID=$!
RESULT=0
wait "$AGENT_PID" || RESULT=$?
AGENT_PID=""
exit "$RESULT"

"""
