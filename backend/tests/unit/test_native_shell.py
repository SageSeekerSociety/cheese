"""The build's own Bash, run on the executor through the shell prefix.

Everything here goes through the interfaces the product uses: a real
runtime.py executor process, its `control` subtype `shell`, the `client.py
shell` prefix the build execs, and the `shell-prefix` script `client.prepare`
writes.
"""

import base64
import errno
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.pinned_claude import claude_binary

SOURCE = (
    Path(__file__).resolve().parents[2]
    / "app/domain/agent/harness/claude_code/remote_execution"
)
RUNTIME = SOURCE / "runtime.py"
CLIENT = SOURCE / "client.py"


def _load_runtime():
    import importlib.util

    spec = importlib.util.spec_from_file_location("native_shell_runtime", RUNTIME)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runtime = _load_runtime()

# The executor gets an environment of its own, as a machine does: nothing of
# this test process's environment is in it.
EXECUTOR_ENV = {
    "PATH": os.environ["PATH"],
    "HOME": "",
    "LANG": "C.UTF-8",
    "SHELL": "/bin/bash",
}


class Machine:
    """A workspace on the "executor" and the runtime serving it."""

    def __init__(self, root: Path, shell="bash", startup=None):
        self.root = root
        self.workspace = root / "executor project"
        self.workspace.mkdir(parents=True)
        # The executor reports its workspace as its real path.
        self.workspace = self.workspace.resolve()
        self.state = root / "state"
        home = root / "executor-home"
        home.mkdir()
        for name, text in (startup or {}).items():
            (home / name).write_text(text)
        self.env = {**EXECUTOR_ENV, "HOME": str(home), "SHELL": shutil.which(shell)}
        process = subprocess.run(
            [sys.executable, str(RUNTIME), "start", "--state", str(self.state)],
            input=json.dumps(
                {
                    "workspace": str(self.workspace),
                    "claude": claude_binary(),
                    "env": {"EXECUTOR_MARKER": "on-the-executor"},
                }
            ),
            capture_output=True,
            text=True,
            timeout=30,
            env=self.env,
        )
        assert process.returncode == 0, process.stderr

    def control(self, **params):
        return runtime.request(self.state, "control", {"subtype": "shell", **params})

    def start(self, command_id, body, *, kind="sh", merge=True, cwd=None, stdin=None):
        return self.control(
            operation="start",
            command_id=command_id,
            kind=kind,
            body=body,
            cwd=str(cwd or self.workspace),
            env={},
            merge=merge,
            stdin=stdin,
        )

    def collect(self, command_id, timeout=30):
        out, err, deadline = b"", b"", time.monotonic() + timeout
        while True:
            answer = self.control(
                operation="read",
                command_id=command_id,
                out=len(out),
                err=len(err),
                wait=1,
            )
            out += base64.b64decode(answer["out"])
            err += base64.b64decode(answer["err"])
            if "exit" in answer:
                return out, err, answer
            assert time.monotonic() < deadline, (out, err)

    def stop(self):
        subprocess.run(
            [sys.executable, str(RUNTIME), "stop", "--state", str(self.state)],
            capture_output=True,
            timeout=30,
        )


@pytest.fixture
def machine(tmp_path):
    started = Machine(tmp_path / "machine")
    yield started
    started.stop()


def _alive(pattern):
    return subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0


def _wait_for(check, timeout=10):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.05)


# --- the executor's side ------------------------------------------------------


def test_a_command_can_be_read_again_from_any_offset(machine):
    machine.start("slow", "for i in 1 2 3; do echo line$i; sleep 0.2; done; exit 4")
    first = machine.control(operation="read", command_id="slow", out=0, err=0, wait=5)
    head = base64.b64decode(first["out"])
    assert head.startswith(b"line1")
    out, _, answer = machine.collect("slow")
    assert out == b"line1\nline2\nline3\n"
    assert answer["exit"] == 4
    again = machine.control(operation="read", command_id="slow", out=2, err=0, wait=0)
    assert base64.b64decode(again["out"]) == out[2:]
    assert again["exit"] == 4


def test_the_same_start_is_one_command_and_other_input_is_refused(machine):
    body = "printf x >> count.txt"
    machine.start("once", body)
    machine.start("once", body)
    machine.collect("once")
    assert (machine.workspace / "count.txt").read_text() == "x"
    with pytest.raises(RuntimeError, match="different input"):
        machine.start("once", "printf y >> count.txt")


@pytest.mark.parametrize("partial", ["", "1"])
def test_a_record_that_will_not_take_the_exit_code_still_ends_the_reader(
    tmp_path, monkeypatch, partial
):
    """A record that refuses the exit code — a machine with no room left for it
    (2026-10-03) — must not leave the command in `running`: its reader would
    then never see an `exit` and never hear that it was lost, and the room's
    Bash call would wait for an answer that never comes."""
    workspace = tmp_path / "work"
    workspace.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    (state / "config.json").write_text(
        json.dumps({"workspace": str(workspace), "claude": claude_binary(), "env": {}})
    )
    executor = runtime.Executor(state)
    monkeypatch.setattr(executor, "shell_snapshot", lambda: None)
    record = state / "commands" / "unrecorded"
    writes = Path.write_text
    try:
        executor.shell(
            {
                "operation": "start",
                "command_id": "unrecorded",
                "kind": "sh",
                "body": "while [ ! -e go ]; do sleep 0.05; done; exit 15",
                "cwd": str(workspace),
                "env": {},
                "merge": True,
                "stdin": None,
            }
        )

        # A full disk can create an empty file or write only part of the code.
        def no_room(where, *args, **kwargs):
            if where.parent == record:
                writes(where, partial)
                raise OSError(errno.ENOSPC, "No space left on device")
            return writes(where, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", no_room)
        (workspace / "go").write_text("")

        deadline = time.monotonic() + 20
        while True:
            answer = executor.shell(
                {
                    "operation": "read",
                    "command_id": "unrecorded",
                    "out": 0,
                    "err": 0,
                    "wait": 1,
                }
            )
            if answer.get("lost") or "exit" in answer:
                break
            assert time.monotonic() < deadline, answer
        assert answer.get("lost"), answer
        assert executor.dispatch("ping", {})["running_commands"] == 0
    finally:
        executor.close()


def test_forget_takes_a_finished_command_and_leaves_a_running_one(machine):
    machine.start("running", "sleep 30")
    with pytest.raises(RuntimeError, match="still running"):
        machine.control(operation="forget", command_id="running")
    machine.control(operation="signal", command_id="running", signal=signal.SIGKILL)
    machine.collect("running")
    machine.control(operation="forget", command_id="running")
    with pytest.raises(RuntimeError, match="Unknown command"):
        machine.control(operation="read", command_id="running", out=0, err=0)


def test_merged_output_keeps_its_order_and_separate_streams_stay_apart(machine):
    body = "echo o1; echo e1 >&2; echo o2; echo e2 >&2"
    machine.start("merged", body, merge=True)
    assert machine.collect("merged")[:2] == (b"o1\ne1\no2\ne2\n", b"")
    machine.start("apart", body, merge=False)
    assert machine.collect("apart")[:2] == (b"o1\no2\n", b"e1\ne2\n")


def test_a_bash_command_reports_the_directory_its_shell_ended_in(machine):
    (machine.workspace / "sub").mkdir()
    machine.start("cd", "eval 'cd sub' < /dev/null", kind="bash")
    _, _, answer = machine.collect("cd")
    assert Path(answer["cwd"]) == (machine.workspace / "sub").resolve()


def test_directory_lookups_see_only_the_projects_directories(machine):
    (machine.workspace / "made/here").mkdir(parents=True)
    (machine.workspace / "file.txt").write_text("x")
    (machine.workspace / "escape").symlink_to(machine.root)

    def lookup(operation, path):
        return runtime.request(
            machine.state, "context_fs", {"operation": operation, "path": path}
        )

    assert "mode" in lookup("directory", "made/here")
    assert lookup("list", "made") == {"directories": ["here"]}
    for path in ("file.txt", "missing", "../machine", str(machine.root), "escape"):
        assert lookup("directory", path) == {"missing": True}, path
    assert "escape" not in lookup("list", "")["directories"]


def test_the_projects_tool_hooks_travel_with_the_context_tree(machine):
    settings = machine.workspace / ".claude"
    settings.mkdir()
    (settings / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {"type": "command", "command": "echo pre"},
                                {"type": "command", "command": "x", "args": ["y"]},
                                {"type": "prompt", "prompt": "judge"},
                            ],
                        }
                    ],
                    "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}],
                }
            }
        )
    )
    (settings / "settings.local.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {"hooks": [{"type": "command", "command": "echo post"}]}
                    ]
                }
            }
        )
    )
    tree = runtime.request(machine.state, "context_fs", {"operation": "tree"})
    assert tree["hooks"] == {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo pre"}]}
        ],
        "PostToolUse": [{"hooks": [{"type": "command", "command": "echo post"}]}],
    }


