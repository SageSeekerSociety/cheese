"""记忆整理（dream）的规矩和账：什么时候跑、读到哪了、答回来的改动收不收。

**整理读会话记录。** 每个作用域一份：team 一份，每个有私人记忆或有新私聊的人
各一份。一份是平台在项目的整理 key 上发的一次模型调用——没有会话、没有工具、没有
座位——输入是那个作用域现有的记忆，加上这个作用域自上次读到的地方之后、平台核实
过的真实消息（`agent/dream_transcript.py`）；答回来的是一份结构化的改动（新建、改、
删），平台整份核过（`check_answer`）、在一个事务里经写入边界落库
（`files_store.MemoryFileStore`）。

三条不变量，由平台守，不靠提示词：

1. **读哪个作用域的会话记录，就只写回那一个作用域。** team 那一份只读公开频道
   和它们的任务、支线里的消息；某个人的那一份只读他和队友的私聊。私密频道（和
   它下面的任务、支线）不喂给任何一份。
2. **只把发布出来的消息当事实来源。** agent 的草稿、压缩摘要、工具参数、注入给
   会话的那些块都不读；新建一条记忆必须引用一条成员自己说的消息里的原话，平台
   核对那条消息确实在这一次喂进去的里面，说话的人和时间从消息上取。
3. **私人那一份对 communication 只读。** communication 是一个人的私人记忆里唯一
   会被带进多人地方的一类，读过私聊的那一份不能新建、改写或删掉它。

**什么时候跑。** 两个条件都满足才整份跑：这个项目自上次整理以来累计的输出 token
≥ 阈值（`project.settings["memory_dream"]`，默认 10,000,000），且距上次整理至少
N 小时（默认 4）。整理自己的花费按 `kind` 剔掉（`DREAM_KIND`）。上一轮因为预算
截断、冲突或失败留下积压的作用域（``pending_backlog``）不必等下一个 1000 万：过了
它自己的退避就接着读。

**读到哪。** 每段对话的消息有一个按对话递增、按提交顺序分配的号（`blocks.seq`，
数据库在一把按对话的锁下给），所以「这段对话读到第几号」就是一个不丢、不重、
不怕同一时刻的游标。每个作用域记一份（`ScopeCursor`），和那个作用域的改动在同一
个事务里推进：改动回滚，游标不动。

**按项目一把锁**（`claim`）：占到锁换一个新令牌，每个作用域落库前在同一个事务里
重核（`lease_held`）。锁过期了才回来的慢调用写不进去。

**删得太多就不写。** 一次整理要删掉一个作用域一半以上、且超过 3 条，这一份整份
不写、报给平台的告警（`removal_refused`）。

**个人芝士的后台整理用同一套核对**（`assistant.memory_tidy`）：作用域是那个人的
personal，喂进去的是他自己在个人芝士里说的话（来源是 ``assistant_message``），
核答案、新建上限、删得太多、最近删过的不重建，都走这里同一份。

**失败了按作用域往后退。** 每个作用域自己记接连失败的次数：第一次失败等
`FAILURE_BACKOFF_FIRST`，之后翻倍，最多 `FAILURE_BACKOFF_MAX`；team 成功不重置
某个人那一份的退避。

这个模块只管规矩和账；读会话记录、发调用、收尾在 `agent/memory_ledger.py`。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.memory import provenance
from app.domain.memory.files import MemoryFileScope, MemoryType, clean_name
from app.domain.memory.models import (
    MemoryDreamRun,
    MemoryDreamRunStatus,
    MemoryDreamState,
    MemoryFileChange,
)
from app.domain.memory.writers import MemoryWriter

#: 一次整理删掉多少条才算「这不像是整理」：比例与条数都过了才拦。要比例，是因为
#: 小的作用域里删一条不该触发；要条数，是因为一个大的作用域里删掉一半也可能只是
#: 几十条里挑了十来条。拦下来的代价是一次本该删的整理要再来一遍；没拦住，是记忆
#: 没了。
BULK_DELETE_RATIO = 0.5
BULK_DELETE_MIN = 3

#: 整理自己那一轮用量的 `kind`（`resource_usage.kind`）。带前缀地判，因为
#: `UsageRepository.add` 在不知道 token 数时会写成 `<kind>:unmetered`。
DREAM_KIND = "memory_dream"

#: 项目设置里放阈值的键：`project.settings[DREAM_SETTINGS_KEY]`。
DREAM_SETTINGS_KEY = "memory_dream"

#: 累计到这个数才值得整理一次（输出 token）。
DEFAULT_THRESHOLD_OUTPUT_TOKENS = 10_000_000

#: 两次整理之间至少隔这么久。
DEFAULT_MIN_INTERVAL = timedelta(hours=4)

#: 一把锁最多被占这么久：占着它的进程没了，锁自己会过期。
CLAIM_TTL = timedelta(hours=6)

#: 一场没收尾的整理被补记成 `interrupted` 时写进 `summary` 的那句交代（`claim`）。
INTERRUPTED_SUMMARY = (
    "这次整理没有收尾：跑它的进程中途没了（多半是一次发布或重启），下一次整理开始时补记"
)

#: 一个作用域失败之后，下一次至少等这么久；接连失败一次翻一倍。
FAILURE_BACKOFF_FIRST = timedelta(minutes=30)

#: 接连失败最多等这么久：原因修好之后，最晚一天内重新整理上。
FAILURE_BACKOFF_MAX = timedelta(days=1)

#: 一批消息的答案接连这么多次不收（形状不对、来源核不上、写入边界不收），就跳过
#: 这一批、报给平台：同一批再喂一遍多半还是同样的答案，不跳过这个作用域就停在
#: 这里，之后的话再也读不到。网关失败（服务不可用、额度用完）不算：那不是这一批
#: 的问题，等它好了照读。
SKIP_AFTER_UNUSABLE = 3

#: 有积压的作用域两次续读之间至少隔这么久（巡检本来就十分钟一次）。
BACKLOG_GAP = timedelta(minutes=10)

#: 读会话记录的整理从这一刻起读：记忆切换到结构化行、旧的整理停下的那一次部署
#: （#5524 在 okcheese.com 上线前的那份备份是 06:12Z，新容器 06:31Z 接管）。从这一
#: 刻起的对话由读会话记录的整理接上，不回退到旧的 `last_dream_at`。
CUTOVER_AT = datetime(2026, 12, 2, 6, 12, tzinfo=UTC)

#: 一个作用域读完、没有积压之后，下一次找新消息从「这一次开始的时刻减去它」找起。
#: 消息的时间是它落库那一刻的，一条写了一个小时才提交的消息不存在；减一点是给
#: 时钟和长事务留的余量。
LATE_GRACE = timedelta(hours=1)

#: 喂给模型的一条成员消息最多多少字。
MSG_MAX_CHARS = 1_500
#: agent 的一条发言最多多少字：它只是上下文，不能当来源。
AI_MSG_MAX_CHARS = 400
#: 一段对话一次最多喂多少字；超了的留到下一次（按完整消息切）。
CONV_PAGE_MAX_CHARS = 12_000
#: 一个作用域一次最多喂多少字的消息。
PROMPT_TRANSCRIPT_MAX = 60_000
#: 一个作用域一次最多读几段对话。
MAX_CONVS_PER_DREAM = 30
#: 一个作用域的现有记忆一次最多带多少字（索引那一行总在，正文带到用完）。
PROMPT_SCOPE_MAX = 30_000

#: 一个作用域一次最多新建几条。超了整份不收：多半是把对话逐句记了下来。
MAX_DREAM_CREATES_PER_SCOPE = 8

#: 最近这么久里有人删过的名字，整理不重新建：重读旧对话不该把刚删的写回来。
RESURRECT_WINDOW = timedelta(days=30)

#: 每个作用域收哪几类：communication 不由整理新建（见模块开头第 3 条）。
DREAM_TYPES: dict[MemoryFileScope, tuple[MemoryType, ...]] = {
    MemoryFileScope.team: (
        MemoryType.feedback,
        MemoryType.project,
        MemoryType.reference,
    ),
    MemoryFileScope.private: (
        MemoryType.user,
        MemoryType.feedback,
        MemoryType.project,
        MemoryType.reference,
    ),
    MemoryFileScope.personal: (
        MemoryType.user,
        MemoryType.feedback,
        MemoryType.project,
        MemoryType.reference,
    ),
}

#: 整理自己删掉的那几条（它并掉的）不算「有人删过」：重新建一条是它自己的事。
_TIDY_WRITERS = (
    MemoryWriter.dream_team,
    MemoryWriter.dream_private,
    MemoryWriter.assistant_tidy,
)


# --- 触发 ------------------------------------------------------------------


@dataclass(frozen=True)
class DreamSettings:
    """这个项目的整理阈值，已经从 settings 里取好、带上了默认值。"""

    threshold_output_tokens: int
    min_interval: timedelta


def dream_settings(raw: dict | None) -> DreamSettings:
    """项目设置里那一段整理阈值；没配过、或者配坏了就是默认值。"""
    section = raw.get(DREAM_SETTINGS_KEY) if isinstance(raw, dict) else None
    section = section if isinstance(section, dict) else {}
    threshold = section.get("threshold_output_tokens")
    if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold <= 0:
        threshold = DEFAULT_THRESHOLD_OUTPUT_TOKENS
    hours = section.get("min_interval_hours")
    if not isinstance(hours, (int, float)) or isinstance(hours, bool) or hours <= 0:
        interval = DEFAULT_MIN_INTERVAL
    else:
        interval = timedelta(hours=float(hours))
    return DreamSettings(threshold_output_tokens=threshold, min_interval=interval)


@dataclass(frozen=True)
class DreamDue:
    """这个项目该不该整份整理一次，以及为什么。"""

    due: bool
    tokens: int
    reason: str


def due_decision(
    settings: DreamSettings,
    *,
    tokens: int,
    last_dream_at: datetime | None,
    now: datetime,
) -> DreamDue:
    """这个项目现在该整份整理吗（纯函数）。退避按作用域判（`scope_waits`）。"""
    if tokens < settings.threshold_output_tokens:
        return DreamDue(False, tokens, "还没到量")
    if last_dream_at is not None and now - last_dream_at < settings.min_interval:
        return DreamDue(False, tokens, "距上次整理还没到间隔")
    return DreamDue(True, tokens, "")


#: 阈值的时间原点：从没整理过的项目，所有的花销都算数。
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def since_of(state: MemoryDreamState | None) -> datetime:
    """这一次的阈值原点：上次整理的时刻；从没整理过就是 `EPOCH`。"""
    if state is None or state.last_dream_at is None:
        return EPOCH
    return state.last_dream_at


# --- 每个作用域的游标 --------------------------------------------------------


def scope_key(scope: MemoryFileScope, owner: str | None) -> str:
    """`memory_dream_states.scope_cursors` 里这个作用域的键。"""
    return "team" if scope is MemoryFileScope.team else f"private:{owner}"


def failure_backoff(streak: int) -> timedelta:
    """接连失败 ``streak`` 次之后，离最后一次失败至少要等多久。"""
    if streak <= 0:
        return timedelta(0)
    # 翻倍到第 7 次就过了上限，再往上只会让 timedelta 溢出。
    return min(FAILURE_BACKOFF_FIRST * 2 ** (min(streak, 8) - 1), FAILURE_BACKOFF_MAX)


def _at(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass
class ScopeCursor:
    """一个作用域读会话记录读到了哪，以及它自己的积压与退避。

    ``seqs``：对话 id → 这段对话读到的最后一条消息的号（`blocks.seq`）和它落库的
    时刻。找新消息只找 ``floor`` 之后落库的：一个作用域读完、没有积压时，``floor``
    推到那一次开始的时刻减 `LATE_GRACE`，于是不必每次从切换那一刻扫起；最后读到的
    那条早于 ``floor`` 的对话，号也不必再记（之后的新消息号一定更大，也一定在
    ``floor`` 之后）。
    """

    cutoff_at: datetime
    floor: datetime
    seqs: dict[str, tuple[int, datetime]] = field(default_factory=dict)
    pending_backlog: bool = False
    failure_streak: int = 0
    last_failed_at: datetime | None = None
    last_run_at: datetime | None = None
    #: 其中接连几次是答案不收（不算网关失败，见 `SKIP_AFTER_UNUSABLE`）。
    unusable: int = 0

    @classmethod
    def of(cls, raw: object) -> ScopeCursor:
        """库里那一份；没有（这个作用域还没整理过）就从切换那一刻起。"""
        data = raw if isinstance(raw, dict) else {}
        cutoff = _at(data.get("cutoff_at")) or CUTOVER_AT
        seqs = data.get("cursor")
        streak = data.get("failure_streak")
        unusable = data.get("unusable")
        return cls(
            cutoff_at=cutoff,
            floor=max(_at(data.get("floor")) or cutoff, cutoff),
            seqs={
                str(k): (v["seq"], at)
                for k, v in (seqs.items() if isinstance(seqs, dict) else ())
                if isinstance(v, dict)
                and isinstance(v.get("seq"), int)
                and (at := _at(v.get("at"))) is not None
            },
            pending_backlog=bool(data.get("pending_backlog")),
            failure_streak=streak
            if isinstance(streak, int) and not isinstance(streak, bool)
            else 0,
            last_failed_at=_at(data.get("last_failed_at")),
            last_run_at=_at(data.get("last_run_at")),
            unusable=unusable
            if isinstance(unusable, int) and not isinstance(unusable, bool)
            else 0,
        )

    def to_json(self) -> dict:
        return {
            "cutoff_at": self.cutoff_at.isoformat(),
            "floor": self.floor.isoformat(),
            "cursor": {
                key: {"seq": seq, "at": at.isoformat()}
                for key, (seq, at) in sorted(self.seqs.items())
            },
            "pending_backlog": self.pending_backlog,
            "failure_streak": self.failure_streak,
            "last_failed_at": self.last_failed_at.isoformat()
            if self.last_failed_at
            else None,
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "unusable": self.unusable,
        }

    def waits(self, now: datetime) -> bool:
        """这个作用域还在失败的退避里。"""
        return (
            self.last_failed_at is not None
            and now - self.last_failed_at < failure_backoff(self.failure_streak)
        )

    def backlog_due(self, now: datetime) -> bool:
        """有积压、过了退避、离上次续读也够久了：不等项目的阈值就接着读。"""
        return (
            self.pending_backlog
            and not self.waits(now)
            and (self.last_run_at is None or now - self.last_run_at >= BACKLOG_GAP)
        )

    def seq(self, conversation_id: uuid.UUID | str) -> int:
        """这段对话读到的号；没读过是 0。"""
        found = self.seqs.get(str(conversation_id))
        return found[0] if found else 0

    def read_up_to(
        self,
        seqs: dict[str, tuple[int, datetime]],
        *,
        backlog: bool,
        started: datetime,
    ) -> None:
        """这一份落库了：读过的号推进，没有积压时 ``floor`` 跟上、清掉用不着的号。"""
        self.seqs.update(seqs)
        self.pending_backlog = backlog
        self.failure_streak = 0
        self.unusable = 0
        self.last_failed_at = None
        self.last_run_at = started
        if not backlog:
            self.floor = max(self.floor, started - LATE_GRACE)
            self.seqs = {
                key: (seq, at)
                for key, (seq, at) in self.seqs.items()
                if at >= self.floor
            }

    def failed(self, now: datetime, *, unusable: bool = False) -> None:
        """这一份没写成：游标不动，退避加一档，留成积压等退避过了再读。
        ``unusable``：是答案不收，不是网关失败。"""
        self.failure_streak += 1
        if unusable:
            # 网关失败不动这个数：它说明不了这一批读不读得通。
            self.unusable += 1
        self.last_failed_at = now
        self.last_run_at = now
        self.pending_backlog = True

    def give_up_next(self) -> bool:
        """再有一次答案不收，就该跳过这一批了。"""
        return self.unusable + 1 >= SKIP_AFTER_UNUSABLE

    def held_back(self, now: datetime) -> None:
        """撞上了别人的改动（版本冲突）：游标不动，不算失败，下一次重试。"""
        self.last_run_at = now
        self.pending_backlog = True


# --- 锁与记录 ----------------------------------------------------------------


async def state_of(
    session: AsyncSession, project_id: uuid.UUID
) -> MemoryDreamState | None:
    return await session.scalar(
        select(MemoryDreamState).where(MemoryDreamState.project_id == project_id)
    )


async def claim(
    session: AsyncSession, project_id: uuid.UUID, *, now: datetime | None = None
) -> MemoryDreamState | None:
    """占住这个项目的整理锁，换一个新令牌；占不到就返回 None。

    先 upsert 一行，再 `FOR UPDATE` 锁住读出来判：行锁把两个并发进程排成一队。
    判完调用方立刻提交，所以整理本身不占着数据库事务。`claimed_at` 过期
    （`CLAIM_TTL`）当成没占。

    锁到手的这一刻，这个项目还停在 `running` 的记录都没人会再收尾了（上一个占锁
    的进程没收尾就没了）：在这里记成 `interrupted`。
    """
    now = now or datetime.now(UTC)
    await session.execute(
        insert(MemoryDreamState)
        .values(
            id=uuid.uuid4(),
            project_id=project_id,
            claimed_at=None,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=["project_id"])
    )
    state = await session.scalar(
        select(MemoryDreamState)
        .where(MemoryDreamState.project_id == project_id)
        .with_for_update()
    )
    if state is None:  # pragma: no cover - upsert 之后一定读得到
        return None
    if state.claimed_at is not None and now - state.claimed_at < CLAIM_TTL:
        return None
    state.claimed_at = now
    state.lease_token = uuid.uuid4()
    await session.execute(
        update(MemoryDreamRun)
        .where(
            MemoryDreamRun.project_id == project_id,
            MemoryDreamRun.status == MemoryDreamRunStatus.running.value,
        )
        .values(
            status=MemoryDreamRunStatus.interrupted.value,
            summary=INTERRUPTED_SUMMARY,
        )
    )
    await session.flush()
    return state


async def lease_held(
    session: AsyncSession, project_id: uuid.UUID, lease: uuid.UUID
) -> MemoryDreamState | None:
    """锁还是 ``lease`` 这一次的：把那一行锁到事务结束，交回它；不是就 None。"""
    state = await session.scalar(
        select(MemoryDreamState)
        .where(MemoryDreamState.project_id == project_id)
        .with_for_update()
    )
    if state is None or state.lease_token != lease or state.claimed_at is None:
        return None
    return state


def cursors_of(state: MemoryDreamState | None) -> dict[str, ScopeCursor]:
    raw = (state.scope_cursors if state is not None else None) or {}
    return {key: ScopeCursor.of(value) for key, value in raw.items()}


def put_cursor(state: MemoryDreamState, key: str, cursor: ScopeCursor) -> None:
    """把一个作用域的游标写回那一行（整份换掉 JSON，ORM 才看得见这次改动）。"""
    state.scope_cursors = {**(state.scope_cursors or {}), key: cursor.to_json()}


async def release(
    session: AsyncSession,
    state: MemoryDreamState,
    *,
    finished_at: datetime | None = None,
) -> None:
    """放掉锁。``finished_at`` 给了就是这一次整份整理过：它是下一次的阈值原点。"""
    state.claimed_at = None
    state.lease_token = None
    if finished_at is not None:
        state.last_dream_at = finished_at
    await session.flush()


def removal_refused(removed: int, total: int) -> bool:
    """这一次要删的是不是多到不像整理（`BULK_DELETE_*`）。"""
    return removed > BULK_DELETE_MIN and removed > total * BULK_DELETE_RATIO


def clip(text: str, limit: int) -> str:
    """一句交代最多留多少字（写进 `memory_dream_runs.summary` 的那一句）。"""
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


async def open_run(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    tokens_at_start: int,
    now: datetime | None = None,
) -> MemoryDreamRun:
    """开一条整理记录。`tokens_at_start` 是这一次判据读到的那个数。"""
    now = now or datetime.now(UTC)
    run = MemoryDreamRun(
        project_id=project_id,
        status=MemoryDreamRunStatus.running.value,
        tokens_at_start=tokens_at_start,
        started_at=now,
        files_changed=[],
    )
    session.add(run)
    await session.flush()
    return run


async def close_run(
    session: AsyncSession,
    run_id: uuid.UUID,
    *,
    status: MemoryDreamRunStatus,
    summary: str,
    files: list[str] | None = None,
    now: datetime | None = None,
) -> None:
    run = await session.get(MemoryDreamRun, run_id)
    if run is None:
        return
    run.status = status.value
    run.summary = summary
    run.finished_at = now or datetime.now(UTC)
    if files is not None:
        run.files_changed = list(files)
    await session.flush()


async def recently_deleted(
    session: AsyncSession,
    project_id: uuid.UUID | None,
    scope: MemoryFileScope,
    owner: str | None,
    *,
    now: datetime,
) -> set[str]:
    """这个作用域最近 `RESURRECT_WINDOW` 里被人（或 agent 在对话里）删掉的名字。
    ``project_id`` 是 None：一个人的 personal。

    整理自己删的不算：那是它并掉的，重新建一条是它自己的事。"""
    rows = await session.scalars(
        select(MemoryFileChange.name).where(
            MemoryFileChange.project_id.is_(None)
            if project_id is None
            else MemoryFileChange.project_id == project_id,
            MemoryFileChange.scope == scope,
            MemoryFileChange.owner_handle == ("" if owner is None else owner),
            MemoryFileChange.after.is_(None),
            MemoryFileChange.writer.notin_(_TIDY_WRITERS),
            MemoryFileChange.created_at > now - RESURRECT_WINDOW,
        )
    )
    return set(rows.all())


def _cursor_overview(cursors: dict[str, ScopeCursor]) -> dict:
    """team 的游标原样；private 的只给数：键里是人名，对话是那个人的私聊。"""
    team = cursors.get("team")
    privates = [c for key, c in cursors.items() if key != "team"]
    return {
        "team": team.to_json() if team else None,
        "private": {
            "scopes": len(privates),
            "pending_backlog": sum(1 for c in privates if c.pending_backlog),
            "failing": sum(1 for c in privates if c.failure_streak),
            "conversations_read": sum(len(c.seqs) for c in privates),
            "last_run_at": max(
                (c.last_run_at for c in privates if c.last_run_at), default=None
            ),
        },
    }


async def overview(
    session: AsyncSession, project_id: uuid.UUID, *, runs: int = 10
) -> dict:
    """一个项目的整理账本和最近几场的记录，给运营看（`routes/admin_memory.py`）。"""
    state = await state_of(session, project_id)
    rows = (
        await session.scalars(
            select(MemoryDreamRun)
            .where(MemoryDreamRun.project_id == project_id)
            .order_by(MemoryDreamRun.started_at.desc())
            .limit(runs)
        )
    ).all()
    return {
        "last_dream_at": state.last_dream_at.isoformat()
        if state and state.last_dream_at
        else None,
        "claimed_at": state.claimed_at.isoformat()
        if state and state.claimed_at
        else None,
        **_cursor_overview(cursors_of(state)),
        "runs": [
            {
                "id": str(row.id),
                "status": row.status,
                "tokens_at_start": row.tokens_at_start,
                "started_at": row.started_at.isoformat(),
                "finished_at": row.finished_at.isoformat() if row.finished_at else None,
                "summary": row.summary,
                "files_changed": row.files_changed,
            }
            for row in rows
        ],
    }


# --- 答案 ------------------------------------------------------------------


class DreamAnswerError(ValueError):
    """答回来的不是一份平台能照着写的改动：整份不收，这个作用域算失败。"""


class DreamRefused(ValueError):
    """答回来的改动形状没错，但碰了不许碰的（删得太多、动了 communication、
    往这个作用域写不收的类型）：整份不写，报给平台。"""


#: 喂进去的消息是哪一种：项目对话里的一条（`blocks`），或一个人在个人芝士里
#: 说的一句（`assistant_messages`）。来源里写的 ``kind`` 必须和它对得上。
BLOCK = "block"
ASSISTANT_MESSAGE = "assistant_message"


@dataclass(frozen=True)
class FedMessage:
    """喂给这一份整理的一条消息。``citable`` 是成员自己说的：只有它能当来源。
    ``block_id`` 是它的 id，``kind`` 说是哪一种的 id。"""

    block_id: uuid.UUID
    author: str
    at: datetime
    text: str
    citable: bool
    kind: str = BLOCK


@dataclass(frozen=True)
class SnapshotEntry:
    """喂给这一份整理的一条现有记忆，连同它当时的版本。"""

    id: uuid.UUID
    name: str
    type: MemoryType
    version: int
    description: str
    body: str
    sources: tuple[dict, ...] = ()
    #: 正文进了提示词（超过 `PROMPT_SCOPE_MAX` 的只给索引那一行）。没看见正文的
    #: 那几条不许改写正文。
    body_shown: bool = True


def fit_snapshot(entries: list[SnapshotEntry]) -> list[SnapshotEntry]:
    """把一个作用域的记忆压进 `PROMPT_SCOPE_MAX`：每条的名字和描述都在，正文按
    最近改过的先带，带到用完为止（``entries`` 由调用方按最近改过的排好）。"""
    used = 0
    out: list[SnapshotEntry] = []
    for entry in entries:
        size = len(entry.body) + len(entry.description) + len(entry.name)
        shown = used + size <= PROMPT_SCOPE_MAX
        if shown:
            used += size
        out.append(entry if shown else replace(entry, body_shown=False))
    return out


@dataclass(frozen=True)
class PlannedCreate:
    name: str
    type: MemoryType
    description: str
    body: str
    sources: list[dict]


@dataclass(frozen=True)
class PlannedUpdate:
    entry: SnapshotEntry
    description: str | None
    body: str | None
    sources: list[dict]


@dataclass(frozen=True)
class DreamPlan:
    """核过的一份改动：照着它在一个事务里写。"""

    creates: list[PlannedCreate]
    updates: list[PlannedUpdate]
    deletes: list[SnapshotEntry]
    summary: str
    #: 最近被人删过、这一次没有重新建的名字。
    skipped: list[str]

    def is_empty(self) -> bool:
        return not (self.creates or self.updates or self.deletes)


def _json_of(answer: str) -> dict:
    text = answer.strip()
    if text.startswith("```"):
        # 要的是 JSON，较弱的模型仍时不时给它套一层代码块。
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise DreamAnswerError("not_json") from exc
    if not isinstance(parsed, dict):
        raise DreamAnswerError("not_an_object")
    return parsed


def _items(parsed: dict, key: str) -> list[dict]:
    value = parsed.get(key) or []
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise DreamAnswerError(f"bad_{key}")
    return value


def _uuid(value: object, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise DreamAnswerError(f"bad_{what}") from exc


def _text(value: object, what: str, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DreamAnswerError(f"bad_{what}")
    return value.strip()


def _sources(
    raw: object,
    *,
    fed: dict[uuid.UUID, FedMessage],
    snapshot: dict[uuid.UUID, SnapshotEntry],
) -> list[dict]:
    """核过的来源：消息必须在这一次喂进去的成员消息里、摘录是它的原文；记忆必须
    在这一次的快照里，版本取快照的，不信模型复述的。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DreamAnswerError("bad_sources")
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            raise DreamAnswerError("bad_sources")
        kind = item.get("kind")
        ident = _uuid(item.get("id"), "source_id")
        if kind == "entry":
            entry = snapshot.get(ident)
            if entry is None:
                raise DreamAnswerError("source_entry_not_fed")
            out.append({"kind": "entry", "id": str(entry.id), "version": entry.version})
            continue
        message = fed.get(ident)
        if message is None or not message.citable or kind != message.kind:
            raise DreamAnswerError(
                "bad_source_kind"
                if kind not in (BLOCK, ASSISTANT_MESSAGE)
                else "source_block_not_fed"
            )
        quote = item.get("quote")
        quote = quote.strip() if isinstance(quote, str) else ""
        if provenance.quote_refused(quote) or not provenance.quoted_from(
            quote, message.text
        ):
            raise DreamAnswerError("quote_not_in_source")
        out.append(
            {
                "kind": message.kind,
                "id": str(message.block_id),
                "quote": quote,
                "author": message.author,
                "observed_at": message.at.isoformat(),
            }
        )
    return out


