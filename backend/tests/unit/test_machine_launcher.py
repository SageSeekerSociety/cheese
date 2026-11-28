"""平台那半边的启动脚本，用一个不是 Claude Code 的 harness 驱动。

The point of ``machine_launcher`` is that a second harness can start on a device
by filling four holes instead of copying a 559-line script. So these tests fill
them with something emphatically not Claude Code — a shell script that writes a
file — and assert the platform still did its whole job around it.

Whatever these tests prove about the platform half, they prove for every
harness. What a harness puts IN the holes is that harness's own test.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time

import pytest

from app.domain.agent import machine_launcher
from app.domain.agent.harness.claude_code import ClaudeLaunch
from app.domain.agent.launch import MachinePlace
from app.domain.project.environment import EnvironmentConfig


def _machine(tmp_path):
    """A device's home and workdir, plus the environment a screen carries."""
    home = tmp_path / "home"
    (home / ".cheese").mkdir(parents=True)
    work = home / "work"
    work.mkdir()
    return (
        home,
        work,
        {
            **os.environ,
            "HOME": str(home),
            "CHEESE_HOME": str(home),
            "CHEESE_WORK": str(work),
            "CHEESE_TOPIC": "11111111-1111-1111-1111-111111111111",
            "CHEESE_PROJECT": "22222222-2222-2222-2222-222222222222",
            "CHEESE_TOKEN": "scoped-token",
            "CHEESE_TOKEN_EXPIRES": str(int(time.time()) + 3600),
            # The Python its connector placed (`place.PLATFORM_PYTHON`), named
            # here too: a test run inside a room calls this without fixtures.
            "CHEESE_PYTHON": sys.executable,
        },
    )


def _harness(tmp_path, script: str) -> str:
    """A harness's `prepare` hole: leave the command to run in ``$AGENT``.

    That indirection is the contract — ``command`` is substituted into the
    supervisor's ``eval``, so it is a shell WORD, and everything about how the
    agent was found stays on this side of the seam.
    """
    agent = tmp_path / "agent.sh"
    agent.write_text("#!/bin/sh\n" + script)
    agent.chmod(0o755)
    return f'AGENT="{agent}"\n'


def _run(tmp_path, env, *, timeout=30, **holes):
    """Write the launcher to a file and run it, the way a device does."""
    launcher = tmp_path / "launch.sh"
    launcher.write_text(machine_launcher.launch_script(**holes))
    return subprocess.run(
        ["sh", str(launcher)], env=env, capture_output=True, text=True, timeout=timeout
    )


def test_a_harness_that_is_only_a_command_still_gets_the_whole_platform(tmp_path):
    home, work, env = _machine(tmp_path)
    proof = tmp_path / "agent.ran"
    store_env = tmp_path / "store.env"
    store = tmp_path / "project-store"
    env["CHEESE_STORE"] = str(store)
    result = _run(
        tmp_path,
        env,
        prepare=_harness(
            tmp_path,
            f'pwd > "{proof}"\n'
            + "".join(
                f'printf "%s=%s\\n" {name} "${name}" >> "{store_env}"\n'
                for name in _STORE_VARS
            ),
        ),
        command="$AGENT",
    )

    assert result.returncode == 0, result.stderr
    # The agent ran, in the session's workdir.
    assert proof.read_text().strip() == str(work.resolve())
    seen_store = dict(line.split("=", 1) for line in store_env.read_text().splitlines())
    assert seen_store == {
        "UV_CACHE_DIR": str(store / "uv-cache"),
        "UV_PYTHON_INSTALL_DIR": str(store / "uv-python"),
        "npm_config_store_dir": str(store / "pnpm-store"),
        "pnpm_config_store_dir": str(store / "pnpm-store"),
        "npm_config_cache": str(store / "npm-cache"),
        "PIP_CACHE_DIR": str(store / "pip-cache"),
    }
    # And the platform put its own half on the machine around it.
    for name in ("cheese", "gh", "fj", "cheese-environment.py", "cheese-tunnel.py"):
        assert (home / ".cheese" / name).is_file(), name


def test_the_session_looks_nothing_up_in_the_rooms_home(tmp_path):
    """The platform's CLIs are written into the room's `$HOME/.cheese`, which
    the room's sandbox can write, and the session runs outside that sandbox as
    the machine's owner: that directory is on no PATH it has. The room's
    commands find the CLIs in the executor's release, inside the sandbox."""
    home, _work, env = _machine(tmp_path)
    seen = tmp_path / "which.out"
    result = _run(
        tmp_path,
        env,
        prepare=_harness(
            tmp_path,
            f'printf "%s\\n" "$PATH" > "{seen}"\n'
            f'command -v cheese >> "{seen}" || echo none >> "{seen}"\n',
        ),
        command="$AGENT",
    )

    assert result.returncode == 0, result.stderr
    path, found = seen.read_text().splitlines()
    room = os.path.realpath(home / ".cheese")
    assert room not in [os.path.realpath(entry) for entry in path.split(":") if entry]
    assert os.path.realpath(found) != os.path.join(room, "cheese")
    assert (home / ".cheese/cheese").is_file()


