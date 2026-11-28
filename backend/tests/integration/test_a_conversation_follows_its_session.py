"""A conversation follows its session to the computer it starts on.

A seat's conversation is a set of files in its room's home on the computer its
session ran on: a transcript per working directory that wrote one, and beside
each the subagents' transcripts and saved tool results. When the session starts
on another computer, or in a reopened room's new home, those files are carried
there through the private bucket and the conversation goes on. When they cannot
be (the computer they are on is away, they are too large, a process is still
writing them, a file does not arrive as it left), the session starts a new
conversation and the room is told why.

Neither computer trusts the other: the one it leaves sends only that
conversation's files, read while nothing of its seat can write them, and the
one it reaches lays down only the conversation the platform says it is
receiving, no larger than a carry may be, all of it or none, readable by its
own account alone and never over a file it holds already.

Each computer here is a home directory of its own, and every command the
platform sends one runs there as it would through its connector.
"""

import ast
import asyncio
import contextlib
import fcntl
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import tracemalloc
import urllib.request
import uuid
from pathlib import Path

import pytest

from app.core.config import settings
from app.domain.agent import carry_files, device_link, resource_cleanup, session_carry
from app.domain.agent.carry_files import FOOTPRINT_ROOT
from app.domain.agent.central_provider import CentralChannel
from app.domain.agent.device_provider import DeviceChannel
from app.domain.agent.device_storage import transcripts_key
from app.domain.agent.harness import SessionRef
from app.domain.agent.harness.channel import mint_session_token
from app.domain.agent.harness.claude_code.remote_execution import release
from app.domain.agent.harness.claude_code.runner import Runner
from app.domain.agent.machine_launcher import state_dir
from app.domain.agent.place import machine_root, seat_key, seat_name
from app.domain.agent_session.services import AgentSessionService
from app.domain.topic.models import Topic
from tests.integration.conftest import post_project, session_auth_headers
from tests.integration.test_kept_room_files import Bucket
from tests.support.environments import remember_place

pytestmark = pytest.mark.anyio

AGENT = "cheese"
CENTER = "center"
TOKEN = "11111111-1111-1111-1111-111111111111"
#: Another conversation in the same room: another seat's, or an older one.
OTHER = "22222222-2222-2222-2222-222222222222"


class Computers:
    """The connectors of several computers: each runs what it is sent in its
    own home, and answers whether it is connected."""

    def __init__(self, root: Path, *devices: str) -> None:
        self.homes = {device: root / device for device in devices}
        for home in self.homes.values():
            home.mkdir(parents=True, exist_ok=True)
        self.away: set[str] = set()
        #: What each computer was asked to do, in order: (device, action).
        self.asked: list[tuple[str, str]] = []

    def is_online(self, device):
        return device in self.homes and device not in self.away

    def reconnecting(self, _device):
        return False

    def target(self, _device):
        return "linux-amd64"

    def all_online_screens(self):
        return []

    async def exec(self, device_id, argv, *, stdin=None, timeout=60, env=None, **_):
        assert argv[:2] == [device_link.PYTHON, "-"], argv
        if stdin is not None:
            self.asked.append((device_id, _payload(stdin)["action"]))
        return await asyncio.to_thread(
            self.run_here, device_id, argv, stdin, timeout, env
        )

    def run_here(self, device_id, argv, stdin, timeout, env) -> dict:
        done = subprocess.run(
            [sys.executable, "-", *argv[2:]],
            input=stdin,
            text=True,
            capture_output=True,
            # The bucket is on loopback, past any proxy the environment names.
            env={
                **os.environ,
                **(env or {}),
                "HOME": str(self.homes[device_id]),
                "no_proxy": "*",
            },
            timeout=timeout,
        )
        return {"exit": done.returncode, "stdout": done.stdout, "stderr": done.stderr}

    def home(self, device, project, resource) -> Path:
        """A room home on ``device``."""
        return (
            self.homes[device] / FOOTPRINT_ROOT / "home" / str(project) / str(resource)
        )

    def projects(self, device, project, resource) -> Path:
        """The seat's own conversation directory in a room home on ``device``
        (`device_launch`)."""
        return self.home(device, project, resource).joinpath(
            *carry_files.seat_projects_parts(seat_name(seat_key(AGENT)))
        )

    def room_projects(self, device, project, resource) -> Path:
        """The room's conversation directory, which holds what its seats wrote
        before each kept its own."""
        return self.home(device, project, resource) / ".claude" / "projects"


def _payload(stdin: str) -> dict:
    """What the platform asked a computer to do, from the program it sent."""
    called = stdin.rsplit("main(json.loads(", 1)[1].rsplit("))", 1)[0]
    return json.loads(ast.literal_eval(called))


@pytest.fixture
def bucket(monkeypatch):
    answering = Bucket()
    monkeypatch.setattr(session_carry, "private_storage", lambda: answering.storage)
    yield answering
    answering.close()


def _soon() -> float:
    """A carry's deadline that a test does not reach."""
    return time.monotonic() + 60


def _state_name(project, resource) -> str:
    """How the backend names the seat's runner state in that room home."""
    return state_dir(project, resource, "claude-code", seat_key(AGENT))


def _conversation(projects: Path, sid: str = TOKEN) -> dict[str, bytes]:
    """A conversation written under two working directories, with a subagent's
    transcript, a saved tool result, and the link Claude Code leaves to a
    subagent's original when it resumes; and another conversation beside it."""
    files = {
        f"-work-a/{sid}.jsonl": b'{"type":"user","n":1}\n',
        f"-work-b/{sid}.jsonl": b'{"type":"assistant","n":2}\n',
        f"-work-a/{sid}/subagents/agent-1.jsonl": b'{"type":"user","sub":1}\n',
        f"-work-a/{sid}/tool-results/result-1.txt": b"a long tool result\n",
    }
    for path, data in files.items():
        (projects / path).parent.mkdir(parents=True, exist_ok=True)
        (projects / path).write_bytes(data)
    linked = projects / f"-work-b/{sid}/subagents/agent-1.jsonl"
    linked.parent.mkdir(parents=True, exist_ok=True)
    linked.symlink_to(projects / f"-work-a/{sid}/subagents/agent-1.jsonl")
    files[f"-work-b/{sid}/subagents/agent-1.jsonl"] = files[
        f"-work-a/{sid}/subagents/agent-1.jsonl"
    ]
    (projects / "-work-a/someone-else.jsonl").write_bytes(b"not this one\n")
    return files


