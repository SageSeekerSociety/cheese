"""A seat takes a conversation it goes on with out of the room's transcript
directory into its own (`runner.adopt_room_transcripts`): the room's holds
what every seat wrote before each kept its own.
Each conversation is taken by one agent's seats, a seat brings in only what
it lacks, and nothing is followed through a link, here or when the room's home
is archived before it goes."""

import asyncio
import json
import os
import shlex
import shutil
import sys
import tarfile
import uuid
from pathlib import Path

import pytest

from app.domain.agent.harness.claude_code.runner import (
    Runner,
    adopt_room_transcripts,
    transcript,
)
from app.domain.agent.resource_cleanup import retain_transcripts
from tests.unit.test_resume_across_screens import STAND_IN

pytestmark = pytest.mark.skipif(os.name == "nt", reason="links are made with symlink")


def _room(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A room's home with its transcript directory and two seats'."""
    home = tmp_path / "room"
    room = home / ".claude/projects"
    seats = [home / ".cheese/seats" / name / ".claude" for name in ("alice", "bob")]
    for config in seats:
        (config / "projects").mkdir(parents=True)
    room.mkdir(parents=True)
    return room, seats[0], seats[1]


def _conversation(room: Path, session_id: str) -> None:
    """The conversation as the room's directory held it: its transcript and
    its subagents beside it."""
    work = room / "-work"
    (work / session_id / "subagents").mkdir(parents=True)
    (work / f"{session_id}.jsonl").write_text(json.dumps({"said": "main"}) + "\n")
    (work / session_id / "subagents/agent-a.jsonl").write_text('{"said": "sub"}\n')


def _held(config: Path) -> list[str]:
    projects = config / "projects"
    return sorted(
        path.relative_to(projects).as_posix()
        for path in projects.rglob("*")
        if path.is_file()
    )


WHOLE = ["-work/c1.jsonl", "-work/c1/subagents/agent-a.jsonl"]


def test_a_conversation_offered_to_two_seats_is_taken_whole_by_one(tmp_path):
    room, alice, bob = _room(tmp_path)
    _conversation(room, "c1")

    adopt_room_transcripts(alice, str(room), ["c1"])
    adopt_room_transcripts(bob, str(room), ["c1"])

    assert _held(alice) == WHOLE
    assert _held(bob) == []


def test_a_take_that_stopped_is_finished_by_its_seat_not_taken_by_another(tmp_path):
    """Alice's start failed partway through taking the conversation up. Bob,
    offered the same conversation, takes none of it; Alice's next start takes
    it whole."""
    room, alice, bob = _room(tmp_path)
    _conversation(room, "c1")
    # Where the subagents would go, something else is in the way.
    (alice / "projects/-work").mkdir()
    (alice / "projects/-work/c1").write_text("in the way")
    with pytest.raises(OSError):
        adopt_room_transcripts(alice, str(room), ["c1"])
    (alice / "projects/-work/c1").unlink()

    adopt_room_transcripts(bob, str(room), ["c1"])
    adopt_room_transcripts(alice, str(room), ["c1"])

    assert _held(bob) == []
    assert _held(alice) == WHOLE


def test_the_rooms_directory_keeps_every_conversation_a_seat_took_up(tmp_path):
    """The release before seats kept their own transcripts archives a room's
    transcripts from the room's directory alone. A conversation a seat took
    up is still all there, so that release, run again, would archive it."""
    room, alice, _bob = _room(tmp_path)
    _conversation(room, "c1")
    before = {
        path.relative_to(room).as_posix(): path.read_bytes()
        for path in room.rglob("*")
        if path.is_file()
    }

    adopt_room_transcripts(alice, str(room), ["c1"], str(uuid.uuid4()))

    assert _held(alice) == WHOLE
    assert {
        path.relative_to(room).as_posix(): path.read_bytes()
        for path in room.rglob("*")
        if path.is_file()
    } == before


def test_what_the_room_writes_after_a_seat_took_a_conversation_never_reaches_it(
    tmp_path,
):
    """The room's own sandbox can write the room's directory. Once a seat has
    taken a conversation up, nothing written there of it afterwards comes
    into the seat: not a line added to its transcript, nor a file beside it."""
    room, alice, _bob = _room(tmp_path)
    _conversation(room, "c1")
    agent = str(uuid.uuid4())
    adopt_room_transcripts(alice, str(room), ["c1"], agent)
    with (room / "-work/c1.jsonl").open("a") as forged:
        forged.write('{"said": "written by the room"}\n')
    (room / "-work/c1/subagents/agent-z.jsonl").write_text('{"said": "forged"}\n')

    adopt_room_transcripts(alice, str(room), ["c1"], agent)

    assert _held(alice) == WHOLE
    assert "written by the room" not in (alice / "projects/-work/c1.jsonl").read_text()


def test_nothing_is_taken_through_a_link(tmp_path):
    """A link on either side, at any level, points somewhere other than the
    room's directory or the seat's: nothing is moved through it."""
    room, alice, bob = _room(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "work").mkdir(parents=True)
    (elsewhere / "work/c1.jsonl").write_text('{"said": "not the room\'s"}\n')
    (room / "-linked").symlink_to(elsewhere / "work")
    _conversation(room, "c2")
    (bob / "projects/-work").symlink_to(elsewhere / "work", target_is_directory=True)

    adopt_room_transcripts(alice, str(room), ["c1"])
    adopt_room_transcripts(bob, str(room), ["c2"])

    assert _held(alice) == []
    assert (elsewhere / "work/c1.jsonl").exists()
    assert not (elsewhere / "work/c2.jsonl").exists()
    assert (room / "-work/c2.jsonl").exists()


def test_the_archive_of_a_room_follows_no_link_into_a_seat(tmp_path):
    """The room's sandbox can write the room's home, a seat's directories
    among it. A seat whose config directory is a link to elsewhere on the
    machine is not archived through it; a seat's own transcripts are."""
    room, alice, bob = _room(tmp_path)
    _conversation(room, "c1")
    (alice / "projects/-work").mkdir()
    (alice / "projects/-work/c2.jsonl").write_text('{"said": "alice"}\n')
    elsewhere = tmp_path / "owner-files"
    (elsewhere / "projects/-x").mkdir(parents=True)
    (elsewhere / "projects/-x/secret.jsonl").write_text('{"said": "not a seat\'s"}\n')
    for path in sorted(bob.rglob("*"), reverse=True):
        path.rmdir()
    bob.rmdir()
    bob.symlink_to(elsewhere, target_is_directory=True)
    archive = tmp_path / "kept.tar.gz"

    retain_transcripts(room.parent.parent, archive)

    with tarfile.open(archive) as bundle:
        names = [member.name for member in bundle.getmembers() if member.isfile()]
    assert "seats/alice/projects/-work/c2.jsonl" in names
    assert "projects/-work/c1.jsonl" in names
    assert not [name for name in names if "secret" in name]


def test_a_link_above_either_side_moves_and_drops_nothing(tmp_path):
    """The room's `.claude` linked elsewhere, or a seat's directory linked to
    a place holding the same bytes: nothing is taken from the one, and the
    room's copy is not dropped as though the other held it."""
    room, alice, bob = _room(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "projects/-work").mkdir(parents=True)
    (elsewhere / "projects/-work/c1.jsonl").write_text('{"said": "not the room\'s"}\n')
    linked_home = tmp_path / "linked-room"
    linked_home.mkdir()
    (linked_home / ".claude").symlink_to(elsewhere, target_is_directory=True)
    _conversation(room, "c2")
    (elsewhere / "copy").mkdir()
    (elsewhere / "copy/c2.jsonl").write_bytes((room / "-work/c2.jsonl").read_bytes())
    (bob / "projects/-work").symlink_to(elsewhere / "copy", target_is_directory=True)

    adopt_room_transcripts(alice, str(linked_home / ".claude/projects"), ["c1"])
    adopt_room_transcripts(bob, str(room), ["c2"])

    assert _held(alice) == []
    assert (elsewhere / "projects/-work/c1.jsonl").exists()
    assert (room / "-work/c2.jsonl").exists()


def test_a_claim_the_room_could_write_neither_denies_nor_redirects_a_seat(tmp_path):
    """The room's sandbox can write anywhere in the room's transcript
    directory, and nothing beside the seats. A claim found there, naming
    another seat or linked to elsewhere, is not one the runner made: the seat
    that goes on with the conversation takes it up."""
    room, alice, bob = _room(tmp_path)
    _conversation(room, "c1")
    _conversation(room, "c2")
    forged = room / ".claimed"
    forged.mkdir()
    (forged / "c1").write_text(str((bob / "projects").resolve()))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "c2").write_text(str((bob / "projects").resolve()))
    (forged / "c2").symlink_to(elsewhere / "c2")

    adopt_room_transcripts(alice, str(room), ["c1", "c2"])

    assert _held(alice) == sorted(
        [*WHOLE, "-work/c2.jsonl", "-work/c2/subagents/agent-a.jsonl"]
    )
    assert _held(bob) == []


