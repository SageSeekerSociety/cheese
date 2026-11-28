"""A session that starts away from where its conversation last ran.

The harness keeps a seat's conversation on the computer its session runs on
(`device_launch`). A session placed on another computer than the one its row
last recorded, or in another generation of its room's home, finds there
nothing of that conversation, or an older copy of it from an earlier stay.
Left alone, the start would resume nothing, or something the conversation has
moved past, while the platform believed it went on.

So the channel asks here before it records the new place (``host_move``),
and where the conversation may land, has it rebuilt from the platform's own
record and laid down where the session starts (`session_restore`). It asks
again when it records the place, on the row it holds locked: the rebuild
counts only for the conversation the row still names. Either way the new
place keeps where the conversation was (``CONVERSATION_ON``) until the
session has started there. Restored, it then goes on (``restored``); not, the
start continues nothing (`PreparedSession.retired`), and once the session has
started the conversation is ended and the room told why its teammate no
longer remembers what was said (``end_moved``). A start that fails leaves both
undone, and the next start sees the same move again; one that goes back to
where the conversation is continues it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sentences import say
from app.domain.agent import session_restore
from app.domain.agent.announce import announce
from app.domain.agent.harness import SessionRef
from app.domain.agent_session.models import (
    CONVERSATION_ON,
    CONVERSATION_ON_SESSION_HOST,
    ON_SESSION_HOST,
    AgentSession,
)
from app.domain.notice_meta import (
    EVENT_CONVERSATION_NOT_CARRIED,
    SEVERITY_INFO,
    WHO_PLATFORM,
    notice,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class HostMove:
    """A conversation that runs on ``origin`` and is about to start on
    ``target``: each a (session host, room generation) pair."""

    #: The conversation the session would resume.
    token: str
    origin: tuple[str, str]
    target: tuple[str, str]
    #: The teammate whose seat wrote it there.
    agent: str
    #: The conversation ran on the deployment's session host as it was then
    #: (``ON_SESSION_HOST``): what it was handed is every member's.
    from_session_host: bool = False


def host_move(row: AgentSession, *, center: str, resource: str) -> HostMove | None:
    """Whether the session ``row`` is about to start away from its
    conversation: it has one to go on with (a token that was not given up on),
    and the session host or the generation of the room the conversation is on
    is not the one it is placed on now. None for a session that never ran
    anywhere."""
    location = row.runtime_location or {}
    if not row.resume_token or row.abandoned_at is not None or not location:
        return None
    origin = tuple(
        location.get(CONVERSATION_ON)
        or (location["device_id"], location["resource_id"])
    )
    target = (center, resource)
    if origin == target:
        return None
    agent = (location.get("runtime") or {}).get("agent_handle") or row.agent_handle
    from_session_host = bool(
        location.get(CONVERSATION_ON_SESSION_HOST)
        if location.get(CONVERSATION_ON)
        else location.get(ON_SESSION_HOST)
    )
    return HostMove(row.resume_token, origin, target, agent, from_session_host)


#: What the room is told, by why the conversation did not come along
#: (`session_restore`): it is over the size a restore takes, or anything else
#: stopped it.
_SAID = {session_restore.TOO_LARGE: "conversationNotCarriedTooLarge"}


async def end_moved(
    db: AsyncSession, session: SessionRef, move: HostMove, reason: str
) -> None:
    """The session started away from the conversation ``move`` leaves behind,
    which did not come along (``reason``, `session_restore`): give that
    conversation up, tell the room why, and stop recording where it was
    (``CONVERSATION_ON``), in the caller's transaction, on the row held locked:
    the line lands with the give-up or not at all.

    Given up only while the row still names that conversation. No runner's
    report is recorded but the one the platform started at the session's
    place (`chat_places`), so a row naming another one was given it on
    purpose since, as by copying a conversation into the room
    (``TopicService.clone_from``), and keeps it. A row already given up on was
    ended by another backend placing the same session at once, and the room
    hears it once. What the conversation was told stays recorded: this turn tells the
    new one everything, and records that over it."""
    row = await db.scalar(
        select(AgentSession)
        .where(
            AgentSession.conversation_id == session.conversation_id,
            AgentSession.agent_handle == session.agent_handle,
            AgentSession.harness == session.harness,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        return
    location = dict(row.runtime_location or {})
    if location.pop(CONVERSATION_ON, None) is not None:
        location.pop(CONVERSATION_ON_SESSION_HOST, None)
        row.runtime_location = location
    if row.resume_token != move.token or row.abandoned_at is not None:
        return
    row.abandoned_at = row.updated_at = datetime.now(UTC)
    moved(session, move, reason)
    # The same computer, another generation of the room: it was reopened.
    key = (
        "conversationNotCarriedReopened"
        if move.origin[0] == move.target[0]
        else _SAID.get(reason, "conversationNotCarried")
    )
    await announce(
        db,
        place_id=session.topic_id,
        content=say(key, agent=f"<@{session.agent_handle}>"),
        meta={
            **notice(
                EVENT_CONVERSATION_NOT_CARRIED, severity=SEVERITY_INFO, who=WHO_PLATFORM
            ),
            # Shown beside the teammate whose conversation it is.
            "seat": session.agent_handle,
        },
        task_id=session.inner_id,
    )


async def restored(db: AsyncSession, session: SessionRef, move: HostMove) -> None:
    """The session started where it was placed, on the conversation ``move``
    named, rebuilt from the platform's record: the place is where the
    conversation is now. The rebuild read the record by the row's
    conversation, never by which runner reported last."""
    row = await db.scalar(
        select(AgentSession)
        .where(
            AgentSession.conversation_id == session.conversation_id,
            AgentSession.agent_handle == session.agent_handle,
            AgentSession.harness == session.harness,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        return
    location = dict(row.runtime_location or {})
    if location.pop(CONVERSATION_ON, None) is not None:
        location.pop(CONVERSATION_ON_SESSION_HOST, None)
        row.runtime_location = location
    moved(session, move, "restored")


def moved(session: SessionRef, move: HostMove, outcome: str) -> None:
    """The one log line of a move: ``outcome`` is ``restored`` or why not."""
    logger.info(
        "session_host_moved topic=%s seat=%s from=%s to=%s outcome=%s",
        session.conversation_id,
        session.agent_handle,
        "/".join(move.origin),
        "/".join(move.target),
        outcome,
    )
