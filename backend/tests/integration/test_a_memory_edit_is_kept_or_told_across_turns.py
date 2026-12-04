"""改一条记忆：要么进了平台，要么写它的 agent 当场听说了为什么没进。

agent 用 `cheese_memory` 改记忆，每一次改都带回它读到的那一版。别的房间同时也在
记是常态：各记各的一条，都进平台。平台不收它那一次有两种正当理由——别人在它读过
之后改了同一条（版本对不上），或者它写的那一条超了上限——两种都一个字不写，并且
在这一次调用的回答里说清：版本冲突把现在那一版交回去，当轮就能重读、合并、再写；
超限说出哪一条上限。**没人告诉它**才是丢数据：它以为写成功了，下一轮照样写，
照样被盖（FB-79）。
"""

import pytest

from app.domain.memory.files import BODY_MAX, MemoryFileScope
from app.domain.memory.files_store import (
    MemoryFileConflict,
    MemoryFileLimit,
    MemoryFileStore,
)
from tests.support.memory_tool import call, in_a_channel, project_with_room

pytestmark = pytest.mark.anyio

_FIRST = {
    "type": "feedback",
    "description": "回答先说结论，理由跟在后面",
    "body": "他读消息只看第一句。",
}


async def _team(factory, project_id) -> dict[str, tuple[str, str, int]]:
    async with factory() as session:
        rows = await MemoryFileStore(session).list(project_id, MemoryFileScope.team)
    return {row.name: (row.description, row.body, row.version) for row in rows}


async def _with_one_memory(factory):
    project_id, room = await project_with_room(factory)
    turn = in_a_channel(project_id, room)
    await call(
        factory, turn, action="create", scope="team", name="answer-first", **_FIRST
    )
    return project_id, room, turn


async def test_an_edit_with_the_version_it_read_reaches_the_platform(
    business_db_factory,
):
    factory = business_db_factory
    project_id, _, turn = await _with_one_memory(factory)
    read = await call(factory, turn, action="read", scope="team", name="answer-first")

    answer = await call(
        factory,
        turn,
        action="update",
        scope="team",
        name="answer-first",
        description="先说结论",
        expected_version=read.data["version"],
    )

    assert answer.data["changed"] is True
    assert (await _team(factory, project_id))["answer-first"] == (
        "先说结论",
        _FIRST["body"],
        read.data["version"] + 1,
    )
    again = await call(factory, turn, action="read", scope="team", name="answer-first")
    assert again.data["description"] == "先说结论"


async def test_two_turns_each_recording_a_memory_both_keep_theirs(
    business_db_factory,
):
    factory = business_db_factory
    project_id, room = await project_with_room(factory)
    other = in_a_channel(project_id, room)
    here = in_a_channel(project_id, room)

    await call(
        factory,
        here,
        action="create",
        scope="team",
        name="tests-hit-a-real-db",
        type="project",
        description="集成测试不 mock 数据库",
        body="用真的 Postgres。",
    )
    await call(
        factory,
        other,
        action="create",
        scope="team",
        name="from-another-room",
        type="project",
        description="另一间房同时记的一条",
        body="另一件事。",
    )

    assert set(await _team(factory, project_id)) == {
        "tests-hit-a-real-db",
        "from-another-room",
    }


async def test_an_edit_someone_else_got_in_first_is_refused_with_what_is_there_now(
    business_db_factory,
):
    """它读到第 1 版，另一间房先改成了第 2 版：它这一次一个字不写，回答里带着
    第 2 版，它当轮就能在那一版上再改。"""
    factory = business_db_factory
    project_id, room, turn = await _with_one_memory(factory)
    elsewhere = in_a_channel(project_id, room)
    await call(
        factory,
        elsewhere,
        action="update",
        scope="team",
        name="answer-first",
        description="结论放在第一句",
        expected_version=1,
    )

    with pytest.raises(MemoryFileConflict) as refused:
        await call(
            factory,
            turn,
            action="update",
            scope="team",
            name="answer-first",
            description="先说结论",
            expected_version=1,
        )

    entry = refused.value.data["entry"]
    assert (entry["version"], entry["description"]) == (2, "结论放在第一句")
    assert (await _team(factory, project_id))["answer-first"][0] == "结论放在第一句"


async def test_a_name_already_taken_is_not_overwritten_and_says_what_is_there(
    business_db_factory,
):
    factory = business_db_factory
    project_id, _, turn = await _with_one_memory(factory)

    with pytest.raises(MemoryFileConflict) as refused:
        await call(
            factory,
            turn,
            action="create",
            scope="team",
            name="answer-first",
            type="feedback",
            description="另一句",
            body="另一件事。",
        )

    assert refused.value.data["entry"]["description"] == _FIRST["description"]
    assert (await _team(factory, project_id))["answer-first"][0] == _FIRST[
        "description"
    ]


async def test_an_edit_over_the_limit_is_refused_and_says_which_limit(
    business_db_factory,
):
    factory = business_db_factory
    project_id, _, turn = await _with_one_memory(factory)

    with pytest.raises(MemoryFileLimit) as refused:
        await call(
            factory,
            turn,
            action="update",
            scope="team",
            name="answer-first",
            body="字" * (BODY_MAX + 1),
            expected_version=1,
        )

    assert str(BODY_MAX) in refused.value.reason
    assert (await _team(factory, project_id))["answer-first"] == (
        _FIRST["description"],
        _FIRST["body"],
        1,
    )


async def test_an_edit_that_changes_nothing_is_not_a_change(business_db_factory):
    factory = business_db_factory
    project_id, _, turn = await _with_one_memory(factory)

    answer = await call(
        factory,
        turn,
        action="update",
        scope="team",
        name="answer-first",
        body=_FIRST["body"],
        expected_version=1,
    )

    assert answer.data["changed"] is False
    assert answer.change is None
    assert (await _team(factory, project_id))["answer-first"][2] == 1


async def test_a_deleted_memory_is_gone_from_the_next_read(business_db_factory):
    factory = business_db_factory
    project_id, _, turn = await _with_one_memory(factory)

    await call(
        factory,
        turn,
        action="delete",
        scope="team",
        name="answer-first",
        expected_version=1,
    )

    assert await _team(factory, project_id) == {}
    listed = await call(factory, turn, action="list", scope="team")
    assert listed.data["entries"] == []
