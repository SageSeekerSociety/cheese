"""Memory routes — 记忆可见 (spec §8.4).

芝士 writes memories through the platform tool `cheese_memory`, one structured row
per memory, and humans must be able to SEE (and prune) what it remembers, or the
memory is a black box. 这一条路由就是那一面：读 `memory_files`（`files_store.py`），
不是上一版的条目池。

看的是两份：**项目共享的那一份**（`team`，项目里谁写的就是谁的），加上**问的人
自己那一份**（`private`，跟人跟项目走）。别人的 private 不在这里——它属于那个人，
项目管理员也读不到。

条目池（`memory_entries`）已经没有写入方了，而且它那一份既不注入提示词、也没有读点：
再照着它列一遍，读到的是一屏「暂无记忆」，而 `memory_files` 里明明有几十条。修剪
删的是那一行（`MemoryFileStore.delete`）；索引由平台按行现拼，删掉的那条下一轮就
不在索引里了。
"""

import uuid
from datetime import datetime
from typing import Protocol

from fastapi import APIRouter
from sqlalchemy.orm import Mapped

from app.api.auth import ActorResolverDep
from app.api.request_deps import DbSession
from app.api.response import ok, page
from app.api.write_access import ROUTE_DECIDES
from app.core.errors import ForbiddenError, NotFoundError, ValidationError
from app.core.sentences import say
from app.domain.memory.files import MemoryFileScope, MemoryType
from app.domain.memory.files_store import MemoryFileStore
from app.domain.memory.writers import MemoryWriter
from app.domain.project_permissions import Permission

router = APIRouter(prefix="/memory", tags=["memory"])


# `MemoryFileStore` 交回来的行，这一页只读属性。形状写在这里、不导入
# `app.domain.memory.models`，是架构守卫 C2 对路由的要求：路由手上就有会话和 ORM，
# 读得到另一张表的模型，而它跳过的是那个领域自己的存取层。成员声明成 `Mapped[...]`，
# 和模型里写的一模一样——pyright 拿调用方的 `MemoryFileRecord` 跟这里的**类成员**
# 比对，写 `uuid.UUID` 这样的裸类型接不住 `Mapped[uuid.UUID]`；从实例上读出来仍是
# 被包住的那个值。和 `routes/spaces.py` 的 `SpaceMemberRow`、`routes/projects.py` 的
# `ProjectRow` 同一形状。
class MemoryFileRow(Protocol):
    id: Mapped[uuid.UUID]
    project_id: Mapped[uuid.UUID | None]
    scope: Mapped[MemoryFileScope]
    owner_handle: Mapped[str]
    name: Mapped[str]
    memory_type: Mapped[MemoryType]
    description: Mapped[str]
    body: Mapped[str]
    version: Mapped[int]
    updated_by: Mapped[str]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


def _entry_out(row: MemoryFileRow) -> dict:
    """一条记忆，照人读的形状给：名字、类型、一句话描述和正文分开给。"""
    return {
        "id": str(row.id),
        "scope": row.scope.value,
        "owner_handle": row.owner_handle or None,
        "name": row.name,
        "type": row.memory_type.value,
        "description": row.description,
        "body": row.body,
        "version": row.version,
        "updated_by": row.updated_by,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


@router.get("")
async def list_memory(
    db: DbSession,
    resolver: ActorResolverDep,
    project_id: uuid.UUID,
    user_handle: str | None = None,
) -> dict:
    """这个项目的记忆，改过的靠前。

    ``user_handle`` 问的是另一个问题——**我自己那几条**。private 那一份是「人 ×
    项目」：某一个人在这个项目里的那一份，属于那个人，别人（连项目管理员也一样）
    读不到，所以这个参数只认本人。不传就只列项目共享的那一份：一个刚进项目的队友
    打开这一页，看到的是项目记得的事，不是别人私下的偏好。
    """
    actor = await resolver.resolve(project_id=project_id)
    await resolver.authorize_project(actor, project_id=project_id)
    if user_handle and user_handle != actor.handle:
        raise ForbiddenError(say("memoryOwnOnly"))
    store = MemoryFileStore(db)
    wanted: list[tuple[MemoryFileScope, str | None]] = [(MemoryFileScope.team, None)]
    if user_handle:
        wanted.append((MemoryFileScope.private, actor.handle))
    rows = [
        row
        for scope, owner in wanted
        for row in await store.list(project_id, scope, owner)
    ]
    # 改过的那条排前面：这一页是给人扫的，而「最近它记了什么」是扫它的人的问题。
    # 时间戳是同一台钟（`updated_at` 由数据库写），所以比字符串就等于比时刻。
    entries = sorted(
        (_entry_out(row) for row in rows), key=lambda e: e["updated_at"], reverse=True
    )
    return ok(page(entries, len(entries)))


@router.delete("/{entry_id}", dependencies=[ROUTE_DECIDES])
async def delete_memory(
    entry_id: str, db: DbSession, resolver: ActorResolverDep
) -> dict:
    """人工修剪一条记忆。

    一条记忆由「列得出它的人」删：项目共享的那一份，读得到项目的人就删得动；
    关于某个人自己那一份，只有本人。别人一律答「这条不存在」，和从没存在过的 id
    答同一句话——一个答得不一样的拒绝，等于把这个 id 告诉了不该知道它的人。
    """
    actor = await resolver.require_verified_caller()
    try:
        row_id = uuid.UUID(entry_id)
    except ValueError as exc:
        raise ValidationError(say("memoryEntryIdInvalid")) from exc
    missing = NotFoundError(say("memoryEntryNotFound"))
    store = MemoryFileStore(db)
    entry = await store.get_by_id(row_id)
    # A person's own memory is in no project: it is pruned on their settings
    # page, never here, and its id is answered as one that does not exist.
    if entry is None or entry.project_id is None:
        raise missing
    try:
        await resolver.authorize_project(
            actor,
            project_id=entry.project_id,
            permission=Permission.configure_agents
            if entry.scope is not MemoryFileScope.private
            else None,
        )
    except (ForbiddenError, NotFoundError) as exc:
        raise missing from exc
    if entry.scope is MemoryFileScope.private and entry.owner_handle != actor.handle:
        raise missing
    await store.delete(
        project_id=entry.project_id,
        scope=entry.scope,
        owner_handle=entry.owner_handle,
        name=entry.name,
        expected_version=None,
        by=actor.handle,
        writer=MemoryWriter.panel,
    )
    return ok({"deleted": entry_id})
