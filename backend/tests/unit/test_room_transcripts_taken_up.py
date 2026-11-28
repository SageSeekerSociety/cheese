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


def test_a_move_that_stopped_is_finished_by_its_seat_not_taken_by_another(tmp_path):
    """Alice's start moved the transcript and stopped before the subagents.
    Bob, offered the same conversation, takes none of it; Alice's next start
    takes the rest."""
    room, alice, bob = _room(tmp_path)
    _conversation(room, "c1")
    adopt_room_transcripts(alice, str(room), ["c1"])
    # As though the start had stopped after the transcript.
    (room / "-work/c1").mkdir(parents=True)
    (alice / "projects/-work/c1").rename(room / "-work/c1-moved")
    (room / "-work/c1-moved").replace(room / "-work/c1")

    adopt_room_transcripts(bob, str(room), ["c1"])
    adopt_room_transcripts(alice, str(room), ["c1"])

    assert _held(bob) == []
    assert _held(alice) == WHOLE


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


async def _start(state: Path, config: Path, room: Path, agent: str, resume: str):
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
