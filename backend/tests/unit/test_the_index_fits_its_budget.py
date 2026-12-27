"""索引超了会怎样：写入照旧成功，注入时只留装得下的那几条，并且明说截断了。

预算是注入的预算，不是写入的闸。拒绝写入会把「这条记忆没记下来」和「索引太长」
混成一件事——所以这里量的是截断本身，以及那句说明在不在：一段短的索引读起来就是
「记忆就这么多」，读到它的人会以为没有的那几条真的没有。
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.domain.memory.files import (
    INDEX_MAX_BYTES,
    INDEX_MAX_LINES,
    MemoryFileScope,
    MemoryType,
)
from app.domain.memory.index import render_index

_T0 = datetime(2026, 12, 1, tzinfo=UTC)


@dataclass
class _Row:
    name: str
    memory_type: MemoryType
    description: str
    updated_at: datetime


def _rows(count: int, *, width: int = 20) -> list[_Row]:
    """``count`` 条记忆，编号越大改得越近。"""
    return [
        _Row(
            name=f"note-{i:04d}",
            memory_type=MemoryType.project,
            description="x" * width,
            updated_at=_T0 + timedelta(minutes=i),
        )
        for i in range(count)
    ]


def _names(index: str) -> set[str]:
    return {row.name for row in _rows(2000) if f"`{row.name}`" in index}


def test_an_index_inside_the_budget_lists_every_memory_once():
    rows = _rows(3)
    index = render_index(rows, MemoryFileScope.team)
    assert _names(index) == {row.name for row in rows}
    assert len(index.splitlines()) == 3


def test_an_empty_scope_has_no_index():
    assert render_index([], MemoryFileScope.team) == ""


def test_the_same_memories_give_the_same_index_whatever_order_they_come_in():
    """顺序稳定，提示词缓存才不会因为一次无关的读法整段失效。"""
    rows = _rows(5)
    assert render_index(rows, MemoryFileScope.team) == render_index(
        list(reversed(rows)), MemoryFileScope.team
    )


def test_an_index_over_the_line_budget_keeps_the_most_recently_changed():
    rows = _rows(INDEX_MAX_LINES + 5)
    index = render_index(rows, MemoryFileScope.team)

    assert len(index.splitlines()) <= INDEX_MAX_LINES
    kept = _names(index)
    assert kept
    newest_dropped = max(
        (row for row in rows if row.name not in kept), key=lambda r: r.updated_at
    )
    assert all(
        row.updated_at > newest_dropped.updated_at for row in rows if row.name in kept
    )


def test_an_index_over_the_byte_budget_is_cut_even_when_short_on_lines():
    rows = _rows(40, width=2000)
    index = render_index(rows, MemoryFileScope.team)

    assert len(index.encode()) <= INDEX_MAX_BYTES
    assert 0 < len(_names(index)) < len(rows)


def test_a_cut_index_says_how_many_there_are_and_how_to_page_to_the_rest():
    rows = _rows(INDEX_MAX_LINES + 5)
    index = render_index(rows, MemoryFileScope.private)

    assert str(len(rows)) in index
    assert "cheese_memory" in index
    assert "scope=private" in index
