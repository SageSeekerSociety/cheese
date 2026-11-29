"""A member's own Claude Code in a private chat: its session on the member's
computer, its commands and files in the chat's scratch on the platform's
session host, reached through the platform (`private_chat.relay_targets`).

The computer needs no container runtime and no sandbox of its own: the
scratch is the same bounded container a chat with a project's agent has.
Driven through what the product uses: `client.prepare` against a platform that
carries each call to a real `runtime.py` executor serving the scratch, and the
shell prefix the build execs.
"""

import json
import os
import shlex
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.domain.agent.harness.claude_code import grant
from tests.pinned_claude import claude_binary

SOURCE = (
    Path(__file__).resolve().parents[2]
    / "app/domain/agent/harness/claude_code/remote_execution"
)
RUNTIME = SOURCE / "runtime.py"
ROUTE = "/topics/chat/execution/scratch-session"


def _request(state, method, params):
    answer = subprocess.run(
        [sys.executable, str(RUNTIME), "request", "--state", str(state)],
        input=json.dumps({"method": method, "params": params}),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert answer.returncode == 0, answer.stderr
    return json.loads(answer.stdout)


@pytest.fixture
def scratch(tmp_path):
    """The chat's scratch: a private executor serving a directory the
    member's computer never looks into, as the container's /work."""
    work = (tmp_path / "session-host" / "work").resolve()
    work.mkdir(parents=True)
    state = tmp_path / "session-host" / "state"
    started = subprocess.run(
        [sys.executable, str(RUNTIME), "start", "--state", str(state)],
        input=json.dumps(
            {
                "workspace": str(work),
                "claude": claude_binary(),
                "private": True,
                "env": {"SCRATCH_MARKER": "in-the-scratch"},
            }
        ),
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "LANG": "C.UTF-8"},
    )
    assert started.returncode == 0, started.stderr
    yield work, state
    subprocess.run(
        [sys.executable, str(RUNTIME), "stop", "--state", str(state)],
        capture_output=True,
        timeout=30,
    )


@pytest.fixture
def platform(scratch):
    """The platform's route for the session's scratch: each call it carries
    to the executor, as `routes/execution.py` does through `docker exec`."""
    _, state = scratch
    calls = []

    class Platform(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers["Authorization"], body["method"]))
            encoded = json.dumps(
                _request(state, body["method"], body["params"])
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Platform)
    base = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield base, calls
    server.shutdown()
    server.server_close()


@pytest.fixture
def no_docker(tmp_path, monkeypatch):
    """A computer with no container runtime: a `docker` that records being
    asked for, ahead of any real one."""
    bin_dir = tmp_path / "computer-bin"
    bin_dir.mkdir()
    asked = tmp_path / "docker-asked"
    docker = bin_dir / "docker"
    docker.write_text(f'#!/bin/sh\necho "$@" >> {asked}\nexit 127\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return asked


@pytest.fixture
def session(tmp_path, platform, no_docker, monkeypatch):
    """The own session, prepared on the member's computer as the platform
    starts it in a private chat (`owner_provider`)."""
    from app.domain.agent.harness.claude_code.remote_execution import client

    base, _ = platform
    monkeypatch.setenv("CHEESE_API", base)
    monkeypatch.setenv("CHEESE_TOKEN", "session-token")
    directory = tmp_path / "computer" / "session"
    home = tmp_path / "computer" / "home"
    target = {
        "kind": "private",
        "relayed": True,
        "topic": "3c9d8e7f-6a5b-4c3d-2e1f-0a9b8c7d6e5f",
        "url": base + ROUTE,
        "state": "/work/.runtime",
        "workspace": "/work",
        "mcp_servers": [],
        "session_id": "session",
        "local": True,
        "whole_machine": False,
        "apart": True,
        "machine": "bobs-laptop",
    }
    launch = client.prepare(
        directory,
        dict(target),
        claude=claude_binary(),
        home_override=home,
        config_override=home / ".claude",
    )
    return launch, directory, target


def _run(launch, directory, command, cwd):
    """One Bash command, handed to the shell prefix the way the build does."""
    temporary = Path(launch["env"]["CLAUDE_CODE_TMPDIR"])
    cwd_file = temporary / "claude-ab12-cwd"
    cwd_file.unlink(missing_ok=True)
    wrapped = f"eval {shlex.quote(command)} < /dev/null && pwd -P >| {cwd_file}"
    done = subprocess.run(
        [launch["env"]["CLAUDE_CODE_SHELL_PREFIX"], wrapped],
        cwd=cwd,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(directory),
            "CHEESE_API": os.environ["CHEESE_API"],
            "CHEESE_TOKEN": os.environ["CHEESE_TOKEN"],
            "CLAUDE_CODE_TMPDIR": str(temporary),
        },
        capture_output=True,
        timeout=60,
    )
    return done, cwd_file.read_text() if cwd_file.exists() else None


def test_its_commands_run_in_the_scratch_and_nothing_runs_on_the_computer(
    session, scratch, platform, no_docker
):
    launch, directory, _ = session
    work, _ = scratch
    _, calls = platform
    seen = Path(launch["cwd"])
    # The session sits in a directory of its own on the computer; the scratch
    # is not a path the computer has.
    assert seen.is_dir() and seen != work

    done, ended_in = _run(
        launch,
        directory,
        'mkdir -p notes && cd notes && printf "%s|%s\\n" "$PWD" "$SCRATCH_MARKER"'
        " && touch made-here",
        seen,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{work}/notes|in-the-scratch\n".encode()
    assert (work / "notes/made-here").is_file()
    assert not (seen / "notes/made-here").exists()
    # The build is told the directory the shell ended in where it sees it.
    assert ended_in == f"{seen}/notes\n"
    # Every call went to the session's own route, with its own credential.
    assert calls and {path for path, _, _ in calls} == {ROUTE}
    assert {token for _, token, _ in calls} == {"Bearer session-token"}
    # The computer was never asked to run a container.
    assert not no_docker.exists()


def test_it_is_kept_to_its_seat_and_never_asks_whether_it_holds_the_computer(
    session,
):
    """Nothing on the computer is the session's: it starts kept to its own
    seat there, and the check made before each turn of a process that holds
    its machine whole (#5441) does not apply to it, so a grant it never had
    cannot be found revoked."""
    launch, _, target = session
    assert launch["command"][2] == "enter"
    assert grant.unconfined(target) is False
    assert (
        grant.Gate(
            None, {"CHEESE_EXECUTION_TARGET": json.dumps(target)}, wait_s=1, hook_s=1
        ).asks
        is False
    )


def test_its_page_reads_use_the_members_own_network(session):
    """WebFetch reads a page from where the session runs: the member's
    computer and network, as in a room. Subagents stay refused, as in every
    private chat."""
    launch, _, _ = session
    refused = [
        launch["command"][index + 1]
        for index, word in enumerate(launch["command"])
        if word == "--disallowedTools"
    ]
    assert not any("WebFetch" in names.split(",") for names in refused)
    assert any("Agent" in names.split(",") for names in refused)
    assert "CHEESE_WEBFETCH_EGRESS" not in launch["env"]
