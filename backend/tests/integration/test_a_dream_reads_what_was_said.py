"""整理读项目里说过的话，只写回说那些话的那个作用域。

- team 那一份只读公开频道（和它下面的任务）里成员发布出来的消息；私聊、私密频道
  和它下面的任务、没显示在房间里的块、平台自己写的块，一个字都不进它的提示词。
- 某个人那一份只读他和芝士的私聊，只写回他的私人记忆；它碰不了 communication。
- 新建的记忆带着平台核过的来源：哪条消息、谁说的；摘录对不上就整份不写。
- 每个作用域记着读到哪：下一次只读新的，失败的那一份自己退避，读不完的不等下一个
  1000 万 token 就接着读。
"""

import re
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import select

from app.core import alerting
from app.core.config import settings
from app.domain.agent import dream_transcript
from app.domain.agent.memory_ledger import DreamRunner
from app.domain.agent_instance.adapters import named_teammate
from app.domain.block.models import BlockKind
from app.domain.block.repositories import BlockRepository
from app.domain.event_author import AuthorType
from app.domain.memory import dream
from app.domain.memory.files import Memory, MemoryFileScope, MemoryType
from app.domain.memory.files_store import MemoryFileStore
from app.domain.memory.models import MemoryDreamState, MemoryFileChange
from app.domain.memory.writers import MemoryWriter
from app.domain.room_task.repositories import TaskRepository
from app.domain.topic.services import TopicService
from tests.integration.conftest import (
    project_service,
    registered,
    session_auth_headers,
)
from tests.integration.test_gateway_usage import FakeGateway
from tests.support.dream_gateway import answer_dream_calls, prompt_of, system_of

DECIDED = "我们定了：接口字段一律用 snake_case"
IN_TASK = "这个任务的验收标准是全部接口有集成测试"
SECRET_CHANNEL = "secret-in-the-private-channel"
SECRET_CHANNEL_TASK = "secret-in-a-task-of-the-private-channel"
SECRET_DM = "secret-said-to-cheese-in-private"
HIDDEN = "secret-not-shown-in-the-room"
PLATFORM = "secret-the-platform-wrote"
AI_SAID = "我建议把接口字段改成 camelCase"

BLOCK = re.compile(r"\[block:([0-9a-f-]{36})\][^\n]*")


def _cited(prompt: str, words: str) -> tuple[str, str]:
    """The block id of the fed line holding ``words``, and ``words``."""
    for match in BLOCK.finditer(prompt):
        if words in match.group(0):
            return match.group(1), words
    raise AssertionError(f"{words!r} was not fed")


def _fed(prompt: str) -> str:
    """The messages part of a prompt (memories already written may quote them)."""
    return prompt.split("<transcript_data>", 1)[-1]


def _team_answer(prompt: str) -> dict:
    if DECIDED not in _fed(prompt):
        return {"create": [], "update": [], "delete": [], "summary": "没有新的"}
    block, quote = _cited(prompt, DECIDED)
    return {
        "create": [
            {
                "name": "api-fields-snake-case",
                "type": "feedback",
                "description": "接口字段一律用 snake_case",
                "body": "alice 在综合里定下：接口字段用 snake_case。\n**Why:** 未说明\n"
                "**How to apply:** 新接口和改接口时照做",
                "sources": [{"kind": "block", "id": block, "quote": quote}],
            }
        ],
        "update": [],
        "delete": [],
        "summary": "记下了接口字段的命名约定",
    }


def _private_answer(prompt: str) -> dict:
    if SECRET_DM not in _fed(prompt):
        return {"create": [], "update": [], "delete": [], "summary": ""}
    block, quote = _cited(prompt, SECRET_DM)
    return {
        "create": [
            {
                "name": "bob-is-backend-lead",
                "type": "user",
                "description": "bob 是后端负责人",
                "body": f"bob 在私聊里说他是后端负责人（{SECRET_DM}）。",
                "sources": [{"kind": "block", "id": block, "quote": quote}],
            }
        ],
        "update": [],
        "delete": [],
        "summary": "记下了 bob 的角色",
    }