def test_the_agents_exit_status_is_the_launchers(tmp_path):
    _home, _work, env = _machine(tmp_path)
    result = _run(
        tmp_path,
        env,
        prepare=_harness(tmp_path, "exit 17\n"),
        command="$AGENT",
    )
    assert result.returncode == 17, result.stderr


def test_the_environment_runner_wraps_whichever_harness_was_asked_for(tmp_path):
    """``CHEESE_ENVIRONMENT`` is the platform's promise about the machine, so it
    holds the agent the room asked for — not one particular binary.

    The agent must start AFTER preparation and inside it: an agent exec'd
    beside the runner would find a machine the project has not been installed
    on yet, and nothing downstream would say why."""
    home, work, env = _machine(tmp_path)
    env["CHEESE_ENVIRONMENT"] = json.dumps(
        EnvironmentConfig(setup_script="echo setup >> setup").snapshot()
    )
    result = _run(
        tmp_path,
        env,
        prepare=_harness(tmp_path, "echo agent >> agents\n"),
        command="$AGENT",
    )

    assert result.returncode == 0, result.stderr
    assert (work / "setup").read_text() == "setup\n"
    assert (work / "agents").read_text() == "agent\n"
    status = json.loads((home / ".cheese-environment/status.json").read_text())
    assert status["state"] == "ready"


def test_the_connectors_own_python_wins_over_the_systems(tmp_path):
    """The connector placed a Python because the system's is too old, and put
    it first on PATH; the launcher's login shell then put /usr/bin back in
    front (macOS's path_helper). What the session runs is still the
    connector's."""
    home, _work, env = _machine(tmp_path)
    system = tmp_path / "system-bin"
    system.mkdir()
    (system / "python3").write_text("#!/bin/sh\nexit 1\n")
    (system / "python3").chmod(0o755)
    runtime = home / ".cheese/runtime/python/bin"
    runtime.mkdir(parents=True)
    (runtime / "python3").symlink_to(shutil.which("python3"))
    env["PATH"] = f"{system}:{env['PATH']}"
    env["CHEESE_RUNTIME_PATH"] = str(runtime)
    seen = tmp_path / "seen"

    result = _run(
        tmp_path,
        env,
        prepare=_harness(tmp_path, f'command -v python3 > "{seen}"\n'),
        command="$AGENT",
    )

    assert result.returncode == 0, result.stderr
    assert seen.read_text().strip() == str(runtime / "python3")


@pytest.mark.parametrize("machine_cli", [None, "inherited", "connector"])
def test_each_hole_runs_where_the_platform_says_it_does(tmp_path, machine_cli):
    """The holes are a contract about ORDER — the one thing a harness cannot
    arrange for itself. ``machine_cli``: whether the machine has a `cheese` of
    its own under `Developer's Tools/bin`, and in which list of directories:
    the PATH the launch inherits, which it does not search, or one the
    connector names (`CHEESE_RUNTIME_PATH`), which it does."""
    _home, work, env = _machine(tmp_path)
    if machine_cli:
        where = "runtime" if machine_cli == "connector" else "elsewhere"
        own = tmp_path / "home/.cheese" / where / "Developer's Tools/bin/cheese"
        own.parent.mkdir(parents=True)
        own.write_text("#!/bin/sh\n")
        own.chmod(0o755)
        if machine_cli == "inherited":
            env["PATH"] = f"{own.parent}:{env['PATH']}"
        else:
            env["CHEESE_RUNTIME_PATH"] = str(own.parent)
    order = tmp_path / "order"
    result = _run(
        tmp_path,
        env,
        # The session's home is exported by now, so a harness writes its files
        # under it without knowing where the machine put it.
        configure=f'printf "configure:%s\\n" "$HOME" >> "{order}"\n',
        # The platform CLI is on disk by now, but the room's directory it is in
        # is on no PATH outside the sandbox: a `cheese` this hole finds is the
        # machine's own, if it has one.
        credentials='printf "credentials:%s\\n" "$(command -v cheese || echo none)"'
        f' >> "{order}"\n',
        # And by `prepare` the cwd is the workdir the agent will run in.
        prepare=f'printf "prepare:%s\\n" "$(pwd)" >> "{order}"\n'
        + _harness(tmp_path, "true\n"),
        command="$AGENT",
    )

    assert result.returncode == 0, result.stderr
    stages = order.read_text().splitlines()
    assert [stage.split(":")[0] for stage in stages] == [
        "configure",
        "credentials",
        "prepare",
    ]
    assert stages[0] == f"configure:{os.path.realpath(env['CHEESE_HOME'])}"
    room_cli = os.path.join(os.path.realpath(env["CHEESE_HOME"]), ".cheese/cheese")
    assert stages[1] != f"credentials:{room_cli}"
    if machine_cli == "connector":
        assert stages[1] == f"credentials:{own}"
    else:
        assert stages[1] == "credentials:none"
    assert stages[2] == f"prepare:{work.resolve()}"


