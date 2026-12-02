"""记忆的写入边界：读写 `memory_files`，每一条写入路都从这里过。

改记忆的路有好几条——agent 的 `cheese_memory`、面板、恢复、方法确认时并掉的、
旧表搬迁、个人芝士——它们全都经过 `create` / `update` / `put` / `delete`，所以
三件事只在这里做一次，没有哪一条路能漏：

- **判据**：名字、类型与作用域、一句话描述、正文长度（`files.breach`），像凭据的
  文字（`core.obs.scrub_secrets` 认得出的那几种）一律不收，communication 不能点
  别的成员的名（`files.names_another`）。
- **冲突是拒绝，不是合并。** 每一行带 `version`，改和删必须带回读到的那一版；对不
  上就什么都不做，把现在那一版交回去让调用方重读再改。
- **改动记录**（`memory_file_changes`）和改动在同一个事务里：改动回滚，记录跟着
  没了。内容没变的一次「改动」不记，也不算改动（``changed=False``）。
"""

# `MemoryFileStore.list` shadows the builtin inside the class body, so the
# annotations there that need the builtin name it through `builtins`.
import builtins
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import ColumnElement, delete, literal, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.obs import scrub_secrets
from app.core.sentences import say
from app.domain.day_windows import utc_now
from app.domain.memory.files import (
    Memory,
    MemoryFileScope,
    MemoryType,
    breach,
    clean_name,
    names_another,
)
from app.domain.memory.index import render_index
from app.domain.memory.models import MemoryFileChange, MemoryFileRecord
from app.domain.memory.writers import MemoryWriter
from app.domain.topic.models import Topic, is_private_chat


class MemoryFileConflict(ConflictError):
    """这一版已经不是读到的那一版了，或者同名的一条已经在了。

    ``current`` 是现在那一行（已被删掉是 None）。调用方已经判过它读得到这个作用域
    （门在写入之前），所以现在那一版的字段跟着冲突一起交回去，当轮就能合并。
    """

    def __init__(
        self, name: str, expected: int | None, current: MemoryFileRecord | None
    ):
        self.memory_name = name
        self.expected = expected
        self.current = current
        if current is None:
            detail = say("memoryFileDeleted")
        elif expected is None:
            detail = say("memoryFileAlreadyExists", current=current.version)
        else:
            detail = say(
                "memoryFileVersionMoved", expected=expected, current=current.version
            )
        data: dict = {
            "name": name,
            "expected": expected,
            "current": None if current is None else current.version,
        }
        if current is not None:
            data["entry"] = {
                "id": str(current.id),
                "version": current.version,
                "type": current.memory_type.value,
                "description": current.description,
                "body": current.body,
            }
        super().__init__(
            say("memoryFileVersionConflict", path=name, detail=detail), data=data
        )


class MemoryFileLimit(ValidationError):
    """这一条写不进去（`files.breach`、凭据、点名），一个字都没写。"""

    def __init__(self, name: str, reason: str):
        self.memory_name = name
        self.reason = reason
        super().__init__(say("memoryFileNotWritten", path=name, reason=reason))


class MemoryFileMissing(NotFoundError):
    """要改的这一条不在。"""


@dataclass(frozen=True)
class Written:
    """一次写入的结果：现在那一行（删掉了是 None）、记下的那一条改动（没变是
    None），以及它到底改没改。"""

    row: MemoryFileRecord | None
    change: MemoryFileChange | None

    @property
    def changed(self) -> bool:
        return self.change is not None


#: 翻页位置：上一页最后一条的 `(updated_at, id)`。
Cursor = tuple[datetime, uuid.UUID]

#: 一页最多几条。
PAGE_MAX = 100

#: 写进记忆的文字里认出了凭据时说的那句。
# i18n-exempt: returned to the agent's tool call as the reason
LOOKS_LIKE_A_SECRET = "这段文字里有像凭据（密钥、token、密码）的内容，记忆不收凭据"


