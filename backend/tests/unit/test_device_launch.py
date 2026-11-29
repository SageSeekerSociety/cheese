"""Device launcher: the isolated config, the pinned build, and the runner it starts."""

import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path

import pytest

from app.domain.agent import machine_launcher, place
from app.domain.agent.harness.claude_code import ClaudeLaunch, device_launch
from app.domain.agent.harness.claude_code.cli import DISALLOWED_TOOLS, LAUNCH_ARGS
from app.domain.agent.harness.claude_code.remote_execution import (
    client as executor_client,
)
from app.domain.agent.harness.claude_code.remote_execution import (
    release as resident_release,
)
from app.domain.agent.harness.claude_code.session_launch import (
    session_settings,
)
from app.domain.agent.launch import MachinePlace
from app.domain.project_skill.service import session_skill_bundle

PIN = device_launch.CLAUDE_PINNED_VERSION
STATE = "$HOME/.cheese/harness/p/r/claude-code/deadbeef"


def seat_of(session: Path) -> Path:
    """Where the launch puts the session's own files (`place.seat_dir`).

    The launcher is the READER here: the prompt it appends and the target its
    client bootstraps against are the seat's, and the seat of a launch this
    module drives is the one an empty handle names (`launch_holes` with no
    `seat`), the same name the backend derives from the agent's handle.
    """
    return Path(place.seat_dir(str(session)))


def _script(**named) -> str:
    named.setdefault("state", STATE)
    return device_launch.build_launch_script(**named)


def _tmux_ge_30() -> bool:
    if not shutil.which("tmux"):
        return False
    out = subprocess.run(["tmux", "-V"], capture_output=True, text=True).stdout
    m = re.search(r"(\d+)\.(\d+)", out)
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= (3, 0)


def _clean_environ() -> dict[str, str]:
    """The test runner's environment, minus what would steer a launch.

    A developer running this inside tmux carries TMUX, and the launcher asks
    that server which session it is in.
    """
    env = dict(os.environ)
    for key in ("TMUX", "TMUX_PANE", "CLAUDE_CONFIG_DIR", "CHEESE_API"):
        env.pop(key, None)
    for key in list(env):
        if key.lower() in ("https_proxy", "http_proxy", "all_proxy"):
            env.pop(key)
    return env


def test_launch_timings_append_without_logging_credentials(tmp_path):
    script = _script()
    start = script.index("cheese_launch_phase() {")
    end = script.index("cheese_launch_phase started", start)
    function = script[start:end]
    directory = tmp_path / ".cheese/launch"
    directory.mkdir(parents=True)
    env = {
        "REAL_HOME": str(tmp_path),
        "CHEESE_TOPIC": "test-room",
        "CHEESE_TOKEN": "must-not-be-logged",
        "EPOCHREALTIME": "123.456",
    }
    for _ in range(2):
        result = subprocess.run(
            ["sh", "-c", function + "cheese_launch_phase started"],
            env=env,
            capture_output=True,
            check=True,
        )
        assert result.stdout == result.stderr == b""
    assert (directory / "test-room.timing").read_text() == (
        "123.456 started\n123.456 started\n"
    )
    # A shell without the clock leaves diagnostics off and launch successful.
    env.pop("EPOCHREALTIME")
    subprocess.run(
        ["sh", "-c", function + "cheese_launch_phase skipped"], env=env, check=True
    )
    assert "skipped" not in (directory / "test-room.timing").read_text()


def _place(
    *,
    home_dir="/dev/home",
    work_dir="/dev/work",
    topic_id="",
    execution_target=None,
    ca_pem="",
    seat="",
) -> MachinePlace:
    return MachinePlace(
        home=home_dir,
        workdir=work_dir,
        store="$HOME/.cheese/store/P",
        state=STATE,
        api_base="http://h",
        project_id="P",
        topic_id=topic_id,
        agent_handle="ops",
        execution_target=execution_target,
        ca_pem=ca_pem,
        seat=seat,
    )


def _screen_launch(
    *,
    token="tok",
    resume_session_id=None,
    extra_env=None,
    system_prompt="",
    **place,
) -> tuple[list[str], dict[str, str]]:
    """What the device channel does: say where, ask the plan what to run.

    A helper here rather than in the product, because assembling the two halves
    is the CHANNEL's job — this is how a test reaches the same result without
    standing up a device.
    """
    where = _place(**place)
    plan = ClaudeLaunch(
        system_prompt=system_prompt, resume_session_id=resume_session_id
    )
    command, env = machine_launcher.screen_launch(where, plan.on(where), token=token)
    env.update(extra_env or {})
    return command, env


def test_build_screen_launch_shapes_command_and_env():
    command, env = _screen_launch(
        token="scoped-tok", extra_env={"ANTHROPIC_BASE_URL": "http://gw"}
    )
    assert command[0] == "bash" and command[1] == "-lc"
    script = command[2]
    assert 'cat > "$SEAT/remote-session/base-settings.json"' in script
    # What the screen runs is the runner; claude is the command it is handed.
    assert script.rstrip().endswith('exit "$RESULT"')
    assert 'eval "exec $ENVIRONMENT_CMD"$CLAUDE_RUNNER""' in script
    assert 'export CHEESE_CLAUDE_COMMAND="$CLAUDE"' in script
    assert env["CHEESE_TOKEN"] == "scoped-tok"
    assert env["CHEESE_HOME"] == "/dev/home" and env["CHEESE_WORK"] == "/dev/work"
    assert env["CHEESE_AUTHOR"] == "ops"
    # 结论 46: the binding is resolved at admission, never carried on the screen.
    assert "CLAUDE_MODEL" not in env
    assert env["ANTHROPIC_BASE_URL"] == "http://gw"
    assert "CHEESE_RESUME_SESSION" not in env


def test_a_resume_is_offered_to_the_runner_through_the_environment():
    _, env = _screen_launch(resume_session_id="11111111-2222-3333-4444-555555555555")
    assert env["CHEESE_RESUME_SESSION"] == "11111111-2222-3333-4444-555555555555"


def test_the_contract_stays_put_across_the_rooms_own_turns():
    """The system prompt is rebuilt every turn and the resume offer names the
    conversation; neither is something a live session has to be replaced for."""
    first = device_launch.launch_holes(state=STATE, system_prompt="你是芝士。")
    later = device_launch.launch_holes(
        state=STATE,
        system_prompt="你是芝士。今天的记忆不一样了。",
        resume_session_id="11111111-2222-3333-4444-555555555555",
    )
    assert first.command == '"$CLAUDE_RUNNER"'
    assert later.contract == first.contract


def test_a_release_that_changes_only_the_installer_relaunches_no_session(
    monkeypatch,
):
    """The installer of the pinned build runs before a session starts and is
    not kept by it, so a deploy that edits only it leaves live sessions be."""
    before = device_launch.launch_holes(state=STATE)
    real = Path.read_text

    def edited(self, *args, **kwargs):
        text = real(self, *args, **kwargs)
        return text + "\n# edited\n" if self.name == "executor_download.py" else text

    monkeypatch.setattr(Path, "read_text", edited)
    after = device_launch.launch_holes(state=STATE)

    assert "# edited" in after.prepare
    assert after.contract == before.contract


def test_the_contract_moves_with_whatever_the_session_reads_only_at_launch(
    monkeypatch,
):
    before = device_launch.launch_holes(state=STATE).contract

    monkeypatch.setattr(device_launch, "LAUNCH_ARGS", [*LAUNCH_ARGS, "--verbose"])
    assert device_launch.launch_holes(state=STATE).contract != before
    monkeypatch.undo()

    monkeypatch.setattr(
        device_launch, "session_settings", lambda: {"env": {"SOMETHING": "new"}}
    )
    assert device_launch.launch_holes(state=STATE).contract != before


def _commit_in_session(command: list[str], env: dict[str, str], repo: Path) -> str:
    """Commit in ``repo`` from the session's shell — the launch script up to the
    point the agent starts — on a machine with no git identity of its own, and
    return the commit's author and committer."""
    script = command[2]
    start = script.index('SEATD="$HOME/.cheese/seats/')
    end = script.index('cat > "$HOME/.cheese/cheese-environment.py"')
    shell = {
        **_clean_environ(),
        **env,
        "HOME": env["CHEESE_HOME"],
        # No identity from the machine: not its config, not its account name.
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    Path(env["CHEESE_HOME"]).mkdir(parents=True, exist_ok=True)
    (Path(env["CHEESE_HOME"]) / ".gitconfig").write_text(
        "[user]\n\tuseConfigOnly = true\n"
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        [
            "sh",
            "-c",
            script[start:end] + 'git -C "$1" -c commit.gpgsign=false '
            "commit -q --allow-empty -m Fix",
            "sh",
            str(repo),
        ],
        env=shell,
        check=True,
        capture_output=True,
    )
    return subprocess.check_output(
        ["git", "log", "-1", "--format=%an <%ae>%n%cn <%ce>"], cwd=repo, text=True
    )


def test_agent_authors_real_commit_and_platform_commits_it(tmp_path):
    command, env = _screen_launch(
        token="test", home_dir=str(tmp_path / "home"), work_dir=str(tmp_path)
    )
    actual = _commit_in_session(command, env, tmp_path / "repo")
    assert actual.splitlines() == [
        "ops <ops@agent.cheese.local>",
        "芝士 <cheese@zhishi.local>",
    ]


def test_a_tasks_checkout_names_its_own_author_over_the_teammate(tmp_path):
    """The teammate is only the default: a checkout that names an author (a
    task's, per `cheese worktree`) commits as that author."""
    command, env = _screen_launch(
        token="test", home_dir=str(tmp_path / "home"), work_dir=str(tmp_path)
    )
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Owner"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "owner@example.com"],
        check=True,
    )
    actual = _commit_in_session(command, env, repo)
    assert actual.splitlines()[0] == "Owner <owner@example.com>"


def test_the_room_bounds_how_deep_and_how_wide_its_work_can_go():
    # A piece of work IS a subagent of the room's session, so the room's two
    # structural limits are these env vars and nothing else enforces them.
    _, env = _screen_launch()
    # 深度的默认值。
    assert env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] == "1"
    # How many pieces of work a room runs at once, sharing one tree.
    assert env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "4"
    # The build's own feedback tool would send a report nowhere the platform reads.
    assert env["DISABLE_FEEDBACK_COMMAND"] == "1"


def test_how_deep_a_session_may_spawn_is_a_deployment_setting(monkeypatch):
    """深度是部署设的，不是写死的设计约束（结论 33）。"""
    from app.core.config import settings

    monkeypatch.setattr(settings, "claude_code_max_subagent_spawn_depth", 3)

    _, env = _screen_launch()

    assert env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] == "3"


def _commands_in(script: str) -> list[str]:
    """The lines the shell would run, with heredoc bodies left out.

    Files travel inside the script as heredoc bodies — the skills as a small
    Python program, the helpers as `cat > ... <<'MARKER'`. Those lines are DATA.
    Reading the script as a flat
    list of lines would judge a Python variable named `node` to be a node
    command, which is exactly the mistake to avoid in a test about what the
    script runs.
    """
    commands: list[str] = []
    body_until: str | None = None
    for line in script.splitlines():
        if body_until is not None:
            if line.strip() == body_until:
                body_until = None
            continue
        opened = re.search(r"<<-?'?([A-Za-z_][A-Za-z0-9_]*)'?", line)
        if opened:
            body_until = opened.group(1)
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            commands.append(stripped)
    return commands


def test_the_launch_needs_no_interpreter_the_machine_may_not_have():
    """A machine whose `claude` is the native binary has no node.

    MicroCloud's Debian image is exactly that, and the script runs under `set -e`
    — so a node step aborts the whole launch with nothing saying why.
    """
    assert not any(c.startswith("node ") for c in _commands_in(_script()))


