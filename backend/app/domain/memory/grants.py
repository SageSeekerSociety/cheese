"""一轮对话对记忆能做什么：开轮时平台落一行授权（`turn_memory_grants`），
`cheese_memory` 每一次调用按它判。

会话凭证一发三十天，只说「哪个项目、哪段对话、哪位 agent」，分不出是哪一轮、
跑在哪一次启动、哪台主机上；private 记忆读得读不得、读谁的，恰恰取决于这几样。
所以授权跟着轮次走：

- **开轮签发**（`issue`）：输入交给这一轮的会话之前落库。``launch_id`` 是那一刻
  这个座位的 runner 注册的那一次（`launch_id`：骨架加 worker epoch），``host_id``
  是会话进程所在的那台主机；``allowed_owners`` 已经过电脑主人核验
  （`agent.turn_speakers`）：私聊里是那一位（``full``），多人的地方是这一轮答的
  那几位（``communication``）。
- **插话扩权与收回**（`widen` / `narrow`）：插进正在跑的那一轮的人，送进去之前加
  进来，没送到就拿回去。
- **调用时合并**（`merge`）：同一个座位同时开着的几轮（插在一轮中间的输入落在
  正在跑的那一轮里）各有一行，调用时把仍然开着、启动和主机都对得上的那几行并成
  一份（`ActiveGrant`）。判「开着、对得上」的是调用方
  （`agent.queries.memory_grant_for_call`）：轮次和会话的行在上面那一层。

这一层只认这张表；轮次关没关、会话现在在哪，都是调用方读好了交进来的。
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError
from app.domain.day_windows import utc_now
from app.domain.memory.models import TurnMemoryGrant

#: 这一轮不碰任何人的 private。
PRIVATE_NONE = "none"
#: 私聊：那一位的全部私人记忆。
PRIVATE_FULL = "full"
#: 多人的地方：``allowed_owners`` 那几位的 communication 记录。
PRIVATE_COMMUNICATION = "communication"


def launch_id(harness: str, epoch: int) -> str:
    """一次启动的名字：骨架和平台发给它的 runner 的那一次注册（worker epoch）。

    runner 给一次 run 起的名字（``X-Cheese-Run``，``harness/epoch/seq``）以它开头，
    所以一次调用来自哪一次启动，对一下前两段就知道。"""
    return f"{harness}/{epoch}"


class GrantRefused(ForbiddenError):
    """这一次调用没有授权。理由是给调用的 agent 读的，从不带任何一条私人记忆的
    名字或正文：403 之前什么都没查。"""


@dataclass(frozen=True)
class ActiveGrant:
    """这一次调用凭的授权：同一个座位此刻开着、启动和主机都对得上的那几轮并成
    的一份。``work_ids`` 新的在前；``instance_handle`` 是这个座位的 agent 在项目里
    的键（`agent_turns.agent_handle`），私人记忆的改动记录落在本人和它的私聊里时
    用它找那间房。"""

    project_id: uuid.UUID
    conversation_id: uuid.UUID
    agent_handle: str
    harness: str
    allow_team_write: bool
    private_mode: str
    allowed_owners: tuple[str, ...]
    work_ids: tuple[uuid.UUID, ...]
    instance_handle: str | None

    @property
    def work_id(self) -> uuid.UUID:
        """这一次调用记在哪一轮名下：最新开的那一轮。"""
        return self.work_ids[0]


def _mode(private_for: str | None, owners: Sequence[str]) -> str:
    if private_for:
        return PRIVATE_FULL
    return PRIVATE_COMMUNICATION if owners else PRIVATE_NONE


async def issue(
    session: AsyncSession,
    *,
    work_id: uuid.UUID,
    project_id: uuid.UUID,
    conversation_id: uuid.UUID,
    agent_handle: str,
    harness: str,
    launch: str,
    host_id: str,
    allow_team_write: bool,
    private_for: str | None,
    speakers: Sequence[str],
) -> None:
    """给这一轮落一行授权（已有就整行换成这一次的：同一轮的输入又交了一次，
    启动和主机以这一次为准）。

    ``private_for`` 是私聊里那一位（`turn_speakers.private_memory_for`），
    ``speakers`` 是多人的地方这一轮答的那几位（`turn_speakers.talk_notes_for`）；
    两者都已经过电脑主人核验。私聊里只认前者。"""
    owners = [private_for] if private_for else list(dict.fromkeys(speakers))
    values = {
        "project_id": project_id,
        "conversation_id": conversation_id,
        "agent_handle": agent_handle,
        "harness": harness,
        "launch_id": launch,
        "host_id": host_id,
        "allow_team_write": allow_team_write,
        "private_mode": _mode(private_for, owners),
        "allowed_owners": owners,
    }
    await session.execute(
        insert(TurnMemoryGrant)
        .values(work_id=work_id, grant_version=1, **values)
        .on_conflict_do_update(
            index_elements=[TurnMemoryGrant.work_id],
            set_={
                **values,
                "grant_version": TurnMemoryGrant.grant_version + 1,
                "updated_at": utc_now(),
            },
        )
    )


async def _locked(session: AsyncSession, work_id: uuid.UUID) -> TurnMemoryGrant | None:
    return await session.scalar(
        select(TurnMemoryGrant)
        .where(TurnMemoryGrant.work_id == work_id)
        .with_for_update()
    )


async def widen(
    session: AsyncSession, work_id: uuid.UUID, owners: Sequence[str]
) -> tuple[str, ...]:
    """插话的人送进这一轮之前加进来；返回这一次新加的那几位（本来就在的不算，
    没送到时 `narrow` 只拿回这几位）。私聊里那一位的整份授权不动：私聊里插话的
    只会是他本人。"""
    grant = await _locked(session, work_id)
    if grant is None or grant.private_mode == PRIVATE_FULL:
        return ()
    held = list(grant.allowed_owners or [])
    added = tuple(o for o in dict.fromkeys(owners) if o and o not in held)
    if not added:
        return ()
    grant.allowed_owners = [*held, *added]
    grant.private_mode = PRIVATE_COMMUNICATION
    grant.grant_version += 1
    await session.flush()
    return added


async def narrow(
    session: AsyncSession, work_id: uuid.UUID, owners: Sequence[str]
) -> None:
    """插话没送到：`widen` 为它加进来的那几位拿回去。"""
    if not owners:
        return
    grant = await _locked(session, work_id)
    if grant is None or grant.private_mode == PRIVATE_FULL:
        return
    kept = [o for o in grant.allowed_owners or [] if o not in set(owners)]
    grant.allowed_owners = kept
    grant.private_mode = PRIVATE_COMMUNICATION if kept else PRIVATE_NONE
    grant.grant_version += 1
    await session.flush()


async def withdraw(session: AsyncSession, work_id: uuid.UUID) -> None:
    """这一轮的输入没有交出去：它的授权一并收回。"""
    grant = await session.get(TurnMemoryGrant, work_id)
    if grant is not None:
        await session.delete(grant)
        await session.flush()


async def candidates(
    session: AsyncSession, conversation_id: uuid.UUID, agent_handle: str
) -> list[TurnMemoryGrant]:
    """这个座位名下的授权，新的在前。哪几行的轮次还开着由调用方判。"""
    return list(
        (
            await session.scalars(
                select(TurnMemoryGrant)
                .where(
                    TurnMemoryGrant.conversation_id == conversation_id,
                    TurnMemoryGrant.agent_handle == agent_handle,
                )
                .order_by(TurnMemoryGrant.created_at.desc())
            )
        ).all()
    )


def merge(
    rows: Sequence[TurnMemoryGrant], *, instance_handle: str | None
) -> ActiveGrant:
    """几行同一个座位、同一次启动的授权并成一份（``rows`` 新的在前，非空）。

    同一段对话的几轮地点一样，私聊与否、team 能不能写也一样；只有答的人会因轮
    而异，所以多人的地方把各轮答的人合在一起：他们的话都已经送进了这同一个会话。
    私聊里每一轮都是那一位，取最新那一行。"""
    newest = rows[0]
    full = [r for r in rows if r.private_mode == PRIVATE_FULL]
    if full:
        mode, owners = PRIVATE_FULL, tuple(full[0].allowed_owners[:1])
    else:
        owners = tuple(dict.fromkeys(o for r in rows for o in (r.allowed_owners or [])))
        mode = PRIVATE_COMMUNICATION if owners else PRIVATE_NONE
    return ActiveGrant(
        project_id=newest.project_id,
        conversation_id=newest.conversation_id,
        agent_handle=newest.agent_handle,
        harness=newest.harness,
        allow_team_write=all(r.allow_team_write for r in rows),
        private_mode=mode,
        allowed_owners=owners,
        work_ids=tuple(r.work_id for r in rows),
        instance_handle=instance_handle,
    )