def test_no_claim_is_written_or_read_through_a_link(tmp_path):
    room, alice, _bob = _room(tmp_path)
    _conversation(room, "c1")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (alice.parent.parent / ".claimed").symlink_to(elsewhere, target_is_directory=True)

    adopt_room_transcripts(alice, str(room), ["c1"])

    assert not list(elsewhere.iterdir())
    assert _held(alice) == []


async def _start(state: Path, config: Path, room: Path, agent: str, resume: str | None):
    """One start of the real runner on this seat, with a stand-in `claude`
    that records how it was started; its argv."""
    stand_in = state.parent / "claude.py"
    stand_in.write_text(STAND_IN)
    args = state.parent / f"{state.name}.args"
    runner = Runner(state)
    await runner.start(
        command=f"{shlex.quote(sys.executable)} {shlex.quote(str(stand_in))}",
        env={
            "PATH": "/usr/bin:/bin",
            "CLAUDE_CONFIG_DIR": str(config),
            "CHEESE_ROOM_TRANSCRIPTS": str(room),
            "CHEESE_AGENT_INSTANCE": agent,
            "STAND_IN_ARGS": str(args),
            "STAND_IN_MODE": "init",
        },
        resume=resume,
        agent_handle="agent",
    )
    try:
        async with asyncio.timeout(10):
            while not runner.proven:
                await asyncio.sleep(0.02)
    finally:
        await runner.close()
    return json.loads(args.read_text().splitlines()[-1])