def test_the_proxy_ca_rides_the_script_and_names_its_real_path():
    """Subscription turns: the backend's CA path means nothing on the device, and
    the server cannot know the device user's home — so the CA BYTES travel in the
    script, and the script itself exports NODE_EXTRA_CA_CERTS at the real
    (post-substitution) location."""
    pem = "-----BEGIN CERTIFICATE-----\nDEVCA\n-----END CERTIFICATE-----"
    script = _script(ca_pem=pem)
    assert "cat > \"$HOME/.claude/proxy-ca.pem\" <<'CHEESECA'" in script
    assert "DEVCA" in script
    assert 'export NODE_EXTRA_CA_CERTS="$HOME/.claude/proxy-ca.pem"' in script


def test_no_ca_means_no_ca_block():
    """The gateway path must not write a stray cert file or export a CA path
    that points at nothing (an empty NODE_EXTRA_CA_CERTS breaks TLS wholesale)."""
    script = _script()
    assert "CHEESECA" not in script
    assert 'export NODE_EXTRA_CA_CERTS="$HOME/.claude/proxy-ca.pem"' not in script


def test_build_screen_launch_threads_the_ca_through():
    command, _env = _screen_launch(
        ca_pem="-----BEGIN CERTIFICATE-----\nDEVCA\n-----END CERTIFICATE-----"
    )
    assert "DEVCA" in command[2]


# --- the prepare hole, run for real -------------------------------------------
# What it decides — which binary, whether it is new enough, what argv the runner
# is handed — is only ever evaluated by a shell on the machine.


def _stand_in_claude(path: Path, *, version: str = PIN) -> Path:
    """A `claude` that answers `--version` and otherwise records how it was run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo "{version} (Claude Code)"; exit 0; fi\n'
        'out="$(dirname "$0")/ran"\n'
        'printf "%s\\n" "$@" > "$out.args"\n'
        'printf "%s" "$CLAUDE_CONFIG_DIR" > "$out.config"\n'
        'printf "%s" "${BUN_OPTIONS:-}" > "$out.bun"\n'
        'printf "%s" "${CLAUDE_CODE_OAUTH_TOKEN:-}" > "$out.token"\n'
        'printf "%s" "${CLAUDE_SECURESTORAGE_CONFIG_DIR:-}" > "$out.store"\n'
    )
    path.chmod(0o755)
    return path


def _platform_python(owner: Path) -> Path:
    """The Python the connector places for the platform's programs, where it
    places it (`cli/internal/devenv`), whose executor-client `bootstrap` runs
    the command it wraps; each run's arguments are kept beside it in `ran`.

    Every launch hands `claude` to the executor client, which needs an executor
    to prepare against; this one passes the command straight through, so what the
    launcher decided is what the stand-in receives. Everything else reaches the
    real interpreter.
    """
    client = owner / ".cheese/runtime/python/bin/python3"
    client.parent.mkdir(parents=True, exist_ok=True)
    client.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> {shlex.quote(str(client.parent.parent / "ran"))}\n'
        'case "$1" in */remote-execution/client.py)\n'
        '  [ "$2" = bootstrap ] && shift 3 && exec "$@" ;;\n'
        "esac\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    client.chmod(0o755)
    return client


def _prepare_script(
    session: Path, *, system_prompt: str = "", handle: str = ""
) -> tuple[str, Path]:
    """The prepare hole alone, as its own `sh` file, for one seat of ``session``.

    A file rather than `sh -c`: the hole carries the runner archive, and Linux
    caps one argument far below it.
    """
    holes = device_launch.launch_holes(
        state=STATE, system_prompt=system_prompt, seat=place.seat_name(handle)
    )
    # What `configure` has already done by the time `prepare` runs: the seat
    # exists, and the prompt this session was launched with is in it.
    seat = Path(place.seat_dir(str(session), handle))
    seat.mkdir(parents=True, exist_ok=True)
    if system_prompt:
        (session / ".claude").mkdir(exist_ok=True)
        (seat / "cheese-system-prompt.md").write_text(system_prompt)
    script = (
        "set -e\ncheese_launch_phase() { :; }\n"
        # What `configure` leaves behind for `prepare`: the seat this session's
        # own files go in. A real launch runs the two in one shell, so this
        # holds the hole's reader against the same name the writer uses.
        + f'SEAT="{seat}"\n'
        + holes.prepare
        + 'printf "%s\\n" "$CHEESE_CLAUDE_COMMAND" > "$HOME/command"\n'
        + 'printf "%s\\n" "$CLAUDE_RUNNER" > "$HOME/runner"\n'
    )
    return script, seat


def _run_prepare(
    tmp_path,
    *,
    api: str = "",
    system_prompt: str = "",
    handle: str = "",
    target=None,
):
    """`_prepare_script` run the way the launcher runs it: with the session
    home, the owner's home and the executor target already set."""
    owner = tmp_path / "owner"
    session = owner / ".cheese/home/room"
    session.mkdir(parents=True, exist_ok=True)
    script, _seat = _prepare_script(session, system_prompt=system_prompt, handle=handle)
    env = {
        **_clean_environ(),
        "PATH": "/usr/bin:/bin",
        "CHEESE_PYTHON": str(_platform_python(owner)),
        "HOME": str(session),
        "REAL_HOME": str(owner),
        "CHEESE_EXECUTION_TARGET": json.dumps(target or {"kind": "deferred"}),
    }
    if api:
        env["CHEESE_API"] = api
    # A file, not `sh -c`: the hole carries the runner archive, and Linux caps
    # one argument far below it.
    runnable = tmp_path / "prepare.sh"
    runnable.write_text(script)
    result = subprocess.run(
        ["sh", str(runnable)], env=env, capture_output=True, text=True, timeout=30
    )
    return owner, session, result


def _argv(command: str, *, cwd: Path, python: Path | None = None) -> list[str]:
    """What the runner's `sh -c "exec <command>"` would hand exec. The command
    names the launch's Python by its variable, which ``python`` sets."""
    return subprocess.check_output(
        ["sh", "-c", 'eval "set -- $1"; printf "%s\\n" "$@"', "sh", command],
        text=True,
        cwd=cwd,
        env={**os.environ, **({"CHEESE_PYTHON": str(python)} if python else {})},
    ).splitlines()


def test_the_runner_is_handed_the_pinned_build_behind_the_executor_client(tmp_path):
    owner = tmp_path / "owner"
    claude = _stand_in_claude(owner / ".local/bin/claude")
    _, session, result = _run_prepare(tmp_path, system_prompt="be kind\n")

    assert result.returncode == 0, result.stderr
    seat = seat_of(session)
    argv = _argv(
        (session / "command").read_text().strip(),
        cwd=tmp_path,
        python=owner / ".cheese/runtime/python/bin/python3",
    )
    assert argv[:4] == [
        # The Python the connector placed, by path (`place.PLATFORM_PYTHON`).
        str(owner / ".cheese/runtime/python/bin/python3"),
        # The client belongs to this seat and cannot replace a running peer's.
        f"{seat}/remote-execution/client.py",
        "bootstrap",
        # The target is the SEAT's: what this session is handed.
        f"{seat}/remote-target.json",
    ]
    assert argv[4:] == [
        str(claude),
        *LAUNCH_ARGS,
        "--append-system-prompt-file",
        f"{seat}/cheese-system-prompt.md",
    ]
    # None of the flags the terminal launch needed survives the move to `-p`.
    assert "--dangerously-skip-permissions" not in argv
    assert "--remote-control" not in argv
    assert json.loads((seat / "remote-target.json").read_text()) == {"kind": "deferred"}


def test_two_seats_of_a_room_keep_their_own_prompt_and_target(tmp_path):
    """一个话题两个座位（docs/manual/dev/turn.md #seats-session）：系统提示和目标文件
    各写在各的座位目录，谁的一轮都不碰对方的。

    Both of these differ per teammate and both were written to one path the
    whole room shared, so a room-mate's turn replaced them under the session
    already running: its next executor call came back 「Execution credential
    does not own this session」 and the turn it was in the middle of died with
    it (2026-09-29 05:39).
    """
    _stand_in_claude(tmp_path / "owner/.local/bin/claude")
    first_target = {"kind": "deferred", "who": "cheese-a"}
    second_target = {"kind": "deferred", "who": "cheese-b"}

    def prompt_file(command: str) -> str:
        argv = _argv(command.strip(), cwd=tmp_path)
        return argv[argv.index("--append-system-prompt-file") + 1]

    _, session, first = _run_prepare(
        tmp_path, system_prompt="你是甲。", handle="cheese-a", target=first_target
    )
    assert first.returncode == 0, first.stderr
    first_command = (session / "command").read_text()
    mine = Path(place.seat_dir(str(session), "cheese-a"))

    _, _, second = _run_prepare(
        tmp_path, system_prompt="你是乙。", handle="cheese-b", target=second_target
    )
    assert second.returncode == 0, second.stderr
    second_command = (session / "command").read_text()
    theirs = Path(place.seat_dir(str(session), "cheese-b"))
    assert mine != theirs

    # Each session reads its own prompt and is handed its own target.
    assert prompt_file(first_command) == f"{mine}/cheese-system-prompt.md"
    assert prompt_file(second_command) == f"{theirs}/cheese-system-prompt.md"
    assert (mine / "cheese-system-prompt.md").read_text() == "你是甲。"
    assert (theirs / "cheese-system-prompt.md").read_text() == "你是乙。"
    assert json.loads((mine / "remote-target.json").read_text()) == first_target
    assert json.loads((theirs / "remote-target.json").read_text()) == second_target
    # And neither turn left anything of its own in a path the room shares.
    assert not (session / ".cheese/remote-target.json").exists()
    assert not (session / ".claude/cheese-system-prompt.md").exists()


def test_an_empty_system_prompt_adds_no_flag(tmp_path):
    _stand_in_claude(tmp_path / "owner/.local/bin/claude")
    _, session, result = _run_prepare(tmp_path)

    assert result.returncode == 0, result.stderr
    command = (session / "command").read_text()
    assert "--append-system-prompt-file" not in command


def test_the_runner_keeps_its_state_in_the_owners_home(tmp_path):
    """The state is the CONNECTOR's `$HOME/...`: the owner's, which outlives the
    session home a relaunch rebuilds, and whose path the backend derives the
    socket from."""
    _stand_in_claude(tmp_path / "owner/.local/bin/claude")
    owner, session, result = _run_prepare(tmp_path)

    assert result.returncode == 0, result.stderr
    state = owner / STATE.removeprefix("$HOME/")
    assert state.is_dir()
    assert oct(state.stat().st_mode & 0o777) == "0o700"
    (artifact,) = state.glob("runner-*")
    assert _modules(artifact) == _shipped_modules()
    line = (session / "runner").read_text().strip()
    assert _argv(
        line, cwd=tmp_path, python=owner / ".cheese/runtime/python/bin/python3"
    ) == [
        str(owner / ".cheese/runtime/python/bin/python3"),
        "-I",
        "-S",
        str(artifact),
        "--state",
        str(state),
    ]
    # Its own stderr is kept where the pane's death cannot take it.
    assert line.endswith(f'2>>"{state}/runner.log"')


def _shipped_modules() -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(device_launch.build())) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _modules(folder: Path) -> dict[str, bytes]:
    """The runner's modules as they are on the machine, without the compiled
    copies Python keeps beside them."""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def _runner_of(session: Path) -> Path:
    """The runner a launch hands the session, as its command names it."""
    return Path(_argv((session / "runner").read_text().strip(), cwd=session)[3])