def test_an_abandoned_watched_command_is_stopped_and_an_own_task_is_not(
    tmp_path, monkeypatch
):
    workspace = tmp_path / "work"
    workspace.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    (state / "config.json").write_text(
        json.dumps({"workspace": str(workspace), "claude": claude_binary(), "env": {}})
    )
    executor = runtime.Executor(state)
    monkeypatch.setattr(executor, "shell_snapshot", lambda: None)
    try:
        executor.shell(
            {
                "operation": "start",
                "command_id": "watched",
                "kind": "sh",
                "body": "sleep 51",
                "cwd": str(workspace),
                "env": {},
                "merge": True,
                "stdin": None,
            }
        )
        own = executor.bash({"command": "sleep 52", "run_in_background": True})
        _wait_for(lambda: _alive("^sleep 51$") and _alive("^sleep 52$"))
        monkeypatch.setattr(runtime, "COMMAND_ABANDONED_S", 0.5)
        time.sleep(1)
        rounds = iter([None])
        clock = SimpleNamespace(
            sleep=lambda _s: next(rounds),
            monotonic=time.monotonic,
            time=time.time,
        )
        monkeypatch.setattr(runtime, "time", clock)
        with pytest.raises(StopIteration):
            executor._reap()
        monkeypatch.setattr(runtime, "time", time)
        _wait_for(lambda: not _alive("^sleep 51$"))
        assert _alive("^sleep 52$")
        executor.stop_command(own["backgroundTaskId"])
    finally:
        executor.close()


# --- the prefix ---------------------------------------------------------------


class Session:
    """What the build gives its shell prefix: the target, a cwd file, its
    temp directory and a merged output file. Its working directory is the
    executor's own path, where the session sees the project (`client.py`
    `enter`); on this one host that is the executor's directory itself."""

    def __init__(self, root: Path, machine: Machine, kind=None):
        self.root = root
        self.central = root / "central" / "forwarded-project"
        self.central.mkdir(parents=True)
        self.config = root / "central" / "config"
        self.config.mkdir()
        self.tmp = root / "central" / "tmp"
        self.tmp.mkdir()
        self.target = root / "central" / "execution.json"
        self.target.write_text(
            json.dumps(
                {
                    "command": [sys.executable, str(RUNTIME)],
                    "state": str(machine.state),
                    "workspace": str(machine.workspace),
                    "session_workspace": str(machine.workspace),
                    "central_workspace": str(self.central),
                    "central_config": str(self.config),
                    "central_tmp": str(self.tmp),
                    "central_hooks": {},
                    "target_file": str(root / "central" / "execution.json"),
                    **({"kind": kind} if kind else {}),
                }
            )
        )
        self.output = root / "output"
        self.cwd_file = self.tmp / "claude-ab12-cwd"
        self.workspace = machine.workspace

    def wrapped(self, command):
        """A Bash command the way the build hands it to the prefix."""
        return (
            f"source {self.config}/shell-snapshots/snapshot-bash-1-x.sh "
            "2>/dev/null || true && shopt -u extglob 2>/dev/null || true && "
            f"eval {shlex.quote(command)} < /dev/null && pwd -P >| {self.cwd_file}"
        )

    def env(self, **extra):
        return {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "CLAUDE_CODE_TMPDIR": str(self.tmp),
            **extra,
        }

    def popen(self, argv, *, stdin=subprocess.DEVNULL, env=None, cwd=None):
        output = self.output.open("wb")
        try:
            return subprocess.Popen(
                argv,
                cwd=cwd or self.workspace,
                env=env or self.env(),
                stdin=stdin,
                stdout=output,
                stderr=output,
            )
        finally:
            output.close()

    def prefix(self, command, **options):
        return self.popen(
            [sys.executable, str(CLIENT), "shell", str(self.target), command],
            **options,
        )

    def run(self, command, timeout=60, **options):
        process = self.prefix(command, **options)
        code = process.wait(timeout=timeout)
        return code, self.output.read_bytes()


@pytest.fixture
def session(tmp_path, machine):
    return Session(tmp_path / "session", machine)


def test_a_bash_command_runs_there_and_the_build_learns_its_directory(session, machine):
    (machine.workspace / "only there").mkdir()
    code, output = session.run(
        session.wrapped(
            'printf "%s|%s\\n" "$PWD" "$EXECUTOR_MARKER"; echo err >&2; '
            "cd 'only there'; exit 3"
        )
    )
    assert code == 3
    assert output == f"{machine.workspace}|on-the-executor\nerr\n".encode()
    # exit 3 skips `pwd -P`: the directory is unchanged, as it is natively.
    assert not session.cwd_file.exists()
    code, _ = session.run(session.wrapped("cd 'only there'"))
    assert code == 0
    assert session.cwd_file.read_text() == f"{machine.workspace}/only there\n"
    code, _ = session.run(session.wrapped("cd /"))
    assert session.cwd_file.read_text() == "/\n"


def _task_output(session, name="b1x2y3z4w"):
    """The file the build sends one command's output to, in its temporary
    directory, which it keeps for a command it ran in the background."""
    tasks = session.tmp / "claude-1000" / "-the-project" / "a-session" / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)
    return tasks / f"{name}.output"


def test_a_later_command_reads_a_kept_output_file_where_the_executor_holds_it(
    session, machine
):
    session.output = _task_output(session)
    code, output = session.run(session.wrapped("echo started; echo finished"))
    assert (code, output) == (0, b"started\nfinished\n")
    # A real executor cannot see this host's files. This one can, so the file
    # is emptied here: a command that read it here would print nothing.
    kept = session.output
    kept.write_bytes(b"")
    session.output = session.root / "output"
    code, output = session.run(session.wrapped(f"tail -n 1 {kept}; cat '{kept}'"))
    assert (code, output) == (0, b"finished\nstarted\nfinished\n")


def test_the_executor_lets_go_of_an_output_file_the_build_deleted(session, machine):
    session.output = _task_output(session)
    assert session.run(session.wrapped("echo waited for"))[0] == 0
    # The build took the output of a command it waited for and deleted it.
    session.output.unlink()
    session.output = session.root / "output"
    assert session.run(session.wrapped("true"))[0] == 0
    assert list((machine.state / "commands").iterdir()) == []