def _in_project(project_id: uuid.UUID | None) -> ColumnElement[bool]:
    """The rows of one project, or the personal rows, which are in none."""
    if project_id is None:
        return MemoryFileRecord.project_id.is_(None)
    return MemoryFileRecord.project_id == project_id


def _owner(scope: MemoryFileScope, handle: str | None) -> str:
    return "" if scope is MemoryFileScope.team else (handle or "")


def reason_not_written(
    memory: Memory,
    scope: MemoryFileScope,
    *,
    owner: str | None,
    new: bool,
    people: dict[str, str] | None,
) -> str | None:
    """这一条为什么写不进去；写得进去是 None。所有写入路共用这一道。"""
    if reason := breach(memory, scope, new=new):
        return reason
    for text in (memory.description, memory.body):
        if scrub_secrets(text) != text:
            return LOOKS_LIKE_A_SECRET
    if (
        memory.type is MemoryType.communication
        and people is not None
        and (
            named := names_another(
                f"{memory.description}\n{memory.body}", owner or "", people
            )
        )
    ):
        # i18n-exempt: returned to the agent's tool call as the reason
        return (
            f"这条 communication 记录提到了另一位成员（{named}）。要你区别对待别人的"
            "话不记；能改写成不点名、他对自己这边的要求时再记"
        )
    return None


