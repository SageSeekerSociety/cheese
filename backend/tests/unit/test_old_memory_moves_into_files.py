"""迁移的规矩：每条旧记忆都有去处，private 不上 team，先报告后写入。

纯模块（`app/domain/memory/migration.py`）的那一半：旧表长什么样、模型说了什么、
会写成哪几条记忆、报告上写着什么。写下去以后会发生什么（版本冲突、事务）在
`tests/integration/test_the_old_table_moves_only_after_a_human_says_yes.py` 里。
"""

import pytest

from app.domain.memory.files import Memory, MemoryFileScope, MemoryType
from app.domain.memory.migration import (
    MigrationError,
    OldEntry,
    Source,
    build_plan,
    decode_answer,
    migration_prompt,
    overview_entries,
    sources_digest,
)

_DOC = """## 项目是什么

一套给高中生做的算法课。

## 大家都该知道的

- 发版前跑一遍 `make e2e`，它是唯一会打真数据库的那条。

部署走 GitHub Actions，手动触发。

## 项目记忆（由记忆整理迁入）

分页接口用 cursor，不用 offset。

## 现在在做什么

这一块不该被搬。
"""


def _entry(
    source_id: str,
    content: str,
    *,
    origin: Source = Source.agent,
    where: str = "池：芝士-A 在这个项目学到的",
) -> OldEntry:
    return OldEntry(source_id=source_id, origin=origin, where=where, content=content)


_SHELF = Memory(
    name="integration-tests-hit-a-real-db",
    type=MemoryType.feedback,
    description="集成测试打真库",
    body="集成测试必须打真数据库，不许 mock。",
)


def _existing(*names: str, version: int = 3) -> dict[str, tuple[Memory, int]]:
    """team 里已经有的那几条：位置 → 那一条和它的版本。"""
    return {
        f"team/{name}": (
            Memory(name=name, type=MemoryType.project, description=name, body="正文。"),
            version,
        )
        for name in names
    }


def _decision(source: str, destination: str, **fields) -> dict:
    return {
        "source": source,
        "destination": destination,
        "reason": "因为它在这儿",
        **fields,
    }


# --- 来源：项目目标文档 --------------------------------------------------------


def test_only_the_two_named_sections_are_read():
    entries = overview_entries(_DOC)

    assert [entry.source_id for entry in entries] == [
        "overview:大家都该知道的#1",
        "overview:大家都该知道的#2",
        "overview:项目记忆（由记忆整理迁入）#1",
    ]
    # 按空行切段：一段是一条，而 `## 现在在做什么` 不是来源。
    assert all("现在在做什么" not in entry.content for entry in entries)
    assert all(entry.origin is Source.overview for entry in entries)


def test_a_document_without_them_yields_nothing():
    assert overview_entries("## 目标\n\n做一件事。\n") == []


def test_the_digest_moves_when_one_line_moves():
    before = overview_entries(_DOC)
    after = overview_entries(_DOC.replace("cursor", "keyset"))

    assert sources_digest(before) == sources_digest(overview_entries(_DOC))
    assert sources_digest(before) != sources_digest(after)


# --- 模型那段 JSON --------------------------------------------------------


def test_the_answer_can_be_an_object_or_a_bare_list():
    one = [{"source": "a", "destination": "discard", "reason": "r"}]

    assert decode_answer('{"decisions": ' + str(one).replace("'", '"') + "}") == one
    assert decode_answer(str(one).replace("'", '"')) == one


def test_a_fenced_answer_is_still_read():
    fenced = '```json\n{"decisions": []}\n```'

    assert decode_answer(fenced) == []


@pytest.mark.parametrize(
    "answer",
    ["不是 JSON", '{"decisions": "nope"}', "[1, 2]", ""],
)
def test_an_unreadable_answer_is_refused(answer):
    with pytest.raises(MigrationError):
        decode_answer(answer)


# --- 计划：去哪儿、写什么 --------------------------------------------------


def _plan(entries, raw, *, existing=None, owners=None):
    return build_plan(
        project_id="p-1",
        entries=entries,
        existing=existing if existing is not None else {},
        owners=owners if owners is not None else ["alice"],
        raw_decisions=raw,
    )