def _skeleton() -> str:
    """The launcher's own shell, without the files it merely carries.

    A heredoc body is a payload — the platform CLI, the forge CLI, the tunnel
    helper — and what those say about any harness is their own business. What
    this module must not know is in the lines around them.
    """
    script = machine_launcher.launch_script(command="$AGENT")
    lines, delimiter = [], None
    for line in script.split("\n"):
        if delimiter is not None:
            if line == delimiter:
                delimiter = None
            continue
        lines.append(line)
        opened = re.search(r"<<'?([A-Z_]+)'?$", line)
        if opened:
            delimiter = opened.group(1)
    return "\n".join(lines)


@pytest.mark.parametrize(
    "harness_only",
    [
        "CLAUDE_BIN",
        "CLAUDE_CONFIG_DIR",
        "CHEESE_CLAUDE_COMMAND",
        "CLAUDE_RUNNER",
        "--append-system-prompt-file",
        "--resume",
        "cheese-system-prompt.md",
        "settings.json",
        "remote-execution",
    ],
)
def test_the_platform_half_names_no_harness(harness_only):
    """什么进洞里、什么留在骨架上，靠的是这条。

    A skeleton that starts out knowing one harness's flags is a skeleton the
    second harness has to fork. The platform's own files live in
    ``$HOME/.cheese`` for the same reason: ``$HOME/.claude`` was one harness's
    directory that the platform had moved into, and the next reader could only
    read that as deliberate.
    """
    assert harness_only not in _skeleton()
    # The path, not the word: the skeleton explains in a comment why it moved.
    assert '"$HOME/.claude' not in _skeleton()


def _place(**overrides) -> MachinePlace:
    return MachinePlace(
        **{
            "home": "$HOME/.cheese/home/P/R",
            "workdir": "$HOME/.cheese/home/P/R/work",
            "store": "$HOME/.cheese/store/P",
            "state": "$HOME/.cheese/harness/P/R/x/deadbeef",
            "api_base": "https://cheese.example/api",
            "project_id": "P",
            "topic_id": "T",
            "agent_handle": "ops",
            **overrides,
        }
    )


def test_a_screen_carries_the_platforms_half_whatever_runs_in_it():
    """The platform half of the environment is the same sentence for any plan
    a channel is handed: neither the composition nor anything it reads has to
    learn which harness it is holding."""
    plan = ClaudeLaunch(system_prompt="房间的系统提示词")
    place = _place()
    command, env = machine_launcher.screen_launch(
        place,
        plan.on(place),
        token="tok",
    )
    assert command[:2] == ["bash", "-lc"]
    # What the platform promises every session, regardless of what runs in it.
    assert env["CHEESE_HOME"] == place.home
    assert env["CHEESE_WORK"] == place.workdir
    assert env["CHEESE_TOKEN"] == "tok"
    assert env["CHEESE_API"] == place.api_base
    assert env["GIT_COMMITTER_NAME"] == "芝士"
    # And the platform's own half of the script, whoever filled the holes.
    for written in ("cheese-environment.py", "cheese", "gh"):
        assert f'cat > "$HOME/.cheese/{written}"' in command[2]


def test_a_screen_with_no_room_context_is_given_none_rather_than_empty():
    """A probe or a fixture has no topic to name, and empty is not the same
    answer as absent: the launcher and the `cheese` CLI both branch on whether
    the variable is set at all."""
    bare = MachinePlace(
        home="/h",
        workdir="/w",
        store="",
        state="",
        api_base="",
        project_id="",
        topic_id="",
        agent_handle="",
    )
    env = machine_launcher.screen_env(bare, token="t")
    assert not {
        "CHEESE_API",
        "CHEESE_PROJECT",
        "CHEESE_TOPIC",
        "CHEESE_AUTHOR",
        "CHEESE_STORE",
    } & set(env)
    assert "CHEESE_EXECUTION_TARGET" not in env

    placed = machine_launcher.screen_env(_place(), token="t")
    assert placed["CHEESE_TOPIC"] == "T"
    # The seat's name is NOT one of the absent-when-unknown ones: an empty
    # handle hashes to a name of its own, and that name is what keeps the
    # launcher from putting a room's one agent into a teammate's directory.
    # It is the SEAT's name, not the handle it came from and not the room's.
    from app.domain.agent.place import seat_name

    handle = _place().agent_handle
    assert placed["CHEESE_SEAT"] == seat_name(handle)
    assert placed["CHEESE_SEAT"] != handle


# --- the machine's document toolchain ---------------------------------------
#
# These are capabilities rather than dependencies, which decides every assertion
# below: the placement may not fail a launch, may not delay one, and belongs to
# the machine rather than to the room that happened to start first.