def _held(projects: Path) -> dict[str, bytes]:
    return {
        p.relative_to(projects).as_posix(): p.read_bytes()
        for p in projects.rglob("*")
        if p.is_file()
    }


def _ref(project=None):
    return SessionRef(
        project or uuid.uuid4(), uuid.uuid4(), AGENT, harness="claude-code"
    )


def _room_of(projects: Path) -> Path:
    """The room home a seat's conversation directory is in."""
    return projects.parents[4]


async def _carry(computers, session, origin, target):
    return await session_carry.carry(
        computers,
        session,
        TOKEN,
        origin=session_carry.Where(*origin),
        target=session_carry.Where(*target),
        agent=AGENT,
    )


async def test_every_piece_of_the_conversation_arrives_as_it_was(tmp_path, bucket):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    sent = _conversation(computers.projects("old", session.project_id, before))

    assert await _carry(computers, session, ("old", before), ("new", after)) is None

    assert _held(computers.projects("new", session.project_id, after)) == sent


async def test_a_conversation_another_room_already_holds_differently_stays_unchanged(
    tmp_path, bucket
):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))
    there = computers.projects("new", session.project_id, after)
    (there / "-work-a").mkdir(parents=True)
    (there / f"-work-a/{TOKEN}.jsonl").write_bytes(b"other bytes\n")

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED
    assert _held(there) == {f"-work-a/{TOKEN}.jsonl": b"other bytes\n"}


async def test_a_link_out_of_the_room_is_not_followed(tmp_path, bucket):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    projects = computers.projects("old", session.project_id, before)
    _conversation(projects)
    secret = tmp_path / "old" / "secret.txt"
    secret.write_text("the owner's own file")
    (projects / f"-work-a/{TOKEN}/subagents/agent-2.jsonl").symlink_to(secret)

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED
    assert bucket.puts == 0
    assert not computers.projects("new", session.project_id, after).exists()


@contextlib.asynccontextmanager
async def _claude_in(tmp_path: Path, seat: Path):
    """A process that names itself as Claude Code does, working in the seat
    whose config directory is ``seat``, while the block runs."""
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir(exist_ok=True)
    if not claude.exists():
        claude.symlink_to(sys.executable)
    running = subprocess.Popen(
        [str(claude), "-c", "import time; time.sleep(30)"],
        env={**os.environ, "CLAUDE_CONFIG_DIR": str(seat)},
    )
    try:
        # Past its exec: until then the process is still this test's python.
        # Linux names it by its file's name, macOS by its path.
        while (
            Path(
                subprocess.run(
                    ["ps", "-o", "comm=", "-p", str(running.pid)],
                    capture_output=True,
                    text=True,
                ).stdout.strip()
            ).name
            != "claude"
        ):
            await asyncio.sleep(0.05)
        yield
    finally:
        running.kill()
        running.wait()


async def test_a_claude_code_still_writing_it_keeps_it_where_it_is(tmp_path, bucket):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))
    async with _claude_in(
        tmp_path, _seat(computers, "old", session.project_id, before)
    ):
        answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED
    assert bucket.puts == 0


async def test_one_over_the_size_a_carry_takes_is_not_sent(
    tmp_path, bucket, monkeypatch
):
    monkeypatch.setattr(session_carry, "CARRY_MAX_BYTES", 16)
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.TOO_LARGE
    assert bucket.puts == 0


async def test_a_computer_that_is_away_is_not_waited_for(tmp_path, bucket):
    computers = Computers(tmp_path, "old", "new")
    computers.away.add("old")
    session = _ref()

    answer = await _carry(
        computers, session, ("old", str(uuid.uuid4())), ("new", str(uuid.uuid4()))
    )

    assert answer == session_carry.OFFLINE


async def test_a_file_that_did_not_arrive_as_it_left_is_not_laid_down(tmp_path, bucket):
    computers = Computers(tmp_path, "new")
    project, resource = uuid.uuid4(), str(uuid.uuid4())
    key = "carry/test.tar.gz"
    url = await bucket.storage.presign(key, "put_object", 60)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as bundle:
        data = b"changed on the way\n"
        info = tarfile.TarInfo(f"-work-a/{TOKEN}.jsonl")
        info.size = len(data)
        bundle.addfile(info, io.BytesIO(data))
    urllib.request.urlopen(
        urllib.request.Request(url, data=archive.getvalue(), method="PUT")
    ).read()

    with pytest.raises(RuntimeError, match="did not arrive as it was sent"):
        await session_carry._run(
            computers,
            "new",
            {
                "action": "unpack",
                "project": str(project),
                "resource": resource,
                "sid": TOKEN,
                "seat": seat_name(seat_key(AGENT)),
                "state": _state_name(project, resource),
                "max_bytes": session_carry.CARRY_MAX_BYTES,
                "manifest": [
                    {
                        "path": f"-work-a/{TOKEN}.jsonl",
                        "size": 19,
                        "sha256": "0" * 64,
                    }
                ],
                "url": await bucket.storage.presign(key, "get_object", 60),
            },
            _soon(),
        )
    assert not computers.projects("new", project, resource).exists()


def _home(computers, device, project, resource) -> Path:
    return computers.home(device, project, resource)


def _seat(computers, device, project, resource) -> Path:
    """The seat's own Claude Code config directory in that room home."""
    return (
        _home(computers, device, project, resource)
        / FOOTPRINT_ROOT
        / "seats"
        / seat_name(seat_key(AGENT))
        / ".claude"
    )


def _runner_state(computers, device, project, resource) -> Path:
    """Where the seat's runner keeps its state on that computer."""
    named = state_dir(project, resource, "claude-code", seat_key(AGENT))
    return Path(
        named.replace(machine_root(), str(computers.homes[device] / FOOTPRINT_ROOT))
    )


