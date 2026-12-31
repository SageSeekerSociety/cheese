"""agent 用 `cheese_memory` 改下一条记忆，房间里那一行说的是什么。

一行说改了哪一条、是谁的那一份：项目共享的那一条记进写它的那段对话，私人的那
一条只记进本人的私聊（落在哪间房在集成测试里），所以私人的那一行要说成「你的」，
而不是让人以为整个项目都看得到。改了什么收进可展开的 diff，太长就截断并说清还有
多少行，一条事件不该变成没人展开的附件。
"""

from app.domain.agent.platform_notices import MEMORY_DIFF_LINES, memory_changed_notice
from app.domain.block.models import AGENT_NOTICE_META_KEY

_DIFF = "--- answer-first\n+++ answer-first\n-旧\n+新\n"


def _said(*, private: bool, op: str = "updated", diff: str = _DIFF):
    return memory_changed_notice(op=op, private=private, name="answer-first", diff=diff)


def test_the_line_names_the_memory_that_changed():
    for op in ("created", "updated", "deleted"):
        content, _ = _said(private=False, op=op)
        assert "answer-first" in content


def test_creating_changing_and_deleting_are_said_apart():
    said = {_said(private=False, op=op)[0] for op in ("created", "updated", "deleted")}
    assert len(said) == 3


def test_a_private_change_is_said_as_the_readers_own_not_the_projects():
    team, _ = _said(private=False)
    private, _ = _said(private=True)
    assert team != private
    assert "私人" in private
    assert "私人" not in team


def test_the_diff_goes_with_the_line():
    _, meta = _said(private=False)
    assert "+新" in str(meta)


def test_a_huge_diff_is_clamped_and_says_how_much_is_left_out():
    diff = "".join(f"+第{i}行\n" for i in range(MEMORY_DIFF_LINES + 300))
    _, meta = _said(private=False, diff=diff)
    shown = str(meta)
    assert f"+第{MEMORY_DIFF_LINES - 1}行" in shown
    assert f"+第{MEMORY_DIFF_LINES}行" not in shown
    assert "300" in shown


def test_a_change_carries_nothing_for_the_agent():
    """写它的 agent 已经从工具调用的回答里知道改成了：一条 agent_notice 会跟着
    下一轮的 prompt 进去，白说的那句是每一轮都要付的。"""
    _, meta = _said(private=False)
    assert AGENT_NOTICE_META_KEY not in meta
