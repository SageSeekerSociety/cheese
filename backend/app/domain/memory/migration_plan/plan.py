"""一份计划的形状：一条旧记忆的去处、要写的记忆，和只建议的那些。

全是数据，没有一步校验、没有一次渲染：`Destination` 说去处有哪五种（没有第六种
「先放着」），`Decision` 是一条旧记忆被模型派去了哪儿，`PlannedMemory` 是这一版要
写下去的整条记忆，`Suggestion` 是只建议、一个字都不自动改的那些。`MigrationPlan`
把它们收在一起，并回答报告要用的那几个数。

把模型的回答读成这些形状、逐条校验，在 `decode.py`；把决定码成一条条记忆在
`layout.py`；报告在 `report.py`。这一份只放它们共用的形状和常量。
"""

from dataclasses import dataclass, field
from enum import StrEnum

from app.domain.memory.files import MemoryFileScope, MemoryType
from app.domain.memory.migration_sources import OldEntry

#: 迁移后 team 的 L1 索引目标行数（一条记忆一行）。**是目标，不是闸**：超了照样出
#: 报告，但报告上要红着写出来——这次迁移的意义之一就是把索引压回去，压不回去得让
#: 人看见。注入预算本身是 200 行（`files.INDEX_MAX_LINES`），那是「读不读得到」的线。
TEAM_INDEX_GOAL_LINES = 120

#: 一条理由最多多少字。
REASON_MAX = 200

#: 一次迁移里，报告本身要留在哪。给人看的落点是项目总览房间，这份报告是附件。
REPORT_TITLE = "旧记忆迁移报告"


class Destination(StrEnum):
    """一条旧记忆的五种去处。**每一条都要有一个**，没有第六种「先放着」。

    ``merge`` 和 ``team`` / ``private`` 分开，是因为它们写的动作不一样：前者是
    往一条已经存在的记忆上补，后者是新开一条。报告要让人看出「这一版新开了 40
    条」和「这一版把 40 条并进了 12 条已有的」是两件事。
    """

    team = "team"
    private = "private"
    merge = "merge"
    #: 只建议写进 `CLAUDE.md` / `SKILL.md`，**一个字都不自动改**：那不是记忆的地
    #: 方，改它要另一次人的决定。
    suggest = "suggest"
    discard = "discard"


#: 每个去处允许的 `type`。`user` 永远 private（「这个人是谁」不是项目共识），
#: team 里也不该出现它——那正是「private 不许升级进 team」在类型上的样子。`merge`
#: 不在这张表里：并进去的那一段跟着目标那条记忆自己的 type，不从这一条上取。
_ALLOWED_TYPES: dict[Destination, tuple[MemoryType, ...]] = {
    Destination.team: (
        MemoryType.project,
        MemoryType.reference,
        MemoryType.feedback,
    ),
    Destination.private: (MemoryType.user, MemoryType.feedback),
}


class MigrationError(ValueError):
    """这份计划搬不动：模型给的东西不合法，或者缺了谁的去处。

    理由里带上**是哪一条**、**哪里不对**：一次迁移要人复核，读报告的人（和改
    prompt 的人）要能从这句话里知道下一步动什么，而不是只知道「失败了」。
    """


@dataclass(frozen=True)
class Decision:
    """一条旧记忆的去处。"""

    source_id: str
    destination: Destination
    reason: str
    #: 新记忆的名字（kebab-case），或 `merge` 的目标那条的名字。空的时候是它连
    #: 名字都没给——`_slug` 会拒。
    name: str = ""
    #: `private` / `merge` 的主人。
    owner: str = ""
    #: `merge` 的目标作用域：空串 = team。
    scope: MemoryFileScope | None = None
    type: MemoryType | None = None
    description: str = ""
    body: str = ""
    #: `suggest` 的落点：`CLAUDE.md` / `SKILL.md` / 别的文件名。
    target: str = ""

    def target_memory(self) -> tuple[MemoryFileScope, str, str]:
        """这条决定要写进哪一条：`(作用域, 主人, 名字)`；team 的主人是空串。"""
        owner = self.owner if self.scope is MemoryFileScope.private else ""
        return (self.scope or MemoryFileScope.team), owner, self.name

    def target_scope(self) -> str:
        """这条决定动的是哪一份：`team` 或 `private/<handle>`。"""
        scope, owner, _ = self.target_memory()
        return where_of(scope, owner)

    def target_where(self) -> str:
        """这条决定动的是哪一条（带作用域，人读的）。`suggest` 没有目标记忆——它
        说的是一份文档，所以这里给空串。"""
        if self.destination is Destination.suggest:
            return ""
        return where_of(*self.target_memory())


def where_of(scope: MemoryFileScope, owner: str, name: str = "") -> str:
    """报告和模型读的那个位置：`team/<name>`、`private/<handle>/<name>`；不给名字
    就是那一份本身。"""
    head = "team" if scope is MemoryFileScope.team else f"private/{owner}"
    return f"{head}/{name}" if name else head


@dataclass(frozen=True)
class PlannedMemory:
    """要写下去的一条记忆：整条新内容，和读到的那一版。"""

    scope: MemoryFileScope
    owner: str
    name: str
    type: MemoryType
    description: str
    body: str
    #: dry-run 时读到的那一版；新建是 None。apply 带上它，对不上就是有人在这期间
    #: 改过——那一条冲突会让整次搬迁停下来（见 `migration_service.apply`）。
    version: int | None
    #: 这一条装着哪几条旧记忆。
    sources: tuple[str, ...] = ()
    #: 新建（True）还是并进已有的（False）。
    is_new: bool = True

    @property
    def where(self) -> str:
        """报告里用的完整位置（`team/x`）。"""
        return where_of(self.scope, self.owner, self.name)


@dataclass(frozen=True)
class Suggestion:
    """一条只建议、不自动改的东西。"""

    source_id: str
    target: str
    text: str
    reason: str


@dataclass(frozen=True)
class MigrationPlan:
    """一次搬迁的全部内容：报告、要写的记忆、和它算出来的账。"""

    project_id: str
    sources: tuple[OldEntry, ...]
    decisions: tuple[Decision, ...]
    memories: tuple[PlannedMemory, ...]
    suggestions: tuple[Suggestion, ...]
    #: 搬之前 team 已经有几条（索引一条一行）。
    team_before: int = 0
    #: 旧表那几条的指纹。apply 前对一次：`dry-run` 之后旧表又被人写过，说明这份
    #: 报告描述的已经不是现在的旧表了，得重跑。
    sources_digest: str = ""
    #: 每条旧记忆的原样（模型的输入）。重建计划要用它，报告不用。
    raw_decisions: tuple[dict, ...] = field(default=())

    def team_index_lines(self) -> int:
        """迁移后 team 索引有多少行：已有的那几条，加这一次新建进 team 的。"""
        return self.team_before + sum(
            1
            for planned in self.memories
            if planned.is_new and planned.scope is MemoryFileScope.team
        )

    def over_goal(self) -> bool:
        return self.team_index_lines() > TEAM_INDEX_GOAL_LINES

    def counts(self) -> dict[str, int]:
        """每个去处各几条。报告开头那一行。"""
        tally = {destination.value: 0 for destination in Destination}
        for decision in self.decisions:
            tally[decision.destination.value] += 1
        return tally

    def report(self) -> str:
        # 报告的排版在 `report.py`，而它读的是这一份的形状，两边直接互相 import
        # 会成环。取的是包的入口——子模块引自己的包，边界契约不算环。
        # deferred-import: plan <-> report 会成环
        from app.domain.memory.migration_plan import render_report

        return render_report(self)
