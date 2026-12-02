"""A turn kept open so its session can call `cheese_memory` the way a running
Claude Code session does: with the credential its launch was handed, from the
run its runner names, while the platform still counts the turn as open.

The turn is the product's own (`ChatService.converse` → the seat's session on
a `StubChannel` → a real runner), so the memory grant it opens with is the one
the platform issues; only the model is missing. The session takes its input
and keeps working until the test ends the turn (`OpenTurn.finish`).
"""

import threading
import time
import uuid
from dataclasses import dataclass

from app.api import deps as session_turn_deps
from app.domain.agent.chat import ChatService
from app.domain.agent.compute import ComputePool
from app.domain.agent.harness import CLAUDE_CODE
from app.domain.agent.harness.channel import mint_session_token
from app.domain.agent_session.models import LAUNCH_ISSUED_AT
from app.domain.memory.files import Memory, MemoryFileScope, MemoryType
from app.domain.memory.files_store import MemoryFileStore
from app.domain.memory.writers import MemoryWriter
from app.domain.room_task.progress import RUN_HEADER
from tests.conftest import StubChannel, settle_turn, stub_compute
from tests.support.environments import remember_place


class HeldScreen(StubChannel):
    """A session host whose sessions take their input and keep working.

    Like the platform's own session host, it records where a session's process
    runs as it starts it (``agent_sessions.runtime_location``)."""

    def __init__(self, sessions) -> None:
        super().__init__()
        self._sessions = sessions
        self.arrived = threading.Event()
        self.working: tuple[uuid.UUID, str] | None = None

    async def open(self, session, agent, launch) -> None:
        async with self._sessions() as db:
            await remember_place(
                db,
                conversation_id=session.conversation_id,
                agent_handle=session.agent_handle,
                harness=session.harness,
                runtime_location={
                    "device_id": self.device,
                    "channel": self.name,
                    "resource_id": str(session.conversation_id),
                    # The credential this launch starts with is issued now.
                    LAUNCH_ISSUED_AT: int(time.time()),
                },
            )
            await db.commit()
        await super().open(session, agent, launch)

    def emit_turn(self, topic_id, prompt, reply, *, agent=None) -> None:
        self.starts(topic_id, agent=agent)
        self.acknowledges(topic_id, prompt, agent=agent)
        self.working = (topic_id, agent)
        self.arrived.set()


@dataclass
class OpenTurn:
    """One open turn of a seat, and what its session calls the platform with."""

    client: object
    service: ChatService
    screen: HeldScreen
    project_id: str
    conversation_id: str
    seat: str

    @property
    def epoch(self) -> int:
        runner = self.screen.sessions[(uuid.UUID(self.conversation_id), self.seat)]
        return runner.outbox.epoch

    def headers(self, *, epoch: int | None = None) -> dict[str, str]:
        """The session's own credential (`mint_session_token`), and the run
        its runner names on every platform call."""
        token = mint_session_token(self.project_id, self.conversation_id, self.seat)
        return {
            "Authorization": f"Bearer {token}",
            RUN_HEADER: f"{CLAUDE_CODE}/{self.epoch if epoch is None else epoch}/1",
        }

    def memory(self, headers: dict | None = None, **call):
        """One `cheese_memory` call, as the session's tool posts it."""
        return self.client.post(
            f"/topics/{self.conversation_id}/memory/agent",
            json=call,
            headers=self.headers() if headers is None else headers,
        )

    def finish(self) -> None:
        """The session ends its turn."""
        topic, agent = self.screen.working
        self.screen.stops(topic, "好了。", agent=agent)
        self.client.portal.call(settle_turn, self.service, topic)


def _pool(screen: HeldScreen, sessions) -> ComputePool:
    """The one session host, for a room's agents and for a member's own agent
    alike (wherever its model connection is)."""
    stub_compute(screen, sessions=sessions)
    return ComputePool(
        [screen.runtime],
        owned={(CLAUDE_CODE, on): screen.runtime for on in (False, True)},
    )


def open_turn(
    client, tmp_path, conversation_id, *, author: str, content: str = "帮我看一下"
) -> OpenTurn:
    """``author`` speaks to the conversation's agent, and the agent's session
    is working on it."""
    factory = client.test_request_factory
    screen = HeldScreen(factory)
    service = ChatService(
        work_runner=session_turn_deps.get_work_runner(),
        session_factory=factory,
        compute=_pool(screen, factory),
        base_system_prompt="You are Cheese.",
        workspace_root=str(tmp_path / "ws"),
    )
    return speak(
        client, service, screen, conversation_id, author=author, content=content
    )


def speak(
    client, service, screen, conversation_id, *, author: str, content: str
) -> OpenTurn:
    """Another turn on the same session host (`open_turn`'s)."""
    screen.arrived.clear()

    said: list = []

    async def go():
        async for frame in service.converse(
            topic_id=uuid.UUID(str(conversation_id)),
            author=author,
            content=content,
            summon=True,
        ):
            said.append(frame)

    client.portal.call(go)
    assert screen.arrived.wait(30), f"the session never took the input: {said}"
    topic, seat = screen.working

    async def project():
        from app.domain.conversation.models import Conversation

        async with client.test_request_factory() as db:
            return str((await db.get(Conversation, topic)).project_id)

    return OpenTurn(
        client, service, screen, client.portal.call(project), str(topic), seat
    )


def remember(
    client,
    project_id,
    *,
    name: str,
    body: str,
    owner: str | None = None,
    type: MemoryType = MemoryType.feedback,
    description: str = "一句话说明",
) -> None:
    """A memory already kept: ``owner``'s private one, or the team's."""

    async def write():
        async with client.test_request_factory() as db:
            await MemoryFileStore(db).create(
                project_id=uuid.UUID(str(project_id)),
                scope=MemoryFileScope.private if owner else MemoryFileScope.team,
                owner_handle=owner,
                memory=Memory(name=name, type=type, description=description, body=body),
                by=owner or "alice",
                writer=MemoryWriter.panel,
            )
            await db.commit()

    client.portal.call(write)