async def _pack_here(computers, device, session, resource, bucket, **overrides):
    """What the computer ``device`` answers a pack with, run in this process
    with that computer's home as ``HOME``."""
    payload = {
        "action": "pack",
        "project": str(session.project_id),
        "resource": resource,
        "room": str(session.topic_id),
        "seat": seat_name(seat_key(AGENT)),
        "state": state_dir(
            session.project_id, resource, "claude-code", seat_key(AGENT)
        ),
        "sid": TOKEN,
        "max_bytes": session_carry.CARRY_MAX_BYTES,
        "budget_s": 60,
        **overrides,
    }
    if "url" not in payload:
        payload["url"] = await bucket.storage.presign(
            "carry/here.tar.gz", "put_object", 60
        )
    return carry_files.pack(payload)


@pytest.fixture
def at_home(monkeypatch):
    """Run a computer's half of a carry in this process, at its home."""

    def enter(computers, device):
        monkeypatch.setenv("HOME", str(computers.homes[device]))
        monkeypatch.setenv("no_proxy", "*")

    return enter


def _segments(projects: Path) -> None:
    """One conversation in two pieces, in two working directories' folders:
    the first written in `-z`, the later one in `-a`, which sorts first."""
    for folder, turn, written in (("-z", 1, 1000), ("-a", 2, 2000)):
        piece = projects / folder / f"{TOKEN}.jsonl"
        piece.parent.mkdir(parents=True)
        piece.write_text(json.dumps({"turn": turn}) + "\n")
        os.utime(piece, (written, written))


def _turns(projects: Path) -> list[int]:
    """The turns of the conversation as Claude Code resumes it there, once the
    executor client has joined its pieces (`release.carry_conversation`)."""
    release.carry_conversation(projects.parent, ["--resume", TOKEN], "/current")
    joined = release.project_dir(projects.parent, "/current") / f"{TOKEN}.jsonl"
    return [json.loads(line)["turn"] for line in joined.read_text().splitlines()]


async def test_pieces_written_in_two_folders_keep_their_order_through_a_carry(
    tmp_path, bucket
):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _segments(computers.projects("old", session.project_id, before))

    assert await _carry(computers, session, ("old", before), ("new", after)) is None

    assert _turns(computers.projects("new", session.project_id, after)) == [1, 2]


async def test_pieces_kept_when_the_room_was_archived_keep_their_order_too(
    tmp_path, bucket
):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    projects = computers.projects("old", session.project_id, before)
    _segments(projects)
    archive = resource_cleanup.retained_transcripts(
        computers.homes["old"], str(session.project_id), str(session.topic_id), before
    )
    resource_cleanup.retain_transcripts(_room_of(projects), archive)
    shutil.rmtree(_room_of(projects))

    assert await _carry(computers, session, ("old", before), ("new", after)) is None

    assert _turns(computers.projects("new", session.project_id, after)) == [1, 2]


async def test_a_conversation_goes_back_after_a_turn_on_the_other_computer(
    tmp_path, bucket
):
    computers = Computers(tmp_path, "a", "b")
    session = _ref()
    resource = str(uuid.uuid4())
    first = computers.projects("a", session.project_id, resource) / "-work"
    first.mkdir(parents=True)
    (first / f"{TOKEN}.jsonl").write_bytes(b'{"turn":1}\n')
    assert await _carry(computers, session, ("a", resource), ("b", resource)) is None
    there = computers.projects("b", session.project_id, resource) / "-work"
    with (there / f"{TOKEN}.jsonl").open("ab") as more:
        more.write(b'{"turn":2}\n')

    back = await _carry(computers, session, ("b", resource), ("a", resource))

    assert back is None
    assert (first / f"{TOKEN}.jsonl").read_bytes() == b'{"turn":1}\n{"turn":2}\n'


async def test_an_empty_transcript_is_not_carried_as_a_conversation(tmp_path, bucket):
    """Claude Code resumes nothing from it (`runner.transcript`)."""
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    folder = computers.projects("old", session.project_id, before) / "-work"
    folder.mkdir(parents=True)
    (folder / f"{TOKEN}.jsonl").touch()

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED


async def test_a_room_archive_kept_in_the_bucket_brings_the_conversation_back(
    tmp_path, bucket
):
    """The room was archived, and the session host's own copy expired since:
    the bucket's copy, kept for good, still holds it."""
    computers = Computers(tmp_path, CENTER)
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    projects = computers.projects(CENTER, session.project_id, before)
    sent = _conversation(projects)
    (projects / f"-work-a/{OTHER}.jsonl").write_bytes(b"another conversation\n")
    archive = tmp_path / "kept.tar.gz"
    resource_cleanup.retain_transcripts(_room_of(projects), archive)
    key = transcripts_key(session.project_id, session.topic_id, before, CENTER)
    bucket.objects[key] = archive.read_bytes()
    shutil.rmtree(_room_of(projects))

    answer = await _carry(computers, session, (CENTER, before), (CENTER, after))

    assert answer is None
    # The archive keeps a link as a link; the file it named arrives itself.
    del sent[f"-work-b/{TOKEN}/subagents/agent-1.jsonl"]
    assert _held(computers.projects(CENTER, session.project_id, after)) == sent


async def test_a_room_archive_another_computer_wrote_is_not_taken(tmp_path, bucket):
    """A room reopened on a laptop whose home is gone: the bucket's archive of
    that generation was written by the session host, so what it holds is the
    session host's conversations, not the laptop's. Nothing is taken from it,
    and the laptop's session starts a new conversation."""
    computers = Computers(tmp_path, CENTER, "laptop")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    projects = computers.projects(CENTER, session.project_id, before)
    _conversation(projects)
    archive = tmp_path / "kept.tar.gz"
    resource_cleanup.retain_transcripts(_room_of(projects), archive)
    bucket.objects[
        transcripts_key(session.project_id, session.topic_id, before, CENTER)
    ] = archive.read_bytes()

    answer = await _carry(computers, session, ("laptop", before), ("laptop", after))

    assert answer == session_carry.FAILED
    assert not computers.projects("laptop", session.project_id, after).exists()