def check_answer(
    answer: str,
    *,
    scope: MemoryFileScope,
    snapshot: list[SnapshotEntry],
    fed: list[FedMessage],
    recently_deleted: set[str],
) -> DreamPlan:
    """一次整理调用答回来的改动，核过之后的那一份（`DreamPlan`）。

    答案的样子见 `pieces/dream/answer.md`。改和删按 ``entry_id`` 指向这一次快照
    里的一条，版本由平台从快照绑定；新建必须引用一条喂进去的成员消息。形状不对、
    来源核不上、新建超过上限：`DreamAnswerError`。删得太多、动了 communication、
    写这个作用域不收的类型：`DreamRefused`。
    """
    parsed = _json_of(answer)
    by_id = {entry.id: entry for entry in snapshot}
    names = {entry.name for entry in snapshot}
    by_block = {message.block_id: message for message in fed}
    allowed = DREAM_TYPES[scope]
    raw_creates = _items(parsed, "create")
    raw_updates = _items(parsed, "update")
    raw_deletes = _items(parsed, "delete")
    if len(raw_creates) > MAX_DREAM_CREATES_PER_SCOPE:
        raise DreamAnswerError("too_many_creates")

    def guarded(entry: SnapshotEntry) -> None:
        if entry.type is MemoryType.communication:
            # i18n-exempt: read by the platform's alert and log, not by a member
            raise DreamRefused("communication 只读")

    deletes: list[SnapshotEntry] = []
    # 删了、却没说并进了哪一条的那几条：可能是在给一条新建的腾地方。
    unmerged: set[uuid.UUID] = set()
    for item in raw_deletes:
        entry = by_id.get(_uuid(item.get("entry_id"), "entry_id"))
        if entry is None:
            raise DreamAnswerError("delete_not_fed")
        guarded(entry)
        if not entry.body_shown:
            # 没看过正文就删，等于凭名字和一句描述把一条记忆并掉了。
            raise DreamAnswerError("body_not_shown")
        merged = item.get("merged_into")
        if merged is not None and _uuid(merged, "merged_into") not in by_id:
            raise DreamAnswerError("merged_into_not_fed")
        if merged is None:
            unmerged.add(entry.id)
        if entry not in deletes:
            deletes.append(entry)
    deleted_ids = {entry.id for entry in deletes}
    for item in raw_deletes:
        if item.get("merged_into") is not None and (
            _uuid(item["merged_into"], "merged_into") in deleted_ids
        ):
            raise DreamAnswerError("merged_into_deleted")

    updates: list[PlannedUpdate] = []
    for item in raw_updates:
        entry = by_id.get(_uuid(item.get("entry_id"), "entry_id"))
        if entry is None:
            raise DreamAnswerError("update_not_fed")
        guarded(entry)
        if entry.id in deleted_ids or any(u.entry.id == entry.id for u in updates):
            raise DreamAnswerError("update_twice")
        description = _text(item.get("description"), "description", required=False)
        body = _text(item.get("body"), "body", required=False)
        if description is None and body is None:
            raise DreamAnswerError("empty_update")
        if body is not None and not entry.body_shown:
            raise DreamAnswerError("body_not_shown")
        sources = _sources(item.get("sources"), fed=by_block, snapshot=by_id)
        updates.append(
            PlannedUpdate(
                entry=entry,
                description=description,
                body=body,
                # 没给新的来源：改写的出处是它改的那一版，不把旧的摘录挂到新的
                # 正文上——那句原话说的不一定是改写之后的话。
                sources=sources
                or [{"kind": "entry", "id": str(entry.id), "version": entry.version}],
            )
        )

    creates: list[PlannedCreate] = []
    skipped: list[str] = []
    for item in raw_creates:
        name = clean_name(_text(item.get("name"), "name", required=True) or "")
        try:
            kind = MemoryType(item.get("type"))
        except ValueError as exc:
            raise DreamAnswerError("bad_type") from exc
        if kind not in allowed:
            # i18n-exempt: read by the platform's alert and log, not by a member
            raise DreamRefused(f"{scope.value} 的整理不新建 {kind.value}")
        if name in names or any(c.name == name for c in creates):
            raise DreamAnswerError("create_name_taken")
        sources = _sources(item.get("sources"), fed=by_block, snapshot=by_id)
        if not any(source["kind"] != "entry" for source in sources):
            raise DreamAnswerError("create_without_message")
        if name in recently_deleted:
            skipped.append(name)
            continue
        creates.append(
            PlannedCreate(
                name=name,
                type=kind,
                description=_text(item.get("description"), "description", required=True)
                or "",
                body=_text(item.get("body"), "body", required=True) or "",
                sources=sources,
            )
        )

    if skipped:
        # 一条新建因为名字刚被删过没写：同一份答案里没写 merged_into 的删除，可能
        # 正是它要替换的旧条目（改写后另起名字、删掉旧的）。这一次把它们留着，
        # 不让新旧两头都落空；拿不准就留着。
        deletes = [entry for entry in deletes if entry.id not in unmerged]
    if removal_refused(len(deletes), len(snapshot)):
        # i18n-exempt: read by the platform's alert and log, not by a member
        raise DreamRefused(f"要删 {len(deletes)} 条（共 {len(snapshot)} 条）")
    summary = parsed.get("summary")
    return DreamPlan(
        creates=creates,
        updates=updates,
        deletes=deletes,
        summary=summary.strip() if isinstance(summary, str) else "",
        skipped=skipped,
    )


