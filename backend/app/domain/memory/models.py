"""Memory model.

Per spec §8.4, the block tree (DB) is the source of truth; memory is a
projection for fast AI recall, rebuildable from blocks. Memory is stored as
plain entries, each in one pool, and every pool belongs to a single agent
instance inside a single project (结论 8). 项目没有池：人和 agent 共同看的东西
是文档（结论 7）。
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.domain.common import Timestamps, UuidPk, _now
from app.domain.memory import scopes
from app.domain.memory.files import Memory, MemoryFileScope, MemoryType
from app.domain.memory.writers import MemoryWriter


class MemoryLayer(enum.StrEnum):
    """Which layer a fact belongs to — i.e. when it is allowed to cost prompt.

    A pool grows without bound while the prompt does not, so "everything I
    learned" cannot be the injection unit forever: past a few dozen facts the
    ones that decide *how this agent behaves at all* start losing their seat to
    whatever happened to be written last. Splitting the pool is what stops that:

    - ``core`` — who this agent is, its standing rules and goals. Small,
      hand-curated, injected in full every single turn, never filtered by
      relevance. If it is only true sometimes, it is not core.
    - ``fact`` — everything else it learned. Retrieval used to be a query away
      (`cheese_recall`, since withdrawn): the pool is not injected, so no one
      turn pays for all of it. 记忆现在住会话目录里那棵树，这两档跟着这张表
      一起等迁移（见 `store.py`）。
    """

    core = "core"
    fact = "fact"


def project_scope_prefix(project_id: str | uuid.UUID) -> str:
    """The ``scope_id`` prefix shared by every pool of one project.

    Listing "what did the 芝士 in this project remember" is a prefix scan over
    this, which is why the composite key's shape lives here rather than being
    re-spelled at each call site. Both composite scopes start with it, which is
    also the whole of 结论 8's isolation: a pool of another project cannot be
    named without naming that project's id.
    """
    return f"{project_id}:"


def agent_project_scope_id(project_id: str | uuid.UUID, agent_handle: str) -> str:
    """scope_id for :attr:`scopes.MemoryScope.agent_project`.

    ``scope_id`` is one plain string shared by every scope, so the two parts
    are joined rather than given columns of their own. A handle cannot contain
    ``:`` (it is a username), so the split is unambiguous.
    """
    return f"{project_scope_prefix(project_id)}{agent_handle}"


def user_scope_id(
    project_id: str | uuid.UUID, agent_handle: str, person_handle: str
) -> str:
    """scope_id for :attr:`scopes.MemoryScope.user` — one agent's notes on one person.

    Three parts, because all three are needed to say whose knowledge this is:
    the instance owns it, and an instance only exists inside its project
    (结论 8). Neither a handle nor a project id can contain ``:``, so the split
    stays unambiguous.
    """
    return f"{agent_project_scope_id(project_id, agent_handle)}:{person_handle}"


def user_scope_about(person_handle: str) -> str:
    """The tail every :attr:`scopes.MemoryScope.user` pool about this person ends with.

    A person's own profile page asks the one question that is not about a
    single pool — "what has been learned about me, anywhere" — and a suffix is
    the only way to ask it without enumerating every project and every agent.
    """
    return f":{person_handle}"


def parse_user_scope_id(scope_id: str) -> tuple[uuid.UUID, str, str] | None:
    """``(project id, agent handle, person handle)`` back out of a
    :func:`user_scope_id`, or None when the key is not in that shape."""
    parts = scope_id.split(":")
    if len(parts) != 3:
        return None
    try:
        project_id = uuid.UUID(parts[0])
    except ValueError:
        return None
    return project_id, parts[1], parts[2]


class MemoryDream(UuidPk, Timestamps, Base):
    """A 记忆整理 pass that ran while the clock-driven organizer existed.

    Nothing writes these rows any more. They are kept because `MemoryEntry`
    points at them: each retired entry names the pass that retired it, and
    reading the pool's history means being able to follow that pointer.
    """

    __tablename__ = "memory_dreams"

    topic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    # The kickoff turn that ran the pass.
    turn_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # What the proposal was computed against.
    snapshot_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    applied: Mapped[bool] = mapped_column(Boolean, default=False)
    # 人话 summary of what changed, in 芝士's own words.
    summary: Mapped[str] = mapped_column(Text, default="")


class MemoryEntry(UuidPk, Timestamps, Base):
    __tablename__ = "memory_entries"

    # Injection reads one layer of one pool at a time; the standalone
    # scope/scope_id indexes cannot answer that without a heap scan.
    __table_args__ = (
        Index("ix_memory_entries_pool_layer", "scope", "scope_id", "layer"),
    )

    scope: Mapped[scopes.MemoryScope] = mapped_column(
        Enum(scopes.MemoryScope, native_enum=False, length=16), index=True
    )
    # Which pool: the composite keys built by `agent_project_scope_id` /
    # `user_scope_id`, or a skill name. 200 because the longest key
    # this can hold is `user_scope_id`: a uuid (36) plus an agent handle and a
    # person handle (64 each, `agent_instance.handle` / `topic_memberships.
    # member_handle`) plus two separators — 166. A key that does not fit is not
    # a truncated pool, it was a 500 out of the memory write endpoint and a
    # failed migration, so the column has to outrun the widest key by
    # construction.
    scope_id: Mapped[str] = mapped_column(String(200), index=True)
    content: Mapped[str] = mapped_column(Text)
    # Default `fact`: a memory earns its permanent seat, it is not born with
    # one. Anything written without saying otherwise is something learned.
    layer: Mapped[MemoryLayer] = mapped_column(
        Enum(MemoryLayer, native_enum=False, length=8),
        default=MemoryLayer.fact,
        server_default=MemoryLayer.fact.value,
    )

    # 记忆整理 retired instead of deleting, so the rows it decided against are
    # still here and still have to stay out of every read (`live_entries`).
    # Reinstating them would hand back facts 芝士 checked against the code and
    # found no longer true.
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    # Which pass retired it / created it.
    retired_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memory_dreams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memory_dreams.id", ondelete="SET NULL"), nullable=True, index=True
    )


class MemoryFileRecord(UuidPk, Timestamps, Base):
    """一条记忆：按项目 + 作用域 + 人 + 名字定位，字段分开存（见 `files.py`）。

    agent 通过平台工具 `cheese_memory` 读写这一行，人在面板上看、删、恢复它；
    每一次写入都经过写入边界（`files_store.MemoryFileStore`）。每次写入都带
    `version`，每次成功都 `version + 1`：两个人（或两个芝士）同时改同一条，后到的
    那一次对不上版本号，被拒绝并拿到现在那一版，而不是静默覆盖。

    ``owner_handle`` 对 team 记忆是**空串**，不是 NULL：唯一约束在 SQL 里是
    NULL != NULL，可空的话同一个项目里可以插进去任意多条同名的 team 记忆。

    没有索引行：注入用的那份索引由平台按这些行现拼（`index.render_index`）。
    """

    __tablename__ = "memory_files"

    __table_args__ = (
        Index(
            "uq_memory_files_scope_name",
            "project_id",
            "scope",
            "owner_handle",
            "name",
            unique=True,
        ),
        # A personal memory has no project, and NULL never equals NULL: its
        # (owner, name) needs a uniqueness of its own.
        Index(
            "uq_memory_files_personal_name",
            "owner_handle",
            "name",
            unique=True,
            postgresql_where=text("scope = 'personal'"),
        ),
        # The index renderer reads one scope newest first.
        Index(
            "ix_memory_files_scope_updated",
            "project_id",
            "scope",
            "owner_handle",
            text("updated_at DESC"),
        ),
        # `files.TYPES_IN_SCOPE`, held by the database too.
        CheckConstraint(
            "(scope = 'team' AND memory_type IN ('feedback', 'project', 'reference'))"
            " OR (scope = 'private')"
            " OR (scope = 'personal' AND memory_type IN"
            " ('user', 'feedback', 'project', 'reference'))",
            name="ck_memory_files_type_in_scope",
        ),
    )

    #: None for a ``personal`` memory, which is the person's and in no project.
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=True
    )
    scope: Mapped[MemoryFileScope] = mapped_column(
        Enum(MemoryFileScope, native_enum=False, length=8), index=True
    )
    # 空串 = team（见类注释）；private / personal 时是这个人的 handle。
    owner_handle: Mapped[str] = mapped_column(String(64), default="", server_default="")
    # kebab-case；新建限 64 字符（`files.NAME_MAX`），切换前留下的可以到 200。
    name: Mapped[str] = mapped_column(String(200))
    memory_type: Mapped[MemoryType] = mapped_column(
        Enum(
            MemoryType,
            native_enum=False,
            length=16,
            create_constraint=True,
            name="ck_memory_files_memory_type",
        )
    )
    # 新写入限 120 字符（`files.DESCRIPTION_MAX`）；列宽容纳切换前留下的。
    description: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    #: 平台记下的来源（`provenance.py`）：谁、在哪一轮、从哪条路写的。
    provenance: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    # 乐观锁：写入必须带回读到的那一版。
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # 谁改的。人做的和芝士做的走同一个字段。
    updated_by: Mapped[str] = mapped_column(String(64), default="")

    def memory(self) -> Memory:
        return Memory(
            name=self.name,
            type=self.memory_type,
            description=self.description,
            body=self.body,
        )


class MemoryFileChange(UuidPk, Base):
    """一条记忆被改动的一次：谁、从哪条路、什么时候、改之前和改之后。

    **一行一次改动，改之前和改之后的整份快照都在行上**（`files.Memory.snapshot`；
    切换前的行存的是当时的 markdown 文件，同一个样子）。撤销要的是「改之前那一
    份」原样，而不是一段补丁：补丁要从最新那一版倒着一路打回去，中间任何一版被
    清掉（保留期到了），更早的那几次就再也还原不出来。

    ``before`` 是 NULL：这一次是新建。``after`` 是 NULL：这一次是删除。两者不会
    同时是 NULL（`ck_memory_file_changes_something`）。``entry_id`` 和两个版本号
    钉住是哪一行的哪一版：删掉之后同名重建的那一条从版本 1 重新数，光凭名字和
    版本号会把两条认成一条。

    项目的记忆（team、private）带项目；personal 不带（`ck_memory_file_changes_scope_project`）。

    保留 30 天（`history.RETENTION`），由周期任务清（`history.purge_expired`）。
    """

    __tablename__ = "memory_file_changes"

    __table_args__ = (
        # 面板按作用域倒序读最近的改动，周期任务按时间清：两条读法都从这里走。
        Index(
            "ix_memory_file_changes_scope_created",
            "project_id",
            "scope",
            "owner_handle",
            "created_at",
        ),
        Index("ix_memory_file_changes_created_at", "created_at"),
        Index("ix_memory_file_changes_event_id", "event_id"),
        Index(
            "ix_memory_file_changes_personal_created",
            "owner_handle",
            text("created_at DESC"),
            postgresql_where=text("scope = 'personal'"),
        ),
        CheckConstraint(
            "before IS NOT NULL OR after IS NOT NULL",
            name="ck_memory_file_changes_something",
        ),
        CheckConstraint(
            "(scope = 'personal' AND project_id IS NULL)"
            " OR (scope != 'personal' AND project_id IS NOT NULL)",
            name="ck_memory_file_changes_scope_project",
        ),
    )

    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "projects.id",
            ondelete="CASCADE",
            name="fk_memory_file_changes_project_id_projects",
        ),
        nullable=True,
    )
    scope: Mapped[MemoryFileScope] = mapped_column(
        Enum(
            MemoryFileScope,
            native_enum=False,
            length=8,
            create_constraint=True,
            name="ck_memory_file_changes_scope",
        )
    )
    #: 和 `memory_files.owner_handle` 同一个约定：team 是空串。
    owner_handle: Mapped[str] = mapped_column(String(64), default="", server_default="")
    name: Mapped[str] = mapped_column(String(200))
    writer: Mapped[MemoryWriter] = mapped_column(
        Enum(
            MemoryWriter,
            native_enum=False,
            length=16,
            create_constraint=True,
            name="ck_memory_file_changes_writer",
        )
    )
    #: 动手的那一个（人或芝士的 handle）。
    changed_by: Mapped[str] = mapped_column(String(64), default="")
    #: 这一行属于哪一次改动：一次工具调用、一次面板操作、一次恢复各是一次。
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    #: 改的是哪一行（切换前的记录是 NULL）。
    entry_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    before_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    before: Mapped[str | None] = mapped_column(Text, nullable=True)
    after: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryDreamRunStatus(enum.StrEnum):
    """一次整理跑到哪了。每个作用域各自的结局（ok / truncated / noop / conflict /
    refused / failed）写在 ``summary`` 里；这一列是整场的。

    ``completed``：跑到的每个作用域都落了库或无事可做（还有积压的照样算，积压
    记在那个作用域的游标上）。``partial``：有的作用域落了库，有的失败、冲突或被
    拦下。``refused``：没有作用域失败，但至少一个被防删护栏拦下
    （`dream.removal_refused`）或改到了不许改的那一类，那一份整份没写。
    ``failed``：没有一个作用域写成。

    ``interrupted`` 是**没有收尾**：跑它的进程中途没了（发布换掉了它、它被杀了），
    下一次占锁时补记（`dream.claim`）。进程里出的错不是这个，`run_dream` 当场记成
    ``failed``。
    """

    running = "running"
    completed = "completed"
    partial = "partial"
    failed = "failed"
    refused = "refused"
    interrupted = "interrupted"


class MemoryDreamState(UuidPk, Timestamps, Base):
    """一个项目的整理账本：上次整理是什么时候、现在有没有人在整理、每个作用域
    读会话记录读到了哪。

    **一个项目一行**，唯一约束就是「一把锁」在数据库那一侧的样子。锁用
    ``claimed_at`` 做占位的比较并交换（`dream.claim`），每次占到锁换一个新的
    ``lease_token``：一个作用域落库之前在同一个事务里 `FOR UPDATE` 重读这一行、
    核对令牌还是自己的（`dream.lease_held`），锁过期后才回来的慢请求因此写不进去。

    ``last_dream_at`` 是**触发阈值的时间原点**：累计 token 只算它之后的。

    ``scope_cursors`` 按作用域（``team``、``private:<handle>``）各记一份
    （`dream.ScopeCursor`）：每段对话读到了第几条消息、还有没有积压、接连失败了
    几次。它和那个作用域的改动在同一个事务里推进。
    """

    __tablename__ = "memory_dream_states"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), unique=True, index=True
    )
    #: 上次整理结束的时刻；从没整理过就是 NULL。
    last_dream_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: 现在是谁占着这把锁。过期由 `dream.claim` 判（`CLAIM_TTL`），不是靠
    #: 有人来清——被打断的一次整理（进程没了、机器没了）不该把这个项目锁死。
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: 这一次占锁的令牌；锁放掉时清空。
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    #: 作用域键 → `dream.ScopeCursor.to_json()`。
    scope_cursors: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )


class MemoryDreamRun(UuidPk, Timestamps, Base):
    """一次整理的记录：每个作用域一次模型调用，跑完了才知道它动了什么。"""

    __tablename__ = "memory_dream_runs"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(
        String(16), default=MemoryDreamRunStatus.running.value
    )
    #: 这一轮起点时累计了多少 token（触发它的那个数）。记录它，是为了回答
    #: 「这次为什么跑起来了」，以及事后核对阈值。
    tokens_at_start: Mapped[int] = mapped_column(BigInteger, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: team 那一份自己写的交代，加 private 那几份的数，以及每个作用域的结局。
    summary: Mapped[str] = mapped_column(Text, default="")
    #: 这一轮动过的 team 记忆的名字（private 的只计数，名字也是那个人的内容）。
    files_changed: Mapped[list] = mapped_column(JSON, default=list)


class MemoryMigrationStatus(enum.StrEnum):
    """一次旧表搬迁跑到哪了。"""

    #: 报告出来了，等复核。**这个状态下一个字都没写。**
    draft = "draft"
    #: 复核过（`approved_by`），可以落笔。
    approved = "approved"
    applied = "applied"
    #: 落笔时撞上了冲突（有人在复核期间改了那棵树）。整次都没写。
    failed = "failed"


class MemoryMigrationPlan(UuidPk, Timestamps, Base):
    """一次旧记忆迁移的计划、报告和它的结局。

    计划要**存下来**，不能等到 apply 的时候再问一次模型：人复核的是**这一份**报告，
    再问一次得到的是另一份——两次之间模型可以给出不同的去处，而人点头的是第一条。
    所以 dry-run 把「模型的原始决定」和「它算出来的计划」一起存进来，apply 只重放，
    不再问模型。

    `sources` 存的是旧记忆**当时的原样**（只读的那张表，和复制过来的正文）：apply
    前拿它算一次指纹，和 `sources_digest` 对不上就说明这份报告描述的不是现在这张
    表了，重跑 dry-run。

    这张表也是「哪些旧条目已经搬过」的账本（`source_ids`）：第二次 dry-run 不能再
    把已经搬过的那几条再搬一遍，否则新树里会长出一份重名的东西。
    """

    __tablename__ = "memory_migration_plans"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(
        String(16), default=MemoryMigrationStatus.draft.value
    )
    #: 旧记忆那一份的指纹（`migration.sources_digest`）。
    sources_digest: Mapped[str] = mapped_column(String(32), default="")
    #: 报告正文（`migration.render_report` 的输出）。**人复核的就是它**。
    report: Mapped[str] = mapped_column(Text, default="")
    #: 旧记忆的原样：`[{source_id, origin, where, content}]`。
    sources: Mapped[list] = mapped_column(JSON, default=list)
    #: 已经搬过的那些 source_id（这份计划里的）。
    source_ids: Mapped[list] = mapped_column(JSON, default=list)
    #: 模型的原始决定，原样存着（重放计划要用）。
    decisions: Mapped[list] = mapped_column(JSON, default=list)
    #: 要写的文件：`[{scope, owner, path, content, version, sources, is_new}]`。
    files: Mapped[list] = mapped_column(JSON, default=list)
    #: 要写的索引：`[{scope, owner, content, version, added_lines}]`。
    indexes: Mapped[list] = mapped_column(JSON, default=list)
    #: 只建议、不自动改的那些。
    suggestions: Mapped[list] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    #: 复核人。**落笔前必须是它**，见 `settings.memory_migration_reviewer`。
    approved_by: Mapped[str] = mapped_column(String(64), default="")
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: 结局：写进去几个文件，或者为什么停下。
    summary: Mapped[str] = mapped_column(Text, default="")


class TurnMemoryGrant(Base):
    """一轮对话对记忆能做什么：开轮时由平台定，`cheese_memory` 每一次调用按它判。

    会话凭证一发三十天，只绑 (项目, 对话, 座位)，分不出是哪一轮、跑在哪台机器上；
    而 private 记忆能不能读、读谁的，恰恰取决于这一轮答的是谁、会话跑在谁的电脑
    上。所以授权按轮次落一行：``work_id`` 是这一轮（`agent_turns.id`），这一轮
    结束（`agent_turns.stopped_at`）之后它就不再生效；``launch_id`` 和 ``host_id``
    是这一轮实际跑在哪一次启动、哪台主机上，换了启动或主机的调用对不上。

    ``private_mode``：``none`` 不碰任何人的 private；``full`` 是私聊里那一位的
    全部私人记忆；``communication`` 是多人的地方，只有 ``allowed_owners`` 里那几位
    的 communication 记录。``allowed_owners`` 已经过电脑主人核验
    （`turn_speakers`）。插话进来的人在送达之后加进来，``grant_version`` 随之 +1。
    """

    __tablename__ = "turn_memory_grants"

    work_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "agent_turns.id",
            ondelete="CASCADE",
            name="fk_turn_memory_grants_work_id_agent_turns",
        ),
        primary_key=True,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "projects.id",
            ondelete="CASCADE",
            name="fk_turn_memory_grants_project_id_projects",
        ),
        index=True,
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    agent_handle: Mapped[str] = mapped_column(String(128))
    harness: Mapped[str] = mapped_column(String(32))
    launch_id: Mapped[str] = mapped_column(String(128))
    host_id: Mapped[str] = mapped_column(String(128))
    allow_team_write: Mapped[bool] = mapped_column(Boolean)
    private_mode: Mapped[str] = mapped_column(String(16))
    allowed_owners: Mapped[list] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    grant_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=_now
    )

    __table_args__ = (
        CheckConstraint(
            "private_mode IN ('none', 'full', 'communication')",
            name="ck_turn_memory_grants_private_mode",
        ),
    )
