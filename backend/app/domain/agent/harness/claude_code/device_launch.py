"""Claude Code's half of a device launch: its config, its binary, its runner.

A session the platform opens on the session host runs a self-contained launcher
(no files pre-baked on the machine): the platform half (``machine_launcher``)
prepares the home, the platform CLI and the supervisor, and this half writes an
isolated ``$CLAUDE_CONFIG_DIR`` (settings, first-launch gates, the platform's
skills and system prompt), places the pinned binary, and hands the command that
starts it to the runner (``runner.py``), which is what the screen runs. The
runner starts Claude Code headless and holds its stdin and stdout for the life of
the session.

Everything here is pure (string building) so it is unit-testable without a
device. ``on_machine`` answers a ``MachinePlace`` with this harness's half of a
launch; ``machine_launcher`` owns the other half and joins the two.
"""

import base64
import dataclasses
import hashlib
import json
import shlex
from pathlib import Path

from app.core.config import settings
from app.domain.agent import machine_launcher
from app.domain.agent.harness import CLAUDE_CODE
from app.domain.agent.harness.claude_code.bundle import build
from app.domain.agent.harness.claude_code.cli import LAUNCH_ARGS
from app.domain.agent.harness.claude_code.remote_execution import (
    launch as executor_launch,
)
from app.domain.agent.harness.claude_code.remote_execution import release
from app.domain.agent.harness.claude_code.restore import Restore
from app.domain.agent.harness.claude_code.runner import (
    LAUNCH,
    RESTORE_SHA256_ENV,
    RESTORE_SIZE_ENV,
    RESTORE_URL_ENV,
    RETIRED_ENV,
)
from app.domain.agent.harness.claude_code.session_launch import session_settings
from app.domain.agent.launch import ExecutorLaunch, MachineLaunch, MachinePlace
from app.domain.agent.place import (
    CLAUDE_KEYCHAIN_DIR,
    CLAUDE_LOGIN_DIR,
    CLAUDE_LOGINS_DIR,
    LOGINS_DIR,
    OWN_LOGIN_ID,
    OWN_MODEL,
    OWN_MODEL_AUTH,
    OWN_MODEL_BASE_URL,
    OWN_MODEL_KEY,
    ROOT_PLACEHOLDER,
    SEATS_DIR,
    WORK_DIR,
    seat_name,
)
from app.domain.device.login_kind import FIRST_LOGIN
from app.domain.project_skill.service import (
    project_skill_names,
    publish_session_skill_bundle,
)
from app.domain.skill_library import (
    SKILLS_SHIPPED_BEFORE_THE_LIST,
    shipped_skill_names,
)

# --- the version this session is pinned to ----------------------------------
# The runner drives Claude Code over its stream-json pipes, a protocol no
# document pins: `scripts/remote_execution/headless_contract.py` is what says
# the build still speaks it, so the launcher starts ONE verified build and
# refuses anything under the floor rather than a build nobody checked.
#
# Raising these is a deliberate act: re-run the headless contract against the
# new build first, because "it launched" is not evidence the protocol still holds.
#
# 这是这个骨架**唯一**的 pin：行为声明（``behaviour.py``）引用它，
# ``scripts/test_harness_contracts.py`` 装二进制时问的也是它。另外这几处写着同一
# 个版本号，每一处都 import 不到这里，所以它们是复制品而不是第二个答案——升级要
# 改的就是这张单子，守卫在测试里，改漏一处就红：
#   * ``remote_execution/client.py`` 的 ``PINNED_VERSION``、
#     ``remote_execution/bootstrap.py`` 的 ``VERSION``（机器上单独跑的两个脚本）
#   * ``sandbox/Dockerfile.private`` 里装的那个 claude，以及镜像 tag 的三处写法：
#     ``remote_execution/private.py`` 的 ``IMAGE``、``core/config.py`` 的
#     ``private_chat_executor_image`` 默认值、
#     ``.github/workflows/remote-execution.yml`` build 时打的 tag
#     —— 以上都由 ``tests/unit/test_capability_matrix.py`` 钉住
# ``scripts/remote_execution/package.json`` 和它的 lock 也装一个固定版本，那份没
# 有守卫：对不上时 ``remote_execution/client.py`` 的版本闸门在 CI 里当场拒掉，
# 红得见。
CLAUDE_PINNED_VERSION = "2.1.316"
CLAUDE_MIN_VERSION = "2.1.316"

# What every session carries as its Claude login. It authenticates nothing; the
# metering proxy replaces it with the platform's credential, or answers for it
# when there is none (deploy/metering-proxy/cheese_billing_core.py, the same
# value).
NO_LOGIN_PLACEHOLDER = "sk-ant-oat01-cheese-no-claude-login-on-this-host"