def _fake_upstream(tmp_path):
    """A `curl` on PATH serving real archives for this repo's pinned tools.

    Real archives, not stubs: the launcher finds the binary by name inside
    whatever the vendor packed, so a test that handed it a bare file would skip
    the step most likely to break on a version bump.
    """
    import tarfile

    served = tmp_path / "served"
    served.mkdir()
    payload = tmp_path / "payload"
    # One archive per tool, holding every program placed from it (uv's holds
    # uvx too). A tree keeps its programs under bin/, as node's does.
    programs: dict[str, list[str]] = {}
    for tool, _, kind, name in machine_launcher.toolchain.PLACEMENTS:
        if kind == "bin":
            programs.setdefault(tool, []).append(name)
        elif kind == "tree":
            programs.setdefault(tool, []).extend(f"bin/{n}" for n in (name, "npx"))
    for tool, names in programs.items():
        directory = payload / f"{tool}-some-vendor-layout"
        for name in names:
            program = directory / name
            program.parent.mkdir(parents=True, exist_ok=True)
            program.write_text(f"#!/bin/sh\necho {program.name}\n")
            program.chmod(0o755)
        with tarfile.open(served / tool, "w:gz") as tar:
            tar.add(directory, arcname=directory.name)
    (served / "font-sans").write_bytes(b"OTTO sans")
    (served / "font-serif").write_bytes(b"OTTO serif")
    # agent-browser's artifact is the binary itself (kind "raw"), so a bare
    # file here is the faithful fixture, not a shortcut.
    (served / "agent-browser").write_text("#!/bin/sh\necho agent-browser\n")

    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    log = tmp_path / "curl.log"
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        'out=""; url=""\n'
        "while [ $# -gt 0 ]; do\n"
        '  case "$1" in\n'
        '    -o) out="$2"; shift 2 ;;\n'
        '    http*) url="$1"; shift ;;\n'
        "    *) shift ;;\n"
        "  esac\n"
        "done\n"
        'tool="${url%/*}"; tool="${tool%/*}"; tool="${tool##*/}"\n'
        f'[ -f "{served}/$tool" ] || exit 22\n'
        # Only what this fixture serves is logged. The launcher asks a curl
        # about more than the toolchain — whether a package mirror answers is a
        # HEAD to it — and a log of every invocation would read a room's mirror
        # probe as the toolchain having been fetched again.
        f'printf "%s\\n" "$url" >> "{log}"\n'
        f'cp "{served}/$tool" "$out"\n'
    )
    curl.chmod(0o755)
    return bin_dir, log


def _agent_waiting_for(tmp_path, target, report, variable):
    """A harness that waits for the detached placement, then records what it saw.

    The launch deliberately does not wait for the toolchain, so the test needs
    something that does — and an agent reaching for a tool it wants is exactly
    what a real room does.
    """
    agent = tmp_path / f"agent-{report.name}.sh"
    agent.write_text(
        "#!/bin/sh\n"
        "i=0\n"
        f'while [ $i -lt 150 ] && [ ! -e "{target}" ]; do i=$((i+1)); sleep 0.1; done\n'
        f'printf "%s" "${variable}" > "{report}"\n'
    )
    agent.chmod(0o755)
    return f'AGENT="{agent}"\n'


def _machine_with_upstream(tmp_path):
    home, work, env = _machine(tmp_path)
    bin_dir, log = _fake_upstream(tmp_path)
    # Named the way the connector names what it found elsewhere: a link under
    # its own `runtime`, the one place the launch takes a named directory from.
    named = home / ".cheese/runtime/upstream"
    named.parent.mkdir(parents=True, exist_ok=True)
    named.symlink_to(bin_dir)
    # The launch's search path is its own, never the one it inherits: what
    # stands in for the machine's programs is in a directory the connector
    # names.
    env["CHEESE_RUNTIME_PATH"] = str(named)
    env["CHEESE_API"] = "http://cheese.test/api"
    return home, env, log


def test_the_toolchain_belongs_to_the_machine_not_to_the_room(tmp_path):
    """Every room on a machine shares one copy, and it outlives all of them.

    A per-room copy would refetch for each room and then be thrown away with
    that room's session home.
    """
    home, env, _log = _machine_with_upstream(tmp_path)
    session = home / "rooms" / "one"
    session.mkdir(parents=True)
    env = {**env, "CHEESE_HOME": str(session)}

    chain = home / ".cheese" / "toolchain"
    report = tmp_path / "chain"
    prepare = _agent_waiting_for(
        tmp_path, chain / "bin" / "typst", report, "CHEESE_TOOLCHAIN"
    )
    result = _run(tmp_path, env, prepare=prepare, command='"$AGENT"')

    assert result.returncode == 0, result.stderr
    assert report.read_text() == str(chain), "the tools live in the machine's home"
    assert (chain / "bin" / "typst").exists()
    # Version-named, so a bump lands beside the old copy instead of over it.
    assert (chain / "typst" / machine_launcher.toolchain.TYPST_VERSION).is_dir()
    assert not (session / ".cheese" / "toolchain").exists()


