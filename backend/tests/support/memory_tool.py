"""`cheese_memory` called the way the platform runs it for one turn of one seat.

The tool decides everything from the turn's grant (`grants.ActiveGrant`): which
scope a call lands in, whose private memory it may touch, whether the shared
memory takes writes here. These helpers hand the real tool a grant shaped like
the one the platform issues for a kind of place — a channel answering some
members, a person's private chat, a private channel — so a test can ask what a
turn there can read and write without running a session. How a grant is issued
and checked on the wire is tested where the endpoint is.
"""

import uuid

from app.domain.agent.harness import CLAUDE_CODE
from app.domain.memory.agent_tool import Answer, MemoryAgentTool, MemoryCall
from app.domain.memory.grants import (
    PRIVATE_COMMUNICATION,
    PRIVATE_FULL,
    PRIVATE_NONE,
    ActiveGrant,
)
from app.domain.topic.services import TopicService
from tests.integration.conftest import project_service, registered

#: The seat the turns here are on.
SEAT = "cheese"


async def project_with_room(factory, owner: str = "u") -> tuple[uuid.UUID, uuid.UUID]:
    """A project ``owner`` made, and a room in it."""
    async with factory() as session:
        await registered(session, owner)
        project = await project_service(session).create(name="P", owner_handle=owner)
        room = await TopicService(session).create(
            project_id=project.id, title="排查", created_by=owner
        )
        await session.commit()
        return project.id, room.id


def in_a_channel(
    project_id: uuid.UUID, room: uuid.UUID, *answering: str
) -> ActiveGrant:
    """A turn in a multi-person room answering ``answering``."""
    return _grant(
        project_id,
        room,
        team_write=True,
        mode=PRIVATE_COMMUNICATION if answering else PRIVATE_NONE,
        owners=answering,
    )


def in_a_private_chat(
    project_id: uuid.UUID, chat: uuid.UUID, owner: str
) -> ActiveGrant:
    """A turn in ``owner``'s private chat with the seat."""
    return _grant(
        project_id, chat, team_write=False, mode=PRIVATE_FULL, owners=(owner,)
    )


def in_a_private_channel(project_id: uuid.UUID, room: uuid.UUID) -> ActiveGrant:
    """A turn in a channel only some members are seated in."""
    return _grant(project_id, room, team_write=False, mode=PRIVATE_NONE, owners=())


def _grant(
    project_id: uuid.UUID,
    room: uuid.UUID,
    *,
    team_write: bool,
    mode: str,
    owners: tuple[str, ...],
) -> ActiveGrant:
    return ActiveGrant(
        project_id=project_id,
        conversation_id=room,
        agent_handle=SEAT,
        harness=CLAUDE_CODE,
        allow_team_write=team_write,
        private_mode=mode,
        allowed_owners=owners,
        work_ids=(uuid.uuid4(),),
        instance_handle=None,
    )


async def call(
    factory,
    grant: ActiveGrant,
    *,
    people: dict[str, str] | None = None,
    read_only_note: str | None = None,
    **arguments,
) -> Answer:
    """One `cheese_memory` call under ``grant``, committed as the endpoint
    commits it. ``people`` is the project's members (handle → name)."""
    members = people or {}

    async def roster() -> dict[str, str]:
        return members

    async with factory() as session:
        answer = await MemoryAgentTool(
            session, grant, people=roster, read_only_note=read_only_note
        ).call(MemoryCall(**arguments))
        await session.commit()
        return answer
