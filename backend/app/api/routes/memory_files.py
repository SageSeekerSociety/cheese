"""记忆的读、写、删 —— 给面板和文档芝士用的那一面。

真相在 `memory_files`（见 `app/domain/memory/files_store.py`），这里只是把它露
出来。两条规矩，都是产品决定，不是实现细节：

- **team 是项目里读得到它的人共读的，改它要有配置 AI 队友的权限**（#3830）。
  agent 用 `cheese_memory` 改了 team，会在写它的那段对话的现场里留一条带 diff 的
  记录，所以「谁删的」追得回来。
- **private 只有本人看得见、写得动，项目管理员也不例外。** 它多半是芝士从这个人
  的私聊里记下的，私聊管理员进不去，记忆也不该是后门；「这是谁的判断」正是
  private 这一层唯一要保住的东西。越权读写一律 403。

冲突这一路（版本对不上）在 `MemoryFileStore` 里是 409，带着当前版本号回来；这里
不吞它、也不重试——写入方就在现场，重读一次比自动合并两段散文安全。
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import ActorResolverDep
from app.api.request_deps import DbSession
from app.api.response import ok, page, typed_response
from app.api.write_access import ROUTE_DECIDES, Can, InProject
from app.core.errors import (
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)
from app.core.sentences import say
from app.domain.day_windows import utc_now
from app.domain.memory import history
from app.domain.memory.files import Memory, MemoryFileScope, MemoryType, clean_name
from app.domain.memory.files_store import MemoryFileMissing, MemoryFileStore
from app.domain.memory.index import render_index
from app.domain.memory.models import MemoryFileChange, MemoryFileRecord
from app.domain.memory.writers import MemoryWriter
from app.domain.project_permissions import Permission

router = APIRouter(prefix="/memory/files", tags=["memory"])


def _file_out(row: MemoryFileRecord) -> dict:
    return {
        "id": str(row.id),
        "scope": row.scope.value,
        "owner_handle": row.owner_handle,
        "name": row.name,
        "type": row.memory_type.value,
        "description": row.description,
        "body": row.body,
        "version": row.version,
        "updated_by": row.updated_by,
        "created_at": row.created_at.isoformat(),
        # 回写时对的是这一版；和 `updated_at` 分开说，因为并发那一侧只认版本号
        # ——时间戳在两边是不同的钟。
        "updated_at": row.updated_at.isoformat(),
    }


def _scope_of(raw: str) -> MemoryFileScope:
    """A project's scope. A person's own memory is in no project: it is read
    and written on their settings page and by their own 芝士, never here."""
    try:
        scope = MemoryFileScope(raw)
    except ValueError as exc:
        raise ValidationError(say("memoryScopeInvalid")) from exc
    if scope is MemoryFileScope.personal:
        raise ValidationError(say("memoryScopeInvalid"))
    return scope


async def _readable(
    db: AsyncSession,
    resolver: ActorResolverDep,
    project_id: uuid.UUID,
    owner: str | None,
) -> str:
    """谁在读，读不读得到，一起答完；返回读的人自己的 handle。

    team：项目里读得到它的人就读得到。private：只有本人，项目管理员也不例外——
    它多半是芝士从这个人的私聊里记下的，私聊管理员进不去，记忆也不该是后门。
    别人问起一个 private 作用域时答 403 而不是 404——private 的存在本身不是
    秘密，里面的内容才是，而 404 会让本人也以为自己的记忆不见了。

    文档芝士读 team 也走这一道（`cheese_memory.project`）：它拿的是委托凭证，
    `resolve` / `authorize_project` 按它的答案读者复核项目读权限，所以它读到的
    team 就是这次问题的每个读者都读得到的那一份。
    """
    actor = await resolver.resolve(project_id=project_id)
    await resolver.authorize_project(actor, project_id=project_id)
    if owner is not None and owner != actor.handle:
        raise ForbiddenError(say("privateMemoryOwnerSees"))
    return actor.handle


async def _writable(
    db: AsyncSession,
    resolver: ActorResolverDep,
    project_id: uuid.UUID,
    owner: str | None,
) -> str:
    """谁在写/删，写不写得动，一起答完；返回动手的人自己的 handle。

    private 只认本人，和读的那一道同一条规则、同一个码。team 是项目的 AI 队友
    共用的那一份，改它就是配置 AI 队友（#3830）：读得到的人不一定改得动。
    """
    actor = await resolver.resolve(project_id=project_id)
    await resolver.authorize_project(
        actor,
        project_id=project_id,
        permission=Permission.configure_agents if owner is None else None,
    )
    if owner is not None and owner != actor.handle:
        raise ForbiddenError(say("privateMemoryOwnerSees"))
    return actor.handle


def _name_of(body: dict) -> str:
    """要写、要删的是哪一条。名字合不合规矩由写入边界判（`files.breach`），
    这里只拦一个空名字：它连「哪一条」都没说。"""
    name = str(body.get("name") or "").strip()
    if not name:
        raise ValidationError(say("memoryNameEmpty"))
    return name


def _version_of(body: dict) -> int | None:
    raw_version = body.get("version")
    if raw_version is None:
        return None
    try:
        return int(raw_version)
    except (TypeError, ValueError) as exc:
        raise ValidationError(say("versionMustBeInteger")) from exc


def _text_of(body: dict, field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str):
        raise ValidationError(say("memoryFieldMustBeString", field=field))
    return value


def _owner_of(scope: MemoryFileScope, owner: str | None) -> str | None:
    """private 必须点名是谁的；team 没有 owner（传了也不看）。"""
    if scope is MemoryFileScope.team:
        return None
    if not owner:
        raise ValidationError(say("privateMemoryNeedsOwner"))
    return owner


@router.get("")
async def list_memory_files(
    db: DbSession,
    resolver: ActorResolverDep,
    project_id: uuid.UUID,
    scope: str = Query("team"),
    owner_handle: str | None = None,
) -> dict:
    """一个作用域下的全部记忆，带字段和版本号，外加平台现拼的那份索引。

    一次性给全，不是分页：一个作用域的记忆就是几十条，而面板要拿它画条目，
    文档芝士要拿 ``index`` 先看有哪些——分页只会把一个整块的东西切碎又让人拼回去。
    ``index`` 和注入给房间里芝士的那一份是同一个生成器（`index.render_index`）。
    """
    which = _scope_of(scope)
    owner = _owner_of(which, owner_handle)
    await _readable(db, resolver, project_id, owner)
    rows = await MemoryFileStore(db).list(project_id, which, owner)
    return ok(
        {
            **page([_file_out(r) for r in rows], len(rows)),
            "index": render_index(rows, which),
        }
    )


@router.put("", dependencies=[ROUTE_DECIDES])
async def write_memory_file(
    body: dict, db: DbSession, resolver: ActorResolverDep
) -> dict:
    """写下一条整的：``version`` 缺省是新建（同名已在就是冲突），否则替换那一版
    （对不上就是冲突，`MemoryFileStore.put`）。

    名字、类型、一句话描述、正文分开给；写不进去就拒绝（422），一个字都不写：
    写的人手上就有这一条，当场就改得对。判据和 agent 那一路是同一道
    （`files_store.reason_not_written`）。

    谁写得动由 `_writable` 答：team 要配置 AI 队友的权限，private 只认本人。
    """
    try:
        project_id = uuid.UUID(str(body.get("project_id") or ""))
    except ValueError as exc:
        raise ValidationError(say("projectIdInvalid")) from exc
    which = _scope_of(str(body.get("scope") or "team"))
    owner = _owner_of(which, (body.get("owner_handle") or "").strip() or None)
    actor = await _writable(db, resolver, project_id, owner)
    name = _name_of(body)
    try:
        memory_type = MemoryType(str(body.get("type") or ""))
    except ValueError as exc:
        raise ValidationError(say("memoryTypeInvalid")) from exc
    memory = Memory(
        name=name,
        type=memory_type,
        description=_text_of(body, "description").strip(),
        body=_text_of(body, "body"),
    )
    written = await MemoryFileStore(db).put(
        project_id=project_id,
        scope=which,
        owner_handle=owner,
        memory=memory,
        expected_version=_version_of(body),
        by=actor,
        writer=MemoryWriter.panel,
        provenance={
            "source_kind": "panel",
            "actor_handle": actor,
            "recorded_at": utc_now().isoformat(),
        },
    )
    assert written.row is not None
    return ok({"file": _file_out(written.row)})


@router.post("/delete", dependencies=[ROUTE_DECIDES])
async def delete_memory_file(
    body: dict, db: DbSession, resolver: ActorResolverDep
) -> dict:
    """删掉一条记忆。``version`` 给了就只删那一版（对不上是冲突）。

    删除和写入同一道闸：team 读得到就删得动，private 只认本人（`_writable`）。
    """
    try:
        project_id = uuid.UUID(str(body.get("project_id") or ""))
    except ValueError as exc:
        raise ValidationError(say("projectIdInvalid")) from exc
    which = _scope_of(str(body.get("scope") or "team"))
    owner = _owner_of(which, (body.get("owner_handle") or "").strip() or None)
    actor = await _writable(db, resolver, project_id, owner)
    name = _name_of(body)
    try:
        await MemoryFileStore(db).delete(
            project_id=project_id,
            scope=which,
            owner_handle=owner,
            name=name,
            expected_version=_version_of(body),
            by=actor,
            writer=MemoryWriter.panel,
        )
    except MemoryFileMissing as exc:
        raise ValidationError(str(exc)) from exc
    return ok({"deleted": clean_name(name), "deleted_by": actor})


class MemoryChangeOut(BaseModel):
    """一次改动：谁、从哪条路、什么时候、哪一条，和它的 diff。"""

    id: str
    scope: str
    owner_handle: str
    name: str
    writer: str
    changed_by: str
    created_at: str
    created: bool
    deleted: bool
    diff: str


class MemoryChangesOut(BaseModel):
    """一页改动，新的在前；``next`` 是下一页的 ``before``，读到头了为空。"""

    data: list[MemoryChangeOut]
    next: str | None = None


class MemoryFileOut(BaseModel):
    id: str
    scope: str
    owner_handle: str
    name: str
    type: str
    description: str
    body: str
    version: int
    updated_by: str
    created_at: str
    updated_at: str


class MemoryRestoredOut(BaseModel):
    """恢复之后那条记忆现在的样子。"""

    file: MemoryFileOut


def _change_out(row: MemoryFileChange) -> dict:
    return {
        "id": str(row.id),
        "scope": row.scope.value,
        "owner_handle": row.owner_handle,
        "name": row.name,
        "writer": row.writer.value,
        "changed_by": row.changed_by,
        "created_at": row.created_at.isoformat(),
        # 是新建还是删除，面板据此说这一行做了什么、恢复按钮在不在（新建没有
        # 「改之前」可恢复）。正文不整份给：一条改动很密的记忆一个月能有几百版，
        # 面板要画的只是差在哪。
        "created": row.before is None,
        "deleted": row.after is None,
        "diff": history.diff_of(row),
    }


def _change_cursor(row: MemoryFileChange) -> str:
    return f"{row.created_at.isoformat()}|{row.id}"


def _read_change_cursor(cursor: str) -> history.Cursor:
    try:
        at, _, of = cursor.partition("|")
        return datetime.fromisoformat(at), uuid.UUID(of)
    except ValueError as error:
        raise BadRequestError(say("listCursorUnreadable")) from error


@router.get("/history", **typed_response(MemoryChangesOut))
async def list_memory_changes(
    db: DbSession,
    resolver: ActorResolverDep,
    project_id: uuid.UUID,
    scope: str = Query("team"),
    owner_handle: str | None = None,
    before: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = history.PAGE,
) -> dict:
    """一个作用域的改动（`history.RETENTION` 之内，新的在前），一页一页地读：
    ``before`` 是上一页的 ``next``，``next`` 为空就是读到头了。保留期内的每一条
    都翻得到。

    谁读得到和读记忆同一道门（`_readable`）：team 是项目里的人，某个人的
    private 只有他本人，管理员也一样答 403。
    """
    which = _scope_of(scope)
    owner = _owner_of(which, owner_handle)
    await _readable(db, resolver, project_id, owner)
    rows, more = await history.changes(
        db,
        project_id,
        which,
        owner,
        before=None if before is None else _read_change_cursor(before),
        limit=limit,
    )
    return ok(
        {
            "data": [_change_out(r) for r in rows],
            "next": _change_cursor(rows[-1]) if more and rows else None,
        }
    )


@router.post(
    "/projects/{project_id}/history/{change_id}/restore",
    **typed_response(MemoryRestoredOut),
)
async def restore_memory_change(
    change_id: uuid.UUID,
    at: Annotated[InProject, Can(Permission.ask_agent)],
    db: DbSession,
    resolver: ActorResolverDep,
) -> dict:
    """把一条记忆写回这一次改动之前的样子（`history.restore`）。

    `Can(ask_agent)` 是进门的那一道：能和芝士说话的人才有记忆可恢复。进门之后
    和写入同一道门（`_writable`）：恢复就是一次写入，team 要能配置 AI 队友，
    private 只有本人，写不动这个作用域的人也恢复不了它。恢复本身留下一条新的
    改动记录。
    """
    row = await history.change(db, change_id)
    if row is None or row.project_id != at.project.id:
        raise NotFoundError(say("memoryChangeNotFound"))
    owner = row.owner_handle or None
    actor = await _writable(db, resolver, at.project.id, owner)
    written = await history.restore(db, row, by=actor)
    return ok({"file": _file_out(written)})
