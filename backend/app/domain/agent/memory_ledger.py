"""项目记忆整理（dream）的那一半动作：读花销、读会话记录、发调用、落库、收尾。

规矩和账（阈值、游标、锁、答案收不收）在 `app.domain.memory.dream`；读哪些消息在
`agent/dream_transcript.py`。这里把它们串起来：

- **巡检**（`sweep`，`agent/periodic.py` 的 `memory dream` 一条钟）逐个没归档的
  项目问一句该不该整理，串行地跑：一次整理是几次可能各跑几分钟的模型调用，同时
  起很多个只会互相抢网关，而晚一小时没有代价。
- **一次整理**（`run_dream`）：项目到量了就整份跑（team 一份，每个有私人记忆或
  有私聊的人一份，各自在退避里的跳过）；没到量，只续读上一次留下积压的那几份。
  每一份是项目整理 key 上的一次模型调用，答案整份核过，在一个事务里连同改动记录
  和这一份的游标一起落库（`_commit`）；冲突、锁丢了就整份回滚、游标不动。
- 整理不在任何房间里说话：改了什么在记忆面板的改动记录里看（`writer` 是
  `dream_team` / `dream_private`）。整场的结局记在 `memory_dream_runs`，其中
  private 只记数；被拦下的那一份报给平台的告警。
"""

import logging
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import alerting, model_roles
from app.core.errors import NotFoundError
from app.core.sentences import say
from app.domain.agent.dream_transcript import Batch, collect, private_chat_owners
from app.domain.agent.dream_usage import drain_dream_spend, record_dream_usage
from app.domain.agent.gateway import LlmGateway
from app.domain.agent.queries import _agent_handle
from app.domain.gateway_chat import GatewayCallError, GatewayChat
from app.domain.memory import dream, provenance
from app.domain.memory.dream_prompt import (
    PRIVATE_DREAM_SYSTEM,
    TEAM_DREAM_SYSTEM,
    private_dream_prompt,
    team_dream_prompt,
)
from app.domain.memory.files import Memory, MemoryFileScope
from app.domain.memory.files_store import (
    MemoryFileConflict,
    MemoryFileLimit,
    MemoryFileMissing,
    MemoryFileStore,
    private_owners,
)
from app.domain.memory.models import MemoryDreamRunStatus, MemoryFileRecord
from app.domain.memory.writers import MemoryWriter
from app.domain.project.services import ProjectService
from app.domain.usage.models import ResourceUsage

logger = logging.getLogger(__name__)

#: How long one consolidation call may take, and how much it may answer.
DREAM_CALL_S = 300.0
DREAM_ANSWER_TOKENS = 16_000

#: 一个作用域这一次的结局（写进 `memory_dream_runs.summary`）。
OK = "ok"
TRUNCATED = "truncated"
NOOP = "noop"
CONFLICT = "conflict"
REFUSED = "refused"
FAILED = "failed"
_WROTE = frozenset({OK, TRUNCATED, NOOP})


class DreamHost(Protocol):
    """整理的每一份调用发在项目的整理 key 上，key 由 ``ChatService`` 发放。"""

    async def project_gateway_key(
        self, project_id: uuid.UUID, *, dream: bool = False
    ) -> str | None: ...


@dataclass(frozen=True)
class _Scope:
    scope: MemoryFileScope
    owner: str | None

    @property
    def key(self) -> str:
        return dream.scope_key(self.scope, self.owner)

    @classmethod
    def of_key(cls, key: str) -> "_Scope":
        if key == "team":
            return cls(MemoryFileScope.team, None)
        return cls(MemoryFileScope.private, key.removeprefix("private:"))


@dataclass(frozen=True)
class ScopeResult:
    """一个作用域这一次的结局。"""

    outcome: str
    #: 改过的名字（新建、改、删都在里面）。
    changed: tuple[str, ...] = ()
    created: int = 0
    updated: int = 0
    deleted: int = 0
    summary: str = ""
    #: 没写成、被拦下时的原因。
    reason: str = ""
    #: 这一份发出过模型调用（花了钱）。
    called: bool = False
    #: 锁已经不是这一次的了：后面的作用域不必再跑。
    lease_lost: bool = False