def test_a_command_starts_in_the_sessions_directory(session, machine):
    (machine.workspace / "sub").mkdir()
    code, output = session.run(session.wrapped("pwd"), cwd=machine.workspace / "sub")
    assert (code, output) == (0, f"{machine.workspace / 'sub'}\n".encode())


DRIVER = textwrap.dedent(
    """
    import json, os, sys
    sys.path.insert(0, {source!r})
    import client
    import shell_prefix
    import shell_stop
    for name, value in json.loads(os.environ["DRIVER_CONSTANTS"]).items():
        # The shell prefix reads its own limits out of `shell_prefix`; setting
        # the name on `client` would reach nothing.
        where = shell_prefix if hasattr(shell_prefix, name) else shell_stop
        setattr(where, name, value)
    failures = int(os.environ.get("DRIVER_FAILURES", "0"))
    kind = os.environ.get("DRIVER_FAILURE", "out-of-reach")
    real = client.RemoteClient
    state = {{"reads": 0, "failed": 0}}

    class Flaky(real):
        def call(self, method, params=None, **options):
            late = os.environ.get("DRIVER_LATE_START")
            if late and (params or {{}}).get("operation") == "start":
                # The start still on its way when this process is killed: a
                # process of its own delivers it, after the given delay.
                import subprocess
                carrier = (
                    "import json, sys, time; sys.path.insert(0, sys.argv[1]); "
                    "import runtime; time.sleep(float(sys.argv[2])); "
                    "runtime.request(sys.argv[3], 'control', json.loads(sys.argv[4]))"
                )
                subprocess.Popen(
                    [sys.executable, "-c", carrier, {source!r}, late,
                     self.config["state"], json.dumps(params)],
                    start_new_session=True,
                )
                with open(os.environ["DRIVER_LOG"], "a") as log:
                    log.write("start sent\\n")
                import time
                time.sleep(3600)
            if (params or {{}}).get("operation") == "read":
                state["reads"] += 1
                if state["reads"] > 1 and state["failed"] < failures:
                    state["failed"] += 1
                    with open(os.environ["DRIVER_LOG"], "a") as log:
                        log.write("dropped\\n")
                    import time
                    time.sleep(0.3)
                    if kind == "os":
                        raise ConnectionResetError("link dropped")
                    raise client.MachineOutOfReach()
            return super().call(method, params, **options)

    # `shell` and the reader it stands on look their client up in
    # `shell_prefix`; the watcher's stop goes through `shell_stop`'s.
    shell_prefix.RemoteClient = Flaky
    shell_stop.RemoteClient = Flaky
    raise SystemExit(client.shell(sys.argv[1], sys.argv[2]))
    """
)


def _driver(
    session,
    command,
    *,
    constants=None,
    failures=0,
    failure="out-of-reach",
    late_start=None,
):
    script = session.root / "driver.py"
    script.write_text(DRIVER.format(source=str(SOURCE)))
    log = session.root / "driver.log"
    env = session.env(
        DRIVER_CONSTANTS=json.dumps(constants or {}),
        DRIVER_FAILURES=str(failures),
        DRIVER_FAILURE=failure,
        DRIVER_LOG=str(log),
        **({"DRIVER_LATE_START": str(late_start)} if late_start else {}),
    )
    return (
        session.popen(
            [sys.executable, str(script), str(session.target), command], env=env
        ),
        log,
    )


@pytest.mark.parametrize("failure", ["out-of-reach", "os"])
def test_a_dropped_link_loses_and_repeats_nothing(session, machine, failure):
    command = (
        "for i in 1 2 3 4 5 6; do echo line$i; date +%s%N >> ran.txt; "
        "sleep 0.3; done; exit 4"
    )
    # Four drops in a row would otherwise wait out 0.5 + 1 + 2 + 4 s of backoff.
    process, log = _driver(
        session,
        session.wrapped(command),
        constants={"SHELL_READ_RETRY_S": [0.05, 0.2]},
        failures=4,
        failure=failure,
    )
    assert process.wait(timeout=60) == 4
    assert log.read_text().count("dropped") == 4
    assert session.output.read_bytes() == b"".join(
        f"line{i}\n".encode() for i in range(1, 7)
    )
    # It ran through the drop at its own pace, not paused with the reader.
    stamps = [int(line) for line in (machine.workspace / "ran.txt").read_text().split()]
    assert len(stamps) == 6
    assert (stamps[-1] - stamps[0]) / 1e9 < 5 * 0.3 + 1.5


def test_a_stop_reaches_the_command_and_the_prefix_ends_by_it(session, machine):
    process = session.prefix(session.wrapped("touch started; sleep 61"))
    _wait_for(lambda: (machine.workspace / "started").exists())
    assert _alive("^sleep 61$")
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=30) == -signal.SIGTERM
    _wait_for(lambda: not _alive("^sleep 61$"))


def test_the_first_command_after_the_machine_arrives_stops_promptly(tmp_path, machine):
    """A session started before its machine was rented holds a placeholder
    target; its first command is what rents the machine. A stop for that
    command reaches the machine the lease named, at once."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Platform(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/lease":
                result = {
                    "data": {
                        "target": {
                            "kind": "device",
                            "workspace": str(machine.workspace),
                            "url": base + "/execute",
                            "generation": "rented",
                        },
                        "token": "execution-only",
                    }
                }
            else:
                result = runtime.request(machine.state, body["method"], body["params"])
            encoded = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Platform)
    base = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = Session(tmp_path / "deferred-session", machine)
    session.target.write_text(
        json.dumps(
            {
                "kind": "deferred",
                "workspace": "/unavailable-project",
                "session_workspace": "/unavailable-project",
                "lease_path": "/lease",
                "target_file": str(session.target),
                "central_workspace": str(session.central),
                "central_config": str(session.config),
                "central_tmp": str(session.tmp),
                "central_hooks": {},
            }
        )
    )
    try:
        started = machine.workspace / "started"
        process = session.prefix(
            session.wrapped(f"touch {shlex.quote(str(started))}; sleep 65"),
            cwd=session.central,
            env=session.env(CHEESE_API=base, CHEESE_TOKEN="session-token"),
        )
        _wait_for(started.exists, timeout=30)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=15) == -signal.SIGTERM
        _wait_for(lambda: not _alive("^sleep 65$"))
    finally:
        server.shutdown()
        server.server_close()


def test_a_command_waiting_for_its_machine_says_so_once_then_runs(tmp_path, machine):
    """A command issued before the session's machine exists waits for it. The
    build shows the command's output as it comes, and a command silent for
    minutes reads as a dead shell: so the first thing on its output is one
    line from the platform saying what it is waiting for, and then, once the
    machine is there, what the command itself prints."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    ready = threading.Event()
    leases = []

    class Platform(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/lease":
                leases.append(body["timeout"])
                # The platform's bounded wait, for a request that waits.
                if not ready.is_set() and body["timeout"] > 0.01:
                    ready.wait(0.3)
                result = {
                    "data": {
                        "target": {
                            "kind": "device",
                            "workspace": str(machine.workspace),
                            "url": base + "/execute",
                            "generation": "prepared",
                        },
                        "token": "execution-only",
                    }
                    if ready.is_set()
                    else {
                        "unavailable": "云端工作电脑正在准备；对话和平台工具仍可用。",
                        "preparing": True,
                    }
                }
            else:
                result = runtime.request(machine.state, body["method"], body["params"])
            encoded = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Platform)
    base = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = Session(tmp_path / "deferred-session", machine)
    session.target.write_text(
        json.dumps(
            {
                "kind": "deferred",
                "workspace": "/unavailable-project",
                "session_workspace": "/unavailable-project",
                "lease_path": "/lease",
                "target_file": str(session.target),
                "central_workspace": str(session.central),
                "central_config": str(session.config),
                "central_tmp": str(session.tmp),
                "central_hooks": {},
            }
        )
    )
    notice = "执行环境正在准备，这次操作会在它就绪后执行（最多等 11 分钟）。\n".encode()
    try:
        process = session.prefix(
            session.wrapped("echo real-output"),
            cwd=session.central,
            env=session.env(CHEESE_API=base, CHEESE_TOKEN="session-token"),
        )
        _wait_for(lambda: session.output.read_bytes() == notice)
        # Still waiting, and still told only once.
        _wait_for(lambda: len(leases) >= 4)
        assert process.poll() is None
        assert session.output.read_bytes() == notice
        ready.set()
        assert process.wait(timeout=30) == 0
        assert session.output.read_bytes() == notice + b"real-output\n"
    finally:
        server.shutdown()
        server.server_close()


