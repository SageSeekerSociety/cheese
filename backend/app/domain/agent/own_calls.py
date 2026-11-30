"""Seat the teammates a message names, and ask an assistant's owner privately.

A member's assistant is a teammate on that member's personal connection; its
owner says whether it joins a room, and a private channel seats it only while
its owner is there. A teammate on a team connection is the team's: whoever
added it is recorded, not asked, and need not be in the channel."""

import uuid

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sentences import say
from app.domain.agent.announce import announce
from app.domain.agent.ask import ask, owner_chat
from app.domain.agent_instance.models import AccountConnection, AgentInstance, OwnAgent
from app.domain.agent_instance.own import owned_by_seat, owner_of
from app.domain.agent_instance.own.admission import why_not
from app.domain.device.models import DeviceClaudeLoginRow
from app.domain.identity.handles import AGENT_HANDLE_PREFIX, agent_instance_handle
from app.domain.notice_meta import EVENT_TURN_FAILED, SEVERITY_INFO, WHO_HUMAN, notice
from app.domain.room_task.place import Place
from app.domain.topic.models import is_private_chat
from app.domain.topic_membership.services import TopicMemberService
from app.domain.user.models import User


async def seat_if_named(
    session: AsyncSession, project, topic, content: str, author: str
) -> None:
    """Seat named project teammates using team connections.

    A private channel seats a member's assistant only while its owner is in
    that channel: whoever is seated reads what is said there, so the roster is
    the boundary. Their generated seat handles use the agent namespace. Human
    mentions need no connection lookup; actual seats are still checked against
    project rows.
    """
    members = TopicMemberService(session)
    for seat in await named_own_seats(session, topic, content):
        already = seat in await members.agent_handles(topic.id)
        await members.ensure_agent_seat(topic.id, seat)
        if not already:
            await ask_owner_to_join(session, topic, seat)


async def named_own_seats(session: AsyncSession, topic, content: str) -> list[str]:
    """The personal agents' seats ``content`` names that a message in ``topic``
    seats (`seat_if_named`). Reads only: the composer's preview of who a
    message is for asks it without seating anyone."""
    if not content or f"<@{AGENT_HANDLE_PREFIX}" not in content:
        return []
    owned = await session.scalars(
        select(AgentInstance.id)
        .join(OwnAgent, OwnAgent.instance_id == AgentInstance.id)
        .where(
            AgentInstance.project_id == topic.project_id,
            # One its owner removed from the project is in no room of it.
            AgentInstance.is_active.is_(True),
        )
    )
    handles = {own: agent_instance_handle(own) for own in owned.all()}
    seats = {own: seat for own, seat in handles.items() if f"<@{seat}>" in content}
    members = TopicMemberService(session)
    if topic.members_only:
        # 私密频道只有名册上的人看得到。别人的助理（用成员个人连接的队友）不在名册
        # 上，点名会让它入座、读到这里的内容，等于把频道外的人拉进来。所以助理只认
        # 主人自己也在频道里的那几位。用团队连接的队友是团队的，添加人只作记录，
        # 他在不在频道里都不影响。连接已经没了的，说不清是谁的，按助理处理。
        people = set(await members.people_handles(topic.id))
        team_connection = or_(
            and_(
                AccountConnection.id.is_not(None),
                AccountConnection.owner_user_id.is_(None),
            ),
            and_(
                DeviceClaudeLoginRow.id.is_not(None),
                DeviceClaudeLoginRow.owner_user_id.is_(None),
            ),
        )
        rows = await session.execute(
            select(OwnAgent.instance_id, User.username, team_connection)
            .join(User, User.id == OwnAgent.owner_user_id)
            .outerjoin(
                AccountConnection,
                AccountConnection.id == OwnAgent.account_connection_id,
            )
            .outerjoin(
                DeviceClaudeLoginRow, DeviceClaudeLoginRow.id == OwnAgent.login_id
            )
            .where(OwnAgent.instance_id.in_(list(seats)))
        )
        allowed = {
            instance
            for instance, adder, on_team in rows.all()
            if on_team or adder in people
        }
        seats = {own: seat for own, seat in seats.items() if own in allowed}
    return list(seats.values())


async def owner_chats_to_ask(
    session: AsyncSession, room, seats: list[str]
) -> list[uuid.UUID]:
    """The private chats `ask_owner_to_join` would say something in when these
    seats are seated in ``room`` now: one per personal agent among them not
    seated there yet. Opened here if they are not yet, so a change can name
    them with everything else it writes into (`conversation.numbering`). A
    teammate on a team connection has no such chat (`owner_chat`)."""
    if not seats or is_private_chat(room):
        return []
    seated = set(await TopicMemberService(session).agent_handles(room.id))
    chats = []
    for seat in seats:
        if seat in seated:
            continue
        chat = await owner_chat(session, room.project_id, seat)
        if chat is not None:
            chats.append(chat[0].id)
    return chats


async def ask_owner_to_join(session: AsyncSession, room, seat: str) -> None:
    """Ask in the owner's DM when a member's assistant gains a room seat. A
    teammate on a team connection is nobody's assistant (`owner_of`): it joins
    without asking anyone, its adder included."""
    if is_private_chat(room):
        return
    owned = await owned_by_seat(session, room.project_id, seat)
    if owned is None or await owner_of(session, owned.instance_id) is None:
        return
    await ask(
        session,
        place=Place(room=room),
        seat=seat,
        body={
            "to_owner": True,
            "questions": [
                {
                    "question": str(
                        say(
                            "ownAgentRoomConsent", room=room.title, room_id=str(room.id)
                        )
                    ),
                    "options": [
                        {"text": str(say("ownAgentRoomYes"))},
                        {"text": str(say("ownAgentRoomNo"))},
                    ],
                }
            ],
        },
    )


async def refused(session: AsyncSession, project, recipient: dict):
    """Refuse an unavailable connection using the existing project rules."""
    if not recipient.get("mentioned") or not recipient.get("instance_id"):
        return None
    reason = await why_not(
        session, uuid.UUID(recipient["instance_id"]), project.settings
    )
    if reason is not None:
        recipient["mentioned"] = False
    return reason


async def say_refused(session: AsyncSession, place, block, reason) -> None:
    if reason is not None:
        await announce(
            session,
            place_id=place.room_id,
            task_id=place.inner_id,
            content=reason,
            meta=notice(EVENT_TURN_FAILED, severity=SEVERITY_INFO, who=WHO_HUMAN),
            turn_id=block.turn_id,
        )