class MemoryFileStore:
    """`memory_files` 的读写。一个请求一个实例，跟着那一个会话走。"""

    def __init__(self, session: AsyncSession):
        self._session = session
        #: 一个实例是一次改动（一次工具调用、一个请求、一次恢复）：它记下的每一行
        #: 都带这个 id。
        self.event_id = uuid.uuid4()

    # --- reading ---------------------------------------------------------

    def _scope(
        self,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None,
    ) -> list[ColumnElement[bool]]:
        return [
            _in_project(project_id),
            MemoryFileRecord.scope == scope,
            MemoryFileRecord.owner_handle == _owner(scope, owner_handle),
        ]

    async def list(
        self,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None = None,
        *,
        for_update: bool = False,
    ) -> list[MemoryFileRecord]:
        """一个作用域下的全部记忆，名字序。"""
        stmt = (
            select(MemoryFileRecord)
            .where(*self._scope(project_id, scope, owner_handle))
            .order_by(MemoryFileRecord.name)
        )
        if for_update:
            stmt = stmt.with_for_update()
        return list((await self._session.scalars(stmt)).all())

    async def page(
        self,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None,
        *,
        memory_type: MemoryType | None = None,
        after: Cursor | None = None,
        limit: int = PAGE_MAX,
    ) -> tuple[builtins.list[MemoryFileRecord], Cursor | None]:
        """一页记忆，最近改过的在前；返回这一页和下一页的位置（读到头是 None）。"""
        limit = max(1, min(limit, PAGE_MAX))
        stmt = select(MemoryFileRecord).where(
            *self._scope(project_id, scope, owner_handle)
        )
        if memory_type is not None:
            stmt = stmt.where(MemoryFileRecord.memory_type == memory_type)
        if after is not None:
            stmt = stmt.where(
                tuple_(MemoryFileRecord.updated_at, MemoryFileRecord.id)
                < tuple_(literal(after[0]), literal(after[1]))
            )
        rows = list(
            (
                await self._session.scalars(
                    stmt.order_by(
                        MemoryFileRecord.updated_at.desc(), MemoryFileRecord.id.desc()
                    ).limit(limit + 1)
                )
            ).all()
        )
        page = rows[:limit]
        more = len(rows) > limit
        return page, ((page[-1].updated_at, page[-1].id) if more and page else None)

    async def get(
        self,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None,
        name: str,
        *,
        for_update: bool = False,
    ) -> MemoryFileRecord | None:
        stmt = select(MemoryFileRecord).where(
            *self._scope(project_id, scope, owner_handle),
            MemoryFileRecord.name == clean_name(name),
        )
        if for_update:
            stmt = stmt.with_for_update()
        return await self._session.scalar(stmt)

    async def get_by_id(self, entry_id: uuid.UUID) -> MemoryFileRecord | None:
        """按主键取一行。删除那条路（`routes/memory.py`）手上只有一个 id：这条记忆
        属于哪个项目、哪个作用域、谁的那一份，都要从这一行上读出来。"""
        return await self._session.get(MemoryFileRecord, entry_id)

    async def index(
        self,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None = None,
    ) -> str:
        """这个作用域注入用的索引（`index.render_index`）；没有记忆是空串。"""
        return render_index(await self.list(project_id, scope, owner_handle), scope)

    # --- writing ---------------------------------------------------------

    def _record(
        self,
        *,
        row: MemoryFileRecord,
        writer: MemoryWriter,
        by: str,
        before: MemoryFileRecord | Memory | None,
        before_version: int | None,
        after: Memory | None,
    ) -> MemoryFileChange | None:
        """把这一次改动记进 `memory_file_changes`，和改动同一个事务。

        personal 先不记（个人芝士的历史与撤销在它自己的那一路上）。
        """
        before_memory = (
            before.memory() if isinstance(before, MemoryFileRecord) else before
        )
        before_text = None if before_memory is None else before_memory.snapshot()
        after_text = None if after is None else after.snapshot()
        if before_text == after_text:
            return None
        change = MemoryFileChange(
            project_id=row.project_id,
            scope=row.scope,
            owner_handle=row.owner_handle,
            name=row.name,
            writer=writer,
            changed_by=by,
            event_id=self.event_id,
            entry_id=row.id,
            before_version=before_version,
            after_version=None if after is None else row.version,
            before=before_text,
            after=after_text,
            created_at=utc_now(),
        )
        if row.project_id is not None:
            self._session.add(change)
        return change

    def _check(
        self,
        memory: Memory,
        scope: MemoryFileScope,
        owner: str | None,
        *,
        new: bool,
        people: dict[str, str] | None,
    ) -> None:
        if reason := reason_not_written(
            memory, scope, owner=owner, new=new, people=people
        ):
            raise MemoryFileLimit(memory.name, reason)

    async def create(
        self,
        *,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None,
        memory: Memory,
        by: str,
        writer: MemoryWriter,
        provenance: dict | None = None,
        people: dict[str, str] | None = None,
    ) -> Written:
        """新建一条。同名的已经在就是冲突（不覆盖：先读，再改）。

        两个同时起手的新建会在查重之后撞上唯一约束：输家的 ``IntegrityError`` 是
        答案不是故障，在保存点里接住、回滚这一次保存点、再读一次那一行。
        """
        memory = replace(memory, name=clean_name(memory.name))
        self._check(memory, scope, owner_handle, new=True, people=people)
        existing = await self.get(project_id, scope, owner_handle, memory.name)
        if existing is not None:
            raise MemoryFileConflict(memory.name, None, existing)
        row = MemoryFileRecord(
            project_id=project_id,
            scope=scope,
            owner_handle=_owner(scope, owner_handle),
            name=memory.name,
            memory_type=memory.type,
            description=memory.description,
            body=memory.body.strip(),
            provenance=provenance or {},
            version=1,
            updated_by=by,
        )
        savepoint = await self._session.begin_nested()
        try:
            self._session.add(row)
            await self._session.flush()
        except IntegrityError:
            await savepoint.rollback()
            current = await self.get(project_id, scope, owner_handle, memory.name)
            if current is None:
                raise
            raise MemoryFileConflict(memory.name, None, current) from None
        await savepoint.commit()
        change = self._record(
            row=row,
            writer=writer,
            by=by,
            before=None,
            before_version=None,
            after=row.memory(),
        )
        await self._session.flush()
        return Written(row=row, change=change)

    async def update(
        self,
        *,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None,
        name: str,
        expected_version: int,
        by: str,
        writer: MemoryWriter,
        description: str | None = None,
        body: str | None = None,
        memory_type: MemoryType | None = None,
        provenance: dict | None = None,
        people: dict[str, str] | None = None,
    ) -> Written:
        """改一条：只改给了的字段。版本对不上是冲突；改完和原来一样就什么都不做，
        ``changed`` 是 False，版本不动。"""
        row = await self.get(project_id, scope, owner_handle, name, for_update=True)
        if row is None:
            raise MemoryFileMissing(say("memoryFileGone", path=clean_name(name)))
        if expected_version != row.version:
            raise MemoryFileConflict(row.name, expected_version, row)
        before = row.memory()
        after = Memory(
            name=row.name,
            type=memory_type or row.memory_type,
            description=before.description if description is None else description,
            body=(before.body if body is None else body).strip(),
        )
        if after == before:
            return Written(row=row, change=None)
        self._check(after, scope, owner_handle, new=False, people=people)
        return await self._replace(
            row, before, after, by=by, writer=writer, provenance=provenance
        )

    async def put(
        self,
        *,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None,
        memory: Memory,
        expected_version: int | None,
        by: str,
        writer: MemoryWriter,
        provenance: dict | None = None,
    ) -> Written:
        """写下整条：``expected_version=None`` 是新建（同名已在是冲突），否则替换
        那一版（对不上是冲突）。面板、恢复和个人芝士这些手上有整条的路用它。"""
        if expected_version is None:
            return await self.create(
                project_id=project_id,
                scope=scope,
                owner_handle=owner_handle,
                memory=memory,
                by=by,
                writer=writer,
                provenance=provenance,
            )
        row = await self.get(
            project_id, scope, owner_handle, memory.name, for_update=True
        )
        if row is None or row.version != expected_version:
            raise MemoryFileConflict(clean_name(memory.name), expected_version, row)
        before = row.memory()
        after = replace(memory, name=row.name, body=memory.body.strip())
        if after == before:
            return Written(row=row, change=None)
        self._check(after, scope, owner_handle, new=False, people=None)
        return await self._replace(
            row, before, after, by=by, writer=writer, provenance=provenance
        )

    async def _replace(
        self,
        row: MemoryFileRecord,
        before: Memory,
        after: Memory,
        *,
        by: str,
        writer: MemoryWriter,
        provenance: dict | None,
    ) -> Written:
        before_version = row.version
        row.memory_type = after.type
        row.description = after.description
        row.body = after.body
        if provenance is not None:
            row.provenance = provenance
        row.version = row.version + 1
        row.updated_by = by
        row.updated_at = utc_now()
        change = self._record(
            row=row,
            writer=writer,
            by=by,
            before=before,
            before_version=before_version,
            after=after,
        )
        await self._session.flush()
        return Written(row=row, change=change)

    async def delete(
        self,
        *,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None,
        name: str,
        expected_version: int | None,
        by: str,
        writer: MemoryWriter,
    ) -> Written:
        """删掉一条。``expected_version=None`` 是不论哪一版（面板上点删、整理并掉）。"""
        row = await self.get(project_id, scope, owner_handle, name, for_update=True)
        if row is None:
            raise MemoryFileMissing(say("memoryFileGone", path=clean_name(name)))
        if expected_version is not None and expected_version != row.version:
            raise MemoryFileConflict(row.name, expected_version, row)
        change = self._record(
            row=row,
            writer=writer,
            by=by,
            before=row,
            before_version=row.version,
            after=None,
        )
        await self._session.execute(
            delete(MemoryFileRecord).where(MemoryFileRecord.id == row.id)
        )
        await self._session.flush()
        return Written(row=None, change=change)

    async def forget(
        self,
        *,
        project_id: uuid.UUID | None,
        scope: MemoryFileScope,
        owner_handle: str | None,
        names: Sequence[str],
        by: str,
        writer: MemoryWriter,
    ) -> tuple[str, ...]:
        """删掉几条；已经不在的跳过（把它们并进别处的人只关心它们最后不在了）。
        返回真删掉的名字。"""
        gone: tuple[str, ...] = ()
        for name in dict.fromkeys(clean_name(n) for n in names):
            if await self.get(project_id, scope, owner_handle, name) is None:
                continue
            await self.delete(
                project_id=project_id,
                scope=scope,
                owner_handle=owner_handle,
                name=name,
                expected_version=None,
                by=by,
                writer=writer,
            )
            gone = (*gone, name)
        return gone


