"""整理（dream）读哪些消息：一个作用域、自上次读到的地方之后，平台核实过的发言。

**只读 `blocks` 里发布出来的消息**（``kind = message``、参与者写的、显示在房间里
的）。agent 会话自己的记录（草稿、压缩摘要、工具参数、平台注入给会话的块）一概
不读：那里可能有它从某个人的私人记忆里读到、却没有说出来的东西，读进 team 那一份
就泄露了（`memory.dream` 开头第 2 条）。发布出来的消息谁在场谁就看得见，喂给同一
范围的作用域不会让任何人多看到什么。

**每个作用域只读它自己的那几段对话**，按房间此刻的样子判：

- team：公开频道（不是私聊、不是私密频道、没被删掉）的主线，和它下面的任务、支线。
- 某个人 H 的 private：H 和一位 AI 队友的私聊（私聊的人那一席是 H，对面那一席是
  AI），没被删掉。人与人之间的私聊不读。
- 私密频道（和它下面的任务、支线）不喂给任何一份。

一条消息算谁说的：成员自己写的是来源（`FedMessage.citable`）；AI 队友的发言、
成员的个人芝士代发的，只当上下文喂（截短，不能被引用）。私聊里只认 H 自己的话。

**读到哪按号算**（`blocks.seq`，每段对话按提交顺序递增）。一次最多读
`MAX_CONVS_PER_DREAM` 段、`PROMPT_TRANSCRIPT_MAX` 字，一段最多 `CONV_PAGE_MAX_CHARS`
字，按完整消息切：读不完的留成积压，下一次从读到的那一号接着读。
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.obs import scrub_secrets
from app.domain.block.models import Block, BlockKind, by_assistant
from app.domain.conversation.models import Conversation as ConversationRow
from app.domain.conversation.services import room_column
from app.domain.event_author import AuthorType
from app.domain.identity.handles import looks_like_agent_handle, names_a_person
from app.domain.memory.dream import (
    AI_MSG_MAX_CHARS,
    CONV_PAGE_MAX_CHARS,
    MAX_CONVS_PER_DREAM,
    MSG_MAX_CHARS,
    PROMPT_TRANSCRIPT_MAX,
    FedMessage,
    ScopeCursor,
)
from app.domain.memory.dream_prompt import Conversation, Line, line_text
from app.domain.room_task.place import PlaceResolver
from app.domain.topic.models import Topic, is_private_chat, private_chat
from app.domain.topic_membership.services import TopicMemberService

#: 显示在房间里的那些（和 `block.indexed_rows.SHOWN_ROWS` 同一条判据）。
_IN_ROOM = text("COALESCE(blocks.meta ->> 'in_room', '') <> 'false'")

#: 一段对话一次最多取多少条消息来切页：一页 `CONV_PAGE_MAX_CHARS` 字装不下更多。
_ROWS_PER_PAGE = 400


@dataclass
class Batch:
    """一个作用域这一次读到的：喂给模型的那几段、可以被引用的消息、读完之后每段
    对话推进到的号，以及还有没有没读完的。"""

    conversations: list[Conversation] = field(default_factory=list)
    fed: list[FedMessage] = field(default_factory=list)
    advanced: dict[str, tuple[int, datetime]] = field(default_factory=dict)
    backlog: bool = False

    @property
    def has_messages(self) -> bool:
        return any(message.citable for message in self.fed)


@dataclass(frozen=True)
class _Candidate:
    conversation_id: uuid.UUID
    room: Topic
    last_seq: int
    first_at: datetime


def _messages():
    return (
        Block.kind == BlockKind.message,
        Block.author_type == AuthorType.participant,
        _IN_ROOM,
    )


async def private_chat_owners(
    session: AsyncSession, project_id: uuid.UUID
) -> dict[uuid.UUID, str]:
    """这个项目里每一间「一个人和一位 AI 队友」的私聊 → 那个人。"""
    rooms = (
        await session.scalars(
            select(Topic).where(
                Topic.project_id == project_id,
                private_chat(),
                Topic.deleted_at.is_(None),
            )
        )
    ).all()
    members = TopicMemberService(session)
    owners: dict[uuid.UUID, str] = {}
    for room in rooms:
        seats = await members.private_seats(room.id)
        if seats is None:
            continue
        owner, peer = seats
        if names_a_person(owner) and looks_like_agent_handle(peer):
            owners[room.id] = owner
    return owners


async def _candidates(
    session: AsyncSession, project_id: uuid.UUID, *, floor: datetime
) -> list[_Candidate]:
    """``floor`` 之后有消息的每段对话，连同它所在的房间（房间被删了的不算）。"""
    rows = (
        await session.execute(
            select(
                Block.conversation_id,
                func.max(Block.seq),
                func.min(Block.created_at),
            )
            .where(
                Block.project_id == project_id,
                Block.created_at >= floor,
                *_messages(),
            )
            .group_by(Block.conversation_id)
        )
    ).all()
    if not rows:
        return []
    rooms_of: dict[uuid.UUID, uuid.UUID] = {
        conversation: room
        for conversation, room in (
            await session.execute(
                select(ConversationRow.id, room_column(ConversationRow.id)).where(
                    ConversationRow.id.in_([row[0] for row in rows])
                )
            )
        ).all()
    }
    topics = {
        topic.id: topic
        for topic in (
            await session.scalars(
                select(Topic).where(
                    Topic.id.in_(set(rooms_of.values())), Topic.deleted_at.is_(None)
                )
            )
        ).all()
    }
    out = []
    for conversation_id, last_seq, first_at in rows:
        room_id = rooms_of.get(conversation_id)
        room = topics.get(room_id) if room_id is not None else None
        if room is not None:
            out.append(_Candidate(conversation_id, room, int(last_seq), first_at))
    return sorted(out, key=lambda c: (c.first_at, str(c.conversation_id)))


async def _label(session: AsyncSession, candidate: _Candidate) -> str:
    place = await PlaceResolver(session).conversation(candidate.conversation_id)
    room = candidate.room
    if is_private_chat(room):
        return "私聊"
    if place is not None and place.task is not None:
        return f"频道「{room.title}」里的任务「{place.task.title}」"
    if place is not None and place.thread is not None:
        return f"频道「{room.title}」里的一条支线"
    return f"频道「{room.title}」"


def _line(block: Block, *, owner: str | None) -> tuple[Line, FedMessage | None] | None:
    """一条消息喂进去的样子，和它能不能被引用；不该喂的是 None。"""
    author = block.author or ""
    content = scrub_secrets(block.content or "").strip()
    if not content:
        return None
    if looks_like_agent_handle(author) or by_assistant(block):
        return Line(None, author, block.created_at, content[:AI_MSG_MAX_CHARS]), None
    if not names_a_person(author) or (owner is not None and author != owner):
        return None
    shown = content[:MSG_MAX_CHARS]
    return (
        Line(str(block.id), author, block.created_at, shown),
        FedMessage(block.id, author, block.created_at, shown, citable=True),
    )


async def collect(
    session: AsyncSession,
    project_id: uuid.UUID,
    cursor: ScopeCursor,
    *,
    private_rooms: dict[uuid.UUID, str],
    owner: str | None,
) -> Batch:
    """一个作用域（``owner`` 为 None 是 team）这一次要读的消息。

    ``private_rooms`` 是 `private_chat_owners` 的答案：team 跳过所有私聊，某个人的
    那一份只读他的那几间。"""
    batch = Batch()
    total = 0
    for candidate in await _candidates(session, project_id, floor=cursor.floor):
        room = candidate.room
        if owner is None:
            if is_private_chat(room) or room.members_only:
                continue
        elif private_rooms.get(room.id) != owner:
            continue
        after = cursor.seq(candidate.conversation_id)
        if candidate.last_seq <= after:
            continue
        if len(batch.advanced) >= MAX_CONVS_PER_DREAM or total >= PROMPT_TRANSCRIPT_MAX:
            batch.backlog = True
            break
        blocks = (
            await session.scalars(
                select(Block)
                .where(
                    Block.conversation_id == candidate.conversation_id,
                    Block.seq > after,
                    Block.created_at >= cursor.floor,
                    *_messages(),
                )
                .order_by(Block.seq)
                .limit(_ROWS_PER_PAGE)
            )
        ).all()
        page_limit = min(CONV_PAGE_MAX_CHARS, PROMPT_TRANSCRIPT_MAX - total)
        lines: list[Line] = []
        fed: list[FedMessage] = []
        used = 0
        read_to: tuple[int, datetime] | None = None
        for block in blocks:
            made = _line(block, owner=owner)
            if made is not None:
                size = len(line_text(made[0])) + 1
                if lines and used + size > page_limit:
                    break
                used += size
                lines.append(made[0])
                if made[1] is not None:
                    fed.append(made[1])
            read_to = (block.seq, block.created_at)
        if read_to is None:
            continue
        if read_to[0] < candidate.last_seq:
            batch.backlog = True
        batch.advanced[str(candidate.conversation_id)] = read_to
        if fed:
            batch.conversations.append(
                Conversation(await _label(session, candidate), lines)
            )
            batch.fed.extend(fed)
            total += used
    return batch
