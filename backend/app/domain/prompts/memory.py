"""What a session is told about its memory: the rules (`pieces/memory/`), the
team index it opens with, and one person's private index or notes.

The rules are Claude Code 2.1.283's memory section, translated, with the
platform's changes: memory is read and written through the platform tool
`cheese_memory`, not files; the scopes are `team` and one person's `private`
and follow the project, not a repository; what the platform already records as
structured data (progress, members, tasks, the living document) is not written
into memory; a private chat carries its person's whole private index
(`private_index_note`), and a multi-person place only the `communication` notes of
the people a turn answers (`talk_notes`).

Both of those go to the session as a block of their own (`PrivateText`), never
in the opening or the turn's input: the input is kept in the session record
every reader of the room reads, and a block of its own is stamped with its
person and shown to nobody else (`session_record.privacy`).
"""

from collections.abc import Sequence

from app.domain.prompts.text import piece

#: 一段对话拿到过谁的 communication 记录，记在它被告诉过的东西里
#: （`AgentSession.told`）的键：``talk/<handle>`` → 那一份的摘要。压缩、换对话时
#: 平台把整份清掉（`agent_session.services`），下一次答他时再给。
TALK_TOLD = "talk/"

#: 私聊里那个人的 private 索引给过哪一版，同样记在 `AgentSession.told` 里：
#: ``private_index/<handle>`` → 那一份的摘要。和 `TALK_TOLD` 一样，压缩、换对话时
#: 清掉，下一轮再给。
PRIVATE_INDEX_TOLD = "private_index/"

#: 记在 `AgentSession.told` 里、只属于某一个人的那几种键：对话接着走时它们跟着
#: 留下（`turn.store.session_inputs.remember_opening`）。
PERSON_TOLD = (TALK_TOLD, PRIVATE_INDEX_TOLD)


def memory_block(team: str, notes: Sequence[str] = ()) -> str:
    """开场注入的那一段：项目共享（team）的索引，加上要一并说的话（比如这里
    team 只读）。

    索引是平台按记忆现拼的（`memory.index.render_index`），超出注入预算时它自己
    带着一句「共 N 条，只展示了 K 条」：截断发生在**读**的时候，读到一段短的索引
    却不知道它短了的人，会以为没有的那几条真的没有。
    """
    parts = [
        "## 项目共享记忆（team）的索引\n"
        "正文用 `cheese_memory(action=read, scope=team, name=...)` 读。\n\n"
        + (team.strip() or "（还没有）")
    ]
    for note in notes:
        parts.append(f"> {note}")
    return "\n\n".join(parts)


def private_index_note(owner: str, index: str, *, replaces: bool) -> str:
    """私聊里，那个人的 private 记忆的索引，随这一轮的输入单独一块给会话：这段
    对话第一次拿到它时，和它改过之后。``index`` 是空串时说的是「已经清空了」——
    之前给过的那一份里的条目都不在了，别再照着它。"""
    if not index.strip():
        return piece("memory/private_index_cleared", handle=owner)
    return piece(
        "memory/private_index",
        handle=owner,
        replaces="这一份替换之前给过的那一份。" if replaces else "",
        index=index.strip(),
    )


def talk_notes(person: dict, *, replaces: bool) -> str:
    """多人的地方里，一位成员的 communication 记录本身，随这一轮的输入给会话：
    这段对话第一次答他时，和记录改过之后（`turn.intake.preparation.streaming`）。

    输入原样记进会话记录，房间里的人都读得到，所以这一段不和这一轮别的话写在
    一起：它单独成一块交给 runner，runner 给记着这一块的记录盖上他的名
    （`cheese.private_text`），别人读到的是 `session_record.privacy.HIDDEN`。
    ``person`` 是 ``{"handle", "name", "notes": {名字: 一句话描述加正文}}``；
    ``replaces``：之前给过他改动前的那一份。"""
    notes = "\n".join(
        f"- `{name}`：{body}" for name, body in sorted(person["notes"].items())
    )
    return piece(
        "memory/talk_notes",
        name=person["name"],
        handle=person["handle"],
        replaces="这一份替换之前给过的那一份。" if replaces else "",
        notes=notes,
    )