@pytest.mark.anyio
async def test_an_agent_given_its_own_seat_goes_on_with_its_conversation(tmp_path):
    """An agent that acted under the room's seat took its conversation up
    there. Given a seat of its own, the same agent goes on with it; a seat of
    another agent's gives nothing of its own conversations to it."""
    room, legacy, own = _room(tmp_path)
    other = legacy.parent.parent / "carol/.claude"
    (other / "projects").mkdir(parents=True)
    mine, theirs = str(uuid.uuid4()), str(uuid.uuid4())
    agent, another = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(room, mine)
    _conversation(room, theirs)
    states = tmp_path / "states"
    states.mkdir()

    assert await _start(states / "legacy", legacy, room, agent, mine) == [
        "--resume",
        mine,
    ]
    assert await _start(states / "carol", other, room, another, theirs) == [
        "--resume",
        theirs,
    ]

    assert await _start(states / "own", own, room, agent, mine) == ["--resume", mine]
    assert (await _start(states / "own2", own, room, agent, theirs))[0] == (
        "--session-id"
    )
    assert transcript(own, theirs) is None
    assert transcript(other, theirs) is not None


@pytest.mark.anyio
async def test_another_agent_under_the_same_seat_begins_its_own_conversation(
    tmp_path,
):
    """A room seated before agents had seats of their own answers under one
    seat for whichever agent is the room's. Its agent changed, the new one is
    started there with no conversation of its own to go on with: it begins a
    new one, not the one the seat last ran for the agent before it."""
    room, seat, _other = _room(tmp_path)
    earlier = str(uuid.uuid4())
    _conversation(room, earlier)
    state = tmp_path / "states/seat"
    state.parent.mkdir()

    first = await _start(state, seat, room, str(uuid.uuid4()), earlier)
    after = await _start(state, seat, room, str(uuid.uuid4()), None)

    assert first == ["--resume", earlier]
    assert after[0] == "--session-id" and after[1] != earlier


def _seats_of_one_agent(tmp_path) -> tuple[Path, Path, Path, str, str]:
    """A room whose agent took its conversation up under seat ``a``, and a
    second seat ``b`` for the same agent."""
    room, a, b = _room(tmp_path)
    session_id, agent = str(uuid.uuid4()), str(uuid.uuid4())
    _conversation(room, session_id)
    adopt_room_transcripts(a, str(room), [session_id], agent)
    return room, a, b, session_id, agent


