"""Agent session — where ONE agent's conversation in one place got to.

The third of the three layers the other two already name (see
:mod:`app.domain.agent_instance.models`): a **type** is 出厂设置 and belongs to no
project, an **instance** is that type working in one project and owns what it has
learned there, and a **session** is one conversation that may be thrown away.
Until now the third layer was a single ``topics.session_id`` column, which said —
structurally, not by policy — that a place hosts at most one agent.

Keyed by ``(conversation, agent_handle, harness)`` — so a room can host several
agents at once and each keeps its own conversation, and a task is worked in a
conversation of its own rather than inside the room's. A conversation is a room
or a task (:mod:`app.domain.conversation.models`); its id is the room's or the
task's own. ``agent_handle`` is
:attr:`~app.domain.agent_instance.services.ResolvedAgent.handle`, the same key the
agent's memory pool is named by — not the instance's uuid, because a project that
never configured an agent has no instance row at all and NULL does not compare
equal to NULL in a unique index. It is also not the authorship handle
(``cheese-<topic hex>``): that answers "who took this action", while this answers
"whose conversation is this".

One consequence worth stating: the implicit default and a later-configured
instance that uses the same harness and is called ``cheese`` share a key,
so configuring one inherits the conversation the project's 芝士 already had.
That is the same continuity-over-purity call ``ResolvedAgent`` already makes
for the memory pool.

Handing a topic to a different agent therefore destroys nothing — the new agent
looks up a key that has no row and starts fresh, and handing it back finds the
old row still there.

A row also carries WHERE this conversation's process runs
(``runtime_location``). The machine its work is placed on is the execution
environment it is attached to (``app.domain.environment``), of the choice
that is the agent's own, kept per (conversation, agent) in
``agent_environments``; a room, a task or a project holds only the default a
new agent takes (``agent/environment.environment_of``).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.domain.common import Timestamps, UuidPk

# The registry `conversation_id` points at: mapped wherever a session is, so the
# foreign key resolves in a process that never imports `app.models`.
from app.domain.conversation.models import Conversation  # noqa: F401

#: The key of a recorded place (``AgentSession.runtime_location``) naming
#: where the session's conversation is, while the session has been placed away
#: from it and has not yet started there: a [session host, room generation]
#: pair (`agent.session_move`).
CONVERSATION_ON = "conversation_on"
#: The key of a recorded place naming the conversation the platform started
#: the session on there (its runner's id at the start). The row's conversation
#: changes only by what the platform decides: a report from any other runner —
#: the computer the session left, one left over from an earlier stay — names
#: nothing the room goes on with (`chat_places`).
STARTED_CONVERSATION = "started_conversation"
#: The key of a recorded place saying the session ran on the deployment's
#: session host there, as it was configured then; and of the same said of the
#: computer its conversation is on (``CONVERSATION_ON``). A conversation that
#: ran there was handed every member's content, whatever that computer is now.
ON_SESSION_HOST = "on_session_host"
CONVERSATION_ON_SESSION_HOST = "conversation_on_session_host"
#: The key of a recorded place holding when the credential this launch of the
#: session was started with was issued (its ``iat``). Every credential the
#: platform issues the seat after that — bound to a machine, or minted again
#: for an executor restart — is issued later; one from an earlier launch, kept
#: by whatever held it then, is issued earlier, and the memory tool refuses it
#: (`agent.queries.memory_grant_for_call`).
LAUNCH_ISSUED_AT = "launch_issued_at"


@dataclass(frozen=True, slots=True)
class SessionPlace:
    """一条会话解析出来的地点。

    一条会话分别记录进程所在的会话机和工作机器的租约。更换工作机器时，
    会话进程留在原来的会话机上。

    工作机器那一半是**房间**的（一个话题一个容器，2026-09-28 决定，推翻结论 60）：
    ``lease`` 是房间那一项选择落到这条会话上的那一份，同一条会话的每一轮拿到同一个
    句柄，同一个房间里的两条会话拿到同一台机器上的两份。会话机那一半仍然是这条会话
    自己的。
    """

    #: 会话机：这条会话的进程在哪台机器上。
    machine: str
    #: 哪条通道开的这个进程——通道自己认领会话时按它过滤。
    channel: str
    #: 这一代资源。房间重开会换代，旧代的凭证与残留进程一律不再当作本会话的。
    resource_id: str
    #: 骨架自己要记的运行状态（状态目录、agent handle 之类），平台不解析。
    runtime: dict
    #: 工作机器租约：这条会话的手。私聊这类"手就在会话机上"的路子没有单独的租约。
    lease: dict | None


class AgentSession(UuidPk, Timestamps, Base):
    __tablename__ = "agent_sessions"
    # One session per agent per conversation.
    __table_args__ = (
        Index(
            "uq_agent_sessions_conversation",
            "conversation_id",
            "agent_handle",
            "harness",
            unique=True,
        ),
    )

    # The conversation this session is in: a room's or a task's id.
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    # ResolvedAgent.handle — the agent's key inside its project.
    agent_handle: Mapped[str] = mapped_column(String(64))
    # 哪个骨架跑的这条会话。模型上没有默认值：一个不说骨架的写入，等于把「跑的是
    # 哪个」又答了一遍（结论 28 说只许有一个答法，那个答法是部署设置加项目设置）。
    # 每一条写路径都说得出来——全走 ``AgentSessionRepository._upsert``，它显式传
    # harness——所以这里不必替谁猜。库里那一列的 DDL 默认值也在同一次改动里去掉了
    # （迁移 c9f41b7a2e08），不然这条保证只在按 metadata 建表的测试库上成立。
    harness: Mapped[str] = mapped_column(String(64))
    # What the harness resumes this conversation by. Opaque to the platform: it
    # is Claude Code's session id today and whatever the next harness hands back
    # tomorrow, so nothing here may parse it.
    #
    # NULL until the harness has handed one back. A row now appears the moment
    # this session takes a machine — which is before its first turn has said
    # anything — so "has this place run" is `resume_token IS NOT NULL`, not the
    # bare existence of a row.
    resume_token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 这条会话的进程在哪台会话机上，连同开它的通道与骨架的运行状态。
    runtime_location: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    # 这条会话上一次落位是什么时候。房间只有一块屏，归最后开屏的那条会话——
    # 排这个先后要的就是落位的时刻，不是这一行上任何一列的写入时刻。
    # ``updated_at`` 排不了：每轮跑完存 ``resume_token`` 也在动同一行，于是「最后
    # 开屏的」会变成「最后说过话的」，屏就归错了会话。
    placed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 这条对话最近一次被告知的项目现状，每一段一个摘要
    # （`prompts.SessionOpening.digests`）。下一轮只把和它不一样的那几段再
    # 说一次，好让系统提示词在会话里保持不变。NULL 是还没告诉过，或者告诉过的已经
    # 被一次上下文压缩换成了摘要（`forget_told`）：那一轮整份都说。
    told: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # 这条对话被放弃了：它长过模型的窗口，而把前面整理成摘要那次调用（压缩）
    # 自己失败了。之后每一轮都会把同一段装不下的历史再送一遍、被同样拒绝，
    # 所以平台把下一轮换成一条新会话（`abandon_opening`）。
    #
    # 单独一列，不是把 `resume_token` 置空：空已经是「这里从来没跑过」
    # （`has_any`，现场栏和算力钉都读它），一个跑了几个小时的房间不会因为一段
    # 对话被放弃就变成没跑过。读 `resume_token` 的地方见到这一列就当前者为空。
    abandoned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 这条对话是在它这一类会话的第几版规矩下开的（`prompts.Profile.generation`）。
    # 规矩换到和旧对话相矛盾的那一版时，旧对话不再续上，和被放弃的一样当作没有
    # 可续的（`resume_token`）；下一条新对话记下时一起记下它的版次（`save`）。
    # 版次开始记录之前的会话是 0。
    generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # When the drain of this session's runner began: a runner another release
    # started, at work when this release took it over, is left to finish for
    # at most ``settings.runner_drain_s`` from here (``room.sessions.lifecycle``).
    # Kept with the seat so a backend that takes over mid-drain counts from the
    # same moment. NULL while no drain is under way.
    drain_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The runner that drain is of (its ping's ``launch``): a start left by a
    # drain that never settled (its runner went away during a takeover) does
    # not count for another runner.
    drain_launch: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # What this session's agent is owed about the environment it works in and
    # has not been told: that its sandbox was destroyed (with what was
    # running) or parked.
    # The first tool call that carries a notice reads and clears it.
    environment_notice: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )


class AgentSessionMachine(Base):
    """A machine a session of this conversation was placed on, in one
    generation of its room (``resource_id``): every one, not only the one it
    is on now.

    A session row holds its current place only (``runtime_location``), and a
    session that moved between machines leaves what it wrote in the room's
    home on the machine it left: Claude Code's transcripts among it, which
    hold what the session was given and may be their only copy. Removing the
    room's generation keeps those on every machine named here
    (``room_cleanup.retire._inventory``). Written where a place is remembered
    (``AgentSessionService.remember_place``); gone with the conversation.
    """

    __tablename__ = "agent_session_machines"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "conversations.id",
            ondelete="CASCADE",
            name="fk_agent_session_machines_conversation_id_conversations",
        ),
        primary_key=True,
    )
    resource_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentEnvironment(Base):
    """The execution environment one agent works in, in one conversation
    (``agent.environment``): which sandbox spec, or which self-hosted machine.

    Kept beside the session rows rather than on them: a session row is keyed by
    harness too, so a change of the project's harness opens a new row, and the
    agent's environment is its own whichever harness runs it. Written the first
    time the agent needs one (from the task's, room's or project's default) and
    whenever someone changes it; read on every tool call that needs hands
    (``machine/session_work``).
    """

    __tablename__ = "agent_environments"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "conversations.id",
            ondelete="CASCADE",
            name="fk_agent_environments_conversation_id",
        ),
        primary_key=True,
    )
    agent_handle: Mapped[str] = mapped_column(String(64), primary_key=True)
    environment: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # Who chose it, as an actor (``identity.actor.Actor``): a sandbox on the
    # platform's machines is charged to the project, and the platform records
    # who asked for it. None when it came from a default.
    chosen_by: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentRead(Base):
    """How far one agent has read one conversation.

    One row per ``(conversation, agent seat)``: each teammate follows the room
    with its own eyes, the way every person in it does. A room where one seat's
    reading moved a shared watermark instead would hand whatever it read to
    nobody else — which is exactly the bug this table exists to end.

    The seat is the authorship handle (``cheese-<instance hex>``), not the
    resolved project handle a session row is keyed by: handing a conversation to
    another teammate should start that teammate at the beginning of what it can
    see, not let it inherit what the previous one read.

    Nothing here is per harness. A session row is, and a change of harness opens
    a new one; who has read what is not the harness's question.
    """

    __tablename__ = "agent_reads"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "conversations.id",
            ondelete="CASCADE",
            name="fk_agent_reads_conversation_id_conversations",
        ),
        primary_key=True,
    )
    agent_handle: Mapped[str] = mapped_column(String(64), primary_key=True)
    # The newest block this seat has read, as the timeline orders blocks:
    # ``(created_at, id)``. Stored together so the predicate is one comparison
    # and ties (two messages in the same microsecond) cannot loop or skip.
    read_through_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    read_through_block_id: Mapped[uuid.UUID] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