def _answers(asked: dict) -> dict:
    prompt = prompt_of(asked)
    if "共享记忆（team）" in system_of(asked):
        return _team_answer(prompt)
    return _private_answer(prompt)


class _Host:
    async def project_gateway_key(self, project_id, *, dream: bool = False):
        assert dream
        return "sk-dream-test"


class _Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now


def _runner(client, clock: _Clock | None = None) -> DreamRunner:
    return DreamRunner(
        sessions=client.test_request_factory,
        gateway=cast(Any, FakeGateway()),
        host=_Host(),
        clock=clock,
    )


async def _say(session, ids, where: str, author: str, content: str, **kw) -> None:
    await BlockRepository(session).add(
        project_id=ids["project"],
        conversation_id=ids[where],
        author=author,
        author_type=kw.pop("author_type", AuthorType.participant),
        content=content,
        kind=BlockKind.message,
        **kw,
    )


async def _world(client) -> dict[str, Any]:
    """alice's project: what was said in public, in a private channel and a task
    under it, in bob's private chat, and what the room never showed."""
    async with client.test_request_factory() as session:
        await registered(session, "alice")
        await registered(session, "bob")
        project = await project_service(session).create(name="P", owner_handle="alice")
        assert project.root_topic_id is not None
        topics = TopicService(session)
        hidden_channel = await topics.create(
            project_id=project.id, title="机密", created_by="alice", members_only=True
        )
        dm = await topics.get_or_create_private(
            project_id=project.id, user_handle="bob", named_teammate=named_teammate
        )
        tasks = TaskRepository(session)
        public_task = await tasks.add(
            project_id=project.id,
            room_id=project.root_topic_id,
            title="接口测试",
            owner_handle="alice",
            created_by="alice",
        )
        hidden_task = await tasks.add(
            project_id=project.id,
            room_id=hidden_channel.id,
            title="机密任务",
            owner_handle="alice",
            created_by="alice",
        )
        ids: dict[str, Any] = {
            "project": project.id,
            "root": project.root_topic_id,
            "hidden_channel": hidden_channel.id,
            "dm": dm.id,
            "public_task": public_task.id,
            "hidden_task": hidden_task.id,
        }
        await _say(session, ids, "root", "alice", DECIDED)
        await _say(session, ids, "root", "cheese", AI_SAID)
        await _say(session, ids, "root", "alice", HIDDEN, meta={"in_room": False})
        await _say(
            session, ids, "root", "platform", PLATFORM, author_type=AuthorType.platform
        )
        await _say(session, ids, "public_task", "alice", IN_TASK)
        await _say(session, ids, "hidden_channel", "alice", SECRET_CHANNEL)
        await _say(session, ids, "hidden_task", "alice", SECRET_CHANNEL_TASK)
        await _say(session, ids, "dm", "bob", f"我是后端负责人。{SECRET_DM}")
        await session.commit()
    return ids


async def _rows(client, ids, scope, owner=None):
    async with client.test_request_factory() as session:
        return await MemoryFileStore(session).list(ids["project"], scope, owner)


async def _cursors(client, ids) -> dict:
    async with client.test_request_factory() as session:
        state = await session.scalar(
            select(MemoryDreamState).where(
                MemoryDreamState.project_id == ids["project"]
            )
        )
        assert state is not None
        return dict(state.scope_cursors)


