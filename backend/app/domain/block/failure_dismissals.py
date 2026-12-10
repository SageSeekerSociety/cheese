"""Failure rows a person closed: the red 「已停止」 rows at the top of a channel.

The page draws one red row per teammate stopped on a failure it has not spoken
since (frontend ``lib/agentFailures.ts``); the × on a row hides that one failure
for that person, kept here so it stays hidden on every device. Who may close
or list in a conversation is the caller's door to decide, not this module's.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.block.models import Block, BlockKind, FailureDismissal

#: The event types the page draws as a red row (`agentFailures.ts`
#: ``FAILED_EVENTS``), when their severity is ``error``.
FAILED_EVENTS = frozenset({"turn_failed", "platform_error"})

#: How many block ids one listing returns: newest first. A conversation keeps
#: at most one open failure per teammate, so the page needs only the latest.
LIST_LIMIT = 500


def is_failure_row(block: Block) -> bool:
    """Whether the page draws ``block`` as a red failure row."""
    meta = block.meta or {}
    return (
        block.kind == BlockKind.event
        and str(meta.get("event_type") or "") in FAILED_EVENTS
        and meta.get("severity") == "error"
        and bool(meta.get("agent_handle"))
    )


async def failure_block(
    session: AsyncSession, conversation_id: uuid.UUID, block_id: uuid.UUID
) -> Block | None:
    """The failure record ``block_id`` in this conversation, or None when it is
    not one there."""
    block = await session.get(Block, block_id)
    if block is None or block.conversation_id != conversation_id:
        return None
    return block if is_failure_row(block) else None


async def dismiss(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    person: str,
    block_id: uuid.UUID,
) -> None:
    """Record that ``person`` closed this failure. Closing it again changes
    nothing."""
    await session.execute(
        pg_insert(FailureDismissal)
        .values(conversation_id=conversation_id, person=person, block_id=block_id)
        .on_conflict_do_nothing()
    )


async def dismissed(
    session: AsyncSession, conversation_id: uuid.UUID, person: str
) -> list[uuid.UUID]:
    """The failure blocks ``person`` closed in this conversation, newest first."""
    rows = await session.scalars(
        select(FailureDismissal.block_id)
        .where(
            FailureDismissal.conversation_id == conversation_id,
            FailureDismissal.person == person,
        )
        .order_by(FailureDismissal.created_at.desc())
        .limit(LIST_LIMIT)
    )
    return list(rows)
