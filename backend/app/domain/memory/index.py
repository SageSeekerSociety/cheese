"""L1 索引：一个作用域有哪些记忆，一行一条，由平台按行现拼。

全系统只有这一个索引生成器：房间开场、私聊、文档芝士、个人芝士读的都是它的
输出。以前每个作用域有一份手写的 `MEMORY.md`，好几条写入路各自维护它，于是
指着不存在的文件的行、漏掉的行都会留下来；现在没有那份文件，也就没有第二个
地方能和这些行对不上。

一行是 ``- `name` (type) — description``：不带 `.md`，免得模型去找一个文件读。

**超出注入预算时留最近改过的。** 每个作用域各自不超过 `INDEX_MAX_LINES` 行、
`INDEX_MAX_BYTES` 字节，换行和末尾那句截断提示都算在内。超了就按更新时间从新到
旧挑出装得下的那几条，再按类型和名字排给模型读，并说清还有多少条、怎么翻到它们。
没超就按类型和名字排：顺序稳定，提示词缓存不会因为一次无关的改动整段失效。
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Mapped

from app.domain.memory.files import (
    INDEX_MAX_BYTES,
    INDEX_MAX_LINES,
    MemoryFileScope,
    MemoryType,
)

#: 展示顺序：类型按这个顺序，同类按名字。
_TYPE_ORDER = {kind: n for n, kind in enumerate(MemoryType)}


# Members spelled `Mapped[...]` as the model declares them, so pyright matches
# `MemoryFileRecord` against this protocol (the shape `routes/memory.py` uses).
class IndexRow(Protocol):
    name: Mapped[str]
    memory_type: Mapped[MemoryType]
    description: Mapped[str]
    updated_at: Mapped[datetime]


def line_of(row: IndexRow) -> str:
    return f"- `{row.name}` ({row.memory_type.value}) — {row.description}"


def _shown(row: IndexRow) -> tuple[int, str]:
    return _TYPE_ORDER[row.memory_type], row.name


def truncation_note(total: int, kept: int, scope: MemoryFileScope) -> str:
    return (
        f"共 {total} 条记忆，因达到注入上限仅展示最近更新的 {kept} 条；其余 "
        f"{total - kept} 条可用 cheese_memory(action=list, scope={scope.value}, "
        "cursor=...) 分页查看"
    )


def render_index(rows: Sequence[IndexRow], scope: MemoryFileScope) -> str:
    """``rows`` 是一个作用域的全部记忆；返回注入用的那一段，空作用域是空串。"""
    lines = {id(row): line_of(row) for row in rows}
    total_bytes = sum(len(line.encode()) + 1 for line in lines.values())
    if len(rows) <= INDEX_MAX_LINES and total_bytes <= INDEX_MAX_BYTES:
        return "".join(f"{lines[id(row)]}\n" for row in sorted(rows, key=_shown))
    newest = sorted(rows, key=lambda row: row.name)
    newest.sort(key=lambda row: row.updated_at, reverse=True)
    kept: list[IndexRow] = []
    used = 0
    for row in newest:
        note = truncation_note(len(rows), len(kept) + 1, scope)
        cost = len(lines[id(row)].encode()) + 1
        if (
            len(kept) + 1 > INDEX_MAX_LINES - 1
            or used + cost + len(note.encode()) + 1 > INDEX_MAX_BYTES
        ):
            break
        kept.append(row)
        used += cost
    body = "".join(f"{lines[id(row)]}\n" for row in sorted(kept, key=_shown))
    return body + truncation_note(len(rows), len(kept), scope) + "\n"