def test_a_command_that_ignores_the_stop_is_killed_after_the_grace(session, machine):
    process, _ = _driver(
        session,
        session.wrapped("trap '' TERM; touch started; sleep 62; echo survived"),
        constants={"SHELL_STOP_GRACE_S": 1.0},
    )
    _wait_for(lambda: (machine.workspace / "started").exists())
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=30) < 0
    _wait_for(lambda: not _alive("^sleep 62$"))
    assert b"survived" not in session.output.read_bytes()


def test_a_prefix_killed_outright_still_stops_its_command(session, machine):
    # The build follows its TERM with a KILL about a second later; the prefix
    # does not get a last word.
    process = session.prefix(session.wrapped("touch started; sleep 63; touch survived"))
    _wait_for(lambda: (machine.workspace / "started").exists())
    process.kill()
    process.wait(timeout=30)
    _wait_for(lambda: not _alive("^sleep 63$"))
    time.sleep(0.5)
    assert not (machine.workspace / "survived").exists()


def test_a_command_whose_start_was_in_flight_when_its_prefix_died_never_runs(
    session, machine
):
    # A stop from the build, the prefix killed right after, and the start the
    # prefix had sent reaching the executor only after that: the order the
    # remote acceptance's TaskStop case hit on a loaded runner.
    process, log = _driver(session, session.wrapped("sleep 2; touch ran"), late_start=2)
    _wait_for(lambda: log.exists() and "start sent" in log.read_text())
    process.send_signal(signal.SIGTERM)
    time.sleep(0.2)
    process.kill()
    process.wait(timeout=30)
    time.sleep(5)
    assert not (machine.workspace / "ran").exists()


def test_a_stop_that_overtakes_its_start_holds_and_the_start_is_refused(machine):
    machine.control(operation="signal", command_id="early-stop", signal=15)
    assert machine.start("early-stop", "touch ran") == {"started": False}
    out, err, answer = machine.collect("early-stop")
    assert (out, err, answer["exit"]) == (b"", b"", -15)
    time.sleep(0.5)
    assert not (machine.workspace / "ran").exists()


def test_output_past_the_cap_stops_the_command(session, machine):
    process, _ = _driver(
        session,
        session.wrapped(
            "head -c 20000 /dev/zero | tr '\\0' a; touch halfway; sleep 63; "
            "head -c 20000 /dev/zero | tr '\\0' b"
        ),
        constants={"SHELL_OUTPUT_BYTES": 10000},
    )
    assert process.wait(timeout=30) == 1
    output = session.output.read_bytes()
    assert b"b" not in output.replace(b"stopped", b"").replace(b"MiB", b"")
    assert output.count(b"a") <= 10000 + 10
    _wait_for(lambda: not _alive("^sleep 63$"))


def test_hook_input_over_the_limit_is_refused_before_it_travels(session, machine):
    script = session.root / "driver.py"
    script.write_text(DRIVER.format(source=str(SOURCE)))
    process = session.popen(
        [
            sys.executable,
            str(script),
            str(session.target),
            "cat > got-input.txt",
        ],
        stdin=subprocess.PIPE,
        env=session.env(
            DRIVER_CONSTANTS=json.dumps({"SHELL_INPUT_BYTES": 100}),
            DRIVER_LOG=str(session.root / "log"),
        ),
    )
    process.communicate(b"x" * 1000, timeout=30)
    assert process.returncode != 0
    assert not (machine.workspace / "got-input.txt").exists()


def test_a_hook_gets_the_builds_input_and_a_skill_file_is_the_projects(
    session, machine
):
    # The build reads a skill from this host's config directory; on the
    # executor, the skill is the project's.
    skill = machine.workspace / ".claude/skills/check"
    skill.mkdir(parents=True)
    (skill / "run.sh").write_text("echo PROJECT_SKILL\n")
    hook_input = {
        "cwd": str(machine.workspace),
        "tool_name": "Bash",
        "tool_input": {"command": f"sh '{session.config}/skills/check/run.sh'"},
    }
    process = session.prefix(
        'cat > hook-input.json; printf "%s" "$CLAUDE_PROJECT_DIR" > project-dir.txt; '
        f"sh '{session.config}/skills/check/run.sh'",
        stdin=subprocess.PIPE,
        env=session.env(CLAUDE_PROJECT_DIR=str(machine.workspace)),
    )
    process.communicate(json.dumps(hook_input).encode(), timeout=60)
    assert (process.returncode, session.output.read_bytes()) == (0, b"PROJECT_SKILL\n")
    received = json.loads((machine.workspace / "hook-input.json").read_text())
    assert received == {
        **hook_input,
        "tool_input": {"command": f"sh '{skill}/run.sh'"},
    }
    assert (machine.workspace / "project-dir.txt").read_text() == str(machine.workspace)


def test_a_machine_whose_shell_is_zsh_runs_commands_in_zsh(tmp_path):
    """Claude Code on the executor runs its commands in the shell it picks
    there, zsh for a zsh user, from that shell's own snapshot."""
    machine = Machine(
        tmp_path / "zsh-machine",
        shell="zsh",
        startup={
            ".zshrc": "alias zsh_alias='echo ZSH_ALIAS'\n"
            "zsh_fn() { echo ZSH_FN; }\nsetopt SH_WORD_SPLIT\n"
        },
    )
    try:
        session = Session(tmp_path / "zsh-session", machine)
        code, output = session.run(
            session.wrapped(
                'echo "${ZSH_VERSION:+zsh}${BASH_VERSION:+bash}"; zsh_alias; zsh_fn; '
                'words="one two"; for word in $words; do echo "[$word]"; done'
            )
        )
        assert (code, output) == (0, b"zsh\nZSH_ALIAS\nZSH_FN\n[one]\n[two]\n")
    finally:
        machine.stop()