def test_the_toolchain_fetch_runs_from_where_no_room_can_write_it(tmp_path):
    """The fetch runs as the machine's owner, in the background, after the
    launch. It runs from the machine's toolchain directory, which every room's
    sandbox sees read-only, and nothing of it is put in the room's
    `$HOME/.cheese`, where the room could change it before it runs."""
    home, env, _log = _machine_with_upstream(tmp_path)
    session = home / "rooms" / "one"
    session.mkdir(parents=True)
    env = {**env, "CHEESE_HOME": str(session)}
    chain = home / ".cheese" / "toolchain"
    prepare = _agent_waiting_for(
        tmp_path, chain / "bin" / "typst", tmp_path / "chain", "CHEESE_TOOLCHAIN"
    )

    result = _run(tmp_path, env, prepare=prepare, command='"$AGENT"')

    assert result.returncode == 0, result.stderr
    assert (chain / ".fetch").is_file()
    assert not (session / ".cheese" / "cheese-toolchain").exists()


def test_a_raw_artifact_is_placed_without_unpacking(tmp_path):
    """agent-browser ships a bare binary per platform, not an archive: the raw
    kind must land it in bin/ directly, where the unpack-and-find path would
    just fail tar and unzip both."""
    home, env, _log = _machine_with_upstream(tmp_path)

    chain = home / ".cheese" / "toolchain"
    report = tmp_path / "raw"
    prepare = _agent_waiting_for(
        tmp_path, chain / "bin" / "agent-browser", report, "CHEESE_TOOLCHAIN"
    )
    result = _run(tmp_path, env, prepare=prepare, command='"$AGENT"')

    assert result.returncode == 0, result.stderr
    assert report.read_text(), "the agent gave up waiting for the placement"
    assert (chain / "bin" / "agent-browser").exists()


def test_a_machine_without_node_gets_one_behind_its_own(tmp_path):
    """A project's local MCP servers start with `npx` or `uvx`. A machine with
    neither gets ours; a node the machine keeps where the launch searches (a
    directory the connector names, or the system's own) is used first, because
    ours sits after them."""
    home, env, _log = _machine_with_upstream(tmp_path)
    chain = home / ".cheese" / "toolchain"
    node_bin = chain / "node" / machine_launcher.toolchain.NODE_VERSION / "bin"
    own = home / ".cheese/runtime/own-node"
    own.mkdir(parents=True)
    (own / "node").write_text("#!/bin/sh\necho own node\n")
    (own / "node").chmod(0o755)
    env["CHEESE_RUNTIME_PATH"] = f"{own}:{env['CHEESE_RUNTIME_PATH']}"
    # The system's directories the launch searches may hold an `npx` of their
    # own (a CI runner's), which then comes before ours, as it should.
    system = "/usr/local/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    npx = shutil.which("npx", path=system)

    report = tmp_path / "which"
    agent = tmp_path / "agent-node.sh"
    agent.write_text(
        "#!/bin/sh\n"
        "i=0\n"
        f'while [ $i -lt 150 ] && {{ [ ! -e "{node_bin / "npx"}" ] '
        f'|| [ ! -e "{chain / "bin" / "uvx"}" ]; }}; do i=$((i+1)); sleep 0.1; done\n'
        f'{{ command -v npx; uvx; node; }} > "{report}"\n'
    )
    agent.chmod(0o755)
    result = _run(tmp_path, env, prepare=f'AGENT="{agent}"\n', command='"$AGENT"')

    assert result.returncode == 0, result.stderr
    found_npx, uvx, node = report.read_text().splitlines()
    assert found_npx == (npx or str(node_bin / "npx"))
    assert (uvx, node) == ("uvx", "own node")


def test_a_toolchain_that_cannot_be_fetched_never_fails_the_launch(tmp_path):
    """A room that only answers a question needs none of these tools. Upstream
    being down must not be the reason nobody can talk to it."""
    home, work, env = _machine(tmp_path)
    bin_dir = tmp_path / "deadbin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text("#!/bin/sh\nexit 7\n")
    (bin_dir / "curl").chmod(0o755)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["CHEESE_API"] = "http://cheese.test/api"

    ran = tmp_path / "agent.ran"
    result = _run(
        tmp_path,
        env,
        prepare=_harness(tmp_path, f'touch "{ran}"\n'),
        command='"$AGENT"',
    )

    assert result.returncode == 0, result.stderr
    assert ran.exists(), "the room still runs without its document tools"


