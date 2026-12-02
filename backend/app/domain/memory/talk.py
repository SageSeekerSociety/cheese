"""多人的地方里随一轮输入给会话的那几条 communication 记忆。

一个人的 private 记忆里只有 communication 这一类会进多人的地方（频道主线、任务、
支线）：他要你怎么跟他说话。平台按类型挑出来（不靠提示词嘱咐），随这一轮的输入
交给会话（`prompts.talk_notes`），由 runner 给记着它的那一块盖上他的名。
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.memory.files import MemoryFileScope, MemoryType
from app.domain.memory.models import MemoryFileRecord


async def talk_notes(
    session: AsyncSession, project_id: uuid.UUID, handles: list[str]
) -> dict[str, dict[str, str]]:
    """``handles`` 里各位的 communication 记忆（名字 → 一句话描述加正文），按
    ``handles`` 的顺序；一条都没有的人不在结果里。"""
    if not handles:
        return {}
    rows = (
        await session.scalars(
            select(MemoryFileRecord)
            .where(
                MemoryFileRecord.project_id == project_id,
                MemoryFileRecord.scope == MemoryFileScope.private,
                MemoryFileRecord.owner_handle.in_(handles),
                MemoryFileRecord.memory_type == MemoryType.communication,
            )
            .order_by(MemoryFileRecord.name)
        )
    ).all()
    by_owner: dict[str, dict[str, str]] = {}
    for row in rows:
        body = "\n".join(f"  {line}" for line in row.body.strip().splitlines())
        by_owner.setdefault(row.owner_handle, {})[row.name] = (
            f"{row.description}\n{body}"
        )
    return {handle: by_owner[handle] for handle in handles if handle in by_owner}