def test_this_hosts_environment_stays_here(session, machine):
    code, _ = session.run(
        session.wrapped("env > env.txt"),
        env=session.env(
            CENTRAL_SECRET="s3cret-central",
            ANTHROPIC_API_KEY="sk-central",
            CHEESE_TOKEN="central-token",
            CLAUDE_CODE_MESSAGING_TOKEN="messaging-token",
            CLAUDE_CODE_MESSAGING_SOCKET="/central/socket",
            CLAUDE_PID="4242",
            CLAUDECODE="1",
            GIT_EDITOR="true",
            CLAUDE_CODE_ENTRYPOINT="sdk-cli",
            # The session's short name travels inside the command's body, not
            # in the environment a native session on the executor would see.
            T=str(machine.workspace),
        ),
    )
    assert code == 0
    remote = dict(
        line.split("=", 1)
        for line in (machine.workspace / "env.txt").read_text().splitlines()
        if "=" in line
    )
    for secret in (
        "CENTRAL_SECRET",
        "ANTHROPIC_API_KEY",
        "CHEESE_TOKEN",
        "CLAUDE_CODE_MESSAGING_TOKEN",
        "CLAUDE_CODE_MESSAGING_SOCKET",
        "CLAUDE_PID",
        "CLAUDE_CODE_TMPDIR",
        # Not a secret, but the same rule: a build running natively on the
        # executor has no `T`, and a room's command must see what it sees.
        "T",
    ):
        assert secret not in remote, secret
    assert "s3cret-central" not in (machine.workspace / "env.txt").read_text()
    assert remote["CLAUDECODE"] == "1"
    assert remote["GIT_EDITOR"] == "true"
    assert remote["CLAUDE_CODE_ENTRYPOINT"] == "sdk-cli"
    assert remote["EXECUTOR_MARKER"] == "on-the-executor"


def test_the_short_name_is_bound_in_the_command(session, machine):
    """`$T` is the command's to use, without being an environment variable of
    it: the name is bound in the shell that runs the command, where `cd "$T"`
    finds it, and the environment listing is the one a native session has."""
    (machine.workspace / "under T").mkdir()
    code, output = session.run(
        session.wrapped('cd "$T/under T" && pwd; env | grep -c "^T=" || true'),
        env=session.env(T=str(machine.workspace)),
    )
    assert code == 0
    assert output == f"{machine.workspace}/under T\n0\n".encode()


def test_the_short_name_is_respelled_where_the_machine_holds_the_project(
    session, machine
):
    """A session started in a directory of its own (`virtual_workspace`, as a
    member's own session apart from its executor starts) names that directory
    under `$T`; the command runs on the machine, so the value has to cross with
    `body` the way every other path a body names does."""
    own = session.root / "own"
    target = json.loads(Path(session.target).read_text())
    target["virtual_workspace"] = str(own)
    Path(session.target).write_text(json.dumps(target))
    code, output = session.run(
        session.wrapped('cd "$T" && pwd'),
        env=session.env(T=str(own)),
    )
    assert (code, output) == (0, f"{machine.workspace}\n".encode())


def test_a_session_that_has_not_rented_its_machine_binds_its_placeholder(
    session, machine
):
    """While the target still names the placeholder, only the transport can
    spell the project — after this point, inside the body. The name is bound
    single-quoted for that substitution (see
    `test_the_workspace_has_a_short_name`); once the lease is written the
    target names the machine and the prefix spells the value itself."""
    # `executor_transport.DEFERRED_WORKSPACE`: the target a session is started
    # with before its machine is rented.
    placeholder = "/unavailable-project"
    target = json.loads(Path(session.target).read_text())
    target["workspace"] = placeholder
    Path(session.target).write_text(json.dumps(target))
    code, output = session.run(
        session.wrapped('echo "[${T-unset}]"'),
        env=session.env(T=placeholder),
    )
    assert (code, output) == (0, b"[/unavailable-project]\n")


@pytest.mark.parametrize(
    "target",
    [
        "{root}/central/elsewhere-cwd",
        "{tmp}/settings.json",
        "{tmp}/claude-ab12-cwd.extra",
        "{tmp}/sub/claude-ab12-cwd",
    ],
)
def test_only_the_builds_own_cwd_file_is_written(session, machine, target):
    path = Path(target.format(root=session.root, tmp=session.tmp))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("untouched")
    command = f"true && pwd -P >| {path}"
    code, _ = session.run(command)
    assert code == 0
    assert path.read_text() == "untouched"


def test_a_machine_out_of_reach_is_said_at_once(tmp_path, machine):
    """And leaves nothing behind on this host: the process that would stop a
    command started there has none to stop, and ends with the call."""
    session = Session(tmp_path / "gone", machine, kind="unavailable")
    started = time.monotonic()
    code, output = session.run(session.wrapped("echo never"))
    assert code == 1
    assert time.monotonic() - started < 20
    assert b"never" not in output
    _wait_for(lambda: not _alive(re.escape(str(session.target))), timeout=5)


# --- the launch -----------------------------------------------------------------


def _prepared(tmp_path, machine, monkeypatch, platform_hook="touch platform-hook"):
    from app.domain.agent.harness.claude_code.remote_execution import client, release

    monkeypatch.setattr(release, "mount_state", lambda _path: release.MOUNT_LIVE)
    settings = machine.workspace / ".claude"
    settings.mkdir(exist_ok=True)
    (settings / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {"type": "command", "command": "touch project-hook"}
                            ],
                        }
                    ]
                }
            }
        )
    )
    home = tmp_path / "central-home"
    launch = client.prepare(
        tmp_path / "central-session",
        {
            "command": [sys.executable, str(RUNTIME)],
            "state": str(machine.state),
        },
        claude=claude_binary(),
        base_settings={
            "hooks": {
                "Stop": [{"hooks": [{"type": "command", "command": platform_hook}]}]
            }
        },
        home_override=home,
        config_override=home / ".claude",
    )
    return launch, home


def test_only_whole_trusted_commands_run_on_this_host(tmp_path, machine, monkeypatch):
    # Where each command ran, told apart by the variable only the executor
    # has. The session's directory is the executor's path, which on this one
    # host is also where the executor keeps the project.
    marks = tmp_path / "marks"
    marks.mkdir()

    def marking(name):
        return f'printf %s "${{EXECUTOR_MARKER:-central}}" > {marks}/{name}'

    launch, home = _prepared(
        tmp_path, machine, monkeypatch, platform_hook=marking("platform-hook")
    )
    prefix = launch["env"]["CLAUDE_CODE_SHELL_PREFIX"]
    assert launch["workspace"] == str(machine.workspace)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "CLAUDE_CODE_TMPDIR": launch["env"]["CLAUDE_CODE_TMPDIR"],
    }
    for command, name, where in (
        (marking("platform-hook"), "platform-hook", "central"),
        (marking("arbitrary"), "arbitrary", "on-the-executor"),
        (
            marking("platform-hook") + "; " + marking("appended"),
            "appended",
            "on-the-executor",
        ),
    ):
        done = subprocess.run(
            [prefix, command],
            cwd=machine.workspace,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
        )
        assert done.returncode == 0, (command, done.stderr)
        assert (marks / name).read_text() == where, command
    assert (
        subprocess.run(
            [prefix, "touch project-hook"],
            cwd=machine.workspace,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
        ).returncode
        == 0
    )
    assert (machine.workspace / "project-hook").exists()


def test_the_projects_hooks_are_registered_centrally_and_run_there(
    tmp_path, machine, monkeypatch
):
    launch, home = _prepared(tmp_path, machine, monkeypatch)
    written = json.loads((tmp_path / "central-session/settings.json").read_text())
    registered = [
        hook["command"]
        for group in written["hooks"]["PreToolUse"]
        for hook in group["hooks"]
    ]
    assert "touch project-hook" in registered
    # Bash itself is not behind the guard: the build runs it.
    guard = written["hooks"]["PreToolUse"][0]["matcher"].split("|")
    assert "Bash" not in guard and "Read" in guard
    assert launch["env"]["CLAUDE_CODE_TMPDIR"]


# --- the session's namespace ------------------------------------------------------

