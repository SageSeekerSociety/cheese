"""决定 → 要写的记忆。

`_lay_out` 把一条条决定码成一条条**整条记忆**：同一条的几条决定合起来写一次
（新建的正文按顺序拼，合并的追加到原来那条正文后面）。它只算、不写——写下去以后
会怎样（版本冲突、事务）在 `migration_service.apply` 里。
"""

from app.core.sentences import listing, say
from app.domain.memory.files import Memory, MemoryType, breach

from .plan import (
    Decision,
    Destination,
    MigrationError,
    PlannedMemory,
    Suggestion,
)

_MERGE_SEPARATOR = "\n\n"

#: 已经在的记忆：位置（`plan.where_of`）→ 那一条和它的版本。
Existing = dict[str, tuple[Memory, int]]


def _lay_out(
    *,
    decisions: list[Decision],
    existing: Existing,
) -> tuple[list[PlannedMemory], list[Suggestion]]:
    """把一条条决定码成一条条记忆。

    **同一条的几条决定合起来写一次**：模型把两条旧记忆派到同一个新名字、或者派到
    同一条已经存在的记忆上，都是正常的（同一件事本来就有好几个说法）。落下去只有
    一次写入，所以这里先合：新建的正文按顺序拼，合并的正文追加到原来那条后面。
    写的是整条（不是补丁）——`MemoryFileStore.put` 要的就是整条。
    """
    new_memories: dict[str, list[Decision]] = {}
    merges: dict[str, list[Decision]] = {}
    suggestions: list[Suggestion] = []
    for decision in decisions:
        if decision.destination in (Destination.team, Destination.private):
            new_memories.setdefault(decision.target_where(), []).append(decision)
        elif decision.destination is Destination.merge:
            merges.setdefault(decision.target_where(), []).append(decision)
        elif decision.destination is Destination.suggest:
            suggestions.append(
                Suggestion(
                    source_id=decision.source_id,
                    target=decision.target,
                    text=decision.body,
                    reason=decision.reason,
                )
            )
    planned: dict[str, PlannedMemory] = {}
    for where, group in {**new_memories, **merges}.items():
        scope, owner, name = group[0].target_memory()
        is_new = where in new_memories
        if is_new:
            memory = _new(group)
            version = None
        else:
            # merge 的目标在 `_decisions` 里已经确认存在，这里一定读得到它。
            current, version = existing[where]
            memory = _appended(current, group)
        if reason := breach(memory, scope, new=is_new):
            raise MigrationError(
                say(
                    "migrationFileTooBig",
                    path=where,
                    sources=listing(decision.source_id for decision in group),
                    breach=reason,
                )
            )
        planned[where] = PlannedMemory(
            scope=scope,
            owner=owner,
            name=name,
            type=memory.type,
            description=memory.description,
            body=memory.body,
            version=version,
            sources=tuple(decision.source_id for decision in group),
            is_new=is_new,
        )
    return sorted(planned.values(), key=lambda item: item.where), suggestions


def _new(group: list[Decision]) -> Memory:
    """一条新记忆。几条决定并进同一个名字时，正文按顺序拼，名字、类型和一句话
    描述取第一条的。"""
    head = group[0]
    body = _MERGE_SEPARATOR.join(decision.body for decision in group if decision.body)
    return Memory(
        name=head.name,
        type=head.type or MemoryType.project,
        description=head.description,
        body=body,
    )


def _appended(current: Memory, group: list[Decision]) -> Memory:
    """并进一条已经存在的记忆：正文接在后面，名字、类型、一句话描述一个字不动。

    不动它们是有意的——那是这条记忆的身份，而这次并进去的是一段补充。改它们等于
    让这一条记忆换了身份，而报告上写的是「并进」，不是「改写」。
    """
    body = _MERGE_SEPARATOR.join(decision.body for decision in group if decision.body)
    text = current.body.rstrip()
    return Memory(
        name=current.name,
        type=current.type,
        description=current.description,
        body=f"{text}{_MERGE_SEPARATOR}{body}" if text else body,
    )