# Is the machine-local tunnel helper this room's `claude` was pointed at still
# listening? The session's runner answers whether the process is alive; this
# answers the other half of "the process is alive but cannot reach the model".
#
# The helper is started ONLY by `cheese-tunnel-up`, which runs ONLY before an
# agent is started or claimed — and a reused screen is reasserted (an
# adopt-create), never relaunched. So a helper that dies under a still-running
# `claude` never comes back on its own, and `claude` bakes its HTTPS_PROXY at
# startup and never re-reads it: every turn thereafter dies with `API Error:
# Unable to connect to API (ConnectionRefused)` while the runner reports the
# process alive.
# Measured 2026-08-18 on the dev box: five screens in that state, one of them
# replaying the same 28-message batch for the 30th time, ~3 minutes burnt per
# attempt, with no path in the system able to restore them.
#
# The question is whether THIS room's helper holds the port: LISTEN by the pid
# the room recorded. LISTEN alone is not enough. Once a helper dies, the kernel
# may hand its free port to another room's helper, which then answers every
# connection this room's `claude` makes, on that room's credential — the same
# silent share a derived port used to cause. A lingering helper that has lost its
# upstream still holds its own port and is NOT this failure.
#
# The port is read from the SEAT's own `cheese-tunnel.port`, where that seat's
# helper recorded what the kernel gave it; nothing else knows it. Per seat,
# because a room may seat several agents, each with its own helper and its own
# port. CHEESE_TUNNEL_PROBE_DIR is that directory as the backend names it, with
# the literal `$HOME` placeholder only this machine can resolve.
#
# Prints exactly one of `up` / `down` / `unknown`: only an explicit `down` is
# actionable, so a missing /proc, an
# absent awk, a port file that is missing or unreadable, or any hiccup leaves a
# working screen alone.
DEVICE_TUNNEL_PROBE = r"""dir="${CHEESE_TUNNEL_PROBE_DIR:-}"
case "$dir" in
  '') echo unknown; exit 0 ;;
  '$HOME'*) dir="$HOME${dir#'$HOME'}" ;;
esac
port=$(cat "$dir/cheese-tunnel.port" 2>/dev/null) || { echo unknown; exit 0; }
case "$port" in ''|*[!0-9]*) echo unknown; exit 0 ;; esac
pid=$(cat "$dir/cheese-tunnel.pid" 2>/dev/null) || { echo unknown; exit 0; }
case "$pid" in ''|*[!0-9]*) echo unknown; exit 0 ;; esac
[ -r /proc/net/tcp ] || { echo unknown; exit 0; }
command -v awk >/dev/null 2>&1 || { echo unknown; exit 0; }
hex=$(printf '%04X' "$port" 2>/dev/null) || { echo unknown; exit 0; }
# The recorded helper is gone, so whatever holds its port now is not ours.
[ -d "/proc/$pid" ] || { echo down; exit 0; }
[ -r "/proc/$pid/fd" ] || { echo unknown; exit 0; }
# The helper's sockets, as the inodes its fds point at (`socket:[INODE]`).
inodes=$(ls -l "/proc/$pid/fd" 2>/dev/null \
  | sed -n 's/.*socket:\[\([0-9]*\)\].*/\1/p' | tr '\n' ' ')
# /proc/net/tcp columns: $2 is local_address as HEXIP:HEXPORT, $4 is the state
# (0A = LISTEN), $10 the socket inode. The header row's $4 is the literal "st",
# so it never matches. tcp6 has a 32-char hex address but the same `:PORT`
# suffix, hence split on ":" and compare the LAST field.
for f in /proc/net/tcp /proc/net/tcp6; do
  [ -r "$f" ] || continue
  if awk -v p="$hex" -v mine=" $inodes" '$4=="0A" {
         n=split($2,a,":"); if (a[n]==p && index(mine, " " $10 " ")) { f=1; exit } }
       END { exit f?0:1 }' "$f"; then
    echo up; exit 0
  fi
done
echo down
"""


def platform_skill_prune(shipped: list[str], project: list[str]) -> str:
    """Shell that removes the platform skills this seat got last time and is no
    longer shipped, then records what ships now.

    A seat's config directory is the platform's, but files are only ever
    written into it, so a retired skill would stay listed to the agent for good.
    A seat with no list yet is taken to have the skills shipped before there was
    one. A project skill of the same name is the project's and stays."""
    listed = '"$CLAUDE_CONFIG_DIR/skills/.cheese-platform-skills"'
    return (
        f"ship={shlex.quote(' '.join(shipped))}\n"
        f"own={shlex.quote(' '.join(project))}\n"
        'mkdir -p "$CLAUDE_CONFIG_DIR/skills"\n'
        f"[ -f {listed} ] || printf '%s\\n' "
        f"{shlex.join(SKILLS_SHIPPED_BEFORE_THE_LIST)} > {listed}\n"
        "while IFS= read -r stale; do\n"
        '  case "$stale" in ""|*/*|.|..) continue ;; esac\n'
        '  case " $ship $own " in *" $stale "*) ;; '
        '*) rm -rf "$CLAUDE_CONFIG_DIR/skills/$stale" ;; esac\n'
        f"done < {listed}\n"
        f"printf '%s\\n' {shlex.join(shipped)} > {listed}"
    )


def project_skill_prune(shipped: list[str], platform: list[str]) -> str:
    """Shell that removes the project skills a machine got last time and no
    longer ships, then records what ships now. Nothing at all for a project
    that never had one. The platform's own folders are never touched here."""
    listed = '"$CLAUDE_CONFIG_DIR/skills/.cheese-project-skills"'
    return (
        f"keep={shlex.quote(' '.join(shipped))}\n"
        f"platform={shlex.quote(' '.join(platform))}\n"
        f'if [ -n "$keep" ] || [ -f {listed} ]; then\n'
        '  mkdir -p "$CLAUDE_CONFIG_DIR/skills"\n'
        f"  touch {listed}\n"
        "  while IFS= read -r stale; do\n"
        '    case "$stale" in ""|*/*|.|..) continue ;; esac\n'
        '    case " $keep $platform " in *" $stale "*) ;; '
        '*) rm -rf "$CLAUDE_CONFIG_DIR/skills/$stale" ;; esac\n'
        f"  done < {listed}\n"
        f"  printf '%s\\n' {shlex.join(shipped)} > {listed}\n"
        "fi"
    )


