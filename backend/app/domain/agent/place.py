"""A place: what of ours is on a machine we borrow, and what it can do.

Where the platform's own files sit
----------------------------------

A room's machine belongs to someone else. Everything the platform installs on
it — the executor and its helpers, the CLI, the environment runner, the launch
scripts, the session homes, the shared package store — goes under one root, so
that removing the platform from a machine is deleting one directory rather than
recalling every path some launcher ever wrote. That root is `footprint_root()`,
directly under the machine owner's own `$HOME`, and it is the whole of what
`cheese uninstall` removes.

Inside a session home there is a second name to read. `.claude` is the root
earlier launchers installed into, and a room does not move: it keeps its
executor, its markers and its helpers where the launcher that prepared it put
them until something prepares it again. Reading only the current root answers
"this room never had an executor" for a room that has one running. So the
current root is what we write, and `session_platform_dirs()` is what we read —
in this order, most recent first.

That pair exists INSIDE A SESSION HOME and nowhere else. On the machine's own
`$HOME` the platform has only ever written `footprint_root()`; the `~/.claude`
beside it is the machine owner's — their Claude Code credentials, their
settings, every transcript they have — and nothing here writes it, moves it or
removes it. An uninstall walks the footprint root and stops.

Six programs cannot ask this module and carry the names themselves: the
environment runner, the cleanup script, the executor bootstrap, the session
transfer and the sandbox CLI (`backend/sandbox/cheese`) all run where nothing of
ours is importable — two are piped in on stdin and have no `__file__` to look
at, one is written out beside the room's own files and run as a script, one is
exec'd out of a string, one is shipped into the agent's container as a
standalone program — and the connector is Go. Their copies are checked against
this module by `backend/tests/unit/test_footprint_root.py`. The values are
chosen here and nowhere else.

What it can do
--------------

The same module answers the other question about that borrowed machine: what
this place gives out. The capability a place can be asked for is named here, so
that the one physical fact behind it — are the hands the very machine the
session process runs on — is what upstream reads, and nothing has to ask a
channel which class it is (结论 24).
"""

import hashlib
import uuid

_ROOT = ".cheese"

# The directory the platform installed into inside a session home before the
# root moved. Session homes only: see the module docstring.
_PREVIOUS_SESSION_DIR = ".claude"


def footprint_root() -> str:
    """The one directory the platform writes under a machine's own `$HOME`."""
    return _ROOT


#: How a machine path names the enrollment's root: the connector running that
#: enrollment supplies CHEESE_PROFILE_ROOT (`.cheese`, or a named profile's
#: `.cheese/profiles/<name>`), and expands this where it resolves a path itself.
ROOT_PLACEHOLDER = "${CHEESE_PROFILE_ROOT:-" + _ROOT + "}"


def machine_root() -> str:
    """Execution root, resolved by the enrollment process on the machine."""
    return f"$HOME/{ROOT_PLACEHOLDER}"


def session_platform_dirs() -> tuple[str, ...]:
    """The platform's directories inside a SESSION home, current one first."""
    return (_ROOT, _PREVIOUS_SESSION_DIR)


# What a room's HOME is SHARED out of, and what a seat keeps for itself.
#
# A room's teammates share the machine, the checkout and the project store, and
# everything that says where any of those are. They share none of what a TURN
# writes: the forwarded-fs token, the execution target, the harness's system
# prompt, and every file the execution client derives from the config beside
# it (its `tmp/`, `plugin/`, `forwarded-project`, `mcp.json`, the shell prefix).
# Those belong to one seat's session, and two seats writing one path is how a
# room's second teammate starting a turn used to kill the first one's: the
# token was replaced under a turn that was mid-flight (its command died with
# exit 137) and the session came back pointed at the other seat's target.
#
# So the files that are per-seat live under this directory, one child per seat,
# inside the room's home. The room keeps `$HOME/.cheese/executor`,
# `.cheese-environment/status.json` and the `room/` checkout, which programs
# that resolve room paths find there, and in `$HOME/.claude/projects` the
# transcripts written before each seat kept its own (`device_launch`,
# `resource_cleanup`). Claude
# settings, skills, execution helpers and transcripts belong to a seat: a new
# launch must not replace a busy peer's files, and a transcript holds what its
# session was given, a person's private input among it.
SEATS_DIR = "seats"