def test_a_tool_already_on_the_machine_is_not_fetched_again(tmp_path):
    """The placement runs on EVERY launch, so anything but a cheap no-op would
    re-download the whole toolchain for every room start on that machine."""
    home, env, log = _machine_with_upstream(tmp_path)

    chain = home / ".cheese" / "toolchain"
    for tool, version, kind, name in machine_launcher.toolchain.PLACEMENTS:
        if kind == "font":
            target = chain / "fonts" / machine_launcher.toolchain.fonts_pin()
        else:
            target = chain / tool / version
        target.mkdir(parents=True, exist_ok=True)
        (target / name).write_text("already here")
        (target / name).chmod(0o755)

    ran = tmp_path / "agent.ran"
    result = _run(
        tmp_path,
        env,
        prepare=_harness(tmp_path, f'sleep 1; touch "{ran}"\n'),
        command='"$AGENT"',
    )

    assert result.returncode == 0, result.stderr
    assert ran.exists()
    assert not log.exists(), "a placed toolchain must not be fetched again"


def test_tearing_a_screen_down_does_not_wait_for_the_toolchain(tmp_path):
    """`cleanup` ends in a bare `wait`, which waits for every CHILD of the
    launcher. A fetch started as an ordinary background job becomes one, so
    shutting a screen down would block on a download nobody was waiting for —
    it spent the whole 20s teardown budget before this was a double fork.
    """
    home, work, env = _machine(tmp_path)
    bin_dir = tmp_path / "slowbin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text("#!/bin/sh\nsleep 60\n")
    (bin_dir / "curl").chmod(0o755)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["CHEESE_API"] = "http://cheese.test/api"

    launcher = tmp_path / "launch.sh"
    launcher.write_text(
        machine_launcher.launch_script(
            prepare=_harness(tmp_path, "sleep 60\n"), command='"$AGENT"'
        )
    )
    process = subprocess.Popen(
        ["sh", str(launcher)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        time.sleep(1.0)  # long enough for the fetch to be under way
        process.terminate()
        # Ten seconds is already generous; the failure this guards against was
        # unbounded, held open by a curl with its own minutes-long timeout.
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
            pytest.fail("the launcher waited for the toolchain fetch")


def test_typst_is_pointed_at_the_fonts_we_ship(tmp_path):
    """With no CJK face typst exits 0 and writes a PDF of ordinary size in which
    every Chinese character is an empty box. Nothing the platform can check sees
    that, so the fonts have to be where typst looks without being asked."""
    home, env, _log = _machine_with_upstream(tmp_path)

    pin = machine_launcher.toolchain.fonts_pin()
    fonts = home / ".cheese" / "toolchain" / "fonts" / pin
    report = tmp_path / "fontpaths"
    prepare = _agent_waiting_for(
        tmp_path, fonts / "NotoSerifSC-VF.otf", report, "TYPST_FONT_PATHS"
    )
    result = _run(tmp_path, env, prepare=prepare, command='"$AGENT"')

    assert result.returncode == 0, result.stderr
    assert report.read_text() == str(fonts)
    assert (fonts / "NotoSansSC-VF.otf").exists()
    assert (fonts / "NotoSerifSC-VF.otf").exists()


def _room(tmp_path, project: str, room: str, store: str | None = "$HOME"):
    """One room of ``project`` on a machine whose own home is ``tmp_path``.

    Laid out the way `device_provider` lays it out, because the whole question
    these tests ask is where a path falls RELATIVE to the room — a fixture that
    put the room's home at the machine's home could not tell the two apart.
    """
    machine_home = tmp_path / "machine"
    room_home = machine_home / ".cheese/home" / project / room
    (room_home / ".cheese").mkdir(parents=True)
    work = machine_home / ".cheese/work" / project / room
    work.mkdir(parents=True)
    env = {
        **_no_inherited_stores(),
        "HOME": str(machine_home),
        "CHEESE_HOME": str(room_home),
        "CHEESE_WORK": str(work),
        "CHEESE_TOPIC": room,
        "CHEESE_PROJECT": project,
        "CHEESE_TOKEN": "scoped-token",
        "CHEESE_TOKEN_EXPIRES": str(int(time.time()) + 3600),
    }
    if store == "$HOME":
        # The literal placeholder a real launch carries — the backend cannot
        # know the device user's home, so the script resolves it.
        env["CHEESE_STORE"] = f"$HOME/.cheese/store/{project}"
    elif store is not None:
        env["CHEESE_STORE"] = store
    return machine_home, room_home, env


def _no_inherited_stores() -> dict[str, str]:
    """The caller's environment, minus any store the caller had of its own.

    CI exports `UV_CACHE_DIR` for its own uv. Inherited into a launch, it comes
    back out of the agent and reads exactly like something the launcher set —
    so a test asking "did the launcher set this" would be answered by the
    machine it happens to run on.
    """
    return {name: v for name, v in os.environ.items() if name not in _STORE_VARS}


_STORE_VARS = (
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
    "npm_config_store_dir",
    "pnpm_config_store_dir",
    "npm_config_cache",
    "PIP_CACHE_DIR",
)


def _installer_env(env, dump):
    """Run the generated synchronous project-store setup and report its environment."""
    launcher = machine_launcher.launch_script(command=":")
    start = launcher.index('CS="${CHEESE_STORE:-}"')
    end = launcher.index("\nfi\n", start) + len("\nfi\n")
    probe = "".join(
        f'printf "%s=%s\\n" {name} "${name}" >> "{dump}"\n' for name in _STORE_VARS
    )
    # Exercise the synchronous store contract without starting unrelated
    # detached maintenance processes.
    result = subprocess.run(
        ["sh", "-c", f'REAL_HOME="$HOME"\n{launcher[start:end]}{probe}'],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    seen = dict(
        line.split("=", 1) for line in dump.read_text().splitlines() if "=" in line
    )
    dump.unlink()
    assert set(seen) == set(_STORE_VARS)
    # An unset variable reports as an empty VALUE here, never as a missing key,
    # so "did the launcher set this" is only ever a question about the value.
    return {name: value for name, value in seen.items() if value}


def test_two_rooms_of_one_project_install_into_one_store(tmp_path):
    """The saving itself: two rooms, one set of package directories.

    Each room's HOME is its own, and every one of these tools defaults its
    store inside HOME — so without this the second room downloads and unpacks
    a copy of everything the first one already has, and keeps it. That is the
    failure measured on the container path this replaces (one project's 220
    worktrees holding 236GB) and again on CI (#1104: a venv built from a warm
    cache is 8MB of links, the same venv kept unshared is 1.3GB).
    """
    _machine_home, home_a, env_a = _room(tmp_path, "proj", "room-a")
    _machine_home, home_b, env_b = _room(tmp_path, "proj", "room-b")

    seen_a = _installer_env(env_a, tmp_path / "a.env")
    seen_b = _installer_env(env_b, tmp_path / "b.env")

    assert set(seen_a) == set(_STORE_VARS)
    assert seen_a == seen_b
    # And it is nobody's HOME, so neither room's retirement takes it away.
    for value in seen_a.values():
        assert not value.startswith(str(home_a))
        assert not value.startswith(str(home_b))


def test_another_project_on_the_same_machine_gets_its_own_store(tmp_path):
    """Sharing stops at the project, which is where the sharing that already
    exists stops: rooms of one project read each other's checkouts anyway."""
    _m, _home, env_ours = _room(tmp_path, "ours", "room")
    _m, _home, env_theirs = _room(tmp_path, "theirs", "room")

    seen_ours = _installer_env(env_ours, tmp_path / "ours.env")
    seen_theirs = _installer_env(env_theirs, tmp_path / "theirs.env")

    assert set(seen_ours) == set(seen_theirs) == set(_STORE_VARS)
    for name in _STORE_VARS:
        assert seen_ours[name] != seen_theirs[name], name


def test_the_store_lands_on_the_machine_home_the_placeholder_names(tmp_path):
    """`$HOME` in the value is a LITERAL the backend sends, not an expansion —
    it cannot know the device user's home. Resolved against the machine's home,
    never against the room's, or every room would have a store of its own and
    the whole exercise would be a rename."""
    machine_home, room_home, env = _room(tmp_path, "proj", "room")
    assert env["CHEESE_STORE"].startswith("$HOME/")

    seen = _installer_env(env, tmp_path / "s.env")

    assert seen["UV_CACHE_DIR"] == f"{machine_home}/.cheese/store/proj/uv-cache"
    assert not seen["UV_CACHE_DIR"].startswith(str(room_home))
    assert "$HOME" not in seen["UV_CACHE_DIR"]


def test_a_screen_with_no_store_leaves_every_tool_on_its_own_default(tmp_path):
    """A probe or a fixture has no project and so no project store. It must get
    no store rather than an empty one: pointing UV_CACHE_DIR at `/uv-cache`
    would be worse than not pointing it anywhere."""
    _m, _home, env = _room(tmp_path, "proj", "room", store=None)

    seen = _installer_env(env, tmp_path / "n.env")

    assert seen == {}


def test_a_store_that_cannot_be_created_does_not_fail_the_launch(tmp_path):
    """None of this is worth a room for. `set -e` is in force around it, so a
    machine whose store path is not creatable has to come up anyway — on the
    tools' own defaults, which is exactly where it was before this existed."""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    _m, _home, env = _room(tmp_path, "proj", "room", store=f"{blocker}/store")
    proof = tmp_path / "agent.ran"

    result = _run(
        tmp_path,
        env,
        prepare=_harness(tmp_path, f'echo ok > "{proof}"\n'),
        command="$AGENT",
    )

    assert result.returncode == 0, result.stderr
    assert proof.read_text().strip() == "ok"


# The room-local copies the tools used to keep, and the one that must survive.
_DEAD_CACHES = (
    ("Library/Caches/uv/w", "Library/Caches/pip/w", ".npm/_cacache/w")
    if sys.platform == "darwin"
    else (".cache/uv/w", ".cache/pip/w", ".npm/_cacache/w")
)
_LIVE_INTERPRETER = ".local/share/uv/python/cpython-3.13/bin/python"


def _seed_caches(home):
    for rel in (*_DEAD_CACHES, _LIVE_INTERPRETER):
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")


def _settled(home, rel, *, gone: bool, timeout=10.0):
    """The sweep is detached, so read the answer rather than assume the timing."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (home / rel).exists() is not gone:
            return True
        time.sleep(0.02)
    return (home / rel).exists() is not gone


def test_a_rooms_dead_package_caches_are_reclaimed(tmp_path):
    """Redirecting the stores leaves the room's old copies unreachable, not
    gone. A room made before the store existed keeps them until it is retired,
    and nothing retires an idle room — so the launch that redirects them is
    also the one that reclaims them.

    Worth (measured 2026-09-17): every byte of `.npm/_cacache` (792MiB) and
    `.cache/pip` (240MiB), and the 12%/2% of uv's and pnpm's stores that is not
    hardlinked into an install that stays.
    """
    _machine_home, home, env = _room(tmp_path, "proj", "room")
    _seed_caches(home)

    result = _run(tmp_path, env, prepare=_harness(tmp_path, "true\n"), command="$AGENT")
    assert result.returncode == 0, result.stderr

    for rel in _DEAD_CACHES:
        assert _settled(home, rel, gone=True), rel
    # But NOT the managed interpreter: a venv reaches it by absolute symlink and
    # `pyvenv.cfg` names it, so removing it strands every venv in the room.
    assert (home / _LIVE_INTERPRETER).exists()


def test_a_machine_owners_own_caches_are_never_swept(tmp_path):
    """The guard that matters. A session whose HOME *is* the machine's home is
    not a room with leftovers — it is someone's actual account, and `~/.cache`
    there belongs to them. Deleting it would be the platform destroying data on
    a machine it was lent."""
    home = tmp_path / "owner"
    (home / ".cheese").mkdir(parents=True)
    work = home / "work"
    work.mkdir()
    _seed_caches(home)
    env = {
        **_no_inherited_stores(),
        "HOME": str(home),
        # The machine's home and the session's home are the same directory.
        "CHEESE_HOME": str(home),
        "CHEESE_WORK": str(work),
        "CHEESE_STORE": str(tmp_path / "store"),
        "CHEESE_TOPIC": "t",
        "CHEESE_PROJECT": "p",
        "CHEESE_TOKEN": "scoped-token",
        "CHEESE_TOKEN_EXPIRES": str(int(time.time()) + 3600),
    }

    result = _run(tmp_path, env, prepare=_harness(tmp_path, "true\n"), command="$AGENT")
    assert result.returncode == 0, result.stderr

    for rel in (*_DEAD_CACHES, _LIVE_INTERPRETER):
        assert _settled(home, rel, gone=False), rel


def test_nothing_is_swept_when_the_stores_were_not_redirected(tmp_path):
    """No store means every tool is still using the directories below — they are
    live caches, not leftovers, and sweeping them would delete work in use."""
    _machine_home, home, env = _room(tmp_path, "proj", "room", store=None)
    _seed_caches(home)

    result = _run(tmp_path, env, prepare=_harness(tmp_path, "true\n"), command="$AGENT")
    assert result.returncode == 0, result.stderr

    for rel in (*_DEAD_CACHES, _LIVE_INTERPRETER):
        assert _settled(home, rel, gone=False), rel


@pytest.mark.parametrize("own_room", [True, False], ids=["a-room", "not-a-room"])
def test_a_session_is_kept_to_its_room_only_where_the_platform_says_rooms_are(
    tmp_path, own_room
):
    """The platform names where the machine's rooms are (`MachinePlace.homes`)
    and the session is kept to its own room among them. A session whose home is
    not one of them — a probe, a fixture with its home beside the machine
    owner's files — is not narrowed to one: what lies beside its home is the
    machine's, not another room's, and hiding it would hide what the session
    runs (its Claude Code build)."""
    machine_home, room_home, env = _room(tmp_path, "proj", "room")
    if not own_room:
        room_home = tmp_path / "beside-the-owner"
        (room_home / ".cheese").mkdir(parents=True)
        env["CHEESE_HOME"] = str(room_home)
    env["CHEESE_HOMES"] = "$HOME/.cheese/home"
    seen = tmp_path / "homes.out"
    result = _run(
        tmp_path,
        env,
        prepare=_harness(
            tmp_path, f'printf "%s" "${{CHEESE_HOMES_ROOT-}}" > "{seen}"\n'
        ),
        command="$AGENT",
    )

    assert result.returncode == 0, result.stderr
    expected = str((machine_home / ".cheese/home").resolve()) if own_room else ""
    assert seen.read_text() == expected
