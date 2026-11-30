"""What a teammate does reaches its room with credentials taken out, while it
works, as its stored record shows them to a reader afterwards; the record
itself is kept as the session wrote it.

The room is shown a session's work twice: as it is written (the live frame
of the block it is writing, sent to everyone in the room) and as the events
read off its journal land (the lines, notices and frames the room's books make
of them). Both carry ``***`` where a token, a key or a password was.
"""

import json
import uuid
from datetime import UTC, datetime

import pytest

from app.domain.agent import live_frames
from app.domain.agent.harness import SessionRef
from app.domain.agent.harness.claude_code.events import Assembler
from app.domain.agent.harness.driven import reporting
from app.domain.agent.reads import Read, Writing
from app.domain.agent.room import reads as room_reads
from app.domain.agent.service import AgentResult, AgentStepFailed, AgentToolUse

pytestmark = pytest.mark.anyio

HARNESS = "claude-code"
WORK = uuid.uuid4()
GITHUB = "ghp_" + "Q7x2Lm9Pz4Rt8Vb1Nc6Ks3Hd5Jf0Wy2Ae4Gu"
OPENAI = "sk-proj-" + "T9fK2mXq7Lp4Rz8Vn1Bc6Hs3Dj5Wg0Ya"
PASSWORD = "hunter2-correct-horse"
SECRETS = (GITHUB, OPENAI, PASSWORD)


class _Room:
    """The room's books, as far as this test watches them: every event they
    are handed, and every live frame sent to the room."""

    def __init__(self) -> None:
        self.events: list = []
        self.frames: list[dict] = []
        self.hook_events = self

    async def accept(self, project, topic, work, event, eid, seen, unsolicited):
        self.events.append(event)

    def writing_shown(self, topic_id, work_id) -> None:
        pass

    async def publish(self, channel: str, frame: dict) -> None:
        self.frames.append(frame)


@pytest.fixture
def room(monkeypatch) -> _Room:
    room = _Room()
    monkeypatch.setattr(live_frames, "get_broker", lambda: room)
    return room


def _journal() -> list[dict]:
    """A teammate reads ``.env`` and pushes with what it found; the push
    fails, and the build hands the command's output back as the error."""
    now = datetime.now(UTC).isoformat()
    stamp = {"work_id": str(WORK), "agent_handle": "cheese-a"}
    output = (
        "Exit code 1\n"
        f"remote: Invalid credentials {GITHUB}\n"
        f"OPENAI_KEY in use: {OPENAI}\n"
        f"db: password={PASSWORD}\n"
        "fatal: Authentication failed"
    )
    return [
        {
            "sequence": 1,
            "at": now,
            "record": {
                "type": "assistant",
                "uuid": "a-1",
                "session_id": "native-1",
                "cheese": stamp,
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "Bash",
                            "input": {
                                "command": f"git push https://x:{GITHUB}@github.com/o/r",
                                "description": "push",
                            },
                        }
                    ]
                },
            },
        },
        {
            "sequence": 2,
            "at": now,
            "record": {
                "type": "user",
                "uuid": "u-1",
                "session_id": "native-1",
                "cheese": {**stamp, "calls": {"toolu_1": {"name": "Bash"}}},
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_1",
                            "is_error": True,
                            "content": output,
                        }
                    ]
                },
            },
        },
    ]


def _shows_none_of_the_secrets(value: object) -> None:
    said = json.dumps(value, ensure_ascii=False, default=str)
    for secret in SECRETS:
        assert secret not in said
    assert "***" in said


async def test_a_journal_record_reaches_the_room_scrubbed_and_is_kept_raw(room):
    seat = SessionRef(uuid.uuid4(), uuid.uuid4(), "cheese-a", harness=HARNESS)
    hear = room_reads.reader(room)  # type: ignore[arg-type]
    kept: list[dict] = []
    rows = _journal()

    async def call(method: str, params: dict) -> dict:
        after = params.get("records_after") or 0
        return {
            "worker_epoch": 1,
            "events": [],
            "records": [row for row in rows if row["sequence"] > after],
            "state": {},
        }

    async def records(ref, page: list[dict]) -> None:
        kept.extend(page)

    async def show(work, event, eid, unsolicited):
        await hear(seat, Read(str(work), event, eid=eid, unsolicited=unsolicited))

    async def nothing(*args, **kwargs) -> None:
        return None

    reading = reporting.Reading(
        reporting.Whose(seat, "cheese-a", seat.topic_id, "cheese-a", HARNESS, "CC"),
        call,
        epoch=lambda: 1,
        assemble=Assembler("native-1").accept,
        show=show,
        hand=nothing,
        records=records,
        controls=nothing,
    )
    await reading.drain()

    used, failed = room.events
    assert isinstance(used, AgentToolUse) and isinstance(failed, AgentStepFailed)
    _shows_none_of_the_secrets(used.input)
    _shows_none_of_the_secrets(failed.text)
    # What the room keeps its books by is as the session said it.
    assert (used.name, used.call_id, failed.call_id) == ("Bash", "toolu_1", "toolu_1")
    assert used.input["description"] == "push"
    assert "fatal: Authentication failed" in failed.text

    # The session's record holds what it wrote, every credential included.
    raw = json.dumps([row["record"] for row in kept], ensure_ascii=False)
    for secret in SECRETS:
        assert secret in raw


async def test_what_a_teammate_is_writing_reaches_the_room_scrubbed(room):
    seat = SessionRef(uuid.uuid4(), uuid.uuid4(), "cheese-a", harness=HARNESS)
    arguments = json.dumps(
        {"command": f"export GH={GITHUB} OPENAI={OPENAI}", "password": PASSWORD}
    )
    block = {"type": "tool_use", "name": "Bash", "arguments": arguments}

    await room_reads.reader(room)(  # type: ignore[arg-type]
        seat, Read(str(WORK), Writing((block,)))
    )

    (frame,) = room.frames
    _shows_none_of_the_secrets(frame["blocks"])
    assert frame["blocks"][0]["name"] == "Bash"


async def test_how_a_teammates_work_failed_reaches_the_room_scrubbed(room):
    seat = SessionRef(uuid.uuid4(), uuid.uuid4(), "cheese-a", harness="codex")
    said = f"request refused for key {OPENAI}; password={PASSWORD}"

    await room_reads.reader(room)(  # type: ignore[arg-type]
        seat,
        Read(
            str(WORK),
            AgentResult(text=said, session_id="native-2", is_error=True, errors=[said]),
        ),
    )

    (result,) = room.events
    _shows_none_of_the_secrets([result.text, result.errors])
    assert (result.session_id, result.is_error) == ("native-2", True)
