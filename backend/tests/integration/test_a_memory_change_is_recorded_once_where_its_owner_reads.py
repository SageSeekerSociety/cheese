"""Every change a turn makes to memory leaves exactly one run record, in the
conversation whose readers may know it (plan §3.3):

- a team memory: in the conversation it was written from;
- a person's private memory: in that person's private chat with the agent
  that wrote it — also when it was written in a place with several people,
  never in that place itself;
- a person's private memory change is never found through the platform's
  run-record search, its detail, or a platform room's run records.

A call that changes nothing records nothing, and a call sent again with the
same call id changes once and is recorded once. A version conflict is told to
the caller who may read the memory, with what the memory now says.

The endpoint and its records are new with the memory tool, so none of these
could be red against main.
"""

import uuid

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.domain.memory.models import MemoryFileChange
from app.domain.notice_meta import EVENT_MEMORY_CHANGED
from tests.integration.conftest import (
    join_project_team,
    post_project,
    session_auth_headers,
)
from tests.support.memory_turns import open_turn, remember
from tests.support.run_records import records_of

ADMIN = "ops"


@pytest.fixture
def project(client, monkeypatch) -> str:
    """Alice's project, which works on the platform itself (so a room of it
    may read run records), with Bob in it."""
    made = post_project(client, {"name": "知是"}, owner="alice").json()["data"]["id"]
    monkeypatch.setattr(
        settings, "docs_dev_repositories", [f"project-{uuid.UUID(made).hex}/code"]
    )
    monkeypatch.setattr(settings, "platform_admin_handles", [ADMIN])
    join_project_team(client, made, "bob")
    return made


def _channel(client, project) -> str:
    made = client.post(
        "/topics",
        json={"project_id": project, "title": "发布"},
        headers=session_auth_headers("alice"),
    )
    assert made.status_code == 200, made.text
    return made.json()["data"]["id"]


def _private_chat(client, project, who="alice") -> str:
    found = client.get(
        f"/projects/{project}/private-chat",
        params={"user_handle": who},
        headers=session_auth_headers(who),
    )
    assert found.status_code == 200, found.text
    return found.json()["data"]["id"]


def _changes(client, conversation) -> list:
    async def read():
        async with client.test_request_factory() as db:
            return [
                r
                for r in await records_of(db, conversation)
                if (r.meta or {}).get("event_type") == EVENT_MEMORY_CHANGED
            ]

    return client.portal.call(read)


def _history(client, name) -> int:
    async def count():
        async with client.test_request_factory() as db:
            return await db.scalar(
                select(func.count())
                .select_from(MemoryFileChange)
                .where(MemoryFileChange.name == name)
            )

    return client.portal.call(count)


def _talk(name="alice-wants-short-replies", **extra):
    return {
        "action": "create",
        "scope": "private",
        "owner": "alice",
        "name": name,
        "type": "communication",
        "description": "回复要短",
        "body": "回复她时先给结论，别超过三句",
        **extra,
    }


def test_a_team_change_is_recorded_once_in_the_conversation_it_was_made_in(
    client, tmp_path, project
):
    room = _channel(client, project)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        made = turn.memory(
            action="create",
            scope="team",
            name="deploy-on-friday",
            type="project",
            description="周五发布",
            body="每周五下午发布一次",
        )
    finally:
        turn.finish()

    assert made.status_code == 200, made.text
    [record] = _changes(client, room)
    assert "deploy-on-friday" in record.content
    assert "每周五下午发布一次" in record.meta["detail"]


def test_a_private_change_in_a_private_chat_is_recorded_there(
    client, tmp_path, project
):
    chat = _private_chat(client, project)
    turn = open_turn(client, tmp_path, chat, author="alice")
    try:
        made = turn.memory(
            action="create",
            scope="private",
            name="alice-on-call",
            type="user",
            description="她这周值班",
            body="这周值班，晚上找她要先问",
        )
    finally:
        turn.finish()

    assert made.status_code == 200, made.text
    [record] = _changes(client, chat)
    assert "alice-on-call" in record.content


def test_a_note_written_in_a_shared_place_is_recorded_in_its_owners_private_chat(
    client, tmp_path, project
):
    room = _channel(client, project)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        made = turn.memory(**_talk())
    finally:
        turn.finish()

    assert made.status_code == 200, made.text
    assert _changes(client, room) == []
    [record] = _changes(client, _private_chat(client, project))
    assert "alice-wants-short-replies" in record.content
    # The private chat with the agent that wrote it, no other one.
    assert _changes(client, _private_chat(client, project, "bob")) == []


