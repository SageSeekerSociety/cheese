"""A seat takes a conversation it goes on with out of the room's transcript
directory into its own (`runner.adopt_room_transcripts`): the room's holds
what every seat wrote before each kept its own, and what a handover brings.
Each conversation is taken whole by one seat, once, and nothing is followed
through a link, here or when the room's home is archived before it goes."""

import json
import os
import tarfile
from pathlib import Path

import pytest

from app.domain.agent.harness.claude_code.runner import adopt_room_transcripts
from app.domain.agent.resource_cleanup import retain_transcripts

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


def test_a_handover_repeated_after_the_seat_took_it_up_adds_nothing(tmp_path):
    """The seat took the conversation up and went on with it. The same
    handover lands the same transcript in the room's directory again: the
    seat's transcript is not given its beginning a second time."""
    room, alice, _bob = _room(tmp_path)
    _conversation(room, "c1")
    adopt_room_transcripts(alice, str(room), ["c1"])
    kept = alice / "projects/-work/c1.jsonl"
    with kept.open("a") as transcript:
        transcript.write(json.dumps({"said": "later"}) + "\n")
    _conversation(room, "c1")

    adopt_room_transcripts(alice, str(room), ["c1"])

    assert _held(alice) == WHOLE
    assert [json.loads(line)["said"] for line in kept.read_text().splitlines()] == [
        "main",
        "later",
    ]
    assert not list(room.rglob("*.jsonl"))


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


def test_a_handover_repeated_after_the_seat_moved_on_adds_nothing(tmp_path):
    """The seat took the conversation up and went on with it in another
    checkout, where the launch gathered it (`release.carry_conversation`). The
    same handover, repeated, lands the old transcript and subagents under the
    old checkout's directory: they are already held, and neither the
    transcript's order nor a later subagent file is changed by them."""
    room, alice, _bob = _room(tmp_path)
    _conversation(room, "c1")
    adopt_room_transcripts(alice, str(room), ["c1"])
    work, moved = alice / "projects/-work", alice / "projects/-elsewhere"
    work.rename(moved)
    with (moved / "c1.jsonl").open("a") as transcript:
        transcript.write(json.dumps({"said": "later"}) + "\n")
    with (moved / "c1/subagents/agent-a.jsonl").open("a") as sub:
        sub.write('{"said": "sub later"}\n')
    _conversation(room, "c1")

    adopt_room_transcripts(alice, str(room), ["c1"])

    assert _held(alice) == [
        "-elsewhere/c1.jsonl",
        "-elsewhere/c1/subagents/agent-a.jsonl",
    ]
    assert [json.loads(line)["said"] for line in (moved / "c1.jsonl").open()] == [
        "main",
        "later",
    ]
    assert (moved / "c1/subagents/agent-a.jsonl").read_text().splitlines()[-1] == (
        '{"said": "sub later"}'
    )
    assert not list(room.rglob("*.jsonl"))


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