def seat_key(agent_handle: str, inner_id: object = None) -> str:
    """Which seat a session takes: the agent's in its room, or that agent's
    in one task or 支线 of the room.

    A task's or a 支线's session is a conversation of its own beside the
    room's, for the same agent on the same machine, and it writes everything a
    seat writes — its launcher, its state, its credential, its prompt. Keyed by
    the handle alone, a task starting wrote the room session's credential with
    its own, and the room's agent was refused everywhere as working another
    conversation, while the task's launcher came up on the room's state and
    never answered.
    """
    return agent_handle if inner_id is None else f"{agent_handle}@{inner_id}"


def seat_name(seat: str) -> str:
    """One seat's name under `SEATS_DIR`, derived from its key (`seat_key`).

    The same sha256 the launcher file and the runner's state directory are
    named by (`launcher_path`,
    `machine_launcher.state_dir`): one key, one name, everywhere. An empty
    key is the room's own seat — a screen from before seats, a probe, a
    fixture — and hashes to a name of its own rather than to any teammate's.
    """
    return hashlib.sha256(seat.encode()).hexdigest()[:12]


def launcher_path(topic_id: uuid.UUID, seat: str = "") -> str:
    """The launcher file a screen runs, where `_ship_launcher` writes it.

    One per SEAT (`seat_key`), not one per room. The file says where that
    seat's runner keeps its state (``CLAUDE_STATE``); a screen reads it exactly
    once, at birth, and another seat's turn writing it in between leaves the
    first one coming up on the wrong state — its own socket, the one every
    later call dials, never bound. ``seat`` empty is the room's own file: a
    caller that has no seat (recovery of a screen from before seats) asks for
    the room's.
    """
    return f"{machine_root()}/launch/{topic_id}-{seat_name(seat)}.sh"


def seat_dir(home: str, seat: str = "") -> str:
    """Where one seat's own files go inside the room's home.

    ``home`` is the room's home as the backend names it — a path whose literal
    ``$HOME`` only the machine can resolve (`device_provider.device_home_dir`)
    — so the answer keeps that placeholder and stays a path the device's own
    shell is the one to expand.
    """
    return f"{home}/{_ROOT}/{SEATS_DIR}/{seat_name(seat)}"


# The directory inside a session's home that files fetched for the agent go
# into. The checkout the agent works in is that home's `room/`
# (`device_provider._work_dir`), so a name chosen here is a name chosen NOT to
# be in it.
#
# The sandbox CLI carries a copy (`backend/sandbox/cheese`): `cheese library
# get` writes its default here rather than into the work tree, and the two
# copies are held together by `tests/unit/test_footprint_root.py`.
STAGED_DIR = "attachments"

#: The checkout, relative to a session's home — **the name is chosen here**, and
#: the code that creates the directory reads it from here. That is the whole
#: point: a rule that names the directory it excludes is only checkable while
#: the name it excludes and the name the checkout actually gets are the same
#: string. Declared beside the rule and read by nobody who makes the directory,
#: it would go on rejecting `room/` after a rename while waving the real
#: checkout through.
#:
#: `device_provider._work_dir` builds the path the backend hands a machine.
#: The executor bootstrap and cleanup script run on the machine without
#: importing this module. `tests/unit/test_footprint_root.py` checks their
#: copies of the checkout name and footprint root.
#:
CHECKOUT_DIR = "room"

#: Under the footprint root, beside the rooms and never inside one: which rooms
#: run in a sandbox, a file per room naming the release it was started from
#: (`remote_execution/bootstrap.record_sandbox`). A sandboxed room can write all
#: of its home, so what runs outside its sandbox for it — the teardown, the
#: environment reset — reads this to take its programs from that release, which
#: no room can write, rather than from the room. Copied by the bootstrap and the
#: cleanup script, held to this one by `tests/unit/test_footprint_root.py`.
SANDBOXES_DIR = "sandboxes"

#: Under the enrollment root: the checkouts rooms on the machine kept there
#: (`device_provider.DEVICE_WORK_ROOT`), none of which a member's own Claude
#: Code there is given.
WORK_DIR = "work"

#: Under the enrollment root: every login its team gave the platform on the
#: machine, the first (`CLAUDE_LOGIN_DIR`) and the rest (`CLAUDE_LOGINS_DIR`).
#: A member's own Claude Code there keeps its own and sees none of the others
#: (`device_launch._OWN_LOGIN_CREDENTIALS`).
LOGINS_DIR = "logins"