def test_each_scope_reads_only_its_own_place_and_writes_back_only_there(
    client, monkeypatch
):
    asked = answer_dream_calls(monkeypatch, _answers)
    ids = client.portal.call(lambda: _world(client))
    result = client.portal.call(
        lambda: _runner(client).run_dream(project_id=ids["project"], now_anyway=True)
    )
    assert result["status"] == "completed", result

    team_prompts = [prompt_of(a) for a in asked if "（team）" in system_of(a)]
    private_prompts = [prompt_of(a) for a in asked if "（team）" not in system_of(a)]
    assert len(team_prompts) == 1 and len(private_prompts) == 1
    team_prompt, bob_prompt = team_prompts[0], private_prompts[0]
    assert DECIDED in team_prompt and IN_TASK in team_prompt
    # An AI teammate's words are context, never a source.
    assert "[ai]" in team_prompt and AI_SAID in team_prompt
    for secret in (SECRET_CHANNEL, SECRET_CHANNEL_TASK, SECRET_DM, HIDDEN, PLATFORM):
        assert secret not in team_prompt
    assert SECRET_DM in bob_prompt
    for secret in (SECRET_CHANNEL, SECRET_CHANNEL_TASK, HIDDEN, PLATFORM, DECIDED):
        assert secret not in bob_prompt
    # Nothing said in the private channel or its task reached any pass.
    assert not any(
        SECRET_CHANNEL in prompt_of(a) or SECRET_CHANNEL_TASK in prompt_of(a)
        for a in asked
    )

    team = client.portal.call(lambda: _rows(client, ids, MemoryFileScope.team))
    assert [row.name for row in team] == ["api-fields-snake-case"]
    source = team[0].provenance["sources"][0]
    assert source["author"] == "alice" and source["quote"] == DECIDED
    assert team[0].provenance["source_kind"] == "dream"
    assert SECRET_DM not in str([(r.description, r.body) for r in team])
    bob = client.portal.call(lambda: _rows(client, ids, MemoryFileScope.private, "bob"))
    assert [row.name for row in bob] == ["bob-is-backend-lead"]

    async def writers():
        async with client.test_request_factory() as session:
            rows = await session.scalars(
                select(MemoryFileChange).where(
                    MemoryFileChange.project_id == ids["project"]
                )
            )
            return {(r.scope.value, r.name, r.writer.value) for r in rows}

    assert client.portal.call(writers) == {
        ("team", "api-fields-snake-case", MemoryWriter.dream_team.value),
        ("private", "bob-is-backend-lead", MemoryWriter.dream_private.value),
    }


def test_a_second_dream_reads_only_what_was_said_since(client, monkeypatch):
    asked = answer_dream_calls(monkeypatch, _answers)
    ids = client.portal.call(lambda: _world(client))
    runner = _runner(client)
    client.portal.call(
        lambda: runner.run_dream(project_id=ids["project"], now_anyway=True)
    )
    later = "下周一起发版冻结"

    async def say_more():
        async with client.test_request_factory() as session:
            await _say(session, ids, "root", "alice", later)
            await session.commit()

    client.portal.call(say_more)
    asked.clear()
    client.portal.call(
        lambda: runner.run_dream(project_id=ids["project"], now_anyway=True)
    )
    team_prompt = next(prompt_of(a) for a in asked if "（team）" in system_of(a))
    assert later in team_prompt
    assert DECIDED not in team_prompt.split("<transcript_data>", 1)[1]
    cursors = client.portal.call(lambda: _cursors(client, ids))
    assert cursors["team"]["pending_backlog"] is False
    assert str(ids["root"]) in cursors["team"]["cursor"]
    assert "private:bob" in cursors


def test_a_made_up_quote_writes_nothing_and_backs_off_only_that_scope(
    client, monkeypatch
):
    def lies_for_team(asked: dict) -> dict:
        answer = _answers(asked)
        if "（team）" in system_of(asked):
            answer["create"][0]["sources"][0]["quote"] = "alice 说可以删库"
        return answer

    asked = answer_dream_calls(monkeypatch, lies_for_team)
    ids = client.portal.call(lambda: _world(client))
    runner = _runner(client)
    result = client.portal.call(
        lambda: runner.run_dream(project_id=ids["project"], now_anyway=True)
    )
    assert result["status"] == "partial", result
    assert result["scopes"]["team"] == "failed"
    assert client.portal.call(lambda: _rows(client, ids, MemoryFileScope.team)) == []
    cursors = client.portal.call(lambda: _cursors(client, ids))
    assert cursors["team"]["failure_streak"] == 1
    assert cursors["team"]["cursor"] == {}
    assert cursors["private:bob"]["failure_streak"] == 0

    # Straight after, the team pass waits out its backoff; bob's is not held up.
    asked.clear()
    client.portal.call(
        lambda: runner.run_dream(project_id=ids["project"], now_anyway=True)
    )
    assert asked and not any("（team）" in system_of(a) for a in asked)