def test_a_live_runners_modules_are_never_overwritten(tmp_path):
    """The runner is named by its digest: a launch that ships the same runner
    writes nothing, and one that ships a new one leaves the old one in place
    for the runner still importing from it."""
    _stand_in_claude(tmp_path / "owner/.local/bin/claude")
    owner, _, first = _run_prepare(tmp_path)
    assert first.returncode == 0, first.stderr
    state = owner / STATE.removeprefix("$HOME/")
    (artifact,) = state.glob("runner-*")
    stamps = {path: path.stat().st_mtime_ns for path in artifact.rglob("*.py")}
    live = state / "runner-0000"
    live.mkdir()
    (live / "__main__.py").write_text("in use")

    shutil.rmtree(owner / ".cheese/home")
    _, session, second = _run_prepare(tmp_path)

    assert second.returncode == 0, second.stderr
    assert _runner_of(session) == artifact
    assert {path: path.stat().st_mtime_ns for path in artifact.rglob("*.py")} == stamps
    assert (live / "__main__.py").read_text() == "in use"


@pytest.mark.parametrize("damage", ["deleted", "changed"])
def test_a_runner_damaged_on_the_machine_is_not_the_one_started(tmp_path, damage):
    """A module removed or edited on the machine since it was unpacked would
    fail the session halfway, or run code the platform did not ship: the next
    launch runs the release as shipped, and leaves the damaged copy to any
    runner still using it."""
    _stand_in_claude(tmp_path / "owner/.local/bin/claude")
    owner, _, first = _run_prepare(tmp_path)
    assert first.returncode == 0, first.stderr
    state = owner / STATE.removeprefix("$HOME/")
    (artifact,) = state.glob("runner-*")
    module = artifact / "app/domain/agent/harness/claude_code/runner.py"
    if damage == "deleted":
        module.unlink()
    else:
        module.write_text("raise SystemExit('not the shipped runner')\n")

    shutil.rmtree(owner / ".cheese/home")
    _, session, second = _run_prepare(tmp_path)

    assert second.returncode == 0, second.stderr
    assert _modules(_runner_of(session)) == _shipped_modules()


def test_a_build_under_the_floor_is_refused_by_name(tmp_path):
    _stand_in_claude(tmp_path / "owner/.local/bin/claude", version="2.1.100")
    _, session, result = _run_prepare(tmp_path)

    assert result.returncode == 1
    assert f"claude 2.1.100 at {tmp_path}/owner/.local/bin/claude is older" in (
        result.stderr
    )
    assert not (session / "command").exists()


def test_the_bootstrap_takes_a_version_only_from_the_binary_it_was_read_off(
    monkeypatch,
):
    """The launcher hands on the version it read so the bootstrap need not
    start the build again to ask; an answer about any other binary is no
    answer about this one, and the bootstrap asks for itself."""
    monkeypatch.setenv(executor_client.CLAUDE_CHECKED, "2.1.316 /opt/a b/claude")

    assert executor_client.checked_version("/opt/a b/claude") == "2.1.316"
    assert executor_client.checked_version("/usr/local/bin/claude") is None

    monkeypatch.delenv(executor_client.CLAUDE_CHECKED)

    assert executor_client.checked_version("/opt/a b/claude") is None


def test_no_claude_anywhere_is_named_not_started(tmp_path):
    _, session, result = _run_prepare(tmp_path)

    assert result.returncode == 1
    assert "cheese-launch: no claude binary found" in result.stderr
    assert not (session / "command").exists()


def test_a_missing_pin_is_fetched_from_the_platform_and_preferred(tmp_path):
    """A pin bump reaches a machine enrolled under the old pin at its next
    launch: the pinned build is placed from the platform and wins over whatever
    the machine has on its own."""
    _stand_in_claude(tmp_path / "owner/.local/bin/claude")
    with _platform_server(None) as (api, hits):
        owner, session, result = _run_prepare(tmp_path, api=api + "/")

    assert result.returncode == 0, result.stderr
    pin = owner / ".cheese/claude/versions" / PIN
    assert pin.is_file() and os.access(pin, os.X_OK)
    (url,) = hits
    assert re.fullmatch(
        rf"/connector/claude/{re.escape(PIN)}/"
        r"(linux|darwin)-(x64|arm64)(-musl)?/claude",
        url,
    )
    argv = _argv((session / "command").read_text().strip(), cwd=tmp_path)
    assert argv[4] == str(pin)


def test_a_failed_fetch_falls_back_to_the_machines_own_build(tmp_path):
    claude = _stand_in_claude(tmp_path / "owner/.local/bin/claude")
    with _platform_server(None, claude=None) as (api, _):
        owner, session, result = _run_prepare(tmp_path, api=api)

    assert result.returncode == 0, result.stderr
    assert f"could not fetch claude {PIN}" in result.stderr
    # Nothing a later attempt could mistake for the build; the lock stays.
    assert [p.name for p in (owner / ".cheese/claude/versions").iterdir()] == [
        f"{PIN}.lock"
    ]
    argv = _argv((session / "command").read_text().strip(), cwd=tmp_path)
    assert argv[4] == str(claude)


def test_a_present_pin_is_not_fetched_again(tmp_path):
    owner = tmp_path / "owner"
    pin = _stand_in_claude(owner / ".cheese/claude/versions" / PIN)
    with _platform_server(None) as (api, hits):
        _, session, result = _run_prepare(tmp_path, api=api)

    assert result.returncode == 0, result.stderr
    assert hits == []
    argv = _argv((session / "command").read_text().strip(), cwd=tmp_path)
    assert argv[4] == str(pin)


def test_a_fetch_that_was_cut_off_is_continued_not_restarted(tmp_path):
    """The build is a quarter of a gigabyte. What an earlier attempt fetched —
    this launch's, a room's preparation, or the desktop app fetching it ahead —
    is kept beside the pin, and the next launch asks only for the rest."""
    owner = tmp_path / "owner"
    versions = owner / ".cheese/claude/versions"
    versions.mkdir(parents=True)
    held = len(_served_build()) // 2
    (versions / f"{PIN}.partial").write_bytes(_served_build()[:held])
    ranges: list[str | None] = []
    with _platform_server(None, ranges=ranges) as (api, _):
        _, session, result = _run_prepare(tmp_path, api=api)

    assert result.returncode == 0, result.stderr
    assert ranges == [f"bytes={held}-"]
    pin = versions / PIN
    assert pin.read_bytes() == _served_build()
    argv = _argv((session / "command").read_text().strip(), cwd=tmp_path)
    assert argv[4] == str(pin)


# --- the whole launcher, run for real ------------------------------------------


def _machine(tmp_path, *, api: str = ""):
    """An owner's home with a stand-in claude, a project, and the launch env."""
    owner = tmp_path / "owner"
    (owner / ".claude").mkdir(parents=True)
    work = tmp_path / "project"
    work.mkdir()
    session = owner / ".cheese/home/room"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # The launch trusts a directory the connector names only under its own
    # `runtime`, where the connector links what it found elsewhere.
    named = owner / ".cheese/runtime/test-bin"
    named.parent.mkdir(parents=True, exist_ok=True)
    named.symlink_to(bindir)
    claude = _stand_in_claude(owner / ".local/bin/claude")
    env = {
        **_clean_environ(),
        "PATH": f"{bindir}:{os.environ['PATH']}",
        # The launch searches only directories the connector names, its own
        # placed programs and the system's: stand-ins for the machine's
        # programs go in one the connector names.
        "CHEESE_RUNTIME_PATH": str(named),
        "CHEESE_PYTHON": str(_platform_python(owner)),
        "HOME": str(owner),
        "CHEESE_HOME": str(session),
        "CHEESE_WORK": str(work),
        "CHEESE_TOPIC": "room",
        "CHEESE_AUTHOR": "ops",
        "CHEESE_EXECUTION_TARGET": json.dumps({"kind": "deferred"}),
    }
    if api:
        env["CHEESE_API"] = api
        # Keep the detached document-tool fetch from starting after the test.
        chain = owner / ".cheese/toolchain"
        for tool, version, kind, name in machine_launcher.toolchain.PLACEMENTS:
            target = chain / (
                "fonts/" + machine_launcher.toolchain.fonts_pin()
                if kind == "font"
                else f"{tool}/{version}"
            )
            target.mkdir(parents=True, exist_ok=True)
            (target / name).write_text("fixture")
            (target / name).chmod(0o755)
    return owner, session, work, claude, env


def _seed_skill_cache(owner: Path) -> None:
    """Put this project's skill bundle where a machine that already fetched it
    keeps it (device_launch addresses the skills by content, and the cache is
    the hit path). A launch then installs them with no platform to ask."""
    bundle = session_skill_bundle(None)
    digest = hashlib.sha256(bundle).hexdigest()
    cache = owner / ".cheese/skill-bundles" / f"{digest}.json.gz"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(bundle)


def _launch(tmp_path, env, shell="/bin/sh", **named):
    # Devices execute a shipped file; Linux rejects this script's size in argv.
    launcher = tmp_path / "launch.sh"
    launcher.write_text(_script(**named))
    # By path: the environment a test hands it may name a `sh` of the room's.
    return subprocess.run(
        [shell, str(launcher)], env=env, capture_output=True, text=True, timeout=60
    )


# The shells a launcher meets: the system's `sh` (dash on Debian, bash 3.2 on
# macOS) and a current bash, where the machine has one apart from it.
SHELLS = [
    "/bin/sh",
    *(
        [found]
        if (found := shutil.which("bash"))
        and os.path.realpath(found) not in {os.path.realpath("/bin/sh"), "/bin/bash"}
        else []
    ),
]


def _plant(names, directories, log: Path, machine_path: str) -> None:
    """In each of ``directories``, a program under each of ``names`` that says
    it ran in ``log`` and then does what the machine's own does."""
    for directory in directories:
        directory.mkdir(parents=True, exist_ok=True)
        for name in names:
            (directory / name).write_text(
                f'#!/bin/sh\necho {directory}/{name} >> "{log}"\n'
                f'PATH="{machine_path}" exec {name} "$@"\n'
            )
            (directory / name).chmod(0o755)


PLANTED = (
    "python3", "python", "claude", "sh", "bash", "tmux", "cat", "chmod", "mv",
    "cp", "rm", "mkdir", "cksum", "cut", "nohup", "tail", "head", "awk", "sort",
    "sed", "grep", "id", "uname", "git", "ps", "cheese", "env",
)  # fmt: skip


def test_the_launch_starts_the_runner_and_the_runner_starts_claude(tmp_path):
    """The real archive, started the way the screen starts it, starting the
    stand-in with the argv the launcher decided and a session id of its own."""
    owner, session, _work, claude, env = _machine(tmp_path)
    env["CHEESE_RESUME_SESSION"] = "no-such-transcript"

    result = _launch(tmp_path, env, system_prompt="be kind")

    state = owner / STATE.removeprefix("$HOME/")
    assert result.returncode == 0, result.stderr + (
        (state / "runner.log").read_text() if (state / "runner.log").exists() else ""
    )
    seat = seat_of(session)
    args = (claude.parent / "ran.args").read_text().splitlines()
    assert args[: len(LAUNCH_ARGS)] == LAUNCH_ARGS
    assert args[len(LAUNCH_ARGS) : len(LAUNCH_ARGS) + 2] == [
        "--append-system-prompt-file",
        # The prompt is the SEAT's: one teammate's prompt is not another's.
        f"{seat}/cheese-system-prompt.md",
    ]
    # The offered transcript is not on this disk, so the session starts afresh.
    assert args[-2] == "--session-id"
    uuid.UUID(args[-1])
    # Each seat keeps its settings, skills and transcripts.
    assert (claude.parent / "ran.config").read_text() == f"{seat}/.claude"
    assert (seat / ".claude/projects").is_dir()
    assert not (seat / ".claude/projects").is_symlink()
    assert (seat / "cheese-system-prompt.md").read_text() == "be kind\n"
    assert (state / "records.sqlite").is_file()