__all__ = [
    "AI_MSG_MAX_CHARS",
    "ASSISTANT_MESSAGE",
    "BLOCK",
    "BACKLOG_GAP",
    "BULK_DELETE_MIN",
    "BULK_DELETE_RATIO",
    "CLAIM_TTL",
    "CONV_PAGE_MAX_CHARS",
    "CUTOVER_AT",
    "DEFAULT_MIN_INTERVAL",
    "DEFAULT_THRESHOLD_OUTPUT_TOKENS",
    "DREAM_KIND",
    "DREAM_SETTINGS_KEY",
    "DREAM_TYPES",
    "EPOCH",
    "FAILURE_BACKOFF_FIRST",
    "FAILURE_BACKOFF_MAX",
    "INTERRUPTED_SUMMARY",
    "LATE_GRACE",
    "MAX_CONVS_PER_DREAM",
    "MAX_DREAM_CREATES_PER_SCOPE",
    "MSG_MAX_CHARS",
    "PROMPT_SCOPE_MAX",
    "PROMPT_TRANSCRIPT_MAX",
    "RESURRECT_WINDOW",
    "SKIP_AFTER_UNUSABLE",
    "DreamAnswerError",
    "DreamDue",
    "DreamPlan",
    "DreamRefused",
    "DreamSettings",
    "FedMessage",
    "PlannedCreate",
    "PlannedUpdate",
    "ScopeCursor",
    "SnapshotEntry",
    "check_answer",
    "fit_snapshot",
    "claim",
    "clip",
    "close_run",
    "cursors_of",
    "dream_settings",
    "due_decision",
    "failure_backoff",
    "lease_held",
    "open_run",
    "overview",
    "put_cursor",
    "recently_deleted",
    "release",
    "removal_refused",
    "scope_key",
    "since_of",
    "state_of",
]