async def private_owners(session: AsyncSession, project_id: uuid.UUID) -> list[str]:
    """这个项目里有哪些人有私人记忆，人名序。"""
    rows = await session.scalars(
        select(MemoryFileRecord.owner_handle)
        .where(
            _in_project(project_id),
            MemoryFileRecord.scope == MemoryFileScope.private,
        )
        .distinct()
        .order_by(MemoryFileRecord.owner_handle)
    )
    return [handle for handle in rows.all() if handle]


#: 私聊里说给 agent 的那句：项目共享记忆在这里只读（#3830）。私聊和私密频道
#: 各有一句：两处能记什么不一样，一句话同时说两处，模型会在私密频道里说「这是
#: 私聊」。
TEAM_READ_ONLY_IN_PRIVATE_CHAT = (
    "这里是一位成员和你的私聊：项目共享记忆（team）在这里只读，私聊里听到的不写进"
    "全项目共看的记忆。他对你的要求、他的偏好记进他的私人记忆。"
)
#: 私密频道（和它里面的任务、支线）里说给 agent 的那句。这里说的话哪一种记忆都
#: 不新记：team 全项目共看；一位成员的 communication 记录会交给每一个答他的频道，
#: 公开的也在内，记在这里就把频道里说的话带给了频道外的人。
TEAM_READ_ONLY_IN_PRIVATE_CHANNEL = (
    "这里是私密频道，只有频道里的成员看得到：这里说的话不新记进任何记忆。项目共享"
    "记忆（team）在这里只读，这里定下的约定要成为项目约定，请成员到公开频道里说；"
    "成员的 communication 记录会在别的频道里交给你，所以这里也不给任何人新记，他要你"
    "怎么跟他说话，请他单独跟你说。已有的记忆照常读。"
)