#: Under the enrollment root: the first Claude Code login its team gives the
#: platform on a machine (`cheesehost claude login`), kept apart from the
#: owner's own `~/.claude`, which the machine calls `login_kind.FIRST_LOGIN`.
#: A session of the owner's own Claude Code keeps its own `CLAUDE_CONFIG_DIR`
#: and reads its login's directory as its credential store
#: (`CLAUDE_SECURESTORAGE_CONFIG_DIR`), so every session on the machine with
#: that login shares it and Claude Code's own refresh renews it for all of
#: them. On macOS the login is a Keychain item named after this path; the
#: connector retains that item's namespace when moving the old shared directory.
#: The connector writes it
#: (`cli/internal/claudecode`) and the backend's probe reads it; both copies
#: are held to this one by `tests/unit/test_footprint_root.py`.
CLAUDE_LOGIN_DIR = f"{LOGINS_DIR}/claude-login"

#: Under the enrollment root: every further login, one directory each, named by
#: what the machine calls it. Held to the connector's copy by the same test.
CLAUDE_LOGINS_DIR = f"{LOGINS_DIR}/claude-logins"


#: In a migrated login: a security command retaining its original Keychain
#: items while credential files are read from the enrollment's new directory.
CLAUDE_KEYCHAIN_DIR = "keychain"

#: The Python the platform's own programs on a machine run on, as a shell word:
#: the one its connector placed under the enrollment root and names by path
#: (`cli/internal/devenv`, `runtimepath.Python`), never a `python3` found on
#: PATH, which on a person's machine is theirs (nix, uv, pyenv) and may sit in
#: a home a session is kept from. Where the connector placed none, the shell
#: stops there and says so: in the words of a connector that tried and could
#: not (``CHEESE_NO_PYTHON``, `runtimepath.NoPython`), and otherwise in
#: ``NO_PLATFORM_PYTHON``, which only a connector from before it placed one
#: leaves to be said (`device_hub_rpc._platform_python_unknown`). A launch
#: checks it once (`machine_launcher`) and then names `"$CHEESE_PYTHON"`
#: itself.
NO_PLATFORM_PYTHON = (
    "the connector has placed no Python on this machine;"
    " restart the connector to place it"
)
PLATFORM_PYTHON = '"${CHEESE_PYTHON:?${CHEESE_NO_PYTHON:-' + NO_PLATFORM_PYTHON + '}}"'

#: The same Python in a command a room's executor runs for the platform (pi's
#: reading of the project, its jobs' relay). An executor of this release always
#: names it (`runtime.Executor`). One started by an earlier release names none,
#: and nothing is pushed into it: its sandbox may not even see the Python the
#: machine has now. These commands run there on the `python3` its PATH finds,
#: as they always did with it. This is a rollout compatibility path: it keeps
#: pi working in a room or private chat whose executor stayed running across
#: the update (a background command still running, a release store too full to
#: stage the new release, a private chat's container from an earlier turn),
#: at the cost of those rooms still running pi's helpers on the project's
#: `python3` until that executor is replaced at its next idle point. It is
#: removed, leaving `PLATFORM_PYTHON`, once no executor from before this
#: release can still be running.
EXECUTOR_PYTHON = '"${CHEESE_PYTHON:-python3}"'

#: A member's own Claude Code on a connection their account holds (#2991): its
#: session host is the deployment's, and the connection reaches the launch as
#: these variables of the session it starts. The launch turns them into Claude
#: Code's own (`ANTHROPIC_BASE_URL`, the key, the model) and removes them, so
#: nothing else the launch starts reads them. ``OWN_KEY`` marks such a session;
#: ``OWN_MODEL_AUTH`` is ``api_key`` (an Anthropic key, sent as ``x-api-key``)
#: or ``bearer`` (a model service's, as ``ANTHROPIC_AUTH_TOKEN``).
OWN_KEY = "CHEESE_OWN_KEY"
#: A member's own Claude Code on a login on its owner's machine: which of the
#: machine's logins its session signs in with, as the machine calls it
#: (`login_kind.FIRST_LOGIN` for the one in `CLAUDE_LOGIN_DIR`).
OWN_LOGIN_ID = "CHEESE_OWN_LOGIN_ID"
OWN_MODEL_BASE_URL = "OWN_MODEL_BASE_URL"
OWN_MODEL_KEY = "OWN_MODEL_KEY"
OWN_MODEL_AUTH = "OWN_MODEL_AUTH"
OWN_MODEL = "OWN_MODEL"