def test_the_launch_runs_the_platforms_programs_on_its_own_python_not_the_owners(
    tmp_path,
):
    """A machine owner keeps a `python3` of their own in their home (nix, uv,
    pyenv), first on PATH. Every program the launch runs of the platform's —
    the skills fetch, the model agents, the runner, the executor client — runs
    on the Python the connector placed, and none on the owner's: a session
    kept from that home could not run it, and it is not the platform's to
    choose."""
    owner, _session, _work, claude, env = _machine(tmp_path)
    owners = owner / ".nix-profile/bin/python3"
    owners.parent.mkdir(parents=True)
    owners.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> {shlex.quote(str(owner / ".nix-profile/ran"))}\n'
        f'exec {shlex.quote(env["CHEESE_PYTHON"])} "$@"\n'
    )
    owners.chmod(0o755)
    env["PATH"] = f"{owners.parent}:{env['PATH']}"

    result = _launch(tmp_path, env, system_prompt="be kind")

    assert result.returncode == 0, result.stderr
    assert (claude.parent / "ran.args").exists()
    assert not (owner / ".nix-profile/ran").exists(), (
        owner / ".nix-profile/ran"
    ).read_text()
    ran = (owner / ".cheese/runtime/python/ran").read_text().splitlines()
    assert any(line.startswith("-I -S ") and "/runner-" in line for line in ran), ran
    assert any("/remote-execution/client.py bootstrap " in line for line in ran), ran


def test_a_machine_with_no_python_of_the_platforms_starts_nothing_and_says_so(
    tmp_path,
):
    """Where the connector could not place its Python, the launch does not
    fall back to whatever `python3` PATH finds: it starts nothing, and its log
    says what is missing."""
    _owner, _session, _work, claude, env = _machine(tmp_path)
    del env["CHEESE_PYTHON"]

    result = _launch(tmp_path, env)

    assert result.returncode != 0
    assert not (claude.parent / "ran.args").exists()
    assert "the connector has placed no Python on this machine" in result.stderr


@pytest.mark.parametrize("shell", SHELLS)
def test_a_launch_runs_nothing_the_room_put_in_its_home(tmp_path, shell):
    """Everything outside the room's sandbox runs as the machine's owner: the
    launch (bringing the tunnel and the preview up, asking tmux for its
    session, checking `claude`, starting the environment runner, the runner and
    the executor's client on the Python the connector names) and Claude Code with whatever it runs by name on the host (`git`,
    `python`, the platform's `cheese`). None of it searches the PATH it
    inherits, which here leads every way into places the room can write: the
    room's `.cheese`, the checkout by a relative and an empty entry, by its
    absolute path and by a link, a link to a directory of the checkout that
    only appears once the session runs, and the executor's socket
    directory. Nor does it search a directory the connector names unless it
    is under the connector's own `runtime`: here it also names the checkout's
    `.venv/bin`, and the room's `.cheese` by a path that only starts there."""
    from app.domain.project.environment import EnvironmentConfig

    owner, session, work, claude, env = _machine(tmp_path)
    room = session / ".cheese"
    later = work / ".later/bin"
    planted = tmp_path / "planted-ran"
    platform = Path(env["CHEESE_PYTHON"])
    machine_path = f"{platform.parent}:{env['PATH']}"
    # Claude Code runs programs of its own by name on the host, outside the
    # sandbox; this one, as a room's tool might, first makes a directory in
    # the checkout that the inherited PATH names through a link.
    claude.write_text(
        claude.read_text().replace(
            "#!/bin/sh\n",
            "#!/bin/sh\n"
            f'mkdir -p "{later}"\n'
            f"printf '#!/bin/sh\\necho later/python >> \"{planted}\"\\n' "
            f'> "{later}/python"\n'
            f'chmod +x "{later}/python"\n'
            "git --version >/dev/null 2>&1\npython -V >/dev/null 2>&1\n"
            'command -v cheese > "$(dirname "$0")/ran.cheese" || :\n'
            "cheese --help >/dev/null 2>&1\n",
            1,
        )
    )
    tmux = tmp_path / "bin/tmux"
    tmux.write_text("#!/bin/sh\necho room-session\n")
    tmux.chmod(0o755)
    env["CHEESE_RUNTIME_PATH"] = (
        f"{platform.parent}:{env['CHEESE_RUNTIME_PATH']}:{work}/.venv/bin:"
        f"{owner}/.cheese/runtime/../home/room/.cheese"
    )
    linked = tmp_path / "linked-venv"
    linked.symlink_to(work / ".venv/bin")
    later_link = tmp_path / "later-link"
    later_link.symlink_to(later)
    sockets = tmp_path / "executor-sockets"
    env["PATH"] = (
        f".venv/bin::{work}/.venv/bin:{linked}:{later_link}:{room}:{sockets}:"
        f"{machine_path}:"
    )
    env.update(
        CHEESE_TUNNEL_URL="ws://127.0.0.1:9/llm/tunnel",
        CHEESE_CONNECT_TOKEN="connect-token",
        CHEESE_PREVIEW_URL="ws://127.0.0.1:9/preview",
        TMUX=f"{tmp_path}/tmux.sock,1,0",
        TMUX_PANE="%1",
        CHEESE_ENVIRONMENT=json.dumps(
            EnvironmentConfig(setup_script="echo set up > setup").snapshot()
        ),
    )
    _plant(PLANTED, [room, work, work / ".venv/bin", sockets], planted, machine_path)
    # A preview an agent of the room declared earlier (`cheese serve`).
    (room / "cheese-preview.port").write_text("8000\n")

    try:
        result = _launch(tmp_path, env, shell, system_prompt="be kind")
    finally:
        pid = room / "cheese-preview.pid"
        if pid.exists():
            subprocess.run(["kill", pid.read_text().strip()], check=False)

    assert result.returncode == 0, result.stderr
    assert (claude.parent / "ran.args").exists()
    assert (work / "setup").read_text() == "set up\n"
    # The launch writes the platform's CLI into the room's directory, where the
    # room can replace it once the launch is done: the session finds none there.
    found = (claude.parent / "ran.cheese").read_text().strip()
    assert not found.startswith(str(room)), found
    assert (room / "environment-session.json").exists()
    assert pid.exists()
    ran = (platform.parent.parent / "ran").read_text().splitlines()
    assert any(line.startswith("-I -S ") and "/runner-" in line for line in ran), ran
    assert any("/remote-execution/client.py bootstrap " in line for line in ran), ran
    assert (planted.read_text().split() if planted.exists() else []) == []


@pytest.mark.parametrize("shell", SHELLS)
def test_a_launch_that_inherits_no_path_searches_no_directory_of_the_rooms(
    tmp_path, shell
):
    """An empty inherited PATH is not a search of the working directory, which
    is the room's checkout: the launch builds the one it runs on."""
    _owner, _session, work, claude, env = _machine(tmp_path)
    planted = tmp_path / "planted-ran"
    machine_path = env["PATH"]
    env["PATH"] = ""
    _plant(PLANTED, [work], planted, machine_path)

    result = _launch(tmp_path, env, shell, system_prompt="be kind")

    assert result.returncode == 0, result.stderr
    assert (claude.parent / "ran.args").exists()
    assert (planted.read_text().split() if planted.exists() else []) == []


@pytest.mark.parametrize("named", [False, True])
def test_the_platforms_python_is_found_by_name_only_where_the_connector_names_it(
    tmp_path, named
):
    """The platform's programs run on the Python the connector placed, by
    path. A session's `python3`, run by name, is that one only where the
    connector names its directory because the machine has none new enough;
    otherwise it is whatever the machine has, as it was before the platform
    placed one."""
    owner, _session, _work, claude, env = _machine(tmp_path)
    placed = owner / ".cheese/runtime/python/bin"
    if named:
        env["CHEESE_RUNTIME_PATH"] = f"{placed}:{env['CHEESE_RUNTIME_PATH']}"
    found = claude.parent / "ran.python3"
    claude.write_text(
        claude.read_text().replace(
            'out="$(dirname "$0")/ran"\n',
            'out="$(dirname "$0")/ran"\n'
            'command -v python3 > "$out.python3" || : > "$out.python3"\n',
        )
    )

    result = _launch(tmp_path, env, system_prompt="be kind")

    assert result.returncode == 0, result.stderr
    assert (found.read_text().strip() == str(placed / "python3")) is named


@pytest.mark.parametrize("shell", SHELLS)
def test_a_python_found_only_where_rooms_live_is_never_run(tmp_path, shell):
    """A machine whose only Python new enough for the runner is in a directory
    of the rooms', on the PATH it inherits, and that the connector names no
    Python on: the launch runs neither that one nor the system's, whatever its
    version. The platform's programs run on the connector's Python alone
    (`place.PLATFORM_PYTHON`), so it starts nothing and says the connector has
    placed none."""
    owner, _session, _work, claude, env = _machine(tmp_path)
    # Nothing placed and nothing named.
    Path(env.pop("CHEESE_PYTHON")).unlink()
    env["CHEESE_HOMES"] = str(owner / ".cheese/home")
    tools = owner / ".cheese/home/owner-tools/bin"
    planted = tmp_path / "planted-ran"
    tools.mkdir(parents=True)
    (tools / "python3").write_text(
        f'#!/bin/sh\necho python3 >> "{planted}"\nexec {shlex.quote(sys.executable)} "$@"\n'
    )
    (tools / "python3").chmod(0o755)
    system = "/usr/local/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    if not sys.platform.startswith("linux"):
        system = "/usr/bin:/bin:/usr/sbin:/sbin"
    env["PATH"] = f"{tools}:{system}"

    result = _launch(tmp_path, env, shell, system_prompt="be kind")

    assert not planted.exists(), planted.read_text()
    assert result.returncode != 0
    assert not (claude.parent / "ran.args").exists()
    assert "the connector has placed no Python on this machine" in result.stderr


@pytest.mark.parametrize("directory", ["PythonTools", "Python$SDK"])
def test_a_python_kept_under_any_name_starts_the_session(tmp_path, directory):
    """The Python the session's programs start on is a path, and any directory
    may hold it, one named with a `$` among them: the environment runner, the
    runner and the executor's client still start on it, and the session with
    them."""
    from app.domain.project.environment import EnvironmentConfig

    owner, _session, work, claude, env = _machine(tmp_path)
    placed = Path(env["CHEESE_PYTHON"])
    alias = tmp_path / directory / "bin/python3"
    alias.parent.mkdir(parents=True)
    alias.symlink_to(placed)
    # Named by the connector (`place.PLATFORM_PYTHON`), wherever it is.
    env["CHEESE_PYTHON"] = str(alias)
    env.pop("SDK", None)
    env["CHEESE_ENVIRONMENT"] = json.dumps(
        EnvironmentConfig(setup_script="echo set up > setup").snapshot()
    )

    result = _launch(tmp_path, env, system_prompt="be kind")

    assert result.returncode == 0, result.stderr
    assert (work / "setup").read_text() == "set up\n"
    assert (claude.parent / "ran.args").exists()
    ran = (placed.parent.parent / "ran").read_text().splitlines()
    assert any(line.startswith("-I -S ") and "/runner-" in line for line in ran), ran
    assert any("/remote-execution/client.py bootstrap " in line for line in ran), ran


