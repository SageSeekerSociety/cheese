"""项目记忆的平台工具 `cheese_memory`：一次调用，一个作用域，一位主人。

五个动词——``list`` / ``read`` / ``create`` / ``update`` / ``delete``——每一次都只
查一个作用域（``team`` 或 ``private``）、一位主人：一条 ``list`` 不会把几个人的
private 或 team 和 private 混在一起交回去，读的那一侧（会话记录上给这次调用盖
谁的章）才盖得准。

**能做什么全按这一轮的授权判**（`grants.ActiveGrant`），调用里的身份、房间、
作用域声称一概不当真；判在查库之前，所以 403 里什么私人记忆都没有：

- team：读总可以；写要这里不是私聊、也不是私密频道（``allow_team_write``），
  拒绝时按地点说对应的那一句。
- private，私聊（``full``）：那一位的全部私人记忆，五类都能建、改、删；``owner``
  可省，写了就必须是他。
- private，多人的地方（``communication``）：只有这一轮答的那几位
  （``allowed_owners``）的 communication 记录，且必须写 ``owner``；能列、能读、
  能新建，已有的不改不删——改它会把在别处写下的话带进这里的人眼前。私密频道
  （和它下面的任务、支线）里也不新建：communication 记录会交给每一个答他的频道，
  记在这里就把只有频道成员听得到的话带到了频道外。

写入全经写入边界（`files_store.MemoryFileStore`），判据、冲突、改动记录都在那里。
来源由平台盖章（`provenance`）。

**一次调用只改一次。** 写入带 ``call_id``（工具调用的 id）：这一次改动记下的
那几行用它和这一轮算出的 id（`event_id_for`）记 ``event_id``。HTTP 回答丢了、
同一次调用重发时，先按这个 id 找已经提交的改动，找到就照原样回答，不再改一次、
也不再记一次运行记录。
"""

import base64
import binascii
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, ValidationError
from app.core.sentences import say
from app.domain.memory import provenance
from app.domain.memory.files import Memory, MemoryFileScope, MemoryType, clean_name
from app.domain.memory.files_store import (
    PAGE_MAX,
    TEAM_READ_ONLY,
    TEAM_READ_ONLY_IN_PRIVATE_CHANNEL,
    Cursor,
    MemoryFileConflict,
    MemoryFileMissing,
    MemoryFileStore,
    Written,
    is_private_channel,
    team_read_only_note,
)
from app.domain.memory.grants import (
    PRIVATE_COMMUNICATION,
    PRIVATE_FULL,
    ActiveGrant,
    GrantRefused,
)
from app.domain.memory.models import MemoryFileChange, MemoryFileRecord
from app.domain.memory.writers import MemoryWriter
from app.domain.topic.models import Topic

VERBS = ("list", "read", "create", "update", "delete")
WRITES = frozenset({"create", "update", "delete"})

#: 幂等键的命名空间：同一轮里同一次工具调用算出同一个 ``event_id``。
_CALLS = uuid.UUID("5b0d2a9e-6f4c-4e4b-9a57-0c8f6c1d3e21")


def event_id_for(work_id: uuid.UUID, call_id: str) -> uuid.UUID:
    """这一轮里这一次工具调用的改动记在哪个 ``event_id`` 下。"""
    return uuid.uuid5(_CALLS, f"{work_id}:{call_id}")


@dataclass(frozen=True)
class MemoryCall:
    """一次 `cheese_memory` 调用带来的参数，原样。"""

    action: str
    scope: str
    owner: str | None = None
    name: str | None = None
    type: str | None = None
    description: str | None = None
    body: str | None = None
    expected_version: int | None = None
    entry_id: uuid.UUID | None = None
    source_ref: uuid.UUID | None = None
    quote: str | None = None
    cursor: str | None = None
    limit: int | None = None
    call_id: str | None = None


@dataclass(frozen=True)
class Answer:
    """这一次调用的回答，和它这一次真改下的那一条（没改、或重发时照原样回答
    的是 None：运行记录只为这一条记）。"""

    data: dict
    scope: MemoryFileScope
    owner: str | None
    change: MemoryFileChange | None = None


def _refuse(reason: str) -> GrantRefused:
    return GrantRefused(reason)


def _invalid(reason: str) -> ValidationError:
    return ValidationError(reason)