def launch_holes(
    *,
    state: str,
    system_prompt: str = "",
    ca_pem: str = "",
    resume_session_id: str | None = None,
    retired_session_id: str | None = None,
    restore: Restore | None = None,
    project_id: str | None = None,
    launch_name: str = "",
    seat: str = "",
    own_login: bool = False,
    own_key: bool = False,
) -> MachineLaunch:
    """Claude Code's half of a device launch: the four holes, and its own env.

    ``own_login``: a member's own Claude Code on their own machine (#2991),
    which authenticates with the login its owner gave the platform
    (`cheesehost claude login`, `place.CLAUDE_LOGIN_DIR`) instead of the
    metering proxy's. The session keeps its own config directory and reads
    that one as its credential store; nothing of the metering proxy's — its
    CA, its placeholder, the WebFetch transport fix made for its route — is
    put on the owner's machine.

    ``own_key``: a member's own Claude Code on a connection its owner's
    account holds, on the session host. It calls the model with the address,
    key and model its session was started with (`place.OWN_MODEL_*`) and
    nothing of the metering proxy's either; no login is read.

    The platform half is ``machine_launcher``; nothing below belongs to it. It
    reads a few env vars the screen is created with: ``CHEESE_HOME`` (isolated
    config/home dir), ``CHEESE_WORK`` (cwd) and ``CHEESE_EXECUTION_TARGET``.

    ``state`` is where the runner keeps its journal and socket, as the
    CONNECTOR resolves it (a literal ``$HOME/...``): the backend derives the
    socket it calls from that same string.

    ``seat`` is which teammate this session belongs to (`place.seat_name`), as
    the name of its directory under the room's home. Everything a turn writes
    that belongs to one seat goes there, and NOT into the room's shared files:
    the execution target and the config the client derives from it, and the
    system prompt, which differs per teammate. Two seats of one room writing
    one path is what put a room's second teammate's turn on the first one's
    credential. Each seat has its own Claude config and skills. The room's
    seats share the transcript directory used by the runner to resume and
    by ``release.stage`` to check for active sessions.

    ``system_prompt`` (the platform's assembled system prompt) is embedded in the
    script itself — written to the seat's ``cheese-system-prompt.md`` on the
    device and handed to `claude` via ``--append-system-prompt-file``. Embedding
    beats an env var here: the connector's env transport is not guaranteed to
    survive multi-KB values with newlines, while a quoted heredoc is.

    ``ca_pem`` (the metering proxy's CA) rides the same way for the same reason,
    written to ``$HOME/.claude/proxy-ca.pem`` with ``NODE_EXTRA_CA_CERTS``
    exported over whatever placeholder the screen env carried — the server
    cannot know the device user's home, so only the script can name the real
    absolute path (an untrusted CA fails as an opaque TLS error far from its
    cause). It is the room's, not the seat's: it is the same file for every
    session of the room and is read by the probe that answers whether the
    room's tunnel helper is up (`screen_model_env._DEVICE_PROXY_CA_PATH`)."""
    # The seat's own directory inside the room's home, as this script spells it:
    # by the time any hole runs the skeleton has resolved CHEESE_HOME into
    # `$HOME`, so `$HOME` here is the room and this is the seat below it. One
    # spelling, shared with the backend that refreshes the same directory over
    # an exec and with `place.seat_dir`, which answers the same path in the
    # backend's own `$HOME/...` form.
    seat_home = f"$HOME/.cheese/{SEATS_DIR}/{seat or seat_name('')}"
    # The heredoc delimiter must sit on its own line, so the content always ends
    # with exactly one newline (empty stays empty → the [ -s ] launch guard skips
    # the flag and claude runs with its stock prompt).
    system_prompt = system_prompt.rstrip("\n") + "\n" if system_prompt else ""
    ca_block = ""
    if ca_pem:
        ca_pem = ca_pem.rstrip("\n") + "\n"
        ca_block = f"""cat > "$HOME/.claude/proxy-ca.pem" <<'CHEESECA'
{ca_pem}CHEESECA
export NODE_EXTRA_CA_CERTS="$HOME/.claude/proxy-ca.pem"
"""
    webfetch_transport = Path(__file__).with_name("webfetch_transport.cjs").read_text()
    webfetch_block = (
        ""
        if own_login or own_key
        else f"""cat > "$CLAUDE_CONFIG_DIR/webfetch_transport.cjs" <<'CHEESE_WEBFETCH'
{webfetch_transport}CHEESE_WEBFETCH
WEBFETCH_PRELOAD="$CLAUDE_CONFIG_DIR/webfetch_transport.cjs"
# Quote the whole first option: Bun skips quoted paths after another option
# and rejects quotes after the equals sign in --preload="path".
export BUN_OPTIONS="\\"--preload=$WEBFETCH_PRELOAD\\"${{BUN_OPTIONS:+ $BUN_OPTIONS}}"
"""
    )
    platform = shipped_skill_names()
    project = project_skill_names(project_id)
    prune = (
        platform_skill_prune(platform, project)
        + "\n"
        + project_skill_prune(project, platform)
    )
    # The skills, by content address. The digest is the sha256 of the bundle
    # frozen for this launch (``publish_session_skill_bundle``), which
    # `/connector/skill-bundles/<digest>` serves back byte for byte even if the
    # project's skills change before the machine asks; a change to the skills
    # moves the digest, and with it the launch contract.
    #
    # The bytes are NOT carried inline any more: the platform set alone is
    # ~250KB compressed and rode inside every launch script for every session,
    # so a machine that already had them was re-sent them on every launch. The
    # script instead carries the digest and fetches once per machine, caching
    # under the MACHINE home ($REAL_HOME, like the pinned claude beside it):
    # the platform skills are the same for every project and room on the
    # machine, so a per-session cache would only refetch them per new room.
    #
    # Fetched with the platform's Python (already required below) rather than
    # curl, which not every machine has. A fetch that still fails starts the
    # session without the skills and says so loudly in the launch log — the same
    # policy as the pinned claude download above: a machine that cannot reach
    # the platform for a moment must not become one where nothing starts.
    # A screen with no CHEESE_API (a probe, a fixture) has no platform to ask.
    skill_digest = publish_session_skill_bundle(project_id)
    skill_setup = f"""{prune}
_cache="$REAL_HOME/.cheese/skill-bundles"
"$CHEESE_PYTHON" - "$CLAUDE_CONFIG_DIR" "$_cache" "{skill_digest}" <<'CHEESE_SKILLS'
import gzip, hashlib, json, os, sys, time, urllib.request
config, cache, want = sys.argv[1], sys.argv[2], sys.argv[3]
bundle = os.path.join(cache, want + ".json.gz")


def warn(text):
    sys.stderr.write("cheese-launch: " + text + "\\n")


def intact(blob):
    return blob is not None and hashlib.sha256(blob).hexdigest() == want


blob = None
try:
    with open(bundle, "rb") as cached:
        blob = cached.read()
except OSError:
    pass
if blob is not None and not intact(blob):
    # A corrupt or truncated cache must not stick: drop it and fetch again.
    warn("cached skill bundle " + want + " is damaged; fetching it again")
    os.remove(bundle)
    blob = None
api = os.environ.get("CHEESE_API", "").rstrip("/")
if blob is None and api:
    request = urllib.request.Request(
        api + "/connector/skill-bundles/" + want,
        headers={{"Authorization": "Bearer " + os.environ.get("CHEESE_TOKEN", "")}},
    )
    # The pause between attempts grows from this step; a test sets it to 0.
    step = float(os.environ.get("CHEESE_SKILL_FETCH_BACKOFF_S", "2"))
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=120) as answer:
                fetched = answer.read()
        except Exception as exc:  # noqa: BLE001
            reason = type(exc).__name__ + ": " + str(exc)[:200]
            warn("skill bundle fetch failed (" + reason + ")")
            if attempt < 2:
                time.sleep(step * (attempt + 1))
            continue
        if intact(fetched):
            blob = fetched
            os.makedirs(cache, exist_ok=True)
            partial = bundle + "." + str(os.getpid()) + ".part"
            with open(partial, "wb") as out:
                out.write(blob)
            os.replace(partial, bundle)
            break
        warn("fetched skill bundle does not hash to " + want)
if blob is None:
    where = "could not be fetched from " + api if api else "is not cached, no API"
    warn("STARTING WITHOUT THIS PROJECT'S SKILLS: bundle " + want + " " + where)
    sys.exit(0)
for name, content in json.loads(gzip.decompress(blob)).items():
    # An earlier session may have linked the repository's skill of this name
    # here, into the project; the platform's is written in its place, never
    # through the link.
    top = os.path.join(config, *name.split("/")[:2])
    if os.path.islink(top):
        os.unlink(top)
    path = os.path.join(config, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as out:
        out.write(content)
CHEESE_SKILLS"""
    settings_json = json.dumps(session_settings(), ensure_ascii=False)
    claude_args = " " + shlex.join(LAUNCH_ARGS)
    pinned_version = CLAUDE_PINNED_VERSION
    executor_download = (
        Path(release.__file__).with_name("executor_download.py").read_text()
    )
    helper_sources = release.sources()
    # base64 through the script: the archive is bytes. Single-quoted into the
    # script: the literal `$HOME` in the state is the CONNECTOR's placeholder,
    # and a double-quoted assignment would have the session's own shell expand
    # it to the ISOLATED home instead. The enrollment's root in it is left
    # outside the quotes: the connector names that root (CHEESE_PROFILE_ROOT)
    # in this script's environment.
    root = "${CHEESE_PROFILE_ROOT:-.cheese}"
    quoted_state = f'"{root}"'.join(shlex.quote(part) for part in state.split(root))
    archive = base64.b64encode(build()).decode()

    def holes(
        system_prompt: str, helper_sources: dict[str, str], installer: str
    ) -> tuple[str, str]:
        """The configure and prepare holes, written for this prompt, these
        helpers and this installer of the pinned build: once for the launch,
        and once for what the launch is compared by (below)."""
        execution_setup = 'mkdir -p "$SEAT/remote-execution"\n'
        for name, source in helper_sources.items():
            execution_setup += (
                f'cat > "$SEAT/remote-execution/{name}" '
                "<<'CHEESE_EXECUTION_SOURCE'\n"
                + source
                + ("" if source.endswith("\n") else "\n")
                + "CHEESE_EXECUTION_SOURCE\n"
            )
        execution_setup += """mkdir -p "$SEAT"
printf '%s' "$CHEESE_EXECUTION_TARGET" \\
  > "$SEAT/remote-target.json"
EXECUTOR_CLIENT="$SEAT/remote-execution/client.py"
EXECUTOR_TARGET="$SEAT/remote-target.json"
export CHEESE_EXECUTION_CONFIG="$SEAT/remote-session/execution.json"
CLAUDE="\\"\\$CHEESE_PYTHON\\" \\"$EXECUTOR_CLIENT\\" bootstrap \\"$EXECUTOR_TARGET\\" $CLAUDE"
"""
        execution_setup += (
            'mkdir -p "$SEAT/remote-session"\n'
            f"printf %s {release.digest(helper_sources)} "
            '> "$SEAT/remote-session/release-ready"\n'
        )
        configure = f"""\
# THE isolation boundary on a machine we do not own (#5): claude reads AND
# writes its config — settings.json, .claude.json, .credentials.json — under
# CLAUDE_CONFIG_DIR when it is set, and never falls back to the login user's
# ~/.claude for any of them (verified 2026-08-15: a bogus credential in the
# config dir fails 401 with a valid one sitting in ~/.claude, untouched).
# Without this, os.homedir() ignores our exported $HOME and claude lands in the
# machine owner's real ~/.claude — which is why earlier launches had to REWRITE
# the owner's settings.json to be routed at all, hijacking every claude the
# owner starts by hand. With it, claude never reads or writes the owner's
# files.
ROOM_CONFIG_DIR="$HOME/.claude"
SEAT="{seat_home}"
export CLAUDE_CONFIG_DIR="$SEAT/.claude"
# The session is kept to its own seat of this room
# (`remote_execution/namespace._keep_only`): a seat's session holds what its
# turns were told about the people they answered. To its own room of the
# machine, the platform half of the launch says (`CHEESE_HOMES_ROOT`).
export CHEESE_SEATS_ROOT="$(dirname "$SEAT")"
mkdir -p "$ROOM_CONFIG_DIR/projects" "$CLAUDE_CONFIG_DIR"
# Each seat keeps its own conversation transcripts, in its own config
# directory, where its namespace keeps it (`client._seat_only`): a raw
# transcript holds what the session was given as it was sent, a person's
# private input among it, and the seats of a room work for different people.
# The room's directory holds what was written before seats kept their own;
# the runner moves a conversation it takes up again from there into the
# seat's (`runner.adopt_room_transcripts`). A seat set up when the room's directory
# was shared has a link to it in place of its own, which goes.
export CHEESE_ROOM_TRANSCRIPTS="$ROOM_CONFIG_DIR/projects"
if [ -L "$CLAUDE_CONFIG_DIR/projects" ]; then
  case "$(uname -s)" in
    # A junction: `rmdir` removes the link and leaves what it names.
    MINGW*|MSYS*|CYGWIN*) cmd //c rmdir \\
      "$(cygpath -w "$CLAUDE_CONFIG_DIR/projects")" >/dev/null ;;
    *) rm -f "$CLAUDE_CONFIG_DIR/projects" ;;
  esac
fi
mkdir -p "$CLAUDE_CONFIG_DIR/projects"
export DISABLE_AUTOUPDATER=1
# The project's models as subagent definitions (`gateway_usage.model_agents`),
# written before claude starts: it reads its agents directory once, at start.
# The seat's directory is the platform's, so every `model-*.md` is ours to
# replace, and a session with none (a member's own login) is left with none.
"$CHEESE_PYTHON" - "$CLAUDE_CONFIG_DIR/agents" <<'CHEESE_MODEL_AGENTS'
import glob, json, os, sys
agents = sys.argv[1]
for stale in glob.glob(os.path.join(agents, "model-*.md")):
    os.remove(stale)
wanted = json.loads(os.environ.get("CHEESE_MODEL_AGENTS") or "{{}}")
if wanted:
    os.makedirs(agents, exist_ok=True)
for name, content in wanted.items():
    with open(os.path.join(agents, name), "w", encoding="utf-8") as out:
        out.write(content)
CHEESE_MODEL_AGENTS
{webfetch_block}{skill_setup}
{ca_block}
# This seat's own directory, and everything below that belongs to one session
# rather than to the room: the prompt (one per teammate), the execution target
# the client prepares against, and — through it — the client's own per-turn
# files. Only the transcript directory above stays the room's.
mkdir -p "$SEAT"
mkdir -p "$SEAT/remote-session"
cat > "$SEAT/remote-session/base-settings.json" <<'JSON'
{settings_json}
JSON
cat > "$SEAT/cheese-system-prompt.md" <<'SYSPROMPT'
{system_prompt}SYSPROMPT
"""
        prepare = f"""\
# --- the pinned build, and the floor under it ---------------------------------
# The binary is pinned to a verified build: the runner speaks its stream-json
# protocol, which no document pins, so "whatever `claude` resolves to today" is
# not a basis for a session. PATH is the fallback, still gated by the floor.
#
# The pin is PLACED here when it is missing, from the platform — the same
# unauthenticated route enrollment downloads from — so a pin bump reaches a
# machine enrolled under the previous pin at its next launch, with no
# re-provisioning and no owner action. Non-fatal: the chain below still runs,
# and the floor check still refuses a build that is too old. A screen created
# without CHEESE_API skips this.
_cexe=""
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) _cexe=".exe" ;; esac
_pin="$REAL_HOME/.cheese/claude/versions/{pinned_version}$_cexe"
if [ ! -x "$_pin" ] && [ -n "${{CHEESE_API:-}}" ]; then
  case "$(uname -m)" in
    x86_64|amd64) _carch=x64 ;;
    aarch64|arm64) _carch=arm64 ;;
    *) _carch="" ;;
  esac
  if [ -n "$_carch" ]; then
    case "$(uname -s)" in
      Linux)
        if ldd /bin/ls 2>&1 | grep -q musl; then
          _cplat="linux-$_carch-musl"
        else
          _cplat="linux-$_carch"
        fi ;;
      MINGW*|MSYS*|CYGWIN*) _cplat="win32-$_carch" ;;
      *) _cplat="darwin-$_carch" ;;
    esac
    # By the installer every room's preparation uses (`executor_download`): a
    # download cut off — here, in a room, or by the desktop app fetching it
    # ahead — is continued rather than restarted, checked against the digest
    # the platform names, and one install at a time on the machine.
    if "$CHEESE_PYTHON" - "${{CHEESE_API%/}}/connector/claude/{pinned_version}/$_cplat/claude$_cexe" \\
        "$_pin" "{pinned_version}" <<'CHEESE_EXECUTOR_DOWNLOAD'
{installer}
try:
    install(sys.argv[1], __import__("pathlib").Path(sys.argv[2]), sys.argv[3])
except Exception as stopped:  # noqa: BLE001 - said, and the launch goes on
    sys.exit("cheese-launch: " + str(stopped))
CHEESE_EXECUTOR_DOWNLOAD
    then :; else
      echo "cheese-launch: could not fetch claude {pinned_version} for \\
$_cplat from the platform; trying what the machine has" >&2
    fi
  fi
fi
CLAUDE_BIN=""
for _c in "$_pin" \\
          "$REAL_HOME/.local/bin/claude"; do
  if [ -x "$_c" ]; then CLAUDE_BIN="$_c"; break; fi
done
[ -z "$CLAUDE_BIN" ] && CLAUDE_BIN="$(command -v claude 2>/dev/null || true)"
if [ -z "$CLAUDE_BIN" ]; then
  echo "cheese-launch: no claude binary found" >&2
  exit 1
fi
CLAUDE_V="$("$CLAUDE_BIN" --version 2>/dev/null | head -n 1 | awk '{{print $1}}')"
cheese_launch_phase version_checked
if [ -z "$CLAUDE_V" ] || [ "$(printf '%s\\n%s\\n' "{pinned_version}" "$CLAUDE_V" \\
    | sort -V | head -n 1)" != "{pinned_version}" ]; then
  echo "cheese-launch: claude ${{CLAUDE_V:-unknown}} at $CLAUDE_BIN is older than \\
{pinned_version}, and the platform's pinned build is not at $_pin." >&2
  exit 1
fi
# The bootstrap holds the same binary to the exact pin, and is handed this
# answer instead of starting it a second time to ask (`client.CLAUDE_CHECKED`).
export CHEESE_CLAUDE_CHECKED="$CLAUDE_V $CLAUDE_BIN"
CLAUDE="\\"$CLAUDE_BIN\\"{claude_args}"
# The platform system prompt (written beside the seat's base settings). The path is
# embedded QUOTED so a home dir with spaces survives the runner's `sh -c`.
CHEESE_SP="$SEAT/cheese-system-prompt.md"
[ -s "$CHEESE_SP" ] && CLAUDE="$CLAUDE --append-system-prompt-file \\"$CHEESE_SP\\""
{execution_setup}
# --- the runner that owns the session -----------------------------------------
# It outlives this launch and every backend that talks to it, so its state goes
# where the CONNECTOR resolves the socket from (runner.socket_path), which is the
# owner's home — the session home is rebuilt, this is not.
CLAUDE_STATE={quoted_state}
case "$CLAUDE_STATE" in
  "\\$HOME"*) CLAUDE_STATE="$REAL_HOME${{CLAUDE_STATE#\\$HOME}}";;
esac
mkdir -p "$CLAUDE_STATE"
chmod 700 "$CLAUDE_STATE"
# Every runner's state on the machine is under one root, and its journal
# records what its session's tools read, a seat's memory among it: the session
# is kept to its own (`remote_execution/namespace`).
CHEESE_RUNNERS_ROOT="$REAL_HOME/{ROOT_PLACEHOLDER}/harness"
case "$CLAUDE_STATE" in
  "$CHEESE_RUNNERS_ROOT/"*)
    export CHEESE_RUNNERS_ROOT CHEESE_RUNNER_STATE="$CLAUDE_STATE" ;;
esac
# The runner is unpacked, not run from its archive: Python keeps no compiled
# modules for a zip, so every start compiled the runner again, about half of
# its start. Unpacked into a directory named by the archive's digest, it is
# compiled once per release and machine, and Python keeps that beside it.
CLAUDE_ARTIFACT="$("$CHEESE_PYTHON" - "$CLAUDE_STATE" <<'CLAUDERUNNER'
import base64, hashlib, io, shutil, sys, tempfile, zipfile
from pathlib import Path
state = Path(sys.argv[1])
archive = base64.b64decode("{archive}", validate=True)
with zipfile.ZipFile(io.BytesIO(archive)) as unpacked:
    members = {{name: unpacked.read(name) for name in unpacked.namelist()}}
# A new deployment never overwrites the modules a live runner is already using.
runner = state / f"runner-{{hashlib.sha256(archive).hexdigest()}}"


def intact(folder):
    # Every module as shipped: a file deleted or changed on the machine is a
    # runner that would fail, or run something else, halfway through a session.
    try:
        return all((folder / n).read_bytes() == b for n, b in members.items())
    except OSError:
        return False


if not intact(runner):
    # Unpacked aside and moved into place whole, so a launch beside this one
    # sees no runner or all of it. A damaged one is left where it is, since a
    # runner may still be using it, and this launch runs from its own copy.
    fresh = Path(tempfile.mkdtemp(dir=state, prefix=runner.name + "."))
    for name, content in members.items():
        (fresh / name).parent.mkdir(parents=True, exist_ok=True)
        (fresh / name).write_bytes(content)
    try:
        fresh.rename(runner)
    except OSError:
        if intact(runner):
            shutil.rmtree(fresh, ignore_errors=True)
        else:
            runner = fresh
print(runner, end="")
CLAUDERUNNER
)"
# The command reaches the runner in its environment: it is a shell string, and
# the runner starts it with `sh -c` so the quoting above means what it says.
export CHEESE_CLAUDE_COMMAND="$CLAUDE"
# Its own stderr is kept: a runner that fails on the way up takes the pane with
# it, and this file is then the only record of why.
CLAUDE_RUNNER="\\"\\$CHEESE_PYTHON\\" -I -S \\"$CLAUDE_ARTIFACT\\" --state \\"$CLAUDE_STATE\\" \\
  2>>\\"$CLAUDE_STATE/runner.log\\""
"""
        return configure, prepare

    env: dict[str, str] = {
        # Work is a subagent of the room's session, so these two are the shape
        # of the room itself. Depth is a harness setting and not a design
        # constraint (结论 33): work is flat in the room, there are no child
        # cards, and nothing on the platform branches on this number — a
        # deployment that wants a piece of work to spawn work of its own raises
        # it and no code here changes. Concurrency 4: how many pieces of work a
        # room runs at once; they share one tree, so the ceiling is about how
        # much simultaneous editing of one tree stays comprehensible, not about
        # machine capacity.
        "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": str(
            settings.claude_code_max_subagent_spawn_depth
        ),
        "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "4",
        # 关掉 Claude Code **自带**的 `/feedback` 与 `SendFeedback` 工具。
        #
        # 两个意图相同的工具并排放在同一个清单里，模型会选错那一个：它撞到的毛病是
        # **这个平台**的，而官方那个入口把草稿写进本机队列、由人自己找地方发出去，
        # 结果就是「提了、但没到平台的反馈里」——一份谁都看不见的证据。
        #
        # 这一条必须是**环境变量**：那个开关按设计只在进程启动时读一次，改
        # settings.json 不管用（官方的开关就是给部署方这么用的）。
        # （旧名 `DISABLE_BUG_COMMAND` 官方也还认，用新名。）
        "DISABLE_FEEDBACK_COMMAND": "1",
    }
    if resume_session_id:
        # An OFFER, not an instruction: the runner takes it only if the
        # transcript is on that machine's disk (``runner.transcript``). Carried
        # on the env for the same reason the tunnel vars are — a remote launch
        # is built entirely out of its environment.
        env["CHEESE_RESUME_SESSION"] = resume_session_id
    if retired_session_id:
        # The conversation the platform no longer continues: the runner does
        # not take it up from its own record either (``runner.start``).
        env[RETIRED_ENV] = retired_session_id
    if restore is not None:
        # The offered conversation as the platform rebuilt it, which the
        # runner lays down before it resumes it (``runner.start``).
        env[RESTORE_URL_ENV] = restore.url
        env[RESTORE_SHA256_ENV] = restore.sha256
        env[RESTORE_SIZE_ENV] = str(restore.size)
    if launch_name:
        # Which start of the runner this is, so a wait on it reads only what
        # this start left in the runner's log (``runner.LAUNCH``).
        env[LAUNCH] = launch_name
    configure, prepare = holes(system_prompt, helper_sources, executor_download)
    launch = MachineLaunch(
        configure=configure,
        credentials=_OWN_KEY_CREDENTIALS
        if own_key
        else _OWN_LOGIN_CREDENTIALS
        if own_login
        else f"""\
# A session never holds a Claude credential. It boots on a placeholder that
# authenticates nothing, and the metering proxy puts the real credential on
# each request on its way to Anthropic when the platform has one, so logging
# in or out takes effect for running sessions without a restart. An env token
# is also one Claude Code never refreshes, so no session ever rotates a pair
# the proxy holds. An inherited token would win over this one: none is let
# through.
unset CLAUDE_CODE_OAUTH_TOKEN
export CLAUDE_CODE_OAUTH_TOKEN="{NO_LOGIN_PLACEHOLDER}"
cheese_launch_phase credentials_selected
""",
        prepare=prepare,
        command='"$CLAUDE_RUNNER"',
        env=env,
    )
    # What a running session is compared against: the whole launch, written
    # without the two things that are not the platform's. The system prompt is
    # the room's and is rebuilt every turn; a live session keeps the one it
    # started with. The resume offer, the retired conversation and the
    # restore name the conversation, which a relaunch continues or replaces by
    # its own rule (``ClaudeCodeDriver.launch``), and the launch name is new on
    # every turn.
    # The helpers a
    # release puts into a running session are left out too, since changing
    # one is a release and not a relaunch, and so is the installer of the
    # pinned build, which runs before the session starts and is not kept by
    # it. Everything
    # else here is read once by a process that keeps it for its life — the
    # binary, the argv, the seat's base settings, the skills, the runner,
    # the environment,
    # and everything `client.prepare` writes — so any change to it has to
    # reach a live session as a new one.
    configured, prepared = holes("", release.launch_only(helper_sources), "")
    fixed_env = {
        k: v
        for k, v in env.items()
        if k
        not in (
            "CHEESE_RESUME_SESSION",
            RETIRED_ENV,
            LAUNCH,
            RESTORE_URL_ENV,
            RESTORE_SHA256_ENV,
            RESTORE_SIZE_ENV,
        )
    }
    contract = hashlib.sha256(
        json.dumps(
            [configured, launch.credentials, prepared, launch.command, fixed_env],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return dataclasses.replace(launch, contract=contract)


# A member's own Claude Code on their own machine reads the one login its owner
# gave the platform there that it was added with (`OWN_LOGIN_ID`, as the machine
# calls it): the seat keeps its own CLAUDE_CONFIG_DIR, and that login's
# directory is its credential store, shared by every session on the machine with
# that login so that Claude Code's own refresh renews it for all of them. The
# launch stops when the session was not told which login, rather than guess.
# An inherited token or key would win over it, so none is let through. A
# service started by launchd has no USER, and Claude Code has been reported
# unable to find a Keychain login on macOS without it
# (anthropics/claude-code#77213).
#
# On macOS that login is a Keychain item, and `security`, which Claude Code
# runs to read and renew it, finds the login keychain through HOME: under the
# room's HOME it finds no keychain and the session is not logged in. The
# `security` the session finds runs with the machine's HOME, so the session's
# own HOME stays the room's. An agent's own `security` reaches the owner's
# keychain the same way, which its owner's machine already lets it do. It is
# the seat's: it names this seat's login, and the room's sandbox, which shares
# the room's HOME, can neither see nor replace what is in a seat
# (`confinement.SEATS`), and it goes first on the session's PATH
# (`SESSION_PATH`). It runs on the machine's own search path (`REAL_PATH`), as
# this block does, which never holds the room's `$HOME/.cheese`: the room's
# sandbox can write that, and a `security`, or any other program, put there
# would run as the machine's owner. The one other `security` it may run is
# the one the connector put in a moved login (`CLAUDE_KEYCHAIN_DIR`), under
# the machine's home, where no room's sandbox can write.
#
# Unless its session holds the machine whole, the session is kept to its own
# room, seat and runner state, and of the machine's logins and the checkouts
# kept there, to its own login and nothing else; of its owner's home, to what
# it runs on (`client._seat_only`, `remote_execution/namespace._keep_own`). On
# Linux the bubblewrap cheesehost placed makes its namespace.
#
_OWN_LOGIN_CREDENTIALS = f"""\
unset CLAUDE_CODE_OAUTH_TOKEN ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL
case "${{{OWN_LOGIN_ID}:?which login this session signs in with}}" in
  {FIRST_LOGIN}) OWN_LOGIN="$REAL_HOME/{ROOT_PLACEHOLDER}/{CLAUDE_LOGIN_DIR}" ;;
  *) OWN_LOGIN="$REAL_HOME/{ROOT_PLACEHOLDER}/{CLAUDE_LOGINS_DIR}/${OWN_LOGIN_ID}" ;;
esac
export CLAUDE_SECURESTORAGE_CONFIG_DIR="$OWN_LOGIN"
export CHEESE_LOGINS_ROOT="$REAL_HOME/{ROOT_PLACEHOLDER}/{LOGINS_DIR}"
export CHEESE_WORKS_ROOT="$REAL_HOME/{ROOT_PLACEHOLDER}/{WORK_DIR}"
export CHEESE_OWNER_HOME="$REAL_HOME"
[ -n "${{USER:-}}" ] || export USER="$(id -un)"
if [ "$(uname -s)" = Linux ]; then
  export CHEESE_SESSION_BWRAP="$REAL_HOME/{ROOT_PLACEHOLDER}/runtime/bubblewrap/bwrap"
fi
if [ "$(uname -s)" = Darwin ] && _security="$(command -v security)"; then
  if [ -x "$OWN_LOGIN/{CLAUDE_KEYCHAIN_DIR}/security" ]; then
    _security="$OWN_LOGIN/{CLAUDE_KEYCHAIN_DIR}/security"
  fi
  mkdir -p "$SEAT/keychain"
  # The wrapper is read as shell, and a machine's paths may hold any
  # character (`Developer's Tools`): each value is written single-quoted, with
  # its own quotes as '\\''.
  _quoted() {{ printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\\\\\''/g")"; }}
  printf '#!/bin/sh\\nHOME=%s PATH=%s exec %s "$@"\\n' \\
    "$(_quoted "$REAL_HOME")" "$(_quoted "$REAL_PATH")" "$(_quoted "$_security")" \\
    > "$SEAT/keychain/security"
  chmod +x "$SEAT/keychain/security"
  SESSION_PATH="$SEAT/keychain${{SESSION_PATH:+:$SESSION_PATH}}"
fi
if [ -n "${{{OWN_MODEL}:-}}" ]; then export ANTHROPIC_MODEL="${{{OWN_MODEL}}}"; fi
unset {OWN_MODEL}
export CHEESE_OWN_LOGIN=1
cheese_launch_phase credentials_selected
"""

# A member's own Claude Code on a connection its owner's account holds, on the
# session host: it calls that connection's address with its key — an Anthropic
# key as `ANTHROPIC_API_KEY`, a model service's as `ANTHROPIC_AUTH_TOKEN` — and,
# for a model service, its model everywhere Claude Code names one, as above. No
# login is read and no placeholder set, so nothing the platform holds can stand
# in for the key. The variables the session was started with are removed once
# read, so nothing else the launch starts finds them under those names.
_OWN_KEY_CREDENTIALS = f"""\
unset CLAUDE_CODE_OAUTH_TOKEN ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL
export ANTHROPIC_BASE_URL="${OWN_MODEL_BASE_URL}"
if [ "${OWN_MODEL_AUTH}" = bearer ]; then
  export ANTHROPIC_AUTH_TOKEN="${OWN_MODEL_KEY}"
else
  export ANTHROPIC_API_KEY="${OWN_MODEL_KEY}"
fi
if [ -n "${{{OWN_MODEL}:-}}" ]; then
  for name in ANTHROPIC_MODEL ANTHROPIC_DEFAULT_OPUS_MODEL \\
      ANTHROPIC_DEFAULT_SONNET_MODEL ANTHROPIC_DEFAULT_HAIKU_MODEL \\
      CLAUDE_CODE_SUBAGENT_MODEL; do
    export "$name=${OWN_MODEL}"
  done
fi
unset {OWN_MODEL_BASE_URL} {OWN_MODEL_KEY} {OWN_MODEL_AUTH} {OWN_MODEL}
export CHEESE_OWN_LOGIN=1
cheese_launch_phase credentials_selected
"""


@dataclasses.dataclass(frozen=True, slots=True)
class ClaudeLaunch:
    """Claude Code as a ``LaunchPlan``: 跑什么，交给机器去说在哪。

    The values a turn actually chooses, held until a channel says where its
    machine keeps things — at which point ``on`` turns them into the launch.

    It sits beside ``on_machine`` rather than with the settings it is launched
    with (``session_launch``): ``on`` can only be answered here, and a
    ``ClaudeLaunch`` that imported this module while this module imported the
    settings would make the pair a cycle (``.importlinter``, C3). Now only one
    direction is left — this file reads the settings, nothing reads back.
    """

    system_prompt: str
    model: str | None = None
    resume_session_id: str | None = None
    # The conversation the platform no longer continues (``RETIRED_ENV``).
    retired_session_id: str | None = None
    # The offered conversation as the platform rebuilt it from its record,
    # laid down before it is resumed (``RESTORE_URL_ENV``).
    restore: Restore | None = None
    # Names this start of the runner (``runner.LAUNCH``); new on every turn,
    # so it is never part of what a live session is compared against.
    launch_name: str = ""
    harness: str = CLAUDE_CODE

    @property
    def execution(self) -> ExecutorLaunch:
        return executor_launch

    def on(self, place: MachinePlace) -> MachineLaunch:
        return on_machine(
            place,
            system_prompt=self.system_prompt,
            # A screen is retired and reopened for reasons that say nothing
            # about the conversation, so every launch offers to continue it.
            resume_session_id=self.resume_session_id,
            retired_session_id=self.retired_session_id,
            restore=self.restore,
            launch_name=self.launch_name,
        )


def on_machine(
    place: MachinePlace,
    *,
    system_prompt: str,
    resume_session_id: str | None,
    retired_session_id: str | None = None,
    restore: Restore | None = None,
    launch_name: str = "",
) -> MachineLaunch:
    """Claude Code, now that a machine has said where and what this room is.

    ``place`` states facts; what they mean is decided here. Every room ships
    the executor client and hands ``claude`` to it, and a CA to trust is a file
    only the script can name an absolute path for.
    """
    return launch_holes(
        state=place.state,
        system_prompt=system_prompt,
        ca_pem=place.ca_pem,
        resume_session_id=resume_session_id,
        retired_session_id=retired_session_id,
        restore=restore,
        project_id=place.project_id,
        launch_name=launch_name,
        # Which seat this session is: the agent the place was opened for, in
        # the room or in one of its tasks. It names the directory the prompt
        # and the execution target go into, and it is in the launch identity —
        # so a session started under the previous per-room layout is replaced
        # on its next turn instead of being handed a room-mate's files.
        seat=seat_name(place.seat or place.agent_handle),
        own_login=place.own_login,
        own_key=place.own_key,
    )


def build_launch_script(**named) -> str:
    """The launcher a device runs for a Claude Code session."""
    holes = launch_holes(**named)
    return machine_launcher.launch_script(
        configure=holes.configure,
        credentials=holes.credentials,
        prepare=holes.prepare,
        command=holes.command,
    )
