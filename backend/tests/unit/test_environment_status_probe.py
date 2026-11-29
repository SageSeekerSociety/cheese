"""`environment_status` must find the runner wherever a launcher put it.

Every copy of `cheese-environment.py` is byte-identical and every one of them
reads and writes the same `$HOME/.cheese-environment/status.json`, so whichever
one is on disk can answer for the place. What changes is where it was left: a
launcher decides that, and a place keeps whatever the launcher that prepared it
chose until something prepares it again. A root the platform has moved off is
therefore still live on every room that has not relaunched since.

The probe used to look under one directory only, so a place prepared by another
launcher read as `{"state": "pending"}` forever — the room waited out its whole
deadline with `"state": "ready"` sitting on disk one directory over. The last
test here is what keeps that from coming back: the write side may not move
without the read side.
"""

import importlib.util
import os
import re
import subprocess
import uuid
from dataclasses import dataclass
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

from app.core.device_failures import DeviceCallError
from app.domain.agent import machine_launcher
from app.domain.agent.device_provider import (
    ENVIRONMENT_RUNNER_PATHS,
    environment_status,
)
from app.domain.agent.harness.channel import ScreenSetupError
from app.domain.agent.harness.claude_code.remote_execution import bootstrap
from app.domain.agent.harness.claude_code.remote_execution.launch import payload_for


@dataclass
class Place:
    """A device with one place on it, and that place's isolated home."""

    device_home: Path  # the device's own $HOME, what the probe's shell expands
    home: Path  # $device_home/.cheese/home/<project>/<topic>
    project_id: uuid.UUID
    topic_id: uuid.UUID


class ShellHub:
    """Runs the probe's command for real, with this test's $HOME on the machine.

    The child gets a deliberately small environment — a real remote shell has
    its own, and inheriting this process's would let a variable some earlier
    test exported decide the answer here.
    """

    def __init__(self, device_home: Path) -> None:
        self.device_home = str(device_home)
        self.commands: list[list[str]] = []

    async def exec(
        self, device_id, argv, *, cwd=None, env=None, timeout=60, stdin=None
    ) -> dict:
        self.commands.append(argv)
        done = subprocess.run(
            argv,
            env={**os.environ, "HOME": self.device_home},
            capture_output=True,
            text=True,
        )
        return {
            "stdout": done.stdout,
            "stderr": done.stderr,
            "exit": done.returncode,
            "truncated": False,
        }


def _place(
    tmp_path, *, shipped_by=(), state='{"state": "ready"}', exit_code=0
) -> Place:
    """A device $HOME with one place in it, prepared by the named launchers.

    `shipped_by` names the directories a launcher has dropped the runner into:
    ".cheese" is where every launcher writes it today, ".claude" where a room
    prepared before the platform moved its own files still has it.
    """
    project_id, topic_id = uuid.uuid4(), uuid.uuid4()
    home = tmp_path / ".cheese" / "home" / str(project_id) / str(topic_id)
    home.mkdir(parents=True)
    for directory_name in shipped_by:
        directory = home / directory_name
        directory.mkdir()
        (directory / "cheese-environment.py").write_text(
            f"import sys\nprint({state!r})\nsys.exit({exit_code})\n"
        )
    return Place(tmp_path, home, project_id, topic_id)


async def _probe(place: Place, **kwargs):
    return await environment_status(
        ShellHub(place.device_home), "dev1", place.project_id, place.topic_id, **kwargs
    )


async def test_probe_finds_the_runner_a_previous_root_left(tmp_path):
    """The regression: a room prepared under the old root must still come up."""
    place = _place(tmp_path, shipped_by=(".claude",))

    assert await _probe(place) == {"state": "ready"}


async def test_probe_finds_the_runner_the_launchers_write_today(tmp_path):
    place = _place(tmp_path, shipped_by=(".cheese",))

    assert await _probe(place) == {"state": "ready"}


async def test_a_sandboxed_room_is_read_with_its_release_and_not_its_own_copy(
    tmp_path,
):
    """A sandboxed room can write all of its home, and this runs outside the
    sandbox: the runner is the one in the release the room was started from,
    whatever the room left where its own copy goes."""
    place = _place(tmp_path, shipped_by=(".cheese",), state='{"state": "forged"}')
    release = tmp_path / ".cheese/executor-releases" / ("0" * 64)
    release.mkdir(parents=True)
    (release / "cheese-environment.py").write_text('print(\'{"state": "ready"}\')\n')
    marker = (
        tmp_path / ".cheese/sandboxes" / str(place.project_id) / str(place.topic_id)
    )
    marker.parent.mkdir(parents=True)
    marker.write_text(str(release))

    assert await _probe(place) == {"state": "ready"}


async def test_the_current_root_wins_when_both_are_on_disk(tmp_path):
    place = _place(tmp_path, shipped_by=(".cheese",))
    other = place.home / ".claude"
    other.mkdir()
    (other / "cheese-environment.py").write_text('print(\'{"state": "failed"}\')\n')

    assert await _probe(place) == {"state": "ready"}