class _LeaseLost(Exception):
    """落库前发现锁已经不是这一次的了。"""


class DreamRunner:
    """一个项目的整理，从判据到收尾。见模块开头。"""

    def __init__(
        self,
        *,
        sessions: async_sessionmaker,
        gateway: LlmGateway | None,
        host: DreamHost,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = sessions
        self._gateway = gateway
        self._host = host
        self._clock = clock or (lambda: datetime.now(UTC))

    async def sweep(self) -> dict:
        """巡检一圈：哪些项目该整理记忆了，逐个跑。一个项目出错不挡别的项目。"""
        done = failed = 0
        async with self._sessions() as session:
            # An archived project runs nothing, a dream included.
            projects, _ = await ProjectService(session).list_all()
            project_ids = [p.id for p in projects if p.archived_at is None]
        for project_id in project_ids:
            try:
                answer = await self.run_dream(project_id=project_id)
            except Exception:
                logger.exception("memory dream failed project=%s", project_id)
                failed += 1
                continue
            if answer.get("status") not in ("not_due", "locked"):
                done += 1
        return {"dreams": done, "failed": failed}

    async def run_dream(
        self, *, project_id: uuid.UUID, now_anyway: bool = False
    ) -> dict:
        """跑一次整理；不该跑就什么都不做。

        ``now_anyway``：不看阈值和间隔，现在就整份跑一次（运营从管理接口手动触发，
        `routes/admin_memory.py`）。锁和每个作用域的退避照样算。
        """
        now = self._clock()
        async with self._sessions() as session:
            project = await ProjectService(session).get(project_id)
            if project is None:
                raise NotFoundError(say("projectNotFound"))
            if project.root_topic_id is None:
                return {"status": "not_due", "reason": "项目没有根房间"}
            root_topic_id = project.root_topic_id
            state = await dream.state_of(session, project_id)
            tokens = await _output_tokens_since(
                session, project_id, dream.since_of(state)
            )
            decision = dream.due_decision(
                dream.dream_settings(project.settings),
                tokens=tokens,
                last_dream_at=None if state is None else state.last_dream_at,
                now=now,
            )
            full = decision.due or now_anyway
            cursors = dream.cursors_of(state)
            if full:
                private_rooms = await private_chat_owners(session, project_id)
                owners = sorted(
                    set(await private_owners(session, project_id))
                    | set(private_rooms.values())
                )
                due = [
                    s
                    for s in (
                        _Scope(MemoryFileScope.team, None),
                        *(_Scope(MemoryFileScope.private, o) for o in owners),
                    )
                    if not (s.key in cursors and cursors[s.key].waits(now))
                ]
            else:
                # 没到量：只续读留下积压的那几份，不必先问一遍这个项目的私聊。
                due = [
                    _Scope.of_key(key)
                    for key, cursor in sorted(cursors.items())
                    if cursor.backlog_due(now)
                ]
                private_rooms = (
                    await private_chat_owners(session, project_id) if due else {}
                )
            if not due:
                return {
                    "status": "not_due",
                    "reason": decision.reason or "每个作用域都还在退避里",
                    "tokens": tokens,
                }
            claimed = await dream.claim(session, project_id, now=now)
            if claimed is None:
                return {"status": "locked"}
            lease = claimed.lease_token
            assert lease is not None
            author = await _agent_handle(session, root_topic_id)
            run = await dream.open_run(
                session, project_id, tokens_at_start=tokens, now=now
            )
            run_id = run.id
            await session.commit()
        logger.info(
            "memory dream starting project=%s tokens=%s scopes=%s full=%s",
            project_id,
            tokens,
            len(due),
            full,
        )
        try:
            results = await self._run_scopes(
                project_id, run_id, lease, due, author, private_rooms, now
            )
            return await self._finish(
                project_id, run_id, root_topic_id, lease, results, tokens, full
            )
        except Exception as exc:
            # 进程里出了错：当场记成 failed、放锁，在同一个事务里。
            async with self._sessions() as session:
                state = await dream.lease_held(session, project_id, lease)
                if state is not None:
                    await dream.release(session, state)
                await dream.close_run(
                    session,
                    run_id,
                    status=MemoryDreamRunStatus.failed,
                    summary=f"整理中途出错：{type(exc).__name__}: {exc}",
                    now=self._clock(),
                )
                await session.commit()
            raise

    async def _run_scopes(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        lease: uuid.UUID,
        due: list[_Scope],
        author: str,
        private_rooms: dict[uuid.UUID, str],
        started: datetime,
    ) -> dict[_Scope, ScopeResult]:
        results: dict[_Scope, ScopeResult] = {}
        team_index: str | None = None
        for scope in due:
            if scope.scope is MemoryFileScope.private and team_index is None:
                # private 那几份对着的是 team 整理之后的索引。
                async with self._sessions() as session:
                    team_index = await MemoryFileStore(session).index(
                        project_id, MemoryFileScope.team
                    )
            try:
                result = await self._dream_scope(
                    project_id,
                    run_id,
                    lease,
                    scope,
                    author=author,
                    private_rooms=private_rooms,
                    team_index=team_index or "",
                    started=started,
                )
            except Exception as exc:
                logger.exception(
                    "memory dream scope failed project=%s scope=%s",
                    project_id,
                    scope.scope.value,
                )
                result = ScopeResult(FAILED, reason=type(exc).__name__, called=True)
                try:
                    await self._mark(project_id, lease, scope, failed=True)
                except _LeaseLost:
                    result = ScopeResult(FAILED, reason="lease_lost", lease_lost=True)
            results[scope] = result
            if result.lease_lost:
                break
        return results

    async def _dream_scope(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        lease: uuid.UUID,
        scope: _Scope,
        *,
        author: str,
        private_rooms: dict[uuid.UUID, str],
        team_index: str,
        started: datetime,
    ) -> ScopeResult:
        """一个作用域：读它的新消息和现有记忆，一次调用，核过答案，一个事务落库。"""
        async with self._sessions() as session:
            state = await dream.state_of(session, project_id)
            cursor = dream.ScopeCursor.of(
                (state.scope_cursors or {}).get(scope.key) if state else None
            )
            batch = await collect(
                session,
                project_id,
                cursor,
                private_rooms=private_rooms,
                owner=scope.owner,
            )
            rows = await MemoryFileStore(session).list(
                project_id, scope.scope, scope.owner
            )
            snapshot = dream.fit_snapshot(
                [
                    _entry(row)
                    for row in sorted(
                        rows, key=lambda r: (r.updated_at, r.name), reverse=True
                    )
                ]
            )
            deleted = await dream.recently_deleted(
                session, project_id, scope.scope, scope.owner, now=started
            )
        if not batch.has_messages and not snapshot:
            # 没有新话可读、也没有记忆可整：只把读过的号推上去。
            return await self._commit(
                project_id,
                run_id,
                lease,
                scope,
                batch,
                None,
                author=author,
                started=started,
            )
        today = self._clock()
        if scope.scope is MemoryFileScope.team:
            system = TEAM_DREAM_SYSTEM
            prompt = team_dream_prompt(snapshot, batch.conversations, today=today)
        else:
            system = PRIVATE_DREAM_SYSTEM
            prompt = private_dream_prompt(
                snapshot,
                batch.conversations,
                team_index,
                owner=scope.owner or "",
                today=today,
            )
        key = await self._host.project_gateway_key(project_id, dream=True)
        if not key:
            await self._mark(project_id, lease, scope, failed=True)
            return ScopeResult(FAILED, reason="no_gateway")
        chat = GatewayChat(
            key, model_roles.model("agent_model"), max_tokens=DREAM_ANSWER_TOKENS
        )
        try:
            said = await chat.complete(
                system=system, prompt=prompt, timeout=DREAM_CALL_S, json_response=True
            )
            plan = dream.check_answer(
                said.content,
                scope=scope.scope,
                snapshot=snapshot,
                fed=batch.fed,
                recently_deleted=deleted,
            )
        except GatewayCallError as exc:
            logger.warning(
                "memory dream call failed project=%s scope=%s: %s",
                project_id,
                scope.scope.value,
                exc,
            )
            await self._mark(project_id, lease, scope, failed=True)
            return ScopeResult(FAILED, reason="gateway", called=True)
        except dream.DreamAnswerError as exc:
            logger.warning(
                "memory dream answer not taken project=%s scope=%s: %s",
                project_id,
                scope.scope.value,
                exc,
            )
            return await self._unusable(
                project_id,
                run_id,
                lease,
                scope,
                batch,
                cursor,
                str(exc),
                author=author,
                started=started,
            )
        except dream.DreamRefused as exc:
            # 推进游标：同一批消息再喂一遍多半还是同一份答案。告警交给人看。
            result = await self._commit(
                project_id,
                run_id,
                lease,
                scope,
                batch,
                None,
                author=author,
                started=started,
            )
            if result.lease_lost:
                return result
            return ScopeResult(REFUSED, reason=str(exc), called=True)
        result = await self._commit(
            project_id,
            run_id,
            lease,
            scope,
            batch,
            plan,
            author=author,
            started=started,
        )
        if result.outcome == FAILED and not result.lease_lost:
            # 写入边界不收（名字、长度、像凭据）：和答案不收是一回事。
            return await self._unusable(
                project_id,
                run_id,
                lease,
                scope,
                batch,
                cursor,
                result.reason,
                author=author,
                started=started,
            )
        return ScopeResult(
            result.outcome,
            changed=result.changed,
            created=result.created,
            updated=result.updated,
            deleted=result.deleted,
            summary=plan.summary,
            reason=result.reason,
            called=True,
            lease_lost=result.lease_lost,
        )

    async def _unusable(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        lease: uuid.UUID,
        scope: _Scope,
        batch: Batch,
        cursor: dream.ScopeCursor,
        reason: str,
        *,
        author: str,
        started: datetime,
    ) -> ScopeResult:
        """答案不收：退避一档；接连 `SKIP_AFTER_UNUSABLE` 次，跳过这一批（推进游标、
        报给平台），不然这个作用域停在这一批上，之后的话再也读不到。"""
        if not cursor.give_up_next():
            try:
                await self._mark(project_id, lease, scope, failed=True, unusable=True)
            except _LeaseLost:
                return ScopeResult(FAILED, reason="lease_lost", lease_lost=True)
            return ScopeResult(FAILED, reason=reason, called=True)
        skipped = await self._commit(
            project_id,
            run_id,
            lease,
            scope,
            batch,
            None,
            author=author,
            started=started,
        )
        if skipped.lease_lost:
            return skipped
        return ScopeResult(
            REFUSED,
            reason=f"答案接连 {dream.SKIP_AFTER_UNUSABLE} 次不收，跳过这一批：{reason}",
            called=True,
        )

    async def _mark(
        self,
        project_id: uuid.UUID,
        lease: uuid.UUID,
        scope: _Scope,
        *,
        failed: bool,
        unusable: bool = False,
    ) -> None:
        """这一份没写成：游标不动，失败的加一档退避，冲突的只记积压。"""
        now = self._clock()
        async with self._sessions() as session:
            state = await dream.lease_held(session, project_id, lease)
            if state is None:
                raise _LeaseLost
            cursor = dream.cursors_of(state).get(scope.key) or dream.ScopeCursor.of(
                None
            )
            if failed:
                cursor.failed(now, unusable=unusable)
            else:
                cursor.held_back(now)
            dream.put_cursor(state, scope.key, cursor)
            await session.commit()

    async def _commit(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        lease: uuid.UUID,
        scope: _Scope,
        batch: Batch,
        plan: dream.DreamPlan | None,
        *,
        author: str,
        started: datetime,
    ) -> ScopeResult:
        """这一份的改动、改动记录和游标，一个事务。

        事务里先锁住整理那一行、核对锁还是这一次的；每一条要改、要删的先按快照
        核对它还是那一行的那一版（删掉后同名重建的那一条从 1 重新数，所以也核
        id）。任何一处对不上，整份回滚、游标不动。"""
        writer = (
            MemoryWriter.dream_team
            if scope.scope is MemoryFileScope.team
            else MemoryWriter.dream_private
        )
        changed: list[str] = []
        async with self._sessions() as session:
            state = await dream.lease_held(session, project_id, lease)
            if state is None:
                return ScopeResult(CONFLICT, reason="lease_lost", lease_lost=True)
            store = MemoryFileStore(session)
            try:
                for update in [] if plan is None else plan.updates:
                    await _still(store, project_id, scope, update.entry)
                    written = await store.update(
                        project_id=project_id,
                        scope=scope.scope,
                        owner_handle=scope.owner,
                        name=update.entry.name,
                        expected_version=update.entry.version,
                        by=author,
                        writer=writer,
                        description=update.description,
                        body=update.body,
                        provenance=_stamp(author, run_id, update.sources),
                    )
                    if written.changed:
                        changed.append(update.entry.name)
                for entry in [] if plan is None else plan.deletes:
                    await _still(store, project_id, scope, entry)
                    await store.delete(
                        project_id=project_id,
                        scope=scope.scope,
                        owner_handle=scope.owner,
                        name=entry.name,
                        expected_version=entry.version,
                        by=author,
                        writer=writer,
                    )
                    changed.append(entry.name)
                for create in [] if plan is None else plan.creates:
                    await store.create(
                        project_id=project_id,
                        scope=scope.scope,
                        owner_handle=scope.owner,
                        memory=Memory(
                            name=create.name,
                            type=create.type,
                            description=create.description,
                            body=create.body,
                        ),
                        by=author,
                        writer=writer,
                        provenance=_stamp(author, run_id, create.sources),
                    )
                    changed.append(create.name)
            except (MemoryFileConflict, MemoryFileMissing) as exc:
                await session.rollback()
                logger.info(
                    "memory dream conflict project=%s scope=%s: %s",
                    project_id,
                    scope.scope.value,
                    exc,
                )
                try:
                    await self._mark(project_id, lease, scope, failed=False)
                except _LeaseLost:
                    return ScopeResult(CONFLICT, reason="lease_lost", lease_lost=True)
                return ScopeResult(CONFLICT, reason="version_moved")
            except MemoryFileLimit as exc:
                await session.rollback()
                return ScopeResult(FAILED, reason=exc.reason)
            cursor = dream.cursors_of(state).get(scope.key) or dream.ScopeCursor.of(
                None
            )
            cursor.read_up_to(batch.advanced, backlog=batch.backlog, started=started)
            dream.put_cursor(state, scope.key, cursor)
            await session.commit()
        if batch.backlog:
            outcome = TRUNCATED
        elif changed or batch.has_messages:
            outcome = OK
        else:
            outcome = NOOP
        return ScopeResult(
            outcome,
            changed=tuple(changed),
            created=0 if plan is None else len(plan.creates),
            updated=0 if plan is None else len(plan.updates),
            deleted=0 if plan is None else len(plan.deletes),
        )

    async def _finish(
        self,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        root_topic_id: uuid.UUID,
        lease: uuid.UUID,
        results: dict[_Scope, ScopeResult],
        tokens: int,
        full: bool,
    ) -> dict:
        drained = None
        if any(r.called for r in results.values()):
            # 这一次花的钱都在项目的整理 key 上：当场按 dream 记下。
            drained = await drain_dream_spend(
                self._sessions, self._gateway, project_id, root_topic_id, run_id
            )
        status = _run_status(list(results.values()))
        team = next(
            (r for s, r in results.items() if s.scope is MemoryFileScope.team), None
        )
        privates = [r for s, r in results.items() if s.scope is MemoryFileScope.private]
        summary = _summary(team, privates)
        async with self._sessions() as session:
            state = await dream.lease_held(session, project_id, lease)
            if state is not None:
                await dream.release(
                    session, state, finished_at=self._clock() if full else None
                )
            await dream.close_run(
                session,
                run_id,
                status=status,
                summary=summary,
                files=list(team.changed) if team else [],
                now=self._clock(),
            )
            await record_dream_usage(
                session,
                project_id=project_id,
                root_topic_id=root_topic_id,
                turn_id=run_id,
                drained=bool(drained),
            )
            await session.commit()
        logger.info(
            "memory dream %s project=%s %s",
            status.value,
            project_id,
            summary.replace("\n", " | "),
        )
        if (team and team.outcome == REFUSED) or any(
            p.outcome == REFUSED for p in privates
        ):
            _alert_refused(project_id, run_id, team, privates)
        return {
            "status": status.value,
            "run_id": str(run_id),
            "tokens": tokens,
            "files": list(team.changed) if team else [],
            "summary": summary,
            "scopes": {
                "team": team.outcome if team else None,
                "private": dict(Counter(p.outcome for p in privates)),
            },
        }


def _entry(row: MemoryFileRecord) -> dream.SnapshotEntry:
    sources = (row.provenance or {}).get("sources")
    return dream.SnapshotEntry(
        id=row.id,
        name=row.name,
        type=row.memory_type,
        version=row.version,
        description=row.description,
        body=row.body,
        sources=tuple(s for s in sources if isinstance(s, dict))
        if isinstance(sources, list)
        else (),
    )


async def _still(
    store: MemoryFileStore,
    project_id: uuid.UUID,
    scope: _Scope,
    entry: dream.SnapshotEntry,
) -> None:
    """这一条还是快照里的那一行、那一版；不是就冲突。"""
    row = await store.get(
        project_id, scope.scope, scope.owner, entry.name, for_update=True
    )
    if row is None or row.id != entry.id or row.version != entry.version:
        raise MemoryFileConflict(entry.name, entry.version, row)


def _stamp(author: str, run_id: uuid.UUID, sources: list[dict]) -> dict:
    return provenance.stamp(
        source_kind=provenance.SOURCE_DREAM,
        actor_handle=author,
        conversation_id=None,
        turn_id=None,
        sources=sources,
        dream_run_id=run_id,
    )


def _run_status(results: list[ScopeResult]) -> MemoryDreamRunStatus:
    good = any(r.outcome in _WROTE for r in results)
    bad = any(r.outcome in (FAILED, CONFLICT) for r in results)
    refused = any(r.outcome == REFUSED for r in results)
    if bad:
        return MemoryDreamRunStatus.partial if good else MemoryDreamRunStatus.failed
    if refused:
        return MemoryDreamRunStatus.partial if good else MemoryDreamRunStatus.refused
    return MemoryDreamRunStatus.completed


async def _output_tokens_since(
    session: AsyncSession, project_id: uuid.UUID, since: datetime
) -> int:
    """`since` 之后这个项目花了多少输出 token，不含整理自己那些（按 kind 前缀剔：
    网关的用量是延迟落库的，一条晚到的整理用量只有 kind 认得出来）。"""
    total = await session.scalar(
        select(func.coalesce(func.sum(ResourceUsage.output_tokens), 0)).where(
            ResourceUsage.project_id == project_id,
            ResourceUsage.created_at > since,
            ResourceUsage.kind.notlike(f"{dream.DREAM_KIND}%"),
        )
    )
    return int(total or 0)


def _summary(team: ScopeResult | None, privates: list[ScopeResult]) -> str:
    """`memory_dream_runs.summary`：team 那一份的交代，加 private 那几份的数。

    private 只写数：谁的、改了什么、它自己那句交代都不写——那是这个人的内容，而
    这一行管理后台读得到。"""
    lines: list[str] = []
    if team is not None:
        said = dream.clip(team.summary, 1000) or team.reason or "没有改动"
        lines.append(f"team（{team.outcome}）：{said}")
    if privates:
        line = (
            f"private：{len(privates)} 人，新建 {sum(p.created for p in privates)}、"
            f"改 {sum(p.updated for p in privates)}、删 {sum(p.deleted for p in privates)}"
        )
        outcomes = Counter(p.outcome for p in privates)
        for outcome in (TRUNCATED, CONFLICT, REFUSED, FAILED):
            if outcomes[outcome]:
                line += f"，{outcome} {outcomes[outcome]} 人"
        lines.append(line)
    return "\n".join(lines)


def _alert_refused(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    team: ScopeResult | None,
    privates: list[ScopeResult],
) -> None:
    """一份整理碰了不许碰的、没写：报给平台的告警，不进任何房间。private 只报数。"""
    lines = [f"project {project_id}", f"run {run_id}"]
    if team is not None and team.outcome == REFUSED:
        lines.append(f"team：{team.reason}")
    if refused := sum(1 for p in privates if p.outcome == REFUSED):
        lines.append(f"private：{refused} 份被拦下，没写")
    logger.warning("memory dream refused: %s", "; ".join(lines))
    alerting.send(
        "记忆整理拦下了一份改动",
        lines,
        key=f"memory-dream-refused:{project_id}",
    )
