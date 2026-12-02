"""「读了一次记忆正文」这条判据。

正文由 `cheese_memory(action="read")` 读；切换之前，是 `Read` 打到会话目录里
`.cheese/memory/` 下、不是 `MEMORY.md` 的那个文件。这条数要回答的是「正文有没有
人读」，所以判宽了会把每轮注入的索引也算进去——那个数会永远不是 0。

判据有两份实现：`reads.is_body_read`（纯函数）和 `reads.body_reads` 里的 SQL
谓词。这里钉纯函数那一份；两份是否一致由
`tests/integration/test_the_body_reads_are_counted.py` 里同一批输入喂两边来钉。
"""

import pytest

from app.domain.memory.reads import is_body_read

_HOME = "/home/cheese"


def _read(path: object) -> dict:
    return {"file_path": path}


def test_reading_a_memory_through_the_tool_counts():
    assert is_body_read("cheese_memory", {"action": "read", "name": "release-steps"})


@pytest.mark.parametrize("action", ["list", "create", "update", "delete", None])
def test_other_memory_actions_are_not_reads(action):
    """写进去、列一列都不算读：这条数回答的是「有没有人翻开正文」。"""
    assert not is_body_read("cheese_memory", {"action": action, "name": "x"})


def test_a_read_of_a_body_file_from_before_the_cutover_counts():
    assert is_body_read("Read", _read(f"{_HOME}/.cheese/memory/team/release-steps.md"))
    assert is_body_read("Read", _read(f"{_HOME}/.cheese/memory/private/alice/vim.md"))


@pytest.mark.parametrize("tool", ["Bash", "Write", "Edit", "Grep", "read", ""])
def test_only_the_read_tool_counts(tool):
    path = f"{_HOME}/.cheese/memory/team/release-steps.md"
    assert not is_body_read(tool, _read(path))


def test_reading_something_else_does_not_count():
    assert not is_body_read("Read", _read(f"{_HOME}/work/wt-dream/CLAUDE.md"))
    assert not is_body_read("Read", _read("/etc/hosts"))


def test_the_index_is_not_a_body_file():
    """索引每轮注入，读它不算翻正文。少了这一条，这个数永远不会是 0。"""
    assert not is_body_read("Read", _read(f"{_HOME}/.cheese/memory/team/MEMORY.md"))
    assert not is_body_read(
        "Read", _read(f"{_HOME}/.cheese/memory/private/alice/MEMORY.md")
    )


def test_a_name_that_merely_ends_like_the_index_still_counts():
    """排除的是那个**文件**，不是「名字里有 MEMORY.md 的文件」。"""
    assert is_body_read("Read", _read(f"{_HOME}/.cheese/memory/team/MEMORY.md.bak"))
    assert is_body_read(
        "Read", _read(f"{_HOME}/.cheese/memory/team/MEMORY.mdnotes.md")
    )


def test_a_directory_that_merely_starts_like_the_memory_dir_does_not_count():
    """判据是那一段路径，不是前缀：`memory-notes` 不是记忆目录。"""
    assert not is_body_read("Read", _read(f"{_HOME}/.cheese/memory-notes/team/x.md"))
    assert not is_body_read("Read", _read(f"{_HOME}/.cheese/memory"))


def test_the_agent_directory_is_part_of_the_path_too():
    """会话机上的家目录不一样，所以判据是「含有那一段」而不是「以它开头」。"""
    assert is_body_read("Read", _read("/root/.cheese/memory/team/a.md"))
    assert is_body_read("Read", _read("/srv/x/.cheese/memory/private/bob/b.md"))


def test_a_windows_style_separator_still_finds_the_directory():
    assert is_body_read("Read", _read(r"C:\Users\cheese\.cheese\memory\team\a.md"))
    assert not is_body_read(
        "Read", _read(r"C:\Users\cheese\.cheese\memory\team\MEMORY.md")
    )


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (None, _read(f"{_HOME}/.cheese/memory/team/a.md")),
        ("Read", {}),
        ("Read", _read(42)),
        ("Read", None),
        (None, None),
    ],
)
def test_a_record_without_those_fields_does_not_count(tool, args):
    """老的事件块（`meta` 是别的形状）不该让这个数当场炸掉。"""
    assert not is_body_read(tool, args)