async def test_a_carried_conversation_is_readable_by_its_computers_account_alone(
    tmp_path, bucket
):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))

    assert await _carry(computers, session, ("old", before), ("new", after)) is None

    there = computers.projects("new", session.project_id, after)
    modes = {
        p.relative_to(there).as_posix(): stat.S_IMODE(p.stat().st_mode)
        for p in there.rglob("*")
    }
    assert modes
    assert {
        path: mode
        for path, mode in modes.items()
        if mode != (0o700 if (there / path).is_dir() else 0o600)
    } == {}


async def test_a_link_in_place_of_the_seats_conversations_leads_nowhere(
    tmp_path, bucket
):
    """The new computer's seat has a link where its conversation directory
    goes, as a launch from when seats shared the room's left, or as anything in
    the room could have made it. It is replaced by the seat's own directory, as
    a launch now replaces it; nothing reaches where it pointed."""
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    sent = _conversation(computers.projects("old", session.project_id, before))
    seat = _seat(computers, "new", session.project_id, after)
    seat.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (seat / "projects").symlink_to(elsewhere)

    assert await _carry(computers, session, ("old", before), ("new", after)) is None

    assert list(elsewhere.iterdir()) == []
    assert not (seat / "projects").is_symlink()
    assert _held(computers.projects("new", session.project_id, after)) == sent


async def test_a_link_to_another_conversation_in_the_room_is_not_carried(
    tmp_path, bucket
):
    """The room's seats share one tree of conversations: a link in this one
    may not take another's transcript along."""
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    projects = computers.projects("old", session.project_id, before)
    _conversation(projects)
    (projects / f"-work-a/{OTHER}.jsonl").write_bytes(b"another seat's words\n")
    (projects / f"-work-a/{TOKEN}/subagents/agent-2.jsonl").symlink_to(
        projects / f"-work-a/{OTHER}.jsonl"
    )

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED
    assert bucket.puts == 0


async def test_a_linked_folder_on_the_new_computer_receives_nothing(tmp_path, bucket):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))
    there = computers.projects("new", session.project_id, after)
    there.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (there / "-work-a").symlink_to(outside)

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED
    assert list(outside.iterdir()) == []
    assert _held(there) == {}


async def test_a_file_that_appears_while_it_is_laid_down_is_not_overwritten(
    tmp_path, bucket, at_home, monkeypatch
):
    """Something writes the transcript's path between the check that nothing
    is there and the moment the carried one would go there."""
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))
    key = "carry/race.tar.gz"
    packed = await session_carry._run(
        computers,
        "old",
        {
            "action": "pack",
            "project": str(session.project_id),
            "resource": before,
            "seat": seat_name(seat_key(AGENT)),
            "state": state_dir(
                session.project_id, before, "claude-code", seat_key(AGENT)
            ),
            "sid": TOKEN,
            "max_bytes": session_carry.CARRY_MAX_BYTES,
            "url": await bucket.storage.presign(key, "put_object", 60),
        },
        _soon(),
    )
    payload = {
        "action": "unpack",
        "project": str(session.project_id),
        "resource": after,
        "sid": TOKEN,
        "seat": seat_name(seat_key(AGENT)),
        "state": _state_name(session.project_id, after),
        "budget_s": 60,
        "max_bytes": session_carry.CARRY_MAX_BYTES,
        "manifest": packed["manifest"],
        "url": await bucket.storage.presign(key, "get_object", 60),
    }
    planted: list[str] = []

    def writer_first(real):
        def move(source, destination, *args, **kwargs):
            if not planted and Path(destination).name == f"{TOKEN}.jsonl":
                folder = kwargs.get("dst_dir_fd")
                descriptor = os.open(
                    destination,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                    **({"dir_fd": folder} if folder is not None else {}),
                )
                os.write(descriptor, b"written meanwhile\n")
                os.close(descriptor)
                planted.append(Path(destination).name)
            return real(source, destination, *args, **kwargs)

        return move

    monkeypatch.setattr(os, "link", writer_first(os.link))
    monkeypatch.setattr(os, "replace", writer_first(os.replace))
    at_home(computers, "new")

    with pytest.raises(OSError):
        carry_files.unpack(payload)

    monkeypatch.undo()
    assert planted
    assert list(
        _held(computers.projects("new", session.project_id, after)).values()
    ) == [b"written meanwhile\n"]


async def test_a_runner_holding_the_seat_keeps_the_conversation_where_it_is(
    tmp_path, bucket
):
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))
    state = _runner_state(computers, "old", session.project_id, before)
    state.mkdir(parents=True)
    with (state / "runner.lock").open("a") as lock:
        # As a runner holds it for as long as it lives (`Runner.claim`).
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED
    assert bucket.puts == 0


async def test_a_claude_code_that_starts_while_it_is_read_keeps_it_where_it_is(
    tmp_path, bucket, at_home, monkeypatch
):
    computers = Computers(tmp_path, "old")
    session = _ref()
    before = str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))
    # The seat's processes, each time they are looked for: none, then one.
    looks = iter([[], [4242]])
    monkeypatch.setattr(carry_files, "still_running", lambda _seat: next(looks, [4242]))
    at_home(computers, "old")

    answer = await _pack_here(computers, "old", session, before, bucket)

    assert "manifest" not in answer
    assert bucket.puts == 0


async def test_on_windows_a_conversation_is_not_sent(
    tmp_path, bucket, at_home, monkeypatch
):
    """There a Claude Code a runner left behind is found by nothing."""
    computers = Computers(tmp_path, "old")
    session = _ref()
    before = str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))
    url = await bucket.storage.presign("carry/here.tar.gz", "put_object", 60)
    at_home(computers, "old")
    monkeypatch.setattr(sys, "platform", "win32")

    answer = await _pack_here(computers, "old", session, before, bucket, url=url)

    monkeypatch.undo()
    assert "manifest" not in answer
    assert bucket.puts == 0