def test_a_copy_between_an_agents_seats_that_stopped_is_finished(tmp_path):
    """The agent comes to seat ``b`` and its conversation is copied there
    from ``a``. A copy that fails partway leaves ``b`` without the
    conversation rather than with part of it, and the next start brings it
    whole."""
    room, a, b, session_id, agent = _seats_of_one_agent(tmp_path)
    # Where the subagents would go, something else is in the way.
    (b / "projects/-work").mkdir()
    (b / f"projects/-work/{session_id}").write_text("in the way")

    with pytest.raises(OSError):
        adopt_room_transcripts(b, str(room), [session_id], agent)
    assert transcript(b, session_id) is None

    (b / f"projects/-work/{session_id}").unlink()
    adopt_room_transcripts(b, str(room), [session_id], agent)

    assert _held(b) == [
        f"-work/{session_id}.jsonl",
        f"-work/{session_id}/subagents/agent-a.jsonl",
    ]


class _Killed(BaseException):
    """The process ended where it stood: nothing after it runs."""


def test_a_copy_between_an_agents_seats_killed_midway_is_finished(
    tmp_path, monkeypatch
):
    """The copy to seat ``b`` is killed after a subagent's file was written
    aside and before it was renamed into place. The next start brings the
    conversation whole, and nothing written aside is left in the seat."""
    room, a, b, session_id, agent = _seats_of_one_agent(tmp_path)
    replace = os.replace

    def killed_once(source, destination):
        monkeypatch.setattr(os, "replace", replace)
        raise _Killed

    monkeypatch.setattr(os, "replace", killed_once)
    with pytest.raises(_Killed):
        adopt_room_transcripts(b, str(room), [session_id], agent)
    assert transcript(b, session_id) is None

    adopt_room_transcripts(b, str(room), [session_id], agent)

    assert _held(b) == [
        f"-work/{session_id}.jsonl",
        f"-work/{session_id}/subagents/agent-a.jsonl",
    ]


def test_an_agent_back_at_a_seat_goes_on_with_what_it_said_under_another(tmp_path):
    """The agent went on with its conversation under seat ``b``, then came
    back to seat ``a``: ``a`` takes what it said under ``b``, a subagent's
    file included, and keeps what it had."""
    room, a, b, session_id, agent = _seats_of_one_agent(tmp_path)
    adopt_room_transcripts(b, str(room), [session_id], agent)
    with (b / f"projects/-work/{session_id}.jsonl").open("a") as went_on:
        went_on.write('{"said": "under b"}\n')
    later = b / f"projects/-work/{session_id}/subagents/agent-b.jsonl"
    later.write_text('{"said": "sub under b"}\n')

    adopt_room_transcripts(a, str(room), [session_id], agent)

    assert (a / f"projects/-work/{session_id}.jsonl").read_text() == (
        '{"said": "main"}\n{"said": "under b"}\n'
    )
    assert _held(a) == _held(b)


def test_a_seat_still_joined_to_the_rooms_directory_is_no_seat_of_its_own(
    tmp_path, monkeypatch
):
    """On Windows the launch that shared the room's transcripts joined each
    seat's directory to the room's with a junction, which Python reports
    apart from a symbolic link, and on 3.11 has no `Path.is_junction` for.
    Such a seat holds nothing of its own: it claims none of the room's
    conversations, so the seat that goes on with one takes it whole, and the
    room's archive does not hold the room's transcripts again as that seat's.

    The junction is a directory whose reparse tag Windows reports as a
    junction's, as `os.lstat` there gives it; the rest of the machine is this
    one's."""
    room, alice, bob = _room(tmp_path)
    _conversation(room, "c1")
    joined = bob / "projects"
    shutil.rmtree(joined)
    shutil.copytree(room, joined)
    lstat = os.lstat

    class _OnWindows:
        def __init__(self, status):
            self._status = status
            self.st_reparse_tag = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT

        def __getattr__(self, name):
            return getattr(self._status, name)

    def windows_lstat(path, *args, **kwargs):
        status = lstat(path, *args, **kwargs)
        return _OnWindows(status) if Path(path) == joined else status

    monkeypatch.setattr(os, "lstat", windows_lstat)

    adopt_room_transcripts(bob, str(room), ["c1"], str(uuid.uuid4()))
    adopt_room_transcripts(alice, str(room), ["c1"], str(uuid.uuid4()))
    archive = tmp_path / "kept.tar.gz"
    retain_transcripts(room.parent.parent, archive)

    assert _held(alice) == WHOLE
    with tarfile.open(archive) as bundle:
        names = [member.name for member in bundle.getmembers() if member.isfile()]
    assert not [name for name in names if name.startswith("seats/bob/")]
