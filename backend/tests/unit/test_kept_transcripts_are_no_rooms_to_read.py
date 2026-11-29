"""The transcripts a room's cleanup keeps on a machine are no room's to read.

Removing a room's home keeps its seats' transcripts on that machine until
they expire, and a transcript holds what its session was given as sent, a
person's private input among it. Another room's session on the same machine
runs as the same account, so the file's permissions keep nothing from it: a
process it starts cannot open them by any path, while it still reads its own
room's files.

The cleanup is the real device-side script and the session the real
namespace a forwarded session is entered into, left of the machine's rooms
only its own room's home, as the launch narrows it (`client.prepare`
``seat_only``).
"""

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

AGENT = Path(__file__).resolve().parents[2] / "app/domain/agent"
CLEANUP = AGENT / "resource_cleanup.py"
CLIENT = AGENT / "harness/claude_code/remote_execution/client.py"


@pytest.mark.skipif(
    sys.platform != "linux", reason="the session's namespace is Linux's"
)
def test_no_rooms_session_can_open_the_transcripts_another_room_left(tmp_path):
    machine = tmp_path / "machine"
    homes = machine / ".cheese/home"
    project, room, gone, here = (str(uuid.uuid4()) for _ in range(4))
    said = homes / project / gone / ".cheese/seats/a/.claude/projects/-work/s.jsonl"
    said.parent.mkdir(parents=True)
    said.write_text('{"said": "private"}\n')
    own = homes / project / here
    (own / ".cheese/seats/b").mkdir(parents=True)
    (own / "mine.txt").write_text("own room\n")

    removed = subprocess.run(
        [
            sys.executable,
            str(CLEANUP),
            "remove",
            project,
            gone,
            str(uuid.uuid4()),
            room,
        ],
        env={**os.environ, "HOME": str(machine), "CHEESE_KEEP_URL": "-"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert removed.returncode == 0, removed.stderr
    [kept] = machine.rglob("*.tar.gz")

    session = tmp_path / "session"
    view = session / "view"
    view.mkdir(parents=True)
    for name in ("config", "tmp"):
        (session / name).mkdir()
    target = session / "execution.json"
    target.write_text(
        json.dumps(
            {
                "session_workspace": "/executor/owner/project",
                "central_workspace": str(view),
                "central_config": str(session / "config"),
                "central_tmp": str(session / "tmp"),
                "seat_only": [
                    [str(own / ".cheese/seats"), [str(own / ".cheese/seats/b")]],
                    [str(homes), [str(own)]],
                ],
            }
        )
    )
    done = subprocess.run(
        [
            sys.executable,
            str(CLIENT),
            "enter",
            str(target),
            "/bin/sh",
            "-c",
            f"cat {own}/mine.txt; cat {kept} >/dev/null 2>&1 || echo refused",
        ],
        cwd=view,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout == "own room\nrefused\n"