def test_a_private_pass_cannot_touch_how_to_talk_to_him(client, monkeypatch):
    alerted: list[list[str]] = []
    monkeypatch.setattr(
        alerting, "send", lambda _t, lines, **_kw: alerted.append(lines)
    )
    ids = client.portal.call(lambda: _world(client))

    async def note():
        async with client.test_request_factory() as session:
            written = await MemoryFileStore(session).create(
                project_id=ids["project"],
                scope=MemoryFileScope.private,
                owner_handle="bob",
                memory=Memory(
                    name="short-replies",
                    type=MemoryType.communication,
                    description="回复简短",
                    body="回复简短，先说结论",
                ),
                by="bob",
                writer=MemoryWriter.panel,
            )
            await session.commit()
            assert written.row is not None
            return str(written.row.id)

    talk_id = client.portal.call(note)

    def rewrites_talk(asked: dict) -> dict:
        if "（team）" in system_of(asked):
            return _answers(asked)
        return {
            "create": [],
            "update": [{"entry_id": talk_id, "body": SECRET_DM}],
            "delete": [],
            "summary": "",
        }

    answer_dream_calls(monkeypatch, rewrites_talk)
    result = client.portal.call(
        lambda: _runner(client).run_dream(project_id=ids["project"], now_anyway=True)
    )
    assert result["scopes"]["private"] == {"refused": 1}
    bob = client.portal.call(lambda: _rows(client, ids, MemoryFileScope.private, "bob"))
    assert [(r.name, r.body) for r in bob] == [("short-replies", "回复简短，先说结论")]
    assert alerted and "bob" not in "\n".join(alerted[0])


def test_a_name_someone_just_deleted_is_not_written_back(client, monkeypatch):
    answer_dream_calls(monkeypatch, _answers)
    ids = client.portal.call(lambda: _world(client))

    async def made_and_deleted():
        async with client.test_request_factory() as session:
            store = MemoryFileStore(session)
            await store.create(
                project_id=ids["project"],
                scope=MemoryFileScope.team,
                owner_handle=None,
                memory=Memory(
                    name="api-fields-snake-case",
                    type=MemoryType.feedback,
                    description="接口字段用 snake_case",
                    body="接口字段用 snake_case",
                ),
                by="alice",
                writer=MemoryWriter.panel,
            )
            await store.delete(
                project_id=ids["project"],
                scope=MemoryFileScope.team,
                owner_handle=None,
                name="api-fields-snake-case",
                expected_version=None,
                by="alice",
                writer=MemoryWriter.panel,
            )
            await session.commit()

    client.portal.call(made_and_deleted)
    client.portal.call(
        lambda: _runner(client).run_dream(project_id=ids["project"], now_anyway=True)
    )
    assert client.portal.call(lambda: _rows(client, ids, MemoryFileScope.team)) == []


def test_what_did_not_fit_is_read_next_without_waiting_for_the_threshold(
    client, monkeypatch
):
    # One conversation per pass, so the public task waits for the next one.
    monkeypatch.setattr(dream_transcript, "MAX_CONVS_PER_DREAM", 1)
    asked = answer_dream_calls(monkeypatch, _answers)
    ids = client.portal.call(lambda: _world(client))
    clock = _Clock()
    runner = _runner(client, clock)
    result = client.portal.call(
        lambda: runner.run_dream(project_id=ids["project"], now_anyway=True)
    )
    assert result["scopes"]["team"] == "truncated"
    assert client.portal.call(lambda: _cursors(client, ids))["team"]["pending_backlog"]

    # Far below the 10M threshold: only the scope with a backlog runs.
    asked.clear()
    clock.now += dream.BACKLOG_GAP
    result = client.portal.call(lambda: runner.run_dream(project_id=ids["project"]))
    assert result["scopes"]["team"] == "ok", result
    assert [system_of(a) for a in asked] and all(
        "（team）" in system_of(a) for a in asked
    )
    assert IN_TASK in prompt_of(asked[0]) and DECIDED not in prompt_of(asked[0])
    cursors = client.portal.call(lambda: _cursors(client, ids))
    assert cursors["team"]["pending_backlog"] is False

    clock.now += dream.BACKLOG_GAP
    assert (
        client.portal.call(lambda: runner.run_dream(project_id=ids["project"]))[
            "status"
        ]
        == "not_due"
    )


