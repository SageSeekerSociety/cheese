"""一条记忆的形状：什么写得进哪个作用域，拒绝什么，拒绝时说得出哪里不对。

`files.py` 是纯的，所以「什么算一条合法的记忆」可以直接问，不用起会话、不用起库。
写记忆的是 agent 自己，它写坏一条的时候，这里就是那道闸——拒绝的理由要说得出是
哪一条不对，否则它改不对。
"""

import pytest

from app.domain.memory.files import (
    BODY_MAX,
    DESCRIPTION_MAX,
    NAME_MAX,
    TALK_BODY_MAX,
    Memory,
    MemoryFileError,
    MemoryFileScope,
    MemoryType,
    breach,
    parse_snapshot,
)

_GOOD = Memory(
    name="integration-tests-hit-a-real-db",
    type=MemoryType.project,
    description="集成用例打真的 Postgres，不要拿 sqlite 替",
    body="postgres 有 sqlite 没有的类型，替掉之后用例会绿而线上会红。",
)


def _with(**fields) -> Memory:
    return Memory(**{**_GOOD.__dict__, **fields})


def test_a_memory_reads_back_from_its_snapshot_into_its_four_parts():
    """改动记录存的是快照，撤销靠把它读回来：读回来的必须是同一条。"""
    assert parse_snapshot(_GOOD.snapshot(), name=_GOOD.name) == _GOOD


def test_the_name_on_the_record_wins_over_the_one_in_the_snapshot():
    text = _GOOD.snapshot().replace(_GOOD.name, "another-name")
    assert parse_snapshot(text, name=_GOOD.name).name == _GOOD.name


@pytest.mark.parametrize(
    "text",
    [
        "没有 frontmatter 的正文",
        "---\nname: a\ntype: project\n---\n正文\n",
        "---\nname: a\ndescription: d\n---\n正文\n",
        "---\nname: a\ndescription: d\ntype: 随便\n---\n正文\n",
        "---\nname: a\ndescription: d\ntype: user\n---\n\n",
    ],
    ids=["no-frontmatter", "no-description", "no-type", "unknown-type", "no-body"],
)
def test_a_snapshot_that_is_not_a_memory_is_refused(text):
    with pytest.raises(MemoryFileError):
        parse_snapshot(text, name="a")


def test_a_good_memory_is_taken():
    assert breach(_GOOD, MemoryFileScope.team, new=True) is None


@pytest.mark.parametrize(
    "name", ["NotKebab", "two--dashes", "-leading", "a_b", "a.md/b", ""]
)
def test_a_name_that_is_not_kebab_case_is_refused(name):
    assert "kebab" in (breach(_with(name=name), MemoryFileScope.team, new=True) or "")


def test_a_long_name_cannot_be_created_but_one_already_there_can_still_change():
    """切换前写下的长名字照样能改、能删，不然那几条看得见却动不了。"""
    long = _with(name="-".join(["word"] * 20))
    assert len(long.name) > NAME_MAX
    assert breach(long, MemoryFileScope.team, new=True)
    assert breach(long, MemoryFileScope.team, new=False) is None


@pytest.mark.parametrize(
    "description", ["", "  ", "两行\n描述", "长" * (DESCRIPTION_MAX + 1)]
)
def test_a_description_that_is_not_one_short_line_is_refused(description):
    assert breach(_with(description=description), MemoryFileScope.team, new=True)


def test_a_body_at_the_limit_is_taken_and_one_over_it_is_not():
    assert breach(_with(body="字" * BODY_MAX), MemoryFileScope.team, new=True) is None
    reason = breach(_with(body="字" * (BODY_MAX + 1)), MemoryFileScope.team, new=True)
    assert reason and str(BODY_MAX) in reason


def test_an_empty_body_is_refused():
    assert breach(_with(body="  \n"), MemoryFileScope.team, new=True)


@pytest.mark.parametrize("kind", [MemoryType.user, MemoryType.communication])
def test_the_shared_memory_does_not_take_what_is_about_one_person(kind):
    assert breach(_with(type=kind), MemoryFileScope.team, new=True)


def test_how_to_talk_to_someone_lives_only_in_their_private_memory():
    talk = _with(type=MemoryType.communication, body="回复简短，先说结论")
    assert breach(talk, MemoryFileScope.private, new=True) is None
    assert breach(talk, MemoryFileScope.personal, new=True)


def test_a_note_on_how_to_talk_is_held_to_its_shorter_limit():
    """communication 是会进多人地方的那一类：比这长的多半夹带了别的要求。"""
    talk = _with(type=MemoryType.communication, body="字" * (TALK_BODY_MAX + 1))
    assert breach(talk, MemoryFileScope.private, new=True)
    assert (
        breach(
            _with(body="字" * (TALK_BODY_MAX + 1)), MemoryFileScope.private, new=True
        )
        is None
    )