def test_a_new_team_memory_and_a_new_private_one_are_both_planned():
    entries = [
        _entry("e1", "分页用 cursor"),
        _entry("e2", "他偏好小 PR", origin=Source.person),
    ]
    plan = _plan(
        entries,
        [
            _decision(
                "e1",
                "team",
                name="pagination-uses-cursor",
                type="project",
                description="分页接口用 cursor",
                body="分页接口用 cursor。\n\n**Why:** offset 在深页上慢。",
            ),
            _decision(
                "e2",
                "private",
                owner="alice",
                name="prefers-small-prs",
                type="feedback",
                description="他偏好小 PR",
                body="这一带的改动，他偏好一个合起来的 PR。",
            ),
        ],
    )

    assert sorted(planned.where for planned in plan.memories) == [
        "private/alice/prefers-small-prs",
        "team/pagination-uses-cursor",
    ]
    team = next(m for m in plan.memories if m.scope is MemoryFileScope.team)
    assert team.is_new and team.version is None
    assert (team.name, team.type, team.description) == (
        "pagination-uses-cursor",
        MemoryType.project,
        "分页接口用 cursor",
    )
    # 私人的那一条不算进 team 的索引行数。
    assert plan.team_index_lines() == 1
    assert "team/pagination-uses-cursor" in plan.report()


def test_an_entry_without_a_destination_stops_the_whole_plan():
    entries = [_entry("e1", "一"), _entry("e2", "二")]

    with pytest.raises(MigrationError) as refused:
        _plan(entries, [_decision("e1", "discard")])

    assert "e2" in str(refused.value)


def test_one_entry_cannot_have_two_destinations():
    with pytest.raises(MigrationError) as refused:
        _plan(
            [_entry("e1", "一")],
            [_decision("e1", "discard"), _decision("e1", "discard")],
        )

    assert "两个去处" in str(refused.value)


def test_a_decision_about_an_unknown_source_is_refused():
    with pytest.raises(MigrationError):
        _plan([_entry("e1", "一")], [_decision("e9", "discard")])


def test_every_destination_needs_a_reason():
    with pytest.raises(MigrationError) as refused:
        _plan(
            [_entry("e1", "一")],
            [{"source": "e1", "destination": "discard", "reason": "  "}],
        )

    assert "理由" in str(refused.value)


# --- 两条硬规矩 ------------------------------------------------------------


def test_what_is_about_a_person_never_becomes_a_project_rule():
    """「不许把 private 的内容升级进 team」在代码里长这样。"""
    entry = _entry("e1", "他不喜欢末尾总结", origin=Source.person)

    with pytest.raises(MigrationError) as refused:
        _plan(
            [entry],
            [
                _decision(
                    "e1",
                    "team",
                    name="no-closing-summary",
                    type="feedback",
                    description="不要末尾总结",
                    body="回答末尾不要总结。",
                )
            ],
        )

    assert "不能进 team" in str(refused.value)


def test_the_same_entry_can_go_to_that_persons_private_tree():
    plan = _plan(
        [_entry("e1", "他不喜欢末尾总结", origin=Source.person)],
        [
            _decision(
                "e1",
                "private",
                owner="alice",
                name="no-closing-summary",
                type="feedback",
                description="不要末尾总结",
                body="回答末尾不要总结。",
            )
        ],
    )

    assert plan.memories[0].where == "private/alice/no-closing-summary"


def test_a_user_type_memory_cannot_land_in_team():
    with pytest.raises(MigrationError) as refused:
        _plan(
            [_entry("e1", "他写了十年 Go")],
            [
                _decision(
                    "e1",
                    "team",
                    name="alice-go",
                    type="user",
                    description="他写 Go",
                    body="他写了十年 Go。",
                )
            ],
        )

    assert "user 永远 private" in str(refused.value)


def test_a_private_memory_must_have_a_known_owner():
    with pytest.raises(MigrationError) as refused:
        _plan(
            [_entry("e1", "他喜欢短回答")],
            [
                _decision(
                    "e1",
                    "private",
                    owner="bob",
                    name="short-answers",
                    type="feedback",
                    description="短回答",
                    body="他要短回答。",
                )
            ],
            owners=["alice"],
        )

    assert "bob" in str(refused.value)


# --- 合并：往一条已经存在的记忆上补 ----------------------------------------


def test_a_merge_appends_to_the_body_and_leaves_the_rest_alone():
    plan = _plan(
        [_entry("e1", "上个季度吃过 mock 的亏")],
        [
            _decision(
                "e1",
                "merge",
                name="integration-tests-hit-a-real-db",
                body="**Why:** 上个季度 mock 的测试全过，生产的迁移炸了。",
            )
        ],
        existing={f"team/{_SHELF.name}": (_SHELF, 3)},
    )

    (merged,) = plan.memories
    assert merged.is_new is False
    assert merged.version == 3
    assert (merged.type, merged.description) == (_SHELF.type, _SHELF.description)
    assert merged.body.startswith(_SHELF.body)
    assert "**Why:** 上个季度" in merged.body
    # 并进已有的那一条，team 的条数不变。
    assert plan.team_index_lines() == 1


