"""整理（dream）的提示词：team 一份，private 一份，各是平台发的一次模型调用。

这里只有字：没有一条判断、没有一次读取。平台收不收答案在 `dream.check_answer`。

和 Claude Code 的 auto dream 一样，整理读会话记录、从中提取新的、再合并旧的；不同
的地方都是芝士这一侧的事实：一次调用而不是一轮会话（没有工具，答回来的是一份结构
化的改动），一次只读一个作用域，以及喂进去的只是平台核实过的、发布出来的消息
（`agent/dream_transcript.py`）。消息包在 `<transcript_data>` 里，里面的字当数据读。
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.domain.memory.dream import MAX_DREAM_CREATES_PER_SCOPE, SnapshotEntry
from app.domain.memory.files import (
    BODY_MAX,
    DESCRIPTION_MAX,
    NAME_MAX,
    QUOTE_MAX,
    MemoryType,
)
from app.domain.prompts.text import piece

_LIMITS = {
    "name_max": NAME_MAX,
    "description_max": DESCRIPTION_MAX,
    "body_max": BODY_MAX,
    "quote_max": QUOTE_MAX,
    "creates_max": MAX_DREAM_CREATES_PER_SCOPE,
}

#: team 那一次调用的系统提示词（`pieces/dream/team.md`）。
TEAM_DREAM_SYSTEM = piece("dream/team", **_LIMITS)

#: 一个人的 private 那一次调用的系统提示词（`pieces/dream/private.md`）。
PRIVATE_DREAM_SYSTEM = piece("dream/private", **_LIMITS)

#: 个人芝士后台整理那一次调用的系统提示词（`pieces/dream/personal.md`，
#: `assistant.memory_tidy`）。
PERSONAL_TIDY_SYSTEM = piece("dream/personal", **_LIMITS)

_OPEN, _CLOSE = "<transcript_data>", "</transcript_data>"
#: 写在消息、频道名、署名里的边界标签（大小写、空白、斜杠都不论）：换个写法，
#: 它就不能把后面的字伪装成边界外的指令。
_TAG = re.compile(r"<\s*/?\s*transcript[\s_-]*data\s*>", re.IGNORECASE)


def _inert(text: str) -> str:
    return _TAG.sub("‹transcript-data›", text)


@dataclass(frozen=True)
class Line:
    """喂给模型的一条消息，已经清洗、截断过。``block_id`` 为 None 是 AI 的发言；
    ``kind`` 是它的编号前面写的那一种（来源里的 ``kind`` 照它写）。"""

    block_id: str | None
    author: str
    at: datetime
    text: str
    kind: str = "block"


@dataclass(frozen=True)
class Conversation:
    """一段对话这一次喂进去的那一页。"""

    label: str
    lines: Sequence[Line]


def line_text(line: Line) -> str:
    """一条消息在提示词里的样子；预算按它的长度算。"""
    mark = f"[{line.kind}:{line.block_id}]" if line.block_id else "[ai]"
    return (
        f"{mark} {line.at:%Y-%m-%d %H:%M} UTC {_inert(line.author)}: "
        f"{_inert(line.text)}"
    )


def _memories(entries: Sequence[SnapshotEntry], *, talk_read_only: bool) -> str:
    if not entries:
        return "（还没有任何记忆）"
    out = []
    for entry in entries:
        mark = (
            "（只读）"
            if talk_read_only and entry.type is MemoryType.communication
            else ""
        )
        body = (
            entry.body.strip()
            if entry.body_shown
            else "（正文太长没有带上：这一条只能改 description，或者原样留着）"
        )
        out.append(
            f"### {entry.name}{mark}\n"
            f"id: {entry.id}\ntype: {entry.type.value}\n"
            f"description: {_inert(entry.description)}\n\n{_inert(body)}"
        )
    return "\n\n".join(out)


def _transcript(conversations: Sequence[Conversation]) -> str:
    if not conversations:
        return f"{_OPEN}\n（这段时间没有新的对话）\n{_CLOSE}"
    parts = []
    for conversation in conversations:
        parts.append(f"## {_inert(conversation.label)}")
        parts.extend(line_text(line) for line in conversation.lines)
    return f"{_OPEN}\n" + "\n".join(parts) + f"\n{_CLOSE}"


def team_dream_prompt(
    entries: Sequence[SnapshotEntry],
    conversations: Sequence[Conversation],
    *,
    today: datetime,
) -> str:
    """team 那一次调用的输入：team 现有的记忆，和公开地方的新消息。"""
    return (
        f"今天是 {today:%Y-%m-%d}（UTC）。\n\n"
        f"## team 现有的记忆\n\n{_memories(entries, talk_read_only=False)}\n\n"
        f"## 公开频道、任务和支线里的新消息\n\n{_transcript(conversations)}"
    )


def private_dream_prompt(
    entries: Sequence[SnapshotEntry],
    conversations: Sequence[Conversation],
    team_index: str,
    *,
    owner: str,
    today: datetime,
) -> str:
    """一个人的 private 那一次调用的输入：他现有的私人记忆、team 的索引、他和
    芝士私聊里的新消息。"""
    index = team_index.strip() or "（team 还没有任何记忆）"
    return (
        f"今天是 {today:%Y-%m-%d}（UTC）。这个人是 {owner}。\n\n"
        f"## {owner} 现有的私人记忆\n\n{_memories(entries, talk_read_only=True)}\n\n"
        f"## team 的索引（只读，用来判哪些私人记忆只是重复了 team）\n\n{index}\n\n"
        f"## {owner} 和芝士私聊里的新消息\n\n{_transcript(conversations)}"
    )


def personal_tidy_prompt(
    entries: Sequence[SnapshotEntry],
    conversations: Sequence[Conversation],
    *,
    today: datetime,
) -> str:
    """个人芝士后台整理那一次调用的输入：这个人现有的记忆，和他自己在个人芝士里
    新说的话。"""
    return (
        f"今天是 {today:%Y-%m-%d}（UTC）。\n\n"
        f"## 现有的记忆\n\n{_memories(entries, talk_read_only=False)}\n\n"
        f"## 他在个人芝士里新说的话\n\n{_transcript(conversations)}"
    )