async def test_a_conversation_over_the_cap_is_refused_before_it_is_read(
    tmp_path, bucket, at_home
):
    computers = Computers(tmp_path, "old")
    session = _ref()
    before = str(uuid.uuid4())
    folder = computers.projects("old", session.project_id, before) / "-work"
    folder.mkdir(parents=True)
    (folder / f"{TOKEN}.jsonl").write_bytes(b"a" * (8 * 1024 * 1024))
    url = await bucket.storage.presign("carry/here.tar.gz", "put_object", 60)
    at_home(computers, "old")

    tracemalloc.start()
    try:
        answer = await _pack_here(
            computers, "old", session, before, bucket, url=url, max_bytes=16384
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert "too_large" in answer
    assert peak < 1024 * 1024
    assert bucket.puts == 0


class _Zeros:
    def __init__(self, size: int) -> None:
        self.left = size

    def read(self, n: int = -1) -> bytes:
        n = self.left if n < 0 else min(n, self.left)
        self.left -= n
        return b"\0" * n


async def test_an_archive_that_unpacks_past_the_cap_lays_nothing_down(tmp_path, bucket):
    """A few kilobytes in the bucket that decompress to far more than a carry
    takes: the computer it reaches stops reading."""
    computers = Computers(tmp_path, "new")
    project, resource = uuid.uuid4(), str(uuid.uuid4())
    size = 16 * 1024 * 1024
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as bundle:
        info = tarfile.TarInfo(f"-work-a/{TOKEN}.jsonl")
        info.size = size
        bundle.addfile(info, _Zeros(size))
    digest = hashlib.sha256()
    for _ in range(size // (1 << 20)):
        digest.update(b"\0" * (1 << 20))
    key = "carry/bomb.tar.gz"
    bucket.objects[key] = archive.getvalue()

    with pytest.raises(RuntimeError):
        await session_carry._run(
            computers,
            "new",
            {
                "action": "unpack",
                "project": str(project),
                "resource": resource,
                "sid": TOKEN,
                "seat": seat_name(seat_key(AGENT)),
                "state": _state_name(project, resource),
                "max_bytes": 1024 * 1024,
                "manifest": [
                    {
                        "path": f"-work-a/{TOKEN}.jsonl",
                        "size": size,
                        "sha256": digest.hexdigest(),
                    }
                ],
                "url": await bucket.storage.presign(key, "get_object", 60),
            },
            _soon(),
        )
    assert _held(computers.projects("new", project, resource)) == {}


def _archive(files: dict[str, bytes]) -> tuple[bytes, list[dict]]:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as bundle:
        for path, data in files.items():
            info = tarfile.TarInfo(path)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    manifest = [
        {"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for path, data in files.items()
    ]
    return out.getvalue(), manifest


class _Sender(Computers):
    """Computer "old" answers a pack with any archive and manifest it likes,
    as a connector that is not ours could."""

    def __init__(self, root: Path, files: dict[str, bytes], padding: int = 0) -> None:
        super().__init__(root, "old", "new")
        self.files = files
        #: Bytes after the archive's end, which no reader of it gets to.
        self.padding = padding

    async def exec(self, device_id, argv, *, stdin=None, **kwargs):
        if device_id != "old" or stdin is None:
            return await super().exec(device_id, argv, stdin=stdin, **kwargs)
        payload = _payload(stdin)
        self.asked.append((device_id, payload["action"]))
        archive, manifest = _archive(self.files)
        archive += b"\0" * self.padding
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        await asyncio.to_thread(
            lambda: opener.open(
                urllib.request.Request(payload["url"], data=archive, method="PUT")
            ).read()
        )
        answer = {
            "manifest": manifest,
            "sent": {"size": len(archive), "md5": hashlib.md5(archive).hexdigest()},
        }
        return {"exit": 0, "stdout": json.dumps(answer), "stderr": ""}


@pytest.mark.parametrize(
    "files",
    [
        {f"-a/{TOKEN}.jsonl": b"mine\n", f"-a/{OTHER}.jsonl": b"planted\n"},
        {f"-a/{TOKEN}.jsonl": b"mine\n", f"-a/{OTHER}/subagents/x.jsonl": b"x\n"},
        {f"-a/{TOKEN}.jsonl": b"mine\n", f"-A/{TOKEN}.jsonl": b"one file twice\n"},
        {f"deeper/-a/{TOKEN}.jsonl": b"mine\n"},
        {f"-a/{TOKEN}/subagents/agent-1.jsonl": b"nothing to resume\n"},
        {f"-a/{TOKEN}.jsonl": b""},
    ],
    ids=[
        "another conversation",
        "another conversation's subagents",
        "one file under two names",
        "not in a working directory's folder",
        "no transcript",
        "an empty transcript",
    ],
)
async def test_a_computer_receives_nothing_but_the_conversation_it_was_told_of(
    tmp_path, bucket, files
):
    computers = _Sender(tmp_path, files)
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED
    assert _held(computers.projects("new", session.project_id, after)) == {}


# --- going back to where it was -----------------------------------------------


async def _went_on_elsewhere(computers, session, resource) -> Path:
    """Turn 1 on computer "a" in working directory ``-work``, carried to "b",
    where turn 2 is added: "a"'s transcript, as it stands."""
    first = computers.projects("a", session.project_id, resource) / "-work"
    first.mkdir(parents=True)
    (first / f"{TOKEN}.jsonl").write_bytes(b'{"turn":1}\n')
    assert await _carry(computers, session, ("a", resource), ("b", resource)) is None
    there = computers.projects("b", session.project_id, resource) / "-work"
    with (there / f"{TOKEN}.jsonl").open("ab") as more:
        more.write(b'{"turn":2}\n')
    return first / f"{TOKEN}.jsonl"


async def test_a_runner_on_the_computer_it_returns_to_keeps_its_transcript_as_it_is(
    tmp_path, bucket
):
    """The seat's runner on "a" is alive and may write its transcript at any
    moment: nothing is laid over or onto it meanwhile."""
    computers = Computers(tmp_path, "a", "b")
    session = _ref()
    resource = str(uuid.uuid4())
    transcript = await _went_on_elsewhere(computers, session, resource)
    state = _runner_state(computers, "a", session.project_id, resource)
    state.mkdir(parents=True, exist_ok=True)
    with (state / "runner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        back = await _carry(computers, session, ("b", resource), ("a", resource))

    assert back == session_carry.FAILED
    assert transcript.read_bytes() == b'{"turn":1}\n'


async def test_a_claude_code_on_the_computer_it_returns_to_keeps_its_transcript_too(
    tmp_path, bucket
):
    """A Claude Code a runner of the seat left behind on "a" may still write
    there."""
    computers = Computers(tmp_path, "a", "b")
    session = _ref()
    resource = str(uuid.uuid4())
    transcript = await _went_on_elsewhere(computers, session, resource)
    async with _claude_in(
        tmp_path, _seat(computers, "a", session.project_id, resource)
    ):
        back = await _carry(computers, session, ("b", resource), ("a", resource))

    assert back == session_carry.FAILED
    assert transcript.read_bytes() == b'{"turn":1}\n'


async def test_a_return_that_cannot_finish_leaves_the_transcript_as_it_was(
    tmp_path, bucket, at_home, monkeypatch
):
    """The transcript there goes on with the arriving turn, then a file of the
    conversation turns up where another arriving one goes: the turn added is
    taken off again, and the file that turned up stays."""
    computers = Computers(tmp_path, "a", "b")
    session = _ref()
    resource = str(uuid.uuid4())
    transcript = await _went_on_elsewhere(computers, session, resource)
    subagent = computers.projects("b", session.project_id, resource) / (
        f"-work/{TOKEN}/subagents/agent-1.jsonl"
    )
    subagent.parent.mkdir(parents=True)
    subagent.write_bytes(b'{"sub":1}\n')
    written = transcript.stat().st_mtime_ns
    key = "carry/back.tar.gz"
    packed = await session_carry._run(
        computers,
        "b",
        {
            "action": "pack",
            "project": str(session.project_id),
            "resource": resource,
            "seat": seat_name(seat_key(AGENT)),
            "state": _state_name(session.project_id, resource),
            "sid": TOKEN,
            "max_bytes": session_carry.CARRY_MAX_BYTES,
            "url": await bucket.storage.presign(key, "put_object", 60),
        },
        _soon(),
    )
    real = os.link

    def meanwhile(source, destination, *args, **kwargs):
        if destination == "agent-1.jsonl":
            folder = kwargs["dst_dir_fd"]
            descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT, dir_fd=folder)
            os.write(descriptor, b"written meanwhile\n")
            os.close(descriptor)
        return real(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "link", meanwhile)
    at_home(computers, "a")

    with pytest.raises(OSError):
        carry_files.unpack(
            {
                "action": "unpack",
                "project": str(session.project_id),
                "resource": resource,
                "sid": TOKEN,
                "seat": seat_name(seat_key(AGENT)),
                "state": _state_name(session.project_id, resource),
                "budget_s": 60,
                "max_bytes": session_carry.CARRY_MAX_BYTES,
                "manifest": packed["manifest"],
                "url": await bucket.storage.presign(key, "get_object", 60),
            }
        )

    monkeypatch.undo()
    assert transcript.read_bytes() == b'{"turn":1}\n'
    assert transcript.stat().st_mtime_ns == written
    assert (transcript.parent / f"{TOKEN}/subagents/agent-1.jsonl").read_bytes() == (
        b"written meanwhile\n"
    )


async def test_a_conversation_resumed_elsewhere_under_another_folder_goes_back_whole(
    tmp_path, bucket
):
    """Turn 1 on "a"; "b" resumes it in another working directory and adds
    turn 2; back on "a", it resumes with turns 1 and 2, each once."""
    computers = Computers(tmp_path, "a", "b")
    session = _ref()
    resource = str(uuid.uuid4())
    here = computers.projects("a", session.project_id, resource)
    first = release.project_dir(here.parent, "/cwd-a") / f"{TOKEN}.jsonl"
    first.parent.mkdir(parents=True)
    first.write_text(json.dumps({"turn": 1}) + "\n")
    assert await _carry(computers, session, ("a", resource), ("b", resource)) is None
    seat = _seat(computers, "b", session.project_id, resource)
    release.carry_conversation(seat, ["--resume", TOKEN], "/cwd-b")
    with (release.project_dir(seat, "/cwd-b") / f"{TOKEN}.jsonl").open("a") as more:
        more.write(json.dumps({"turn": 2}) + "\n")

    back = await _carry(computers, session, ("b", resource), ("a", resource))

    assert back is None
    assert _turns(here) == [1, 2]


async def test_a_runner_that_starts_while_the_conversation_is_read_cannot_take_the_seat(
    tmp_path, bucket, at_home, monkeypatch
):
    """The seat never had a runner on this computer: one starting while its
    conversation is read finds the seat taken."""
    computers = Computers(tmp_path, "old")
    session = _ref()
    before = str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))
    state = _runner_state(computers, "old", session.project_id, before)
    claimed: list[bool] = []
    runners: list[Runner] = []

    def a_runner_starts(_seat):
        if not claimed:
            runner = Runner(state)
            runners.append(runner)
            try:
                runner.claim()
            except BlockingIOError:
                claimed.append(False)
            else:
                claimed.append(True)
        return []

    monkeypatch.setattr(carry_files, "still_running", a_runner_starts)
    at_home(computers, "old")
    try:
        await _pack_here(computers, "old", session, before, bucket)
    finally:
        for runner in runners:
            runner.journal.connection.close()
            if runner.lock is not None:
                runner.lock.close()

    assert claimed == [False]


# --- what the bucket hands on --------------------------------------------------


class _Resender(Computers):
    """Computer "old" packs as ours does, then writes other bytes through the
    URL it was handed while "new" is being told to fetch."""

    def __init__(self, root: Path) -> None:
        super().__init__(root, "old", "new")
        self.sent_to = ""

    async def exec(self, device_id, argv, *, stdin=None, **kwargs):
        payload = _payload(stdin) if stdin is not None else {}
        if payload.get("action") == "pack":
            self.sent_to = payload["url"]
        elif payload.get("action") == "unpack" and self.sent_to:
            other, _ = _archive({f"-work-a/{TOKEN}.jsonl": b'{"other":1}\n'})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            again = urllib.request.Request(self.sent_to, data=other, method="PUT")
            await asyncio.to_thread(lambda: opener.open(again).read())
        return await super().exec(device_id, argv, stdin=stdin, **kwargs)


async def test_what_the_sender_writes_after_it_was_checked_does_not_reach_the_receiver(
    tmp_path, bucket
):
    computers = _Resender(tmp_path)
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    sent = _conversation(computers.projects("old", session.project_id, before))

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer is None
    assert _held(computers.projects("new", session.project_id, after)) == sent


async def test_an_upload_larger_than_a_carry_is_neither_handed_on_nor_kept(
    tmp_path, bucket, monkeypatch
):
    monkeypatch.setattr(session_carry, "CARRY_MAX_BYTES", 1024)
    computers = _Sender(
        tmp_path,
        {f"-a/{TOKEN}.jsonl": b"mine\n"},
        padding=carry_files.FRAMING_BYTES + 2048,
    )
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())

    answer = await _carry(computers, session, ("old", before), ("new", after))

    assert answer == session_carry.FAILED
    assert ("new", "unpack") not in computers.asked
    assert [
        key
        for key, body in bucket.objects.items()
        if len(body) > 1024 + carry_files.FRAMING_BYTES
    ] == []


