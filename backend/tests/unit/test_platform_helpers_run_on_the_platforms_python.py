"""The platform's own helpers in a room run on the platform's Python.

A room's PATH is the project's: the `python3` it finds may be the project's
virtualenv, a version manager's shim, or broken. The platform's helpers — pi's
reading of the repository and its job relay, the platform CLI a room runs by
name (the end-of-turn checkpoint included), the preview helper — run on the
Python the connector placed (`CHEESE_PYTHON`) whatever that `python3` does, and
on nothing else where the connector placed none.
"""

import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.domain.agent import machine_launcher
from app.domain.agent.harness.claude_code.remote_execution.launch import (
    file_sources,
)
from tests.support.room_machine import room_machine
from tests.unit.test_cli_worker import CLI, worker  # noqa: F401
from tests.unit.test_pi_background import ended, output, started, until
from tests.unit.test_pi_runner import call

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the project's python3 is a shell script"
)


def _broken_project_python(directory: Path) -> Path:
    """A directory holding a `python3` that runs nothing and says it ran."""
    directory.mkdir(parents=True, exist_ok=True)
    python = directory / "python3"
    python.write_text("#!/bin/sh\necho the-projects-python3 >&2\nexit 77\n")
    python.chmod(0o755)
    return directory


@pytest.mark.anyio
async def test_a_pi_rooms_helpers_run_on_the_platforms_python(tmp_path):
    """pi reads the repository's instructions on the room's machine the first
    time it reaches it, and relays a background job's output from there: both
    run on the Python the connector named, and the job is heard."""
    placed = tmp_path / "placed"
    placed.mkdir()
    ran = placed / "ran"
    python = placed / "python3"
    python.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> {shlex.quote(str(ran))}\n'
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    python.chmod(0o755)
    with room_machine(
        tmp_path / "machine", env={"CHEESE_PYTHON": str(python)}
    ) as target:
        runner = await started(tmp_path, target)
        try:
            job = (await call(runner.state, "job_start", {"command": "echo ran"}))["id"]
            await until(lambda: ended(runner, job) is not None)
            assert ended(runner, job)["status"] == 0, output(runner, job)
            assert "ran" in output(runner, job)
        finally:
            await runner.close()
    programs = ran.read_text().splitlines() if ran.exists() else []
    assert f"- {target['workspace']}" in programs, "the repository was read elsewhere"
    assert any(program.endswith("echo ran") for program in programs), (
        "the job was relayed elsewhere"
    )


def test_the_platform_cli_answers_whatever_the_projects_python3_does(
    tmp_path,
    worker,  # noqa: F811
):
    """`cheese …`, run by name in a room, and the checkpoint at the end of each
    turn that runs it, answer on the platform's Python where the room's
    `python3` is broken."""
    _, address, _ = worker
    release = tmp_path / "release"
    for name, content in file_sources().items():
        path = release / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(0o700)
    broken = _broken_project_python(tmp_path / "project-bin")
    env = {
        "PATH": os.pathsep.join(
            [str(release / "remote-execution/bin"), str(broken), os.defpath]
        ),
        "CHEESE_PYTHON": sys.executable,
        "CHEESE_CLI_SOCKET": address,
    }

    answered = subprocess.run(
        ["sh", "-c", "cheese sync --help"],
        env=env,
        capture_output=True,
        timeout=10,
    )

    expected = subprocess.run(
        [sys.executable, str(CLI), "sync", "--help"], capture_output=True, timeout=10
    )
    assert answered.returncode == 0, answered.stderr
    assert answered.stdout == expected.stdout


def _release(directory: Path) -> Path:
    """The platform's programs as a room's machine is sent them."""
    for name, content in file_sources().items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(0o700)
    return directory


@pytest.fixture
def nothing_named(monkeypatch, tmp_path):
    """A machine whose executor was started with no `CHEESE_PYTHON` (a private
    chat's image, an executor its owner started), whose PATH finds a `python3`
    that runs nothing."""
    monkeypatch.delenv("CHEESE_PYTHON", raising=False)
    broken = _broken_project_python(tmp_path / "project-bin")
    monkeypatch.setenv("PATH", f"{broken}{os.pathsep}{os.environ['PATH']}")


def test_pi_reads_the_projects_hooks_where_the_launch_named_no_python(
    tmp_path,
    nothing_named,
):
    """Before a teammate's read, pi asks the machine whether the project has a
    hook for it. Where the executor was started without the connector naming
    the platform's Python, the question is answered on the Python the
    executor runs on, and the read goes ahead."""
    from app.domain.agent.harness.pi.machine import Machine

    with room_machine(tmp_path / "machine") as target:
        assert Machine(target).has_hooks("PreToolUse", "Read") is False


def test_the_platform_cli_answers_where_the_launch_named_no_python(
    tmp_path,
    nothing_named,
):
    """`cheese worktree --help`, run by name in a room whose executor was
    started without the connector naming the platform's Python, answers on
    the Python the executor runs on."""
    from app.domain.agent.harness.pi.machine import Machine

    with room_machine(_release(tmp_path / "machine")) as target:
        code, said = Machine(target).run("cheese worktree --help")

    expected = subprocess.run(
        [sys.executable, str(CLI), "worktree", "--help"],
        capture_output=True,
        timeout=10,
    )
    assert code == 0, said
    assert expected.stdout in said


@pytest.mark.parametrize("named", [True, False], ids=["placed", "none placed"])
def test_the_preview_helper_never_starts_on_the_projects_python3(tmp_path, named):
    """A preview's helper starts on the platform's Python; on a machine whose
    connector placed none, it does not start at all, and the room's
    `python3` is never run in its place."""
    (tmp_path / ".cheese").mkdir()
    (tmp_path / ".cheese/cheese-preview.py").write_text(
        "import pathlib, sys\n"
        "pathlib.Path(sys.argv[0]).with_name('ran-on').write_text(sys.executable)\n"
    )
    broken = _broken_project_python(tmp_path / "project-bin")
    env = {
        "HOME": str(tmp_path),
        "PATH": f"{broken}:{os.defpath}",
        "CHEESE_PREVIEW_URL": "wss://gw.example/api/preview/tunnel",
    }
    if named:
        env["CHEESE_PYTHON"] = sys.executable

    started_up = subprocess.run(
        ["sh", "-c", machine_launcher.CHEESE_PREVIEW_UP, "cheese-preview-up", "5173"],
        env=env,
        capture_output=True,
        text=True,
    )

    ran_on = tmp_path / ".cheese/ran-on"
    log = tmp_path / ".cheese/cheese-preview.log"
    deadline = time.monotonic() + 10
    while named and not ran_on.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "the-projects-python3" not in (log.read_text() if log.exists() else "")
    if named:
        assert started_up.returncode == 0, started_up.stderr
        assert ran_on.read_text() == sys.executable
    else:
        assert started_up.returncode != 0
        assert not ran_on.exists()
