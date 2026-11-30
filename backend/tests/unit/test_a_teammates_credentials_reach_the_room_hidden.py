"""What a teammate is in the middle of writing reaches everyone in its room
with credentials taken out, as its stored record shows them to a reader
afterwards — at every moment of the stream, not only once a credential is
whole.
"""

import json
import uuid

import pytest

from app.domain.agent import live_frames
from app.domain.agent.harness import SessionRef
from app.domain.agent.reads import Read, Writing
from app.domain.agent.room import reads as room_reads

pytestmark = pytest.mark.anyio

WORK = uuid.uuid4()
GITHUB = "ghp_" + "Q7x2Lm9Pz4Rt8Vb1Nc6Ks3Hd5Jf0Wy2Ae4Gu"
OPENAI = "sk-proj-" + "T9fK2mXq7Lp4Rz8Vn1Bc6Hs3Dj5Wg0Ya"
PASSWORD = "hunter2-correct-horse"


class _Room:
    """The room's books and its channel, as far as this test watches them:
    every frame sent to the room."""

    def __init__(self) -> None:
        self.frames: list[dict] = []

    def writing_shown(self, topic_id, work_id) -> None:
        pass

    async def publish(self, channel: str, frame: dict) -> None:
        self.frames.append(frame)


@pytest.fixture
def room(monkeypatch) -> _Room:
    room = _Room()
    monkeypatch.setattr(live_frames, "get_broker", lambda: room)
    return room


async def _writes(room: _Room, arguments: str) -> None:
    """The teammate has written ``arguments`` of a Bash call so far."""
    seat = SessionRef(uuid.uuid4(), uuid.uuid4(), "cheese-a", harness="claude-code")
    block = {"type": "tool", "id": "toolu_1", "name": "Bash", "arguments": arguments}
    await room_reads.reader(room)(seat, Read(str(WORK), Writing((block,))))  # type: ignore[arg-type]


async def test_a_call_being_written_shows_the_room_no_credential(room):
    arguments = json.dumps(
        {"command": f"export GH={GITHUB} OPENAI={OPENAI}", "password": PASSWORD}
    )

    await _writes(room, arguments)

    (frame,) = room.frames
    said = json.dumps(frame, ensure_ascii=False)
    for secret in (GITHUB, OPENAI, PASSWORD):
        assert secret not in said
    assert "***" in said
    assert frame["blocks"][0]["name"] == "Bash"


async def test_a_url_credential_is_hidden_while_it_streams_in(room):
    """The password in ``https://user:password@host`` is a credential only
    once the ``@`` arrives; every frame before that shows it too."""
    whole = json.dumps({"command": f"git push https://x:{PASSWORD}@github.com/o/r"})

    for end in range(1, len(whole) + 1):
        await _writes(room, whole[:end])

    shown = [frame["blocks"][0]["arguments"] for frame in room.frames]
    assert not [said for said in shown if PASSWORD[:3] in said]
    # The rest of the command still streams as it is written.
    assert "github.com/o/r" in shown[-1]