# --- the carry's time --------------------------------------------------------


class _SlowLink(Computers):
    """Computer "new" fetches the carry over a link that takes ``delay``
    seconds to start answering, and nothing stops its command at the exec's
    timeout: only the carry itself can stop laying files down."""

    def __init__(self, root: Path, delay: float) -> None:
        super().__init__(root, "old", "new")
        self.delay = delay
        self.finished = threading.Event()

    async def exec(self, device_id, argv, *, stdin=None, **kwargs):
        if device_id == "new" and stdin is not None:
            stdin = stdin.replace(
                "\nmain(json.loads(",
                "\nimport time as _clock\n_fetch = _download\n"
                "def _download(*args):\n"
                f"    _clock.sleep({self.delay})\n"
                "    return _fetch(*args)\n"
                "main(json.loads(",
            )
        return await super().exec(device_id, argv, stdin=stdin, **kwargs)

    def run_here(self, device_id, argv, stdin, timeout, env) -> dict:
        if device_id != "new":
            return super().run_here(device_id, argv, stdin, timeout, env)
        try:
            return super().run_here(device_id, argv, stdin, None, env)
        finally:
            self.finished.set()


async def test_a_conversation_that_arrives_after_the_carry_gave_up_is_not_laid_down(
    tmp_path, bucket, monkeypatch
):
    """By then the session started a new conversation."""
    monkeypatch.setattr(session_carry, "CARRY_TIMEOUT_S", 6.0)
    monkeypatch.setattr(session_carry, "MACHINE_MARGIN_S", 1.0)
    computers = _SlowLink(tmp_path, delay=6.0)
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(computers.projects("old", session.project_id, before))

    answer = await _carry(computers, session, ("old", before), ("new", after))
    assert await asyncio.to_thread(computers.finished.wait, 20)

    assert answer == session_carry.FAILED
    assert _held(computers.projects("new", session.project_id, after)) == {}