def test_a_private_change_is_never_found_through_the_platforms_run_records(
    client, tmp_path, project
):
    room = _channel(client, project)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        assert turn.memory(**_talk()).status_code == 200
        team = turn.memory(
            action="create",
            scope="team",
            name="deploy-on-friday",
            type="project",
            description="周五发布",
            body="每周五下午发布一次",
        )
        assert team.status_code == 200, team.text
    finally:
        turn.finish()
    [private] = _changes(client, _private_chat(client, project))
    [shared] = _changes(client, room)
    readers = (
        # The platform's admins, and a room of the platform's own project.
        ("/admin/run-records", {}, session_auth_headers(ADMIN)),
        ("/run-records", {"topic": room}, session_auth_headers("alice")),
    )
    for path, place, headers in readers:

        def overview(query=None, path=path, place=place, headers=headers):
            params = {"window": "24h", **place, **({"q": query} if query else {})}
            found = client.get(path, params=params, headers=headers)
            assert found.status_code == 200, found.text
            return found.text

        def detail(record, path=path, place=place, headers=headers):
            params = {"key": record.content, "kind": record.kind, "window": "24h"}
            return client.get(
                f"{path}/detail", params={**params, **place}, headers=headers
            )

        assert "deploy-on-friday" in overview()
        assert "deploy-on-friday" in overview("deploy-on-friday")
        for query in (None, "alice-wants-short-replies", "回复她时先给结论", "alice"):
            seen = overview(query)
            assert "alice-wants-short-replies" not in seen
            assert "回复她时先给结论" not in seen
        assert detail(shared).status_code == 200
        hidden = detail(private)
        assert hidden.status_code == 404, hidden.text
        assert "回复她时先给结论" not in hidden.text


def test_a_call_sent_again_changes_and_is_recorded_once(client, tmp_path, project):
    """The answer to a write was lost and the session sends the same call."""
    room = _channel(client, project)
    turn = open_turn(client, tmp_path, room, author="alice")
    call = {
        "action": "create",
        "scope": "team",
        "name": "deploy-on-friday",
        "type": "project",
        "description": "周五发布",
        "body": "每周五下午发布一次",
        "call_id": "toolu_01",
    }
    try:
        first = turn.memory(**call)
        again = turn.memory(**call)
    finally:
        turn.finish()

    assert first.status_code == 200, first.text
    assert again.status_code == 200, again.text
    assert again.json()["data"]["id"] == first.json()["data"]["id"]
    assert again.json()["data"]["version"] == first.json()["data"]["version"] == 1
    assert _history(client, "deploy-on-friday") == 1
    assert len(_changes(client, room)) == 1


def test_an_update_that_changes_nothing_is_neither_kept_nor_recorded(
    client, tmp_path, project
):
    remember(
        client, project, name="answer-first", body="先给结论", description="结论先行"
    )
    room = _channel(client, project)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        same = turn.memory(
            action="update",
            scope="team",
            name="answer-first",
            expected_version=1,
            body="先给结论",
            description="结论先行",
        )
    finally:
        turn.finish()

    assert same.status_code == 200, same.text
    assert same.json()["data"]["changed"] is False
    assert same.json()["data"]["version"] == 1
    assert _history(client, "answer-first") == 1  # only its creation
    assert _changes(client, room) == []


def test_a_version_conflict_tells_the_caller_what_the_memory_says_now(
    client, tmp_path, project
):
    remember(
        client, project, name="answer-first", body="先给结论", description="结论先行"
    )
    room = _channel(client, project)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        moved = turn.memory(
            action="update",
            scope="team",
            name="answer-first",
            expected_version=1,
            body="先给结论，再给理由",
        )
        stale = turn.memory(
            action="update",
            scope="team",
            name="answer-first",
            expected_version=1,
            body="别的写法",
        )
    finally:
        turn.finish()

    assert moved.status_code == 200, moved.text
    assert stale.status_code == 409, stale.text
    told = stale.text
    assert "先给结论，再给理由" in told
    assert "结论先行" in told
    assert len(_changes(client, room)) == 1