def _cursor_text(cursor: Cursor | None) -> str | None:
    if cursor is None:
        return None
    raw = f"{cursor[0].isoformat()}|{cursor[1]}".encode()
    return base64.urlsafe_b64encode(raw).decode()


def _cursor_of(text: str | None) -> Cursor | None:
    if not text:
        return None
    try:
        at, _, ident = base64.urlsafe_b64decode(text.encode()).decode().partition("|")
        return datetime.fromisoformat(at), uuid.UUID(ident)
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        # i18n-exempt: returned to the agent's tool call as the reason
        raise _invalid("cursor 不是上一页给的 next_cursor") from exc


def _type_of(value: str | None) -> MemoryType | None:
    if value in (None, ""):
        return None
    try:
        return MemoryType(value)
    except ValueError as exc:
        # i18n-exempt: returned to the agent's tool call as the reason
        raise _invalid(
            "type 只能是 user、feedback、project、reference、communication 之一"
        ) from exc


def _summary(row: MemoryFileRecord) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "scope": row.scope.value,
        "owner": row.owner_handle or None,
        "type": row.memory_type.value,
        "description": row.description,
        "version": row.version,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


class MemoryAgentTool:
    """一位 agent 这一轮的 `cheese_memory`：一个请求一个实例。

    ``people`` 是项目里的人（handle → 名字），给 communication 的点名判据用；只在
    写私人记忆时问，所以给的是一个拿它的办法。``room`` 是这次调用所在的房间
    （任务、支线是它所在的那间）：项目共享记忆只读时说哪一句
    （`files_store.team_read_only_note`）、是不是私密频道，都按它判，判的是调用
    这一刻的房间。"""

    def __init__(
        self,
        session: AsyncSession,
        grant: ActiveGrant,
        *,
        people: Callable[[], Awaitable[dict[str, str]]],
        room: Topic | None,
    ):
        self._session = session
        self._grant = grant
        self._people = people
        self._read_only_note = team_read_only_note(room)
        self._private_channel = is_private_channel(room)
        self._store = MemoryFileStore(session)

    # --- 授权 ---------------------------------------------------------------

    def _place(self, call: MemoryCall) -> tuple[MemoryFileScope, str | None]:
        """这一次调用落在哪个作用域、谁的那一份；授权不够就拒，什么都没查。"""
        grant = self._grant
        if call.action not in VERBS:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _invalid("action 只能是 list、read、create、update、delete 之一")
        if call.scope == MemoryFileScope.team.value:
            # 授权是开轮时落的；这一轮里房间改成了私密频道，按调用这一刻的房间
            # 也只读。
            if call.action in WRITES and (
                not grant.allow_team_write or self._private_channel
            ):
                # i18n-exempt: returned to the agent's tool call as the reason
                # The room turned public after this turn began: its grant
                # still holds team read-only, and no place sentence fits.
                raise _refuse(self._read_only_note or TEAM_READ_ONLY)
            return MemoryFileScope.team, None
        if call.scope != MemoryFileScope.private.value:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _invalid("scope 必须写，只能是 team 或 private")
        if grant.private_mode == PRIVATE_FULL:
            owner = grant.allowed_owners[0]
            if call.owner and call.owner != owner:
                # i18n-exempt: returned to the agent's tool call as the reason
                raise _refuse("私聊里只能读写这位成员自己的私人记忆")
            return MemoryFileScope.private, owner
        if grant.private_mode != PRIVATE_COMMUNICATION:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _refuse("这一轮读写不了任何人的私人记忆")
        if not call.owner:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _invalid(
                "多人的地方读写私人记忆必须写 owner：这一轮你答的是哪一位成员"
            )
        if call.owner not in grant.allowed_owners:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _refuse("多人的地方只能读写这一轮你答的成员的 communication 记录")
        if call.action in ("update", "delete"):
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _refuse(
                "多人的地方不改、不删已有的 communication 记录；要改请在这位成员和"
                "你的私聊里改"
            )
        if call.action == "create" and self._private_channel:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _refuse(TEAM_READ_ONLY_IN_PRIVATE_CHANNEL)
        kind = _type_of(call.type)
        if (call.action == "create" and kind is not MemoryType.communication) or (
            call.action == "list" and kind not in (None, MemoryType.communication)
        ):
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _refuse("多人的地方只碰 communication 这一类私人记忆")
        return MemoryFileScope.private, call.owner

    # --- 动词 ---------------------------------------------------------------

    async def call(self, call: MemoryCall) -> Answer:
        scope, owner = self._place(call)
        if call.action == "list":
            data = await self._list(call, scope, owner)
            return Answer(self._said(data, scope, owner), scope, owner)
        name = clean_name(call.name or "")
        if not name:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _invalid(f"{call.action} 要写 name")
        if call.action == "read":
            data = await self._read(name, scope, owner)
            return Answer(self._said(data, scope, owner), scope, owner)
        if call.call_id:
            replayed = await self._replayed(call)
            if replayed is not None:
                return Answer(self._said(replayed, scope, owner), scope, owner)
            self._store.event_id = event_id_for(self._grant.work_id, call.call_id)
        if call.action == "create":
            data, written = await self._create(call, name, scope, owner)
        elif call.action == "update":
            data, written = await self._update(call, name, scope, owner)
        else:
            data, written = await self._delete(call, name, scope, owner)
        return Answer(self._said(data, scope, owner), scope, owner, written.change)

    def _said(self, data: dict, scope: MemoryFileScope, owner: str | None) -> dict:
        # 平台解析出的实际作用域与主人：读会话记录的那一侧按它给这次调用盖章。
        return {**data, "resolved_scope": scope.value, "resolved_owner": owner}

    @property
    def _in_full(self) -> bool:
        return self._grant.private_mode == PRIVATE_FULL

    async def _list(
        self, call: MemoryCall, scope: MemoryFileScope, owner: str | None
    ) -> dict:
        kind = _type_of(call.type)
        if scope is MemoryFileScope.private and not self._in_full:
            kind = MemoryType.communication
        rows, after = await self._store.page(
            self._grant.project_id,
            scope,
            owner,
            memory_type=kind,
            after=_cursor_of(call.cursor),
            limit=call.limit or PAGE_MAX,
        )
        return {
            "entries": [_summary(row) for row in rows],
            "next_cursor": _cursor_text(after),
        }

    async def _visible(
        self,
        name: str,
        scope: MemoryFileScope,
        owner: str | None,
        *,
        lock: bool = False,
    ) -> MemoryFileRecord | None:
        """这一轮看得见的那一行：多人的地方只看得见 communication，别的类当作
        不在，名字和正文都不交出去。"""
        row = await self._store.get(
            self._grant.project_id, scope, owner, name, for_update=lock
        )
        if (
            row is not None
            and scope is MemoryFileScope.private
            and not self._in_full
            and row.memory_type is not MemoryType.communication
        ):
            return None
        return row

    async def _read(self, name: str, scope: MemoryFileScope, owner: str | None) -> dict:
        row = await self._visible(name, scope, owner)
        if row is None:
            raise MemoryFileMissing(say("memoryFileGone", path=name))
        return {
            **_summary(row),
            "body": row.body,
            "updated_by": row.updated_by,
            "provenance": provenance.for_reader(
                row.provenance,
                with_quotes=scope is MemoryFileScope.team or self._in_full,
            ),
        }

    async def _sources(self, call: MemoryCall) -> list[dict] | None:
        """调用给的来源，核对过；没给是 None。"""
        if call.source_ref is None:
            if call.quote:
                # i18n-exempt: returned to the agent's tool call as the reason
                raise provenance.SourceRefused(
                    "给了 quote 就要给 source_ref：摘的是哪一条消息"
                )
            return None
        return [
            await provenance.block_source(
                self._session,
                conversation_id=self._grant.conversation_id,
                block_id=call.source_ref,
                quote=call.quote or "",
            )
        ]

    def _stamp(self, sources: list[dict] | None) -> dict:
        return provenance.stamp(
            source_kind=provenance.SOURCE_TURN,
            actor_handle=self._grant.agent_handle,
            conversation_id=self._grant.conversation_id,
            turn_id=self._grant.work_id,
            sources=sources,
        )

    async def _people_for(self, scope: MemoryFileScope) -> dict[str, str] | None:
        return await self._people() if scope is MemoryFileScope.private else None

    async def _create(
        self, call: MemoryCall, name: str, scope: MemoryFileScope, owner: str | None
    ) -> tuple[dict, Written]:
        kind = _type_of(call.type)
        if kind is None or not call.description or not call.body:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _invalid("create 要写 type、description 和 body")
        sources = await self._sources(call)
        try:
            written = await self._store.create(
                project_id=self._grant.project_id,
                scope=scope,
                owner_handle=owner,
                memory=Memory(
                    name=name, type=kind, description=call.description, body=call.body
                ),
                by=self._grant.agent_handle,
                writer=MemoryWriter.turn,
                provenance=self._stamp(sources),
                people=await self._people_for(scope),
            )
        except MemoryFileConflict as conflict:
            current = conflict.current
            if (
                scope is MemoryFileScope.private
                and not self._in_full
                and (
                    current is None
                    or current.memory_type is not MemoryType.communication
                )
            ):
                # 同名的是这一轮看不见的那一类：不把它的版本和正文交进多人的地方。
                # i18n-exempt: returned to the agent's tool call as the reason
                raise ConflictError("这个名字已经被占用，换一个名字再建") from None
            raise
        return self._written(written, scope, owner), written

    async def _matching(
        self,
        call: MemoryCall,
        name: str,
        scope: MemoryFileScope,
        owner: str | None,
    ) -> MemoryFileRecord:
        """要改、要删的那一行，还是调用读到的那一行：不在是 404；带了
        ``entry_id`` 而这一行已经不是它（删掉后同名重建了）是冲突。"""
        if call.expected_version is None:
            # i18n-exempt: returned to the agent's tool call as the reason
            raise _invalid(f"{call.action} 要写 expected_version：读到的那一版")
        row = await self._visible(name, scope, owner, lock=True)
        if row is None:
            raise MemoryFileMissing(say("memoryFileGone", path=name))
        if call.entry_id is not None and call.entry_id != row.id:
            raise MemoryFileConflict(row.name, call.expected_version, row)
        return row

    async def _update(
        self, call: MemoryCall, name: str, scope: MemoryFileScope, owner: str | None
    ) -> tuple[dict, Written]:
        row = await self._matching(call, name, scope, owner)
        assert call.expected_version is not None
        sources = await self._sources(call)
        if sources is None:
            # 没给新的来源：原来那几条还是这条记忆的出处。
            sources = (row.provenance or {}).get("sources")
        written = await self._store.update(
            project_id=self._grant.project_id,
            scope=scope,
            owner_handle=owner,
            name=name,
            expected_version=call.expected_version,
            by=self._grant.agent_handle,
            writer=MemoryWriter.turn,
            description=call.description,
            body=call.body,
            memory_type=_type_of(call.type),
            provenance=self._stamp(sources),
            people=await self._people_for(scope),
        )
        return self._written(written, scope, owner), written

    async def _delete(
        self, call: MemoryCall, name: str, scope: MemoryFileScope, owner: str | None
    ) -> tuple[dict, Written]:
        row = await self._matching(call, name, scope, owner)
        written = await self._store.delete(
            project_id=self._grant.project_id,
            scope=scope,
            owner_handle=owner,
            name=name,
            expected_version=call.expected_version,
            by=self._grant.agent_handle,
            writer=MemoryWriter.turn,
        )
        return {
            "deleted": row.name,
            "id": str(row.id),
            "scope": scope.value,
            "owner": owner,
        }, written

    def _written(
        self, written: Written, scope: MemoryFileScope, owner: str | None
    ) -> dict:
        row = written.row
        assert row is not None
        return {
            "id": str(row.id),
            "name": row.name,
            "scope": scope.value,
            "owner": owner,
            "version": row.version,
            "changed": written.changed,
        }

    # --- 幂等 ---------------------------------------------------------------

    async def _replayed(self, call: MemoryCall) -> dict | None:
        """同一次调用已经提交过的那一次改动的回答；没有是 None。

        这一轮和与它并着的几轮都算：调用落在哪一轮名下取的是当时最新开的那一
        轮，重发时可能又开了一轮。"""
        assert call.call_id
        events = [event_id_for(work, call.call_id) for work in self._grant.work_ids]
        done = await self._session.scalar(
            select(MemoryFileChange)
            .where(
                MemoryFileChange.event_id.in_(events),
                MemoryFileChange.project_id == self._grant.project_id,
            )
            .order_by(MemoryFileChange.created_at.desc())
            .limit(1)
        )
        if done is None:
            return None
        scope = done.scope.value
        owner = done.owner_handle or None
        if done.after is None:
            return {
                "deleted": done.name,
                "id": str(done.entry_id) if done.entry_id else None,
                "scope": scope,
                "owner": owner,
            }
        return {
            "id": str(done.entry_id) if done.entry_id else None,
            "name": done.name,
            "scope": scope,
            "owner": owner,
            "version": done.after_version,
            "changed": True,
        }