#: 项目共享记忆只读、却说不出是哪一种地方时的那一句。
TEAM_READ_ONLY = "项目共享记忆（team）在这里只读。"


def is_private_channel(topic: Topic | None) -> bool:
    """只有频道里的成员看得到的那种频道（不是私聊）；它里面的任务、支线随它。"""
    return topic is not None and topic.members_only and not is_private_chat(topic)


def team_read_only_note(topic: Topic | None) -> str | None:
    """这个地方要说给 agent 的「项目共享记忆只读」那一句；能写的地方是 None。"""
    if topic is None:
        return None
    if is_private_chat(topic):
        return TEAM_READ_ONLY_IN_PRIVATE_CHAT
    if is_private_channel(topic):
        return TEAM_READ_ONLY_IN_PRIVATE_CHANNEL
    return None


@dataclass(frozen=True)
class MemoryIndex:
    """这一轮开场注入的项目共享索引，和要一并说给 agent 的话。"""

    team: str
    notes: list[str]

    def is_empty(self) -> bool:
        return not self.team.strip() and not self.notes


async def memory_index(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    read_only_note: str | None = None,
) -> MemoryIndex:
    """这一轮开场注入的项目共享（team）索引。

    私人记忆的索引不在这里：它只在本人的私聊里注入，走只给本人看的那一路
    （`PrivateText`，`private_index`）。
    """
    team = await MemoryFileStore(session).index(project_id, MemoryFileScope.team)
    return MemoryIndex(team=team, notes=[read_only_note] if read_only_note else [])


async def private_index(
    session: AsyncSession, project_id: uuid.UUID, owner: str
) -> str:
    """``owner`` 在这个项目里的私人记忆索引；一条都没有是空串。"""
    return await MemoryFileStore(session).index(
        project_id, MemoryFileScope.private, owner
    )