def test_a_conversation_read_before_is_not_read_again_on_later_passes(
    client, monkeypatch
):
    """Passes with nothing new move where they look for new messages; a
    conversation read a few minutes ago keeps its place, so later passes do not
    read it a second time."""
    asked = answer_dream_calls(monkeypatch, _answers)
    ids = client.portal.call(lambda: _world(client))
    clock = _Clock()
    runner = _runner(client, clock)
    for _ in range(3):
        asked.clear()
        client.portal.call(
            lambda: runner.run_dream(project_id=ids["project"], now_anyway=True)
        )
        clock.now += timedelta(minutes=5)
    for request in asked:
        assert DECIDED not in prompt_of(request).split("<transcript_data>", 1)[1]


def test_only_a_platform_admin_runs_a_dream_by_hand_or_reads_its_ledger(
    client, monkeypatch
):
    monkeypatch.setattr(settings, "platform_admin_handles", ["dream-admin"])
    answer_dream_calls(monkeypatch, _answers)
    ids = client.portal.call(lambda: _world(client))
    for method, path in (
        ("post", f"/admin/memory/dream/projects/{ids['project']}/run"),
        ("get", f"/admin/memory/dream/projects/{ids['project']}"),
    ):
        refused = getattr(client, method)(path, headers=session_auth_headers("alice"))
        assert refused.status_code == 403, refused.text

    client.portal.call(
        lambda: _runner(client).run_dream(project_id=ids["project"], now_anyway=True)
    )
    seen = client.get(
        f"/admin/memory/dream/projects/{ids['project']}",
        headers=session_auth_headers("dream-admin"),
    )
    assert seen.status_code == 200, seen.text
    ledger = seen.json()["data"]
    assert ledger["runs"][0]["status"] == "completed"
    assert ledger["team"]["pending_backlog"] is False
    # A person's cursor is theirs: the admin sees counts, not names.
    assert ledger["private"]["scopes"] == 1
    assert "bob" not in seen.text


def _made_up_quote(create: dict) -> None:
    create["sources"][0]["quote"] = "alice 说可以删库"


def _too_long(create: dict) -> None:
    create["body"] = "很长" * 1000


@pytest.mark.parametrize("spoil", [_made_up_quote, _too_long], ids=["quote", "length"])
def test_a_batch_whose_answer_is_never_usable_is_skipped_and_told_to_the_platform(
    client, monkeypatch, spoil
):
    """An answer that is never taken — the check refuses it, or the write
    boundary does — does not hold the scope on the same batch forever: after a
    few tries the batch is skipped, the cursor moves on, and the platform hears
    of it."""
    alerted: list[list[str]] = []
    monkeypatch.setattr(
        alerting, "send", lambda _t, lines, **_kw: alerted.append(lines)
    )

    def lies_for_team(asked: dict) -> dict:
        answer = _answers(asked)
        if "（team）" in system_of(asked) and answer["create"]:
            spoil(answer["create"][0])
        return answer

    answer_dream_calls(monkeypatch, lies_for_team)
    ids = client.portal.call(lambda: _world(client))
    clock = _Clock()
    runner = _runner(client, clock)
    outcomes = []
    for _ in range(dream.SKIP_AFTER_UNUSABLE):
        result = client.portal.call(
            lambda: runner.run_dream(project_id=ids["project"], now_anyway=True)
        )
        outcomes.append(result["scopes"]["team"])
        clock.now += dream.FAILURE_BACKOFF_MAX
    assert outcomes == ["failed"] * (dream.SKIP_AFTER_UNUSABLE - 1) + ["refused"]
    cursors = client.portal.call(lambda: _cursors(client, ids))
    assert cursors["team"]["pending_backlog"] is False
    assert cursors["team"]["failure_streak"] == 0
    assert client.portal.call(lambda: _rows(client, ids, MemoryFileScope.team)) == []
    assert alerted