async def test_a_runner_that_reads_its_home_from_userprofile_finds_the_room(
    tmp_path,
):
    """Windows: Python's `Path.home()` is USERPROFILE there, not HOME.

    The runner below resolves its home the way Windows Python does, and reads
    the status the room's environment wrote under the room's home. Probed with
    HOME alone, it read the device owner's profile instead and answered
    `pending` for a room whose environment was ready.
    """
    place = _place(tmp_path)
    runner_dir = place.home / ".cheese"
    runner_dir.mkdir()
    (runner_dir / "cheese-environment.py").write_text(
        "import json, os, pathlib\n"
        "home = pathlib.Path(os.environ.get('USERPROFILE', '/nonexistent'))\n"
        "status = home / '.cheese-environment' / 'status.json'\n"
        "print(status.read_text() if status.exists() else "
        "json.dumps({'state': 'pending'}))\n"
    )
    written = place.home / ".cheese-environment"
    written.mkdir()
    (written / "status.json").write_text('{"state": "ready"}')

    assert await _probe(place) == {"state": "ready"}


async def test_probe_still_reports_pending_when_nothing_was_shipped(tmp_path):
    place = _place(tmp_path)

    assert await _probe(place) == {"state": "pending"}


async def test_a_runner_that_fails_still_raises(tmp_path):
    place = _place(
        tmp_path, shipped_by=(".claude",), state='{"state": "pending"}', exit_code=3
    )

    with pytest.raises(ScreenSetupError):
        await _probe(place)


async def test_reset_still_leaves_the_restart_marker(tmp_path):
    """The marker is touched *after* the runner runs — don't return early."""
    place = _place(tmp_path, shipped_by=(".claude",))

    await _probe(place, action="reset")

    assert (place.home / ".cheese" / "environment-restart").exists()


@pytest.mark.parametrize("shipped_by", [(".cheese",), ()], ids=["runner", "none"])
@pytest.mark.parametrize(
    "why",
    [
        "the connector could not place its Python on this machine (download: HTTP"
        " 503); it tries again when the connector restarts",
        None,
    ],
    ids=["could not place one", "connector from before"],
)
async def test_a_machine_without_the_platforms_python_is_not_read_as_pending(
    tmp_path, monkeypatch, shipped_by, why
):
    """A machine whose connector has no Python of the platform's — it could not
    place one and says why, or it is a build from before it placed any — runs
    no environment: whether or not the room has a runner yet, its status and
    its reset are refused, in the connector's words where it gave any, and no
    restart is marked."""
    place = _place(tmp_path, shipped_by=shipped_by)
    monkeypatch.delenv("CHEESE_PYTHON", raising=False)
    if why:
        monkeypatch.setenv("CHEESE_NO_PYTHON", why)
    else:
        monkeypatch.delenv("CHEESE_NO_PYTHON", raising=False)

    for action in ("status", "reset"):
        with pytest.raises(DeviceCallError) as refused:
            await _probe(place, action=action)
        if why:
            assert "HTTP 503" in str(refused.value)

    assert not list(tmp_path.rglob("environment-restart"))


async def test_probe_asks_the_runner_for_the_action_it_was_given(tmp_path):
    place = _place(tmp_path, shipped_by=(".claude",))
    hub = ShellHub(place.device_home)

    await environment_status(
        hub, "dev1", place.project_id, place.topic_id, action="prepare", wait_ready=True
    )

    assert "prepare" in hub.commands[0][-1]
    assert "CHEESE_STATUS_WAIT=1" in hub.commands[0][-1]


def test_the_cli_looks_for_the_runner_where_the_probe_does():
    """The CLI runs the runner too, from inside the place, and cannot import
    this module — it ships into the sandbox as a stdlib-only script. So its
    candidates are a second copy, and a copy that drifts is exactly how a room
    on a machine prepared by the other launcher stopped being able to open a
    task at all: the write side moved and the read side did not."""
    loader = SourceFileLoader(
        "cheese_cli", str(Path(__file__).resolve().parents[2] / "sandbox" / "cheese")
    )
    cli = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader)
    )
    loader.exec_module(cli)

    assert [
        f"$HOME/{directory}/cheese-environment.py"
        for directory in cli.ENVIRONMENT_RUNNER_PATHS
    ] == list(ENVIRONMENT_RUNNER_PATHS)


def test_every_launcher_writes_the_runner_where_the_probe_looks():
    """The two sides of one fact, pinned to each other.

    A launcher that installs the runner somewhere this list does not name is
    invisible rather than broken: the room really does prepare, the status
    really is written, and the probe answers `pending` until the deadline runs
    out. Nothing fails, so nothing says so. Read out of what each launcher
    actually ships, not restated here, because a second copy of the answer is
    the thing that drifts.
    """
    written = set(
        re.findall(
            r'cat > "\$HOME/([^/"]+)/cheese-environment\.py"',
            machine_launcher.launch_script(command="$AGENT"),
        )
    )
    assert written, "the machine launcher stopped writing the runner"
    # The executor's payload names the file; its bootstrap picks the directory.
    payload = payload_for(
        uuid.uuid4(), uuid.uuid4(), {}, sandbox=False, platform_machine=False
    )
    assert "cheese-environment.py" in payload["file_names"]
    written.add(bootstrap.PLATFORM_DIR)

    assert {f"$HOME/{directory}/cheese-environment.py" for directory in written} <= set(
        ENVIRONMENT_RUNNER_PATHS
    )