async def test_reading_a_room_archive_stops_once_the_carry_gives_up(
    tmp_path, bucket, monkeypatch
):
    """The bucket's archive of the room arrives slowly: the backend stops
    reading it when the carry runs out of time, and sends nothing on."""
    monkeypatch.setattr(session_carry, "CARRY_TIMEOUT_S", 3.0)
    monkeypatch.setattr(session_carry, "MACHINE_MARGIN_S", 1.0)
    computers = Computers(tmp_path, CENTER)
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    projects = computers.projects(CENTER, session.project_id, before)
    (projects / "-work").mkdir(parents=True)
    # Random bytes: the archive stays as large as they are.
    (projects / f"-work/{TOKEN}.jsonl").write_bytes(os.urandom(1 << 20))
    archive = tmp_path / "kept.tar.gz"
    resource_cleanup.retain_transcripts(_room_of(projects), archive)
    key = transcripts_key(session.project_id, session.topic_id, before, CENTER)
    bucket.objects[key] = archive.read_bytes()
    shutil.rmtree(_room_of(projects))
    # About five seconds to read whole.
    bucket.trickle = 0.02

    answer = await _carry(computers, session, (CENTER, before), (CENTER, after))
    assert await asyncio.to_thread(bucket.answered.wait, 20)

    assert answer == session_carry.FAILED
    [(read, served, size)] = bucket.served
    assert read == key
    assert served < size
    assert bucket.puts == 0


# --- through the channel ------------------------------------------------------


@pytest.fixture
def room(client):
    project = post_project(client, json={"name": "Carried"}, owner="alice").json()[
        "data"
    ]
    topic = client.post(
        "/topics",
        json={"project_id": project["id"], "title": "Work"},
        headers=session_auth_headers("alice"),
    ).json()["data"]
    return uuid.UUID(project["id"]), uuid.UUID(topic["id"])


def _central(client, computers, monkeypatch) -> CentralChannel:
    monkeypatch.setattr(settings, "agent_session_device_id", CENTER)
    return CentralChannel(
        DeviceChannel(hub=computers, session_factory=client.test_request_factory)
    )


def _start(client, central, session):
    async def start():
        precheck = await central.precheck(session, needs_place=False)
        token = mint_session_token(
            session.project_id, session.topic_id, precheck.agent_handle
        )
        async with central.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            return prepared

    return client.portal.call(start)