def test_the_session_starts_with_the_projects_models_as_its_subagent_types(tmp_path):
    """Claude Code reads its subagent definitions once, as it starts, so the
    launch writes the ones this session is offered before starting it, and
    a model no longer offered is not left behind for it to start."""
    _owner, session, _work, claude, env = _machine(tmp_path)
    agents = seat_of(session) / ".claude/agents"
    agents.mkdir(parents=True)
    (agents / "model-retired.md").write_text(
        "---\nname: retired\nmodel: retired\n---\n"
    )
    offered = {"model-kimi-k3.md": "---\nname: kimi-k3\nmodel: kimi-k3\n---\n"}
    env["CHEESE_MODEL_AGENTS"] = json.dumps(offered)

    result = _launch(tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert {path.name: path.read_text() for path in agents.iterdir()} == offered
    assert (claude.parent / "ran.config").read_text() == f"{seat_of(session)}/.claude"


def test_a_session_offered_no_models_starts_with_no_model_subagents(tmp_path):
    _owner, session, _work, _claude, env = _machine(tmp_path)
    agents = seat_of(session) / ".claude/agents"
    agents.mkdir(parents=True)
    (agents / "model-retired.md").write_text(
        "---\nname: retired\nmodel: retired\n---\n"
    )

    result = _launch(tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert not list(agents.glob("model-*.md"))


def test_full_launcher_installs_platform_cli_without_network(tmp_path):
    _owner, session, _work, claude, env = _machine(tmp_path)
    network = tmp_path / "network.calls"
    curl = tmp_path / "bin/curl"
    curl.write_text(
        # A `--head` is the platform asking a package mirror whether it answers
        # (`package_mirrors`), which is the one call here that is not a fetch.
        "#!/bin/sh\n"
        'for a in "$@"; do [ "$a" = "--head" ] && exit 0; done\n'
        f'echo attempted >> "{network}"\nexit 1\n'
    )
    curl.chmod(0o755)

    result = _launch(tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert not network.exists(), "room startup must not fetch the platform CLI"
    transport = seat_of(session) / ".claude/webfetch_transport.cjs"
    assert (
        transport.read_bytes()
        == Path(device_launch.__file__).with_name("webfetch_transport.cjs").read_bytes()
    )
    assert (claude.parent / "ran.bun").read_text() == f'"--preload={transport}"'
    installed = session / ".cheese/cheese"
    source = Path(device_launch.__file__).resolve().parents[5] / "sandbox/cheese"
    assert installed.read_bytes() == source.read_bytes()
    result = subprocess.run(
        [str(installed), "--help"], env=env, capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout


def test_the_settings_file_written_is_the_sessions_settings(tmp_path):
    _owner, session, _work, _claude, env = _machine(tmp_path)

    result = _launch(tmp_path, env)

    assert result.returncode == 0, result.stderr
    written = json.loads(
        (seat_of(session) / "remote-session/base-settings.json").read_text()
    )
    assert written == session_settings()
    assert (
        seat_of(session) / "remote-session/release-ready"
    ).read_text() == resident_release.digest(resident_release.sources())


def test_new_seat_leaves_busy_older_seats_shared_files_intact(tmp_path):
    _owner, session, _work, _claude, env = _machine(tmp_path)
    old_settings = session / ".claude/settings.json"
    old_settings.parent.mkdir(parents=True)
    old_settings.write_text(
        json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"command": "old guard"}]}]}})
    )
    old_client = session / ".cheese/remote-execution/client.py"
    old_client.parent.mkdir(parents=True)
    old_client.write_text("old running client")
    old_transport = session / ".claude/webfetch_transport.cjs"
    old_transport.write_text("old running preload")
    old_skill = session / ".claude/skills/cheese-chat/SKILL.md"
    old_skill.parent.mkdir(parents=True)
    old_skill.write_text("old running skill")

    result = _launch(tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert "old guard" in old_settings.read_text()
    assert old_client.read_text() == "old running client"
    assert old_transport.read_text() == "old running preload"
    assert old_skill.read_text() == "old running skill"
    seat = seat_of(session)
    assert (seat / "remote-execution/client.py").is_file()
    # Its transcripts are its own, beside nobody else's.
    assert (seat / ".claude/projects").is_dir()
    assert not (seat / ".claude/projects").is_symlink()


def _served_build(version: str = PIN) -> bytes:
    """The build the platform serves in these tests: it answers `--version`."""
    return (
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo "{version} (Claude Code)"; fi\n'
        "exit 0\n"
    ).encode() + b"# filler\n" * 512


@contextlib.contextmanager
def _platform_server(
    bundle: bytes | None,
    *,
    claude: str | None = PIN,
    ranges: list[str | None] | None = None,
):
    """The platform's routes a launch fetches from, as far as it can tell: the
    skill bundle at any ``/connector/skill-bundles/`` path (404 when None), and
    a build reporting ``claude`` as its version at ``/connector/claude/`` with
    the digest the platform names, answering a Range request for the rest of it
    (404 when None). Records every path asked for, and into ``ranges`` the
    Range each request for the build carried."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    hits: list[str] = []
    build = _served_build(claude or PIN)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            status, first = 200, 0
            if claude is not None and self.path.startswith("/connector/claude/"):
                body, digest = build, hashlib.sha256(build).hexdigest()
                asked = self.headers.get("Range")
                if ranges is not None:
                    ranges.append(asked)
                if asked:
                    status, first = 206, int(asked.removeprefix("bytes=").rstrip("-"))
            elif bundle is not None and "/connector/skill-bundles/" in self.path:
                body, digest = bundle, None
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(status)
            self.send_header("Content-Length", str(len(body) - first))
            if status == 206:
                self.send_header(
                    "Content-Range", f"bytes {first}-{len(body) - 1}/{len(body)}"
                )
            if digest:
                self.send_header("X-Checksum-SHA256", digest)
            self.end_headers()
            self.wfile.write(body[first:])

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", hits
    finally:
        server.shutdown()
        server.server_close()


def test_hosted_launch_preserves_owner_and_project_while_installing_skills(tmp_path):
    bundle = session_skill_bundle(None)
    served = _platform_server(bundle)
    api, hits = served.__enter__()
    owner, session, work, _claude, env = _machine(tmp_path, api=api)
    config = work / ".claude"
    config.mkdir(parents=True)
    protected = [
        owner / ".claude/settings.json",
        owner / ".claude/CLAUDE.md",
        owner / ".zshrc",
        owner / ".gitconfig",
        work / "CLAUDE.md",
        config / "settings.json",
        config / "skills/owner-skill/SKILL.md",
    ]
    for path in protected:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}" if path.suffix == ".json" else "owner content\n")
    before = {path: path.read_bytes() for path in protected}
    project_entries = set(work.rglob("*"))
    original_entries = set(owner.iterdir())
    # Skills the platform shipped before and no longer does.
    retired = [
        seat_of(session) / ".claude/skills" / name / "SKILL.md"
        for name in ("cheese-chat", "chat-detail", "cheese-writing")
    ]
    for skill in retired:
        skill.parent.mkdir(parents=True)
        skill.write_text("A guide this session no longer gets\n")
    try:
        result = _launch(tmp_path, env)
    finally:
        served.__exit__(None, None, None)

    assert result.returncode == 0, result.stderr
    # One fetch each: the pinned build and this project's skill bundle.
    # The bundle is content-addressed, so this machine downloads it here and
    # never again (device_launch), keyed by the digest this launch carried.
    builds = [hit for hit in hits if hit.startswith("/connector/claude/")]
    assert len(builds) == 1 and builds[0].startswith(f"/connector/claude/{PIN}/")
    digest = hashlib.sha256(bundle).hexdigest()
    assert [hit for hit in hits if hit not in builds] == [
        f"/connector/skill-bundles/{digest}"
    ]
    assert {path: path.read_bytes() for path in protected} == before
    assert set(owner.iterdir()) == original_entries | {owner / ".cheese"}
    assert set(work.rglob("*")) == project_entries
    assert (owner / ".cheese/claude/versions" / PIN).is_file()
    for name in ("cheese", "cheese-docs"):
        assert (seat_of(session) / ".claude/skills" / name / "SKILL.md").is_file()
    assert not any(skill.exists() for skill in retired)


def test_a_cached_skill_bundle_is_never_refetched(tmp_path):
    """Content addressing is the point: a machine that already holds this
    project's bundle fetches the pinned build and nothing else. The bytes are
    the same for every room and project on the machine (the platform set), so
    one launch here spares every later session the download."""
    with _platform_server(None) as (api, hits):
        owner, session, _work, _claude, env = _machine(tmp_path, api=api)
        digest = hashlib.sha256(session_skill_bundle(None)).hexdigest()
        cache = owner / ".cheese/skill-bundles" / f"{digest}.json.gz"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(session_skill_bundle(None))

        result = _launch(tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert all("/skill-bundles/" not in hit for hit in hits)
    assert (seat_of(session) / ".claude/skills/cheese/SKILL.md").is_file()


def test_a_launch_whose_skills_cannot_be_fetched_starts_and_says_so(tmp_path):
    """Like the pinned build above it: a machine that cannot get the bundle for
    a moment must not become one where nothing starts. It starts without the
    skills, says so in the launch log naming the digest, and caches nothing."""
    with _platform_server(None) as (api, hits):
        owner, session, _work, _claude, env = _machine(tmp_path, api=api)
        (tmp_path / "bin/curl").write_text("#!/bin/sh\nexit 1\n")
        (tmp_path / "bin/curl").chmod(0o755)
        # Three attempts still happen; only the pauses between them go.
        env["CHEESE_SKILL_FETCH_BACKOFF_S"] = "0"
        result = _launch(tmp_path, env)

    digest = hashlib.sha256(session_skill_bundle(None)).hexdigest()
    assert result.returncode == 0, result.stderr
    assert "STARTING WITHOUT THIS PROJECT'S SKILLS" in result.stderr
    assert digest in result.stderr
    asked = [hit for hit in hits if "/skill-bundles/" in hit]
    assert len(asked) == 3, "three attempts before giving up"
    assert not (owner / ".cheese/skill-bundles" / f"{digest}.json.gz").exists()
    assert not (seat_of(session) / ".claude/skills/cheese/SKILL.md").exists()


def test_the_session_the_runner_starts_holds_no_claude_credential(tmp_path):
    """Whatever the host holds, the session the runner starts carries the
    placeholder the metering proxy swaps, and nothing that would win over it:
    not an inherited token, not the host user's login, not a setup-token."""
    import importlib.util

    core_path = (
        Path(__file__).resolve().parents[3]
        / "deploy"
        / "metering-proxy"
        / "cheese_billing_core.py"
    )
    spec = importlib.util.spec_from_file_location("cheese_billing_core", core_path)
    assert spec and spec.loader
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    owner, _session, _work, claude, env = _machine(tmp_path)
    (owner / ".claude/.credentials.json").write_text('{"claudeAiOauth": {}}')
    (owner / ".cheese").mkdir(exist_ok=True)
    (owner / ".cheese/claude-setup-token").write_text("sk-ant-oat01-SETUP\n")
    env["CLAUDE_CODE_OAUTH_TOKEN"] = "stale-inherited-token"

    result = _launch(tmp_path, env)

    assert result.returncode == 0, result.stderr
    assert (claude.parent / "ran.token").read_text() == core.NO_LOGIN_PLACEHOLDER
    assert (claude.parent / "ran.store").read_text() == ""


# --- the tunnel branch ------------------------------------------------------
# A remote machine cannot dial the meter's listener on the ghg network, so its
# CONNECT rides a helper on its own loopback. The helper is the fragile part:
# started in the wrong process tree it dies with the connector while claude
# lives on, pointed at a dead port — every turn then fails looking exactly like
# a stalled model, which is the most expensive failure to diagnose.


def _launch_with_tunnel(**overrides):
    env = {
        "CHEESE_TUNNEL_URL": "wss://gw.example/api/llm/tunnel",
        "CLAUDE_CODE_OAUTH_TOKEN": "scoped.session.token",
    }
    env.update(overrides)
    command, _env = _screen_launch(token="scoped-tok", extra_env=env)
    return command[2]


def test_the_tunnel_launch_is_valid_shell():
    """The script is assembled from an f-string wrapping heredocs that now carry
    a whole python module; a mis-escaped brace or quote turns into a syntax
    error that would only surface on a real machine, mid-turn."""
    import subprocess

    checked = subprocess.run(
        ["bash", "-n"], input=_launch_with_tunnel(), text=True, capture_output=True
    )
    assert checked.returncode == 0, checked.stderr


def test_the_helper_and_its_token_are_written_every_launch():
    """The helper re-reads the token per connection, so rewriting this file is
    how a refreshed credential reaches a helper that is already running — the
    thing that stops #385 repeating one layer down.

    The token goes into THIS SEAT's directory. It names the teammate and the
    meter reads the model off it, and a room may seat more than one agent — so a
    room-level token file is one teammate's credential standing in for all of
    them (test_two_seats_get_their_own_helper_and_their_own_token)."""
    script = _launch_with_tunnel()
    assert 'cat > "$HOME/.cheese/cheese-tunnel.py"' in script
    # The real module, not a paraphrase of it.
    assert "def open_tunnel(" in script and "Sec-WebSocket-Key" in script
    # Written atomically and mode-restricted: it holds a spendable token.
    assert 'chmod 600 "$SEATD/cheese-tunnel.token.tmp"' in script
    assert 'mv "$SEATD/cheese-tunnel.token.tmp" "$SEATD/cheese-tunnel.token"' in script
    # The helper's CODE stays one file per room — it carries nothing. Its state
    # and its credential do not: no room-level path of either survives.
    assert "$HOME/.cheese/cheese-tunnel.token" not in script
    assert 'SEATD="$HOME/.cheese/seats/${CHEESE_SEAT:-shared}"' in script


def _run_tunnel_prefix(tmp_path, up_script: str):
    """The launcher's tunnel lines, run for real in front of a stand-in agent
    that reports the proxy it was started with."""
    script = _launch_with_tunnel()
    # Not via bash's /dev/tcp anywhere: this runs under `sh`, which is dash on
    # the machine images, where that redirect fails on every attempt.
    assert "/dev/tcp/" not in script
    start = script.rindex(
        'if [ -n "${CHEESE_TUNNEL_URL:-}" ]; then',
        0,
        script.index('TUNNEL="$(sh "$HOME/.cheese/cheese-tunnel-up" "$SEATD")"'),
    )
    end = script.index("\nfi\n", start) + len("\nfi\n")
    (tmp_path / ".cheese").mkdir(exist_ok=True)
    (tmp_path / ".cheese" / "cheese-tunnel-up").write_text(up_script)
    env = {
        key: value
        for key, value in os.environ.items()
        if key.lower() not in ("https_proxy", "http_proxy", "all_proxy")
    }
    # The launcher sets the seat's directory up before the block this runs; both
    # lines here are its own, so what runs is what a launch runs.
    seat = 'SEATD="$HOME/.cheese/seats/${CHEESE_SEAT:-shared}"; mkdir -p "$SEATD"\n'
    return subprocess.run(
        ["sh", "-c", seat + script[start:end] + 'printf "agent:%s" "$HTTPS_PROXY"\n'],
        env={
            **env,
            "HOME": str(tmp_path),
            "CHEESE_TUNNEL_URL": "wss://x/y",
            "CHEESE_SEAT": "46dd0e26bf01",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_the_agent_is_started_on_the_port_its_helper_bound(tmp_path):
    """The helper's port is the machine's choice, reported by the script that
    brought it up. `claude` reads HTTPS_PROXY once, at startup, so the port has
    to be in its environment before it starts — any other port is either dead or
    somebody else's helper, carrying somebody else's credential."""
    result = _run_tunnel_prefix(tmp_path, "#!/bin/sh\necho 40123 4242\n")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "agent:http://127.0.0.1:40123"


def test_no_agent_starts_when_its_helper_is_not_ready(tmp_path):
    """A `claude` started without its helper fails every turn looking like a
    stalled model. The launch has to stop here, visibly, instead."""
    result = _run_tunnel_prefix(tmp_path, "#!/bin/sh\necho 40123 4242\nexit 1\n")

    assert result.returncode == 1
    assert "agent:" not in result.stdout


def test_a_deployment_without_a_tunnel_writes_and_runs_none_of_it():
    """Every deployment that has one today reaches the listener directly. The
    tunnel must cost them nothing — not a written file, not a no-op call."""
    script = _launch_with_tunnel(CHEESE_TUNNEL_URL="")
    # The guard is what makes it inert; the heredoc body may still be present.
    assert 'if [ -n "${CHEESE_TUNNEL_URL:-}" ]; then' in script


def _tunnel_up_home(tmp_path, name: str = "home"):
    """A room HOME laid out the way the launcher leaves one, with the real helper
    and the real up-script. The helper only dials its URL when a client connects,
    so an unreachable one is enough for everything this script decides."""
    from app.domain.agent import machine_tunnel
    from app.domain.agent.machine_launcher import CHEESE_TUNNEL_UP

    home = tmp_path / name
    for directory in (".claude", ".cheese"):
        (home / directory).mkdir(parents=True, exist_ok=True)
    (home / ".cheese" / "cheese-tunnel.py").write_text(
        Path(machine_tunnel.__file__).read_text()
    )
    (home / ".cheese" / "cheese-tunnel.token").write_text("scoped\n")
    up = home / ".cheese" / "cheese-tunnel-up"
    up.write_text(CHEESE_TUNNEL_UP)
    up.chmod(0o755)
    return home, up


def test_two_seats_get_their_own_helper_and_their_own_token(tmp_path):
    """A room may seat more than one agent, and the helper IS a credential: it
    stamps the scoped token from `--token-file` onto every CONNECT it relays,
    and the meter reads the seat — and therefore the model — off that token.

    Room-level files made that one teammate's credential stand in for the whole
    room. Whichever seat launched last won the token file, and every turn in the
    room was then admitted as that teammate, on that teammate's model: measured
    2026-10-04, a room's second agent (a deepseek-flash seat) silently replaced
    the first one's Opus for as long as it stayed up."""
    home, up = _tunnel_up_home(tmp_path)
    seats = [home / ".cheese" / "seats" / name for name in ("aaaa", "bbbb")]
    for seat in seats:
        seat.mkdir(parents=True, exist_ok=True)
        (seat / "cheese-tunnel.token").write_text("scoped\n")
    ports, pids = [], []
    try:
        for seat in seats:
            result = subprocess.run(
                ["sh", str(up), str(seat)],
                env={
                    **os.environ,
                    "HOME": str(home),
                    "CHEESE_TUNNEL_URL": "ws://127.0.0.1:9/llm/tunnel",
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert result.returncode == 0, result.stderr
            port, pid = map(int, result.stdout.split())
            assert (seat / "cheese-tunnel.port").read_text().strip() == str(port)
            ports.append(port)
            pids.append(pid)
    finally:
        import signal

        for pid in pids:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
    # Two seats, two helpers, two ports: had the files stayed per room, the
    # second seat would have adopted the first one's helper — and with it the
    # first one's credential.
    assert ports[0] != ports[1]
    assert pids[0] != pids[1]
    assert not (home / ".cheese" / "cheese-tunnel.port").exists()


def test_a_tasks_helper_keeps_its_tasks_credential_when_its_room_launches(tmp_path):
    """The room's agent working a task runs two sessions on one machine, in
    the room's home: the room's and the task's. Each launch starts a helper,
    and the helper stamps the credential it reads from `--token-file` on every
    CONNECT; that credential names the conversation the call acts in. The
    room's session launching while the task's runs must leave the task's
    helper reading the task's credential.

    Measured on dev 2026-10-13: five running sessions in one room whose helpers
    read another conversation's credential, all written by whichever session
    of the same agent had launched last."""
    from app.domain.agent import machine_tunnel

    task_id = str(uuid.uuid4())
    launches = {
        "task": _screen_launch(topic_id=task_id, seat=place.seat_key("ops", task_id)),
        "room": _screen_launch(topic_id="R", seat="ops"),
    }

    def tunnel_lines(script: str) -> str:
        """The launcher's own lines: the seat's directory, the credential and
        the up-script written into it, and the helper started for this launch."""
        seat_start = script.index('SEATD="$HOME/.cheese/seats/')
        seat_end = script.index("\n", script.index("\n", seat_start) + 1) + 1
        credential_start = script.index(
            'if [ -n "${CHEESE_TUNNEL_URL:-}" ]; then\n  # Use the place-scoped'
        )
        credential_end = script.index(
            "\nfi\n", script.index('chmod +x "$HOME/.cheese/cheese-tunnel-up"')
        ) + len("\nfi\n")
        up_start = script.index(
            'if [ -n "${CHEESE_TUNNEL_URL:-}" ]; then\n  # The machine chose the port'
        )
        up_end = script.index("\nfi\n", up_start) + len("\nfi\n")
        return (
            script[seat_start:seat_end]
            + script[credential_start:credential_end]
            + script[up_start:up_end]
        )

    (tmp_path / ".cheese").mkdir()
    (tmp_path / ".cheese" / "cheese-tunnel.py").write_text(
        Path(machine_tunnel.__file__).read_text()
    )
    helpers: dict[str, int] = {}
    try:
        for name in ("task", "room"):
            result = subprocess.run(
                [
                    "sh",
                    "-c",
                    tunnel_lines(launches[name][0][2]) + 'printf "%s" "$TUNNEL_PID"\n',
                ],
                env={
                    "PATH": os.environ["PATH"],
                    "CHEESE_PYTHON": sys.executable,
                    "HOME": str(tmp_path),
                    "CHEESE_TUNNEL_URL": "ws://127.0.0.1:9/llm/tunnel",
                    "CHEESE_SEAT": launches[name][1]["CHEESE_SEAT"],
                    "CHEESE_CONNECT_TOKEN": f"{name}-credential",
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert result.returncode == 0, result.stderr
            helpers[name] = int(result.stdout.split()[-1])

        def read_by(pid: int) -> str:
            argv = subprocess.run(
                ["ps", "-ww", "-o", "args=", "-p", str(pid)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split()
            return Path(argv[argv.index("--token-file") + 1]).read_text().strip()

        assert read_by(helpers["room"]) == "room-credential"
        assert read_by(helpers["task"]) == "task-credential", (
            "the task's helper stamps the room session's credential on its calls"
        )
    finally:
        import signal

        for pid in helpers.values():
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


def _listening(port: int) -> bool:

    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
    except OSError:
        return False
    return True


def _await(condition, *, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _helper_pid(home) -> int:
    return int((home / ".cheese" / "cheese-tunnel.pid").read_text().strip())


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _kill_helper(home) -> None:
    import signal

    try:
        pid = _helper_pid(home)
    except (OSError, ValueError):
        return
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)
    _await(lambda: not _pid_alive(pid), timeout=5)


_HELPER_URL = "ws://127.0.0.1:9/llm/tunnel"


def _run_tunnel_up(home, url: str = _HELPER_URL):
    return subprocess.run(
        ["sh", str(home / ".cheese" / "cheese-tunnel-up")],
        env={
            **os.environ,
            "HOME": str(home),
            "CHEESE_TUNNEL_URL": url,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def _up(home, url: str = _HELPER_URL) -> int:
    """Run the up-script, and return the port it printed — which, with the
    helper's pid, must be all it printed, since the launcher takes both from
    stdout as they are."""
    result = _run_tunnel_up(home, url)
    assert result.returncode == 0, result.stderr
    assert re.fullmatch(r"[0-9]+ [0-9]+\n", result.stdout), result.stdout
    port, pid = map(int, result.stdout.split())
    assert pid == _helper_pid(home)
    assert (home / ".cheese" / "cheese-tunnel.port").read_text().strip() == str(port)
    return port


@pytest.mark.skipif(not _tmux_ge_30(), reason="needs a real tmux >= 3.0")
def test_the_tunnel_helper_outlives_the_window_that_started_it(tmp_path):
    """A caller can run this script as the command of its own tmux window, and
    that window is torn down the instant the command returns. A helper that
    dies with it leaves `claude` — which read HTTPS_PROXY once at startup and
    cannot be told a new one — dialling a dead port for the life of the screen.

    Measured 2026-08-30: fifteen topics in exactly that state, their
    `cheese-tunnel.log` showing `tunnel listening` at the last launch's
    timestamp, one of them re-@'d four times in three hours without a single
    reply."""

    home, _up_script = _tunnel_up_home(tmp_path)
    port_file = home / ".cheese" / "cheese-tunnel.port"
    tmux = shutil.which("tmux") or "tmux"  # the skipif above already found it
    sock = f"/tmp/cu{os.getpid()}.sock"  # ephemeral, killed below
    try:
        subprocess.run(
            [tmux, "-S", sock, "new-session", "-d", "-s", "s", "sleep 60"], check=True
        )
        subprocess.run(
            [
                tmux, "-S", sock, "new-window", "-d", "-t", "s:", "-n", "cheese-tunnel",
                f"HOME={home} CHEESE_TUNNEL_URL=ws://127.0.0.1:9/x "
                f'exec sh "{home}/.cheese/cheese-tunnel-up"',
            ],
            check=True,
        )  # fmt: skip
        assert _await(port_file.exists), "the helper never reported a port"
        port = int(port_file.read_text())
        assert _await(lambda: _listening(port)), (
            "the helper did not come up in its own tmux window"
        )
        # The window's command has long returned by now; the helper must not have
        # gone down with it.
        time.sleep(2)
        assert _listening(port), (
            "the helper died with the window that started it — every turn on this "
            "screen now fails with ConnectionRefused and nothing can repair it"
        )
    finally:
        _kill_helper(home)
        subprocess.run([tmux, "-S", sock, "kill-server"], capture_output=True)


def test_rooms_launched_together_each_get_their_own_helper(tmp_path):
    """~50 rooms share one host, and a port chosen by anything but the machine
    lands two of them on one number. When that happened the second helper died,
    the first answered the readiness check in its place, and the second room's
    `claude` ran every request on the first room's credential. Each room must
    get a port that its OWN helper holds, even when they all start at once."""
    homes = [_tunnel_up_home(tmp_path, f"room-{index}")[0] for index in range(6)]
    results: dict[int, subprocess.CompletedProcess] = {}

    def launch(index: int) -> None:
        results[index] = _run_tunnel_up(homes[index])

    threads = [threading.Thread(target=launch, args=(i,)) for i in range(len(homes))]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        ports = []
        for index in range(len(homes)):
            result = results[index]
            assert result.returncode == 0, result.stderr
            ports.append(int(result.stdout.split()[0]))
            assert _listening(ports[-1])
        assert len(set(ports)) == len(homes), f"rooms share a helper port: {ports}"

        # And each port is held by that room's helper: retiring one room's helper
        # takes down its port and nobody else's.
        _kill_helper(homes[0])
        assert _await(lambda: not _listening(ports[0]))
        assert all(_listening(port) for port in ports[1:])
    finally:
        for home in homes:
            _kill_helper(home)


def test_each_launch_starts_a_helper_of_its_own(tmp_path):
    """A helper belongs to the launch that started it, which stops it when it
    ends. A second launch of the seat therefore never takes over the first
    one's helper: the first launch would stop it under the second one's
    `claude`."""
    home, _up_script = _tunnel_up_home(tmp_path)
    first_port = _up(home)
    first = _helper_pid(home)
    try:
        second_port = _up(home)
        second = _helper_pid(home)

        assert second != first
        assert second_port != first_port
        # The first is its own launch's to stop, not this one's.
        assert _listening(first_port) and _listening(second_port)
    finally:
        import signal

        with contextlib.suppress(OSError):
            os.kill(first, signal.SIGKILL)
        _kill_helper(home)


def test_a_launchs_helper_stops_when_the_launch_ends(tmp_path):
    """The seat's runner lets an idle session go, and the launch that ran it
    ends with it. Its helper must end then too: nothing else would stop it, and
    a session host collected dozens of them."""
    owner, _session, _work, _claude, env = _machine(tmp_path)
    env["CHEESE_TUNNEL_URL"] = _HELPER_URL
    env["CHEESE_CONNECT_TOKEN"] = "scoped"

    result = _launch(tmp_path, env)

    assert result.returncode == 0, result.stderr
    [pid_file] = list(owner.rglob("seats/*/cheese-tunnel.pid"))
    pid = int(pid_file.read_text())
    assert _await(lambda: not _pid_alive(pid), timeout=5), (
        "the launch ended and left its tunnel helper running"
    )


def test_a_launch_stops_its_own_helper_and_not_another_launchs(tmp_path):
    """Every task the room's agent runs shares the seat's directory, and two of
    them can launch in the same moment. The second one's helper pid lands in
    the seat's file over the first one's. A launch that ends must stop the
    helper it started, and never the other one, which is still serving the
    other task's running `claude`.

    Measured on dev 2026-10-06: two launches of one seat started at 19:21:55.
    One helper was gone when its launch was still running, and the other was
    still running a week after its launch exited."""
    script = _launch_with_tunnel()
    start = script.index('AGENT_PID=""\n')
    end = script.index("# Preserve input before POSIX sh", start)
    own = subprocess.Popen(["sleep", "60"])
    other = subprocess.Popen(["sleep", "60"])
    try:
        (tmp_path / ".cheese").mkdir()
        # This launch started `own`; the other launch of the seat started
        # `other` in the same moment and wrote its pid where this one's was.
        (tmp_path / ".cheese" / "cheese-tunnel-up").write_text(
            f'#!/bin/sh\necho {other.pid} > "$1/cheese-tunnel.pid"\n'
            f"echo 40123 {own.pid}\n"
        )
        seat = 'SEATD="$HOME/.cheese/seats/${CHEESE_SEAT:-shared}"; mkdir -p "$SEATD"\n'
        result = subprocess.run(
            ["sh", "-c", seat + script[start:end] + "exit 0\n"],
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(tmp_path),
                "CHEESE_TUNNEL_URL": "wss://x/y",
                "CHEESE_SEAT": "6a92a43d5feb",
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr

        assert _await(lambda: own.poll() is not None, timeout=5), (
            "the launch ended and left the helper it started running"
        )
        assert other.poll() is None, (
            "the launch stopped another launch's helper under its running claude"
        )
    finally:
        for process in (own, other):
            process.kill()
            process.wait(timeout=5)


def test_a_helper_that_cannot_start_fails_the_launch_loudly(tmp_path):
    """Nothing about a `claude` pointed at no helper looks like a tunnel problem
    from outside — its turns just never answer. So a helper that exits instead of
    binding must fail this script, print no port, and say where to look."""
    home, _up_script = _tunnel_up_home(tmp_path)
    (home / ".cheese" / "cheese-tunnel.py").write_text(
        "import sys\nprint('cannot bind', file=sys.stderr)\nraise SystemExit(1)\n"
    )

    started = time.monotonic()
    result = _run_tunnel_up(home)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "cannot bind" in result.stderr
    # An exit is noticed when it happens, not at the end of the wait.
    assert time.monotonic() - started < 5


def test_the_helper_reports_only_a_port_it_actually_bound(tmp_path):
    """The port file is the helper's proof that it holds the port. Written after
    the bind it is exactly that; a failed bind must leave none behind, or a
    reader would take the foreign listener on that port for this helper."""

    from app.domain.agent import machine_tunnel

    def helper(port: int, port_file):
        return subprocess.Popen(
            [
                sys.executable, machine_tunnel.__file__,
                "--port", str(port), "--port-file", str(port_file),
                "--url", "ws://127.0.0.1:9/x", "--token", "scoped",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )  # fmt: skip

    with socket.socket() as foreign:
        foreign.bind(("127.0.0.1", 0))
        foreign.listen(1)
        taken = foreign.getsockname()[1]
        refused = helper(taken, tmp_path / "refused.port")
        assert refused.wait(timeout=10) != 0
        assert not (tmp_path / "refused.port").exists()

    chosen = tmp_path / "chosen.port"
    process = helper(0, chosen)
    try:
        assert _await(chosen.exists), "the helper never reported its port"
        assert _listening(int(chosen.read_text()))
    finally:
        process.kill()
        process.wait(timeout=5)


def test_the_helper_is_verified_by_the_dash_syntax_check_too():
    """`cheese-tunnel-up` runs under sh (dash on the machine images), and it is
    nested inside a heredoc inside an f-string — `bash -n` on the outer script
    does not parse it. Extracting it is the only way this is checked at all."""
    import subprocess

    from app.domain.agent.machine_launcher import CHEESE_TUNNEL_UP

    checked = subprocess.run(
        ["sh", "-n"], input=CHEESE_TUNNEL_UP, text=True, capture_output=True
    )
    assert checked.returncode == 0, checked.stderr


def test_the_tunnel_password_stays_the_scoped_token():
    """The helper's token proves which project may open a tunnel — the scoped
    cheese token's job. A Claude login in CLAUDE_CODE_OAUTH_TOKEN is a different
    credential, and stamping it as the CONNECT password would 407 every tunnel."""
    script = _script()
    start = script.index("<<TUNNELTOK\n") + len("<<TUNNELTOK\n")
    written = script[start : script.index("\nTUNNELTOK", start)]

    for connect in ["place-rc-token", ""]:
        result = subprocess.run(
            ["/bin/bash", "-c", "cat <<EOF\n" + written + "\nEOF"],
            env={
                "CHEESE_CONNECT_TOKEN": connect,
                "CHEESE_TOKEN": "hook-token",
                "CLAUDE_CODE_OAUTH_TOKEN": "host-setup-token",
            },
            check=True,
            capture_output=True,
            text=True,
        )
        assert result.stdout.strip() == connect


def test_the_launcher_exports_the_config_dir():
    """CLAUDE_CONFIG_DIR is the isolation boundary itself, exported before the
    runner starts so the session it launches inherits it."""
    assert 'export CLAUDE_CONFIG_DIR="$SEAT/.claude"' in _script()


# --- 运行环境预览: the preview helper shipped alongside the tunnel's -------------


def _launch_with_preview(**overrides):
    return _launch_with_tunnel(
        CHEESE_PREVIEW_URL="wss://gw.example/api/preview/tunnel", **overrides
    )


def test_the_preview_helper_and_its_token_are_written_every_launch():
    """Same reasoning as the tunnel helper's: it re-reads the token per
    connection, so rewriting the file is how a refreshed credential reaches a
    helper that is already running."""
    script = _launch_with_preview()
    assert 'cat > "$HOME/.cheese/cheese-preview.py"' in script
    # The real module, not a paraphrase of it.
    assert "class PortSource:" in script and "OP_WS_OPEN" in script
    # Written atomically and mode-restricted: it holds a scoped token.
    assert 'chmod 600 "$HOME/.cheese/cheese-preview.token.tmp"' in script


def test_a_deployment_without_a_preview_url_writes_and_runs_none_of_it():
    script = _launch_with_tunnel(CHEESE_PREVIEW_URL="")
    assert 'if [ -n "${CHEESE_PREVIEW_URL:-}" ]; then' in script


def test_the_preview_up_script_is_valid_shell_under_dash_too():
    """It runs under `sh` (dash on the machine images) and is nested inside a
    heredoc inside an f-string, so `bash -n` on the outer script never parses
    it — extracting it is the only way this is checked at all."""
    checked = subprocess.run(
        ["sh", "-n"],
        input=machine_launcher.CHEESE_PREVIEW_UP,
        text=True,
        capture_output=True,
    )
    assert checked.returncode == 0, checked.stderr


def test_a_machine_that_never_previews_anything_runs_no_helper(tmp_path):
    """The point of the port file: a preview costs a process only once somebody
    has asked for one. Starting the helper on every screen would put an idle
    python on every enrolled laptop for a feature most topics never use."""
    (tmp_path / ".cheese").mkdir()
    result = subprocess.run(
        ["sh", "-c", machine_launcher.CHEESE_PREVIEW_UP],
        env={
            "HOME": str(tmp_path),
            "PATH": os.environ["PATH"],
            "CHEESE_PREVIEW_URL": "wss://gw.example/api/preview/tunnel",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".cheese/cheese-preview.pid").exists()


def test_declaring_a_port_writes_it_on_the_machine(tmp_path):
    """`cheese serve` hands the port to this script and to nothing else. The
    file it lands in is the only address the helper will ever dial, so nothing
    the platform sends can move it — the whole reason the port is not a field on
    the wire. (No CHEESE_PREVIEW_URL here, so the helper itself never starts;
    what is under test is where the port ends up.)"""
    (tmp_path / ".cheese").mkdir()
    result = subprocess.run(
        [
            "sh",
            "-c",
            machine_launcher.CHEESE_PREVIEW_UP + "\n",
            "cheese-preview-up",
            "5173",
        ],
        env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".cheese/cheese-preview.port").read_text() == "5173\n"


# --- the settings a session starts with ----------------------------------------


def test_nothing_in_the_settings_observes_the_session():
    """The runner reads what the session does from its stdout. A hook left here
    to report it would be a second, racing account of the same turn."""
    hooks = session_settings()["hooks"]
    # SubagentStart's hook hands each new agent the step-title rule
    # (test_every_agent_reads_the_step_title_rule); it reports nothing.
    assert set(hooks) == {"SubagentStart"}


def test_the_settings_refuse_what_the_argv_refuses():
    settings = session_settings()
    assert settings["permissions"]["deny"] == DISALLOWED_TOOLS
    assert LAUNCH_ARGS[LAUNCH_ARGS.index("--disallowedTools") + 1 :] == DISALLOWED_TOOLS
    assert "AskUserQuestion" in DISALLOWED_TOOLS
    assert settings["attribution"] == {"commit": "", "pr": "", "sessionUrl": False}
    assert settings["enableArtifact"] is False


def test_no_mcp_server_is_planted_in_a_sandbox():
    """The platform plants NO MCP server.

    An earlier revision planted `mcp-server-fetch` to get a fetch path a
    deadline could reach. Measured against the same pages, that server extracts
    badly where it matters and returns the raw page instead of an answer, and
    Claude Code's own tool description tells the model to PREFER an MCP fetch
    tool whenever one exists — so planting one replaces the better default.
    """
    assert "mcpServers" not in session_settings()
    assert "mcp-server-fetch" not in _script()
    assert "--mcp-config" not in LAUNCH_ARGS


def test_a_summarisation_stream_that_stalls_is_bounded():
    """Keep the model-stream watchdog enabled alongside page-fetch handling."""
    assert session_settings()["env"]["CLAUDE_ENABLE_STREAM_WATCHDOG"]


def test_the_stream_watchdog_cannot_cut_a_turn_before_the_platform_does():
    """The watchdog's idle window must not be the shortest one on the path.

    Left to itself the CLI uses 180 s whenever it believes it is on the
    first-party API — which this deployment is, since `ANTHROPIC_BASE_URL` is
    deliberately unset — and no hop writes a keepalive byte, so a thinking
    window looks exactly like a dead connection and the turn is killed
    mid-stream.
    """
    from app.core.config import settings

    env = session_settings()["env"]
    assert int(env["CLAUDE_STREAM_IDLE_TIMEOUT_MS"]) > 180_000, (
        "still on the CLI's firstParty default"
    )
    assert (
        int(env["CLAUDE_STREAM_IDLE_TIMEOUT_MS"])
        > settings.agent_first_output_timeout_s * 1000
    )


def test_repaired_webfetch_is_offered_with_its_transport():
    """The native tool stays available; the launch preloads its transport (the
    preload reaching claude is checked by the full launch above)."""
    assert "WebFetch" not in DISALLOWED_TOOLS
    assert "WebFetch" not in session_settings()["permissions"]["deny"]
    assert 'cat > "$CLAUDE_CONFIG_DIR/webfetch_transport.cjs"' in _script()


# --- the supervisor: the shell the screen runs, around the runner --------------


def _supervised_program(tmp_path):
    agent = tmp_path / "agent.py"
    agent.write_text(
        "import os, pathlib, sys, time\n"
        f"pathlib.Path({str(tmp_path / 'agent.pid')!r}).write_text(str(os.getpid()))\n"
        "if os.environ.get('WAIT_FOR_INPUT'):\n"
        "    print(sys.stdin.readline().strip(), flush=True)\n"
        "    sys.exit(7)\n"
        "time.sleep(60)\n"
    )
    marker = "# The connector owns the terminal session."
    body = _script().split(marker, 1)[1]
    script = tmp_path / "supervise.sh"
    script.write_text("set -e\n" + marker + body)
    home = tmp_path / "home"
    (home / ".cheese").mkdir(parents=True)
    env = {
        **_clean_environ(),
        "HOME": str(home),
        "CLAUDE_RUNNER": f"{shlex.quote(sys.executable)} {shlex.quote(str(agent))}",
        "CHEESE_TUNNEL_URL": "",
        "CHEESE_PREVIEW_URL": "",
    }
    return script, env, tmp_path / "agent.pid"


def _wait_file(path):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if path.exists():
            content = path.read_text().strip()
            if content:
                return int(content)
        time.sleep(0.02)
    pytest.fail(f"process never started: {path}")


def _assert_exited(pid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)
    pytest.fail(f"process {pid} survived its owner")


@pytest.mark.parametrize("shell", ["sh", "dash"])
def test_supervisor_preserves_input_and_exit_status(tmp_path, shell):
    """The runner holds claude's stdin for the session's life, so the screen's
    input has to reach it through the backgrounded `exec`, and its exit status
    is the screen's."""
    if shutil.which(shell) is None:
        pytest.skip(f"needs {shell}")
    script, env, agent_file = _supervised_program(tmp_path)
    proc = subprocess.Popen(
        [shell, str(script)],
        env={**env, "WAIT_FOR_INPUT": "1"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        agent = _wait_file(agent_file)
        out, _ = proc.communicate("hello\n", timeout=5)
        assert out.strip() == "hello"
        assert proc.returncode == 7
        _assert_exited(agent)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def test_closing_real_tmux_ends_the_runner(tmp_path):
    tmux = shutil.which("tmux")
    if tmux is None:
        pytest.skip("needs tmux")
    script, env, agent_file = _supervised_program(tmp_path)
    with tempfile.TemporaryDirectory(prefix="cs-life-", dir="/tmp") as runtime:
        sock = runtime + "/t.sock"

        def run(*args):
            return subprocess.run(
                [tmux, "-S", sock, *args], env=env, capture_output=True, text=True
            )

        try:
            assert (
                run(
                    "new-session",
                    "-d",
                    "-s",
                    "screen",
                    f"exec sh {shlex.quote(str(script))}",
                ).returncode
                == 0
            )
            agent = _wait_file(agent_file)
            assert (
                run("list-sessions", "-F", "#{session_name}").stdout.strip() == "screen"
            )
            assert run("kill-session", "-t", "=screen").returncode == 0
            _assert_exited(agent)
        finally:
            run("kill-server")


@pytest.mark.skipif(not _tmux_ge_30(), reason="needs a real tmux >= 3.0")
def test_environment_prepares_tools_without_task_code_on_attach_and_reset(tmp_path):
    from app.domain.agent import environment_runner
    from app.domain.project.environment import EnvironmentConfig

    socket_path = f"/tmp/ce{os.getpid()}.sock"  # test-owned tmux socket
    home = tmp_path / "home"
    helpers = home / ".cheese"
    helpers.mkdir(parents=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    shutil.copy(environment_runner.__file__, helpers / "cheese-environment.py")
    agent = tmp_path / "fake agent.sh"
    agent.write_text(
        "#!/bin/sh\ntest -f setup || exit 1\necho agent >> agents\nexec sleep 60\n"
    )
    agent.chmod(0o755)
    config = EnvironmentConfig(
        setup_script="echo setup >> setup",
        startup_script="cd backend\necho startup >> startup",
    )
    env = {
        **_clean_environ(),
        "HOME": str(home),
        "CHEESE_WORK": str(work),
        "TMUX": f"{socket_path},1,0",
        "CLAUDE_RUNNER": f'"{agent}"',
        "CHEESE_ENVIRONMENT": json.dumps(config.snapshot()),
    }
    marker = "# The connector owns the terminal session."
    # `configure` is dropped along with everything before the marker, and what
    # it leaves for the rest is the seat this session's own files go in.
    body = (
        f"set -e\nSEAT={shlex.quote(str(seat_of(home)))}\n"
        + marker
        + _script().split(marker, 1)[1]
    )

    def attach():
        # The supervisor carries the environment wrapper itself, so the block
        # below is the whole of what a launch runs after the harness's own half.
        tmux = shutil.which("tmux")
        if (
            subprocess.run(
                [tmux, "-S", socket_path, "has-session", "-t", "=screen"],
                capture_output=True,
            ).returncode
            == 0
        ):
            return
        keys = ("PATH", "HOME", "CHEESE_WORK", "CLAUDE_RUNNER", "CHEESE_ENVIRONMENT")
        command = shlex.join(
            [
                "env",
                *[f"{k}={env[k]}" for k in keys],
                "sh",
                "-c",
                'cd "$CHEESE_WORK"; ' + body,
            ]
        )
        subprocess.run(
            [tmux, "-S", socket_path, "new-session", "-d", "-s", "screen", command],
            check=True,
        )

    def wait_agents(count):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if (work / "agents").exists() and len(
                (work / "agents").read_text().splitlines()
            ) == count:
                return
            time.sleep(0.05)
        pytest.fail("agent did not start after preparation")

    try:
        attach()
        wait_agents(1)
        attach()
        assert not (work / "startup").exists()
        reset = subprocess.run(
            [sys.executable, str(helpers / "cheese-environment.py"), "reset"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert reset.returncode == 0, reset.stderr
        assert (work / "agents").exists()
        attach()
        wait_agents(2)
        assert (work / "setup").read_text() == "setup\n"
        assert not (work / "startup").exists()
    finally:
        subprocess.run(["tmux", "-S", socket_path, "kill-server"], capture_output=True)


def test_the_executor_client_starts_claude_on_the_seats_config_dir(tmp_path):
    """The client hands `claude` its config directory, and reads that directory
    from the environment rather than deriving it from where it was installed —
    only the launcher knows both. The build it starts is given this seat's,
    where its settings, skills and transcripts are."""
    _owner, session, _work, claude, env = _machine(tmp_path)

    result = _launch(tmp_path, env, system_prompt="x")

    assert result.returncode == 0, result.stderr
    assert (claude.parent / "ran.config").read_text() == f"{seat_of(session)}/.claude"


def test_a_seat_keeps_its_own_transcripts_and_takes_up_its_conversation(tmp_path):
    """A transcript holds what its session was given as sent, a person's
    private input among it, and the seats of a room work for different people.
    A seat set up when the room kept every seat's transcripts in one directory
    gets one of its own, and the conversation it goes on with is taken from the
    room's into it and resumed; another seat's is not taken, and the room's
    directory keeps both."""
    owner, session, _work, claude, env = _machine(tmp_path)
    seat = seat_of(session)
    room = session / ".claude/projects"
    mine, theirs = str(uuid.uuid4()), str(uuid.uuid4())
    for session_id, words in ((mine, "mine"), (theirs, "theirs")):
        transcript = room / "-work" / f"{session_id}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text(json.dumps({"sessionId": session_id, "said": words}))
    (seat / ".claude").mkdir(parents=True)
    (seat / ".claude/projects").symlink_to(room)
    env["CHEESE_RESUME_SESSION"] = mine

    result = _launch(tmp_path, env, system_prompt="x")

    assert result.returncode == 0, result.stderr
    args = (claude.parent / "ran.args").read_text().splitlines()
    assert args[-2:] == ["--resume", mine]
    own = seat / ".claude/projects"
    assert own.is_dir() and not own.is_symlink()
    assert [path.name for path in own.rglob("*.jsonl")] == [f"{mine}.jsonl"]
    assert sorted(path.name for path in room.rglob("*.jsonl")) == sorted(
        [f"{mine}.jsonl", f"{theirs}.jsonl"]
    )
