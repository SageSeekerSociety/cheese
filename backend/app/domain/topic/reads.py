"""Same-session room facts without the channel management service's effects."""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.topic.models import (
    Topic,
    TopicProgress,
    TopicStatus,
    not_a_private_chat,
)
from app.domain.topic.repositories import TopicProgressRepository, TopicRepository


async def load_topic(session: AsyncSession, topic_id: uuid.UUID) -> Topic | None:
    """Read a room for the caller's authorized transaction; never commit."""
    return await TopicRepository(session).get(topic_id)


async def project_topics(session: AsyncSession, project_id: uuid.UUID) -> list[Topic]:
    """Read the canonical project topic order for prompt and visibility facts."""
    return list(await TopicRepository(session).list_for_project(project_id))


async def conversation_progress(
    session: AsyncSession, conversation_id: uuid.UUID
) -> TopicProgress | None:
    """Read the caller's progress row; neither flush nor commit is added."""
    return await TopicProgressRepository(session).get(conversation_id)


async def open_rooms(session: AsyncSession, room_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """The rooms among these that anyone in their project may read: neither a
    private chat nor a private channel."""
    if not room_ids:
        return set()
    rows = await session.scalars(
        select(Topic.id).where(
            Topic.id.in_(list(room_ids)),
            not_a_private_chat(),
            Topic.members_only.is_(False),
        )
    )
    return set(rows)


@dataclass(frozen=True, slots=True)
class ExecutionRoom:
    """The room an execution credential works, and what it is bound to."""

    id: uuid.UUID
    project_id: uuid.UUID
    resource_id: uuid.UUID | None
    #: Whether the room still runs anything: an archived one's work is over
    #: and its scratch released (`routes/execution.py` ``execute_in_scratch``).
    archived: bool = False


async def execution_room(
    session: AsyncSession, room_id: uuid.UUID
) -> ExecutionRoom | None:
    """The room facts ``api.routes.execution`` checks a credential against.

    Named columns, not ``load_topic``: that route is served by the device
    connection owner, which an app release leaves running its old image
    (``device.owner_reads`` describes the arrangement), so a full ``Topic`` row
    would let an unrelated column removal break every tool call it serves —
    #1240 did exactly that for three hours. The four columns here are the ones
    that route reads (``status`` for a private chat's scratch, which an
    archived room no longer has); a fifth is a new promise to the owner's
    image, not a convenience.
    """
    row = (
        await session.execute(
            select(
                Topic.id,
                Topic.project_id,
                Topic.resource_id,
                # Compared in SQL: the owner's image never loads a status
                # value a later release may add.
                (Topic.status == TopicStatus.archived).label("archived"),
            ).where(Topic.id == room_id)
        )
    ).one_or_none()
    if row is None:
        return None
    return ExecutionRoom(
        row.id,
        row.project_id,
        row.resource_id,
        archived=bool(row.archived),
    )