async def _reopened(client, central, project, topic) -> tuple[str, str]:
    """The room's seat had conversation ``TOKEN`` on the session host, and the
    room was archived and reopened: a new generation, with a new home there."""
    async with client.test_factory() as db:
        room = await db.get(Topic, topic)
        before = str(room.resource_id or room.id)
        sessions = AgentSessionService(db)
        await sessions.remember(
            conversation_id=topic,
            agent_handle=AGENT,
            resume_token=TOKEN,
            harness="claude-code",
            generation=0,
        )
        await remember_place(
            db,
            conversation_id=topic,
            agent_handle=AGENT,
            environment=None,
            runtime_location={
                "device_id": CENTER,
                "resource_id": before,
                "channel": central.name,
                "runtime": {"agent_handle": AGENT, "state": "/somewhere"},
            },
            harness="claude-code",
        )
        room.resource_id = uuid.uuid4()
        await sessions.reopen_room(topic)
        await db.commit()
        return before, str(room.resource_id)


def _told(client, topic) -> list[dict]:
    blocks = client.get(
        f"/topics/{topic}/blocks", headers=session_auth_headers("alice")
    ).json()["data"]["data"]
    return [
        b
        for b in blocks
        if (b.get("meta") or {}).get("event_type") == "conversation_not_carried"
    ]


async def _continues(client, topic) -> str | None:
    async with client.test_factory() as db:
        return (
            await AgentSessionService(db).continuation(
                topic, AGENT, harness="claude-code", generation=0
            )
        ).resume


async def test_a_reopened_room_goes_on_with_its_conversation(
    client, room, tmp_path, bucket, monkeypatch
):
    project, topic = room
    computers = Computers(tmp_path, CENTER)
    central = _central(client, computers, monkeypatch)
    before, after = await _reopened(client, central, project, topic)
    sent = _conversation(computers.projects(CENTER, project, before))

    started = _start(
        client, central, SessionRef(project, topic, AGENT, harness="claude-code")
    )

    assert started.retired is None
    assert _held(computers.projects(CENTER, project, after)) == sent
    assert await _continues(client, topic) == TOKEN
    assert _told(client, topic) == []


async def test_a_reopened_room_whose_conversation_is_gone_starts_a_new_one_and_says_so(
    client, room, tmp_path, bucket, monkeypatch
):
    project, topic = room
    computers = Computers(tmp_path, CENTER)
    central = _central(client, computers, monkeypatch)
    await _reopened(client, central, project, topic)

    started = _start(
        client, central, SessionRef(project, topic, AGENT, harness="claude-code")
    )

    assert started.retired == TOKEN
    assert await _continues(client, topic) is None
    told = _told(client, topic)
    assert len(told) == 1
    assert told[0]["meta"]["i18n"]["content"]["key"] == "conversationNotCarriedReopened"


async def test_a_conversation_on_a_computer_that_is_away_starts_anew_at_once(
    client, room, tmp_path, bucket, monkeypatch
):
    """Back on the project's model after a member's own login ran it on their
    laptop, which is away now: no wait for it."""
    project, topic = room
    computers = Computers(tmp_path, CENTER, "laptop")
    computers.away.add("laptop")
    central = _central(client, computers, monkeypatch)
    async with client.test_factory() as db:
        room_row = await db.get(Topic, topic)
        resource = str(room_row.resource_id or room_row.id)
        await AgentSessionService(db).remember(
            conversation_id=topic,
            agent_handle=AGENT,
            resume_token=TOKEN,
            harness="claude-code",
            generation=0,
        )
        await remember_place(
            db,
            conversation_id=topic,
            agent_handle=AGENT,
            environment=None,
            runtime_location={
                "device_id": "laptop",
                "resource_id": resource,
                "channel": "owner",
                "runtime": {"agent_handle": AGENT, "state": "/somewhere"},
            },
            harness="claude-code",
        )
        await db.commit()

    started = _start(
        client, central, SessionRef(project, topic, AGENT, harness="claude-code")
    )

    assert started.device_id == CENTER
    assert started.retired == TOKEN
    told = _told(client, topic)
    assert [b["meta"]["i18n"]["content"]["key"] for b in told] == [
        "conversationNotCarriedOffline"
    ]


async def test_a_conversation_arrives_in_the_seats_own_directory_not_the_rooms(
    tmp_path, bucket
):
    """On a computer where the seat has not run yet, the conversation goes
    into the seat's own directory, which no other seat of the room reads, and
    nothing of it into the room's."""
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    sent = _conversation(computers.projects("old", session.project_id, before))

    assert await _carry(computers, session, ("old", before), ("new", after)) is None

    own = computers.projects("new", session.project_id, after)
    assert not own.is_symlink()
    assert _held(own) == sent
    room = computers.room_projects("new", session.project_id, after)
    assert not room.exists() or _held(room) == {}


async def test_a_conversation_still_in_the_rooms_directory_is_carried_too(
    tmp_path, bucket
):
    """A conversation written before seats kept their own is still in the
    room's directory until its seat goes on with it: it is carried from
    there, into the seat's own directory."""
    computers = Computers(tmp_path, "old", "new")
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    sent = _conversation(computers.room_projects("old", session.project_id, before))

    assert await _carry(computers, session, ("old", before), ("new", after)) is None

    assert _held(computers.projects("new", session.project_id, after)) == sent


async def test_a_room_archive_gives_only_this_seats_conversation(tmp_path, bucket):
    """The room's archive in the bucket holds every seat's conversations: only
    this seat's are taken out of it, never another seat's with the same id."""
    computers = Computers(tmp_path, CENTER)
    session = _ref()
    before, after = str(uuid.uuid4()), str(uuid.uuid4())
    projects = computers.projects(CENTER, session.project_id, before)
    sent = _conversation(projects)
    other = _room_of(projects) / ".cheese/seats/someone-else/.claude/projects"
    (other / "-work-z").mkdir(parents=True)
    (other / f"-work-z/{TOKEN}.jsonl").write_bytes(b'{"type":"user","seat":"other"}\n')
    archive = tmp_path / "kept.tar.gz"
    resource_cleanup.retain_transcripts(_room_of(projects), archive)
    bucket.objects[
        transcripts_key(session.project_id, session.topic_id, before, CENTER)
    ] = archive.read_bytes()
    shutil.rmtree(_room_of(projects))

    assert await _carry(computers, session, (CENTER, before), (CENTER, after)) is None

    del sent[f"-work-b/{TOKEN}/subagents/agent-1.jsonl"]
    assert _held(computers.projects(CENTER, session.project_id, after)) == sent