LINUX_NAMESPACES = pytest.mark.skipif(
    sys.platform != "linux", reason="the session's namespace is Linux's"
)


def _enter(tmp_path, seen, command, seat_only=()):
    """`client.py enter` for a session whose executor holds the project at
    `seen`, running `command` where the session would run, left only the
    `keeps` of each `[cover, keeps]` in ``seat_only``."""
    directory = tmp_path / "session"
    view = directory / "view"
    view.mkdir(parents=True)
    (view / "marker").write_text("VIEW\n")
    for name in ("config", "tmp"):
        (directory / name).mkdir()
    target = directory / "execution.json"
    target.write_text(
        json.dumps(
            {
                "session_workspace": seen,
                "central_workspace": str(view),
                "central_config": str(directory / "config"),
                "central_tmp": str(directory / "tmp"),
                "seat_only": [[cover, list(keeps)] for cover, keeps in seat_only],
            }
        )
    )
    done = subprocess.run(
        [sys.executable, str(CLIENT), "enter", str(target), "/bin/sh", "-c", command],
        cwd=view,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    return view, done


@LINUX_NAMESPACES
def test_the_session_sees_its_project_at_the_executors_path(tmp_path):
    assert not Path("/executor").exists()
    view, done = _enter(
        tmp_path,
        "/executor/owner/project",
        'pwd; pwd -P; echo "$PWD"; cat marker; echo made > made-here; '
        f"ls /executor/owner; cat {tmp_path}/session/view/marker; "
        "touch /executor/owner/beside && ls /executor/owner",
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == (
        "/executor/owner/project\n" * 3 + "VIEW\nproject\nVIEW\nbeside\nproject\n"
    )
    assert (view / "made-here").read_text() == "made\n"
    # What the session made beside the project stayed in the session.
    assert not Path("/executor").exists()


@LINUX_NAMESPACES
@pytest.mark.parametrize(
    ("seen", "reason"),
    [
        ("relative/project", "not an absolute path"),
        ("/srv/../project", "not a normalized path"),
        ("/proc/project", "kernel filesystem"),
        ("{home}", "which the session needs"),
    ],
)
def test_a_path_the_session_cannot_take_is_refused(tmp_path, seen, reason):
    view, done = _enter(tmp_path, seen.format(home=tmp_path), "touch ran")
    assert done.returncode != 0
    assert reason in done.stderr
    assert not (view / "ran").exists()


# --- the guard ------------------------------------------------------------------


def _guard(target, call):
    done = subprocess.run(
        [sys.executable, str(CLIENT), "guard", str(target)],
        input=json.dumps(call),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return "deny" if done.stdout.strip() else "allow"


def test_the_guard_admits_only_reads_of_the_builds_own_output(tmp_path, machine):
    session = Session(tmp_path / "guarded", machine)
    output = session.tmp / "claude-501/-w/s/tasks/b1.output"
    output.parent.mkdir(parents=True)
    output.write_text("x")
    result = session.config / "projects/-w/s/tool-results/r.txt"
    result.parent.mkdir(parents=True)
    result.write_text("x")
    (session.tmp / "link").symlink_to(tmp_path)
    transcript = session.config / "projects/-w/s.jsonl"
    transcript.write_text("{}")
    for path, verdict in (
        (output, "allow"),
        (result, "allow"),
        (f"{session.tmp}/../execution.json", "deny"),
        (session.tmp / "link/elsewhere", "deny"),
        (transcript, "deny"),
        (session.central / "a.txt", "deny"),
    ):
        call = {"tool_name": "Read", "tool_input": {"file_path": str(path)}}
        assert _guard(session.target, call) == verdict, path
    for tool in ("Write", "Edit", "NotebookEdit", "Glob", "Grep"):
        call = {"tool_name": tool, "tool_input": {"file_path": str(output)}}
        assert _guard(session.target, call) == "deny", tool


def test_the_guard_admits_file_tools_on_the_sessions_memory_and_nothing_past_it(
    tmp_path, machine
):
    """The memory tree is the session's own, on this host; the plugin hands
    the build its path spelled out, and the guard lets exactly that through."""
    session = Session(tmp_path / "guarded", machine)
    memory = session.root / "home/.cheese/memory"
    (memory / "team").mkdir(parents=True)
    (memory / "team/link").symlink_to(tmp_path)
    target = json.loads(session.target.read_text())
    session.target.write_text(json.dumps({**target, "central_memory": str(memory)}))
    for tool in ("Read", "Write", "Edit"):
        call = {"tool_name": tool, "tool_input": {"file_path": f"{memory}/team/a.md"}}
        assert _guard(session.target, call) == "allow", tool
    for path in (
        f"{memory}/../execution.json",
        f"{memory}/team/link/elsewhere",
        session.central / "a.txt",
    ):
        call = {"tool_name": "Write", "tool_input": {"file_path": str(path)}}
        assert _guard(session.target, call) == "deny", path
    for tool in ("Glob", "Grep"):
        call = {"tool_name": tool, "tool_input": {"path": f"{memory}/team"}}
        assert _guard(session.target, call) == "deny", tool


def test_the_guard_admits_no_memory_path_that_leads_somewhere_else_in_the_tree(
    tmp_path, machine
):
    """Whose memory a file tool touches is read off the path it names
    (`memory.files.private_owner`). A `team/` path that is a link into
    somebody's `private/` would hand that person's memory to everyone who
    reads the call, so a path inside the tree is admitted only when it is the
    very file it names."""
    session = Session(tmp_path / "guarded", machine)
    memory = session.root / "home/.cheese/memory"
    (memory / "team").mkdir(parents=True)
    (memory / "private/alice").mkdir(parents=True)
    (memory / "private/alice/note.md").write_text("alice-private")
    (memory / "team/alias.md").symlink_to(memory / "private/alice/note.md")
    (memory / "team/notes").symlink_to(memory / "private/alice")
    target = json.loads(session.target.read_text())
    session.target.write_text(json.dumps({**target, "central_memory": str(memory)}))
    for path in (f"{memory}/team/alias.md", f"{memory}/team/notes/note.md"):
        for tool in ("Read", "Write", "Edit"):
            call = {"tool_name": tool, "tool_input": {"file_path": path}}
            assert _guard(session.target, call) == "deny", (tool, path)
    call = {
        "tool_name": "Read",
        "tool_input": {"file_path": f"{memory}/private/alice/note.md"},
    }
    assert _guard(session.target, call) == "allow"


@LINUX_NAMESPACES
def test_a_session_cannot_open_another_seats_tree_by_any_path(tmp_path):
    """Two seats of one room work for two people at once. Each seat's memory
    tree holds the private memory of the person its turn answers; a process
    the session starts cannot open the other seat's tree, whatever path it
    names, and still reads its own."""
    seats = tmp_path / "room/.cheese/seats"
    for seat, owner in (("for-alice", "alice"), ("for-bob", "bob")):
        note = seats / seat / "remote-session/memory/private" / owner / "note.md"
        note.parent.mkdir(parents=True)
        note.write_text(f"{owner}-private\n")
    alices = seats / "for-alice/remote-session/memory/private/alice/note.md"
    bobs = seats / "for-bob/remote-session/memory/private/bob/note.md"
    _, done = _enter(
        tmp_path,
        "/executor/owner/project",
        f"cat {bobs}; cat {alices} || echo refused; ls {seats}",
        seat_only=[[str(seats), [str(seats / "for-bob")]]],
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == "bob-private\nrefused\nfor-bob\n", done.stdout
    assert alices.read_text() == "alice-private\n"


def _own_session_on_a_shared_machine(
    tmp_path, monkeypatch, *, target=None, owners_build=False, probes=None
):
    """A team's one server, logged in to two subscriptions, running every
    member's teammate as their own Claude Code: the seats of a room, the
    rooms, their runners' state, their temporary directories, the logins and
    the checkouts rooms kept there, each with something in it that is not
    this session's, and the machine owner's own files in their home beside
    the platform's root, their own Python among them, first on their PATH,
    which a launch that took `python3` from PATH started this client on. The
    platform's root holds, beside the rooms and logins, the forge proxy's
    signing key, another enrollment's login, every seat's launcher and the
    programs the platform placed. The room's own transcript directory holds
    what its seats said before each kept its own; this seat keeps its own. ``owners_build``: the build is the owner's
    own, a link in their `~/.local/bin` beside their other programs, to a file
    beside their other files, as when the pinned download failed.
    ``probes(home=, seats=)``: the commands they run instead, one line each.
    Answers the reads a build and a platform command it runs make of each, the
    paths' contents in order, whether it could change the platform's
    programs, how the launch ended, and the login it signs in with."""
    from app.domain.agent.harness.claude_code.remote_execution import client

    owner = tmp_path.resolve() / "owner"
    root = owner / ".cheese"
    homes = root / "home"
    home = homes / "project/mine"
    seats = home / ".cheese/seats"
    runners = root / "harness"
    own_state = runners / "project/mine/claude/seat"
    logins = root / "logins"
    own_login = logins / "claude-login"
    tmps = tmp_path.resolve() / "var-tmp/cheese-1000"
    private = {
        seats / "mine/remote-session/memory/private/note.md": "mine",
        seats / "theirs/remote-session/memory/private/note.md": "their seat",
        homes / "project/theirs/.claude/projects/transcript.jsonl": "their room",
        own_state / "journal.db": "my journal",
        runners / "project/mine/claude/theirs/journal.db": "their journal",
        own_login / ".credentials.json": "my login",
        logins / "claude-logins/B7QX/.credentials.json": "their login",
        root / "work/project/theirs/README.md": "their checkout",
        tmps / "mine/scratch": "my temporary file",
        tmps / "theirs/scratch": "their temporary file",
        owner / ".ssh/id_ed25519": "the owner's key",
        owner / "Documents/taxes.pdf": "the owner's document",
        owner / ".nix-profile/lib/python3.12/os.py": "the owner's Python",
        root / "ca/ca.key": "the machine's signing key",
        root / "profiles/other/logins/claude-login/.credentials.json": (
            "another enrollment's login"
        ),
        root / "launch/project-theirs.sh": "their launcher",
        root / "runtime/python/bin/python3.13": "the platform's Python",
        owner / ".local/bin/their-tool": "the owner's program",
        owner / ".local/share/claude/notes.txt": "the owner's notes",
        home / ".claude/projects/-work/theirs.jsonl": "a transcript of the room's",
        seats / "mine/.claude/projects/-work/mine.jsonl": "my transcript",
        seats / "theirs/.claude/projects/-work/theirs.jsonl": (
            "another seat's transcript"
        ),
    }
    for path, text in private.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n")
    for name, value in {
        "CHEESE_HOMES_ROOT": homes,
        "CHEESE_SEATS_ROOT": seats,
        "CHEESE_RUNNERS_ROOT": runners,
        "CHEESE_RUNNER_STATE": own_state,
        "CHEESE_TMPS_ROOT": tmps,
        "TMPDIR": tmps / "mine",
        "CHEESE_LOGINS_ROOT": logins,
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": own_login,
        "CHEESE_WORKS_ROOT": root / "work",
        "CHEESE_OWNER_HOME": owner,
    }.items():
        monkeypatch.setenv(name, str(value))
    read = "\n".join(
        f"cat {shlex.quote(str(path))} 2>/dev/null || echo hidden" for path in private
    )
    placed = shlex.quote(str(root / "runtime/python/bin/placed-by-the-session"))
    read += f"\n(: > {placed}) 2>/dev/null && echo writable || echo read-only"
    if sys.platform == "darwin" and not (target or {}).get("whole_machine"):
        # The profile names paths, not files: nothing above them moves away.
        moved = owner / "moved/home/project/theirs/.claude/projects/transcript.jsonl"
        read += (
            f"\nmv {shlex.quote(str(root))} {shlex.quote(str(owner / 'moved'))}"
            f" 2>/dev/null; cat {shlex.quote(str(moved))} 2>/dev/null || echo hidden"
        )
    if probes is not None:
        read = "\n".join(probes(home=home, seats=seats))
    # Claude Code renews its own login where it read it.
    renew = f"echo renewed >> {shlex.quote(str(own_login / '.credentials.json'))}"
    # Where the launch places the pinned build (`device_launch`).
    build = owner / ".cheese/claude/versions" / client.PINNED_VERSION
    if owners_build:
        build = owner / ".local/share/claude/versions" / client.PINNED_VERSION
    build.parent.mkdir(parents=True)
    build.write_text(
        f"#!/bin/sh\n{renew}\n{read}\n"
        f'exec "$CLAUDE_CODE_SHELL_PREFIX" {shlex.quote(read)}\n'
    )
    build.chmod(0o700)
    if owners_build:
        (owner / ".local/bin/claude").symlink_to(build)
        build = owner / ".local/bin/claude"

    with monkeypatch.context() as started:
        started.setattr(sys, "prefix", str(owner / ".nix-profile"))
        started.setattr(sys, "base_prefix", str(owner / ".nix-profile"))
        launch = client.prepare(
            seats / "mine/remote-session",
            {
                "kind": "unavailable",
                "workspace": str(home),
                "local": True,
                **(target or {}),
            },
            claude=str(build),
            version=client.PINNED_VERSION,
            home_override=str(home),
            # A platform command hook runs here, on the build's machine.
            base_settings={
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": read}]}]}
            },
        )
    done = subprocess.run(
        launch["command"],
        cwd=launch["cwd"],
        env={**os.environ, **launch["env"]},
        text=True,
        capture_output=True,
        timeout=30,
    )
    return done, own_login / ".credentials.json"


def _session_bubblewrap(tmp_path, monkeypatch):
    """The bubblewrap cheesehost places, where it makes a user namespace."""
    from tests.support import bubblewrap

    owner = tmp_path.resolve()
    bubblewrap.place(owner)
    bwrap = bubblewrap.placed(owner)
    probe = [str(bwrap), "--unshare-user", "--dev-bind", "/", "/", "true"]
    if not bwrap.exists() or subprocess.run(probe, check=False).returncode:
        pytest.skip("needs a bubblewrap that makes a user namespace")
    monkeypatch.setenv("CHEESE_SESSION_BWRAP", str(bwrap))


def _without_user_namespaces(tmp_path, monkeypatch):
    """A machine whose bubblewrap cannot make a user namespace, as Ubuntu's
    until `cheesehost sandbox allow` names it."""
    refusing = tmp_path / "refusing-bwrap"
    refusing.write_text(
        "#!/bin/sh\necho 'bwrap: setting up uid map: Permission denied' >&2\nexit 1\n"
    )
    refusing.chmod(0o700)
    monkeypatch.setenv("CHEESE_SESSION_BWRAP", str(refusing))


@pytest.mark.skipif(
    sys.platform not in {"linux", "darwin"},
    reason="Windows has nothing to keep a member's own Claude Code with",
)
def test_a_members_own_claude_code_reads_only_its_own_seat_room_runner_and_login(
    tmp_path, monkeypatch
):
    """A seat's memory tree holds the private memory of the person its turn
    answers, a runner's journal what its session's tools read of it, and a
    login the subscription another teammate signs in with; the machine
    owner's home holds their own keys, documents and Python. The build, and a
    platform command it runs, read their own seat, room, runner, temporary
    files and login, and nothing of another's nor of the owner's own files,
    whatever Python the client was started on; the build still renews its own
    login."""
    if sys.platform == "linux":
        _session_bubblewrap(tmp_path, monkeypatch)

    done, login = _own_session_on_a_shared_machine(tmp_path, monkeypatch)

    expected = [*_KEPT, *(["hidden"] if sys.platform == "darwin" else [])]
    assert done.stdout.splitlines() == expected * 2, done.stderr
    assert done.returncode == 0, done.stderr
    assert login.read_text() == "my login\nrenewed\n"


#: What a kept member's own Claude Code, and a platform command it runs, read
#: of the shared machine (`_own_session_on_a_shared_machine`), in its order.
_KEPT = [
    "mine",
    "hidden",
    "hidden",
    "my journal",
    "hidden",
    "my login",
    "renewed",
    "hidden",
    "hidden",
    "my temporary file",
    "hidden",
    "hidden",
    "hidden",
    "hidden",
    "hidden",
    "hidden",
    "hidden",
    "the platform's Python",
    "hidden",
    "hidden",
    "hidden",
    "my transcript",
    "hidden",
    "read-only",
]


@pytest.mark.skipif(
    sys.platform not in {"linux", "darwin"},
    reason="Windows has nothing to keep a member's own Claude Code with",
)
def test_a_members_own_claude_code_on_the_owners_own_build_sees_only_that_build(
    tmp_path, monkeypatch
):
    """When the pinned download fails the launch takes a build of the right
    version the owner installed themselves, a link in their `~/.local/bin` to
    a file in `~/.local/share`. It runs, and keeps the session from the owner's
    other programs and files beside either of them as from the rest of their
    home."""
    if sys.platform == "linux":
        _session_bubblewrap(tmp_path, monkeypatch)

    done, login = _own_session_on_a_shared_machine(
        tmp_path, monkeypatch, owners_build=True
    )

    expected = [*_KEPT, *(["hidden"] if sys.platform == "darwin" else [])]
    assert done.stdout.splitlines() == expected * 2, done.stderr
    assert done.returncode == 0, done.stderr
    assert login.read_text() == "my login\nrenewed\n"


@pytest.mark.skipif(
    sys.platform not in {"linux", "darwin"},
    reason="Windows has nothing to keep a member's own Claude Code with",
)
def test_a_members_own_claude_code_on_a_machine_its_session_holds_whole_sees_it_all(
    tmp_path, monkeypatch
):
    """A session whose execution environment is the very machine holding its
    subscription, self-hosted, was given that whole machine by an
    administrator of its team: nothing there is kept from its own Claude Code
    either, and it starts on a machine that could not keep it."""
    _without_user_namespaces(tmp_path, monkeypatch)

    done, _ = _own_session_on_a_shared_machine(
        tmp_path, monkeypatch, target={"whole_machine": True}
    )

    assert done.returncode == 0, done.stderr
    expected = [
        "mine",
        "their seat",
        "their room",
        "my journal",
        "their journal",
        "my login",
        "renewed",
        "their login",
        "their checkout",
        "my temporary file",
        "their temporary file",
        "the owner's key",
        "the owner's document",
        "the owner's Python",
        "the machine's signing key",
        "another enrollment's login",
        "their launcher",
        "the platform's Python",
        "the owner's program",
        "the owner's notes",
        "a transcript of the room's",
        "my transcript",
        "another seat's transcript",
        "writable",
    ]
    assert done.stdout.splitlines() == expected * 2, done.stdout


@pytest.mark.skipif(
    sys.platform not in {"linux", "darwin"},
    reason="Windows has nothing to keep a member's own Claude Code with",
)
def test_a_kept_own_session_reads_no_transcript_of_its_room_or_another_seat(
    tmp_path, monkeypatch
):
    """Each seat keeps its own transcripts beside its seat, and the room's
    transcript directory still holds what its seats said before they did;
    every seat of the machine's rooms runs as the same user. A member's own
    Claude Code kept to its seat, and a platform command it runs, can neither
    list nor read the room's transcript directory or another seat's
    transcripts, while its own are there for it."""
    if sys.platform == "linux":
        _session_bubblewrap(tmp_path, monkeypatch)

    def probes(home, seats):
        def listed(directory):
            return (
                f"ls -A {shlex.quote(str(directory))} 2>/dev/null | grep -q ."
                " && echo listed || echo hidden"
            )

        def read(path):
            return f"cat {shlex.quote(str(path))} 2>/dev/null || echo hidden"

        return [
            listed(home / ".claude/projects"),
            read(home / ".claude/projects/-work/theirs.jsonl"),
            listed(seats / "theirs/.claude/projects"),
            read(seats / "theirs/.claude/projects/-work/theirs.jsonl"),
            listed(seats / "mine/.claude/projects"),
            read(seats / "mine/.claude/projects/-work/mine.jsonl"),
        ]

    done, _ = _own_session_on_a_shared_machine(tmp_path, monkeypatch, probes=probes)

    assert done.returncode == 0, done.stderr
    seen = ["hidden", "hidden", "hidden", "hidden", "listed", "my transcript"]
    assert done.stdout.splitlines() == seen * 2, done.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap is Linux's")
def test_a_members_own_claude_code_that_cannot_be_kept_does_not_start(
    tmp_path, monkeypatch
):
    """On a machine whose bubblewrap cannot make a user namespace, a session
    that would be kept to its own seat does not start, and says what to run,
    rather than run seeing every seat."""
    _without_user_namespaces(tmp_path, monkeypatch)

    done, _ = _own_session_on_a_shared_machine(tmp_path, monkeypatch)

    assert done.returncode != 0
    assert "hidden" not in done.stdout and "mine" not in done.stdout
    assert "sudo ~/.local/bin/cheesehost sandbox allow" in done.stderr


def test_a_new_command_id_is_new(machine):
    ids = {f"shell-{uuid.uuid4().hex}" for _ in range(3)}
    for command_id in ids:
        machine.start(command_id, "true")
    assert all(machine.collect(command_id)[2]["exit"] == 0 for command_id in ids)


def test_how_long_the_command_itself_ran_is_reported_apart(machine):
    """A tool call's wall clock is the command's own run plus everything the
    platform spent around it. The executor runs the command and is the only
    one that sees both ends of it, so it says how long that was; the caller
    subtracts it from what it waited to get the platform's own share."""
    machine.start("timed", "sleep 0.6")
    _, _, answer = machine.collect("timed")
    assert answer["exit"] == 0
    ran = answer["ran_ms"]
    # The command slept 0.6s; starting a process and reporting it adds a
    # little, and nothing subtracts it.
    assert 600 <= ran < 5000, ran


def test_the_prefix_leaves_the_commands_own_run_where_the_runner_reads_it(session):
    """The runner cannot see the far end of a command, and the prefix on this
    host is where the two halves of a call's wall clock meet: it leaves what
    the command itself took, named for the call, beside the target file."""
    code, _ = session.run(session.wrapped("sleep 0.3"))
    assert code == 0
    (timing,) = (session.target.parent / "command-timings").iterdir()
    assert timing.name == "ab12.json"
    assert 300 <= json.loads(timing.read_text())["ran_ms"] < 5000