def test_merging_into_something_that_is_not_there_is_refused():
    with pytest.raises(MigrationError) as refused:
        _plan(
            [_entry("e1", "一")],
            [_decision("e1", "merge", name="nope", body="正文")],
        )

    assert "merge" in str(refused.value)


def test_a_new_memory_may_not_land_on_top_of_an_existing_one():
    """新建撞上已经存在的那一条，写下去就是整条覆盖——这次迁移没有这个动作。"""
    with pytest.raises(MigrationError) as refused:
        _plan(
            [_entry("e1", "一")],
            [
                _decision(
                    "e1",
                    "team",
                    name="integration-tests-hit-a-real-db",
                    type="feedback",
                    description="打真库",
                    body="正文",
                )
            ],
            existing={f"team/{_SHELF.name}": (_SHELF, 3)},
        )

    assert "已经存在" in str(refused.value)


def test_two_old_memories_sent_to_one_new_name_become_one_memory():
    plan = _plan(
        [_entry("e1", "一"), _entry("e2", "二")],
        [
            _decision(
                "e1",
                "team",
                name="pagination-uses-cursor",
                type="project",
                description="分页用 cursor",
                body="第一句。",
            ),
            _decision(
                "e2",
                "team",
                name="pagination-uses-cursor",
                type="project",
                description="分页用 cursor",
                body="第二句。",
            ),
        ],
    )

    (memory,) = plan.memories
    assert "第一句。" in memory.body and "第二句。" in memory.body
    assert plan.team_index_lines() == 1


# --- 索引条数的目标 --------------------------------------------------------


def _one_more_team_memory(existing):
    return _plan(
        [_entry("e1", "一")],
        [
            _decision(
                "e1",
                "team",
                name="b",
                type="project",
                description="b",
                body="正文。",
            )
        ],
        existing=existing,
    )


def test_the_report_says_whether_the_team_index_made_the_goal():
    plan = _one_more_team_memory(_existing(*(f"a{i}" for i in range(119))))

    assert plan.team_index_lines() == 120
    assert plan.over_goal() is False
    assert "达标" in plan.report()


def test_the_report_says_it_loudly_when_the_index_is_still_too_long():
    plan = _one_more_team_memory(_existing(*(f"a{i}" for i in range(130))))

    assert plan.over_goal() is True
    assert "没达标" in plan.report()


# --- 建议与丢弃 ------------------------------------------------------------


def test_a_suggestion_is_listed_and_writes_nothing():
    plan = _plan(
        [_entry("e1", "测试目录叫 tests/unit")],
        [
            _decision(
                "e1",
                "suggest",
                target="CLAUDE.md",
                body="仓库约定那一节可以写明测试怎么分目录。",
            )
        ],
    )

    assert plan.memories == ()
    assert [item.target for item in plan.suggestions] == ["CLAUDE.md"]
    report = plan.report()
    assert "只是建议，不自动改" in report
    assert "CLAUDE.md" in report


def test_a_suggestion_without_a_target_is_refused():
    with pytest.raises(MigrationError):
        _plan([_entry("e1", "一")], [_decision("e1", "suggest", body="写进哪儿呢")])


def test_a_discard_is_reported_with_its_reason():
    plan = _plan(
        [_entry("e1", "README 里写着怎么跑测试")],
        [_decision("e1", "discard", reason="读一眼 README 就知道，不值得记")],
    )

    assert plan.memories == ()
    assert "读一眼 README 就知道" in plan.report()
    assert "旧表一个字都不删" in plan.report()


def test_the_counts_add_up():
    plan = _plan(
        [_entry("e1", "一"), _entry("e2", "二")],
        [
            _decision("e1", "discard"),
            {
                "source": "e2",
                "destination": "suggest",
                "target": "SKILL.md",
                "reason": "r",
            },
        ],
    )

    assert plan.counts()["discard"] == 1
    assert plan.counts()["suggest"] == 1
    assert plan.counts()["team"] == 0


# --- 问模型的那一段 --------------------------------------------------------


def test_the_prompt_carries_the_sources_the_people_and_the_existing_memories():
    prompt = migration_prompt(
        project_id="p-1",
        project_name="cheese 自建",
        entries=[_entry("e1", "分页用 cursor")],
        owners=["alice"],
        existing={
            "team/a": Memory(
                name="a", type=MemoryType.project, description="钩子一句", body="正文"
            )
        },
    )

    assert "cheese 自建" in prompt and "p-1" in prompt
    assert "alice" in prompt
    assert "`team/a`" in prompt and "钩子一句" in prompt
    assert "`e1`" in prompt and "分页用 cursor" in prompt
