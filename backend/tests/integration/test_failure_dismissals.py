"""The × on a red 「已停止」 row: a person closes one failure, on every device.

Closing is per person and per failure record: nobody else's view changes, and
the same teammate failing again is a new record that shows as usual.
"""

import uuid

from tests.integration.conftest import (
    join_project_team,
    post_project,
    room_agent_headers,
    session_auth_headers,
)


def _channel(client, *, members_only: bool = False) -> str:
    p = post_project(client, json={"name": "P"}, owner="alice").json()["data"]
    join_project_team(client, p["id"], "bob")
    join_project_team(client, p["id"], "carol")
    body = {"project_id": p["id"], "title": "频道"}
    if members_only:
        body["members_only"] = True
    return client.post(
        "/topics", json=body, headers=session_auth_headers("alice")
    ).json()["data"]["id"]


def _store(client, topic_id: str, *, meta: dict | None, kind: str = "event") -> str:
    """Store one block in the channel and return its id."""
    from app.domain.block.models import BlockKind
    from app.domain.block.repositories import BlockRepository
    from app.domain.event_author import AuthorType
    from app.domain.topic.models import Topic

    async def store() -> str:
        async with client.test_factory() as session:
            room = await session.get(Topic, uuid.UUID(topic_id))
            assert room is not None
            block = await BlockRepository(session).add(
                project_id=room.project_id,
                conversation_id=room.id,
                author="system" if kind == "event" else "alice",
                author_type=AuthorType.platform
                if kind == "event"
                else AuthorType.participant,
                kind=BlockKind(kind),
                content="这次没做完：调用的模型出错了",
                meta=meta,
            )
            await session.commit()
            return str(block.id)

    return client.portal.call(store)


def _failure(client, topic_id: str, agent: str = "cheese-opus") -> str:
    return _store(
        client,
        topic_id,
        meta={
            "event_type": "turn_failed",
            "severity": "error",
            "code": "model_error",
            "agent_handle": agent,
        },
    )


def _dismiss(client, topic_id: str, person: str, block_id: str):
    return client.post(
        f"/topics/{topic_id}/failure-dismissals",
        json={"block_id": block_id},
        headers=session_auth_headers(person),
    )


def _dismissed(client, topic_id: str, person: str) -> list[str]:
    r = client.get(
        f"/topics/{topic_id}/failure-dismissals",
        headers=session_auth_headers(person),
    )
    assert r.status_code == 200, r.text
    return r.json()["data"]["block_ids"]


def test_a_closed_failure_stays_closed_for_that_person_only(client):
    topic_id = _channel(client)
    failed = _failure(client, topic_id)

    r = _dismiss(client, topic_id, "bob", failed)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["block_ids"] == [failed]

    # Another request (another device) reads it back; Carol still sees the row.
    assert _dismissed(client, topic_id, "bob") == [failed]
    assert _dismissed(client, topic_id, "carol") == []


def test_closing_twice_keeps_one_and_a_new_failure_is_not_closed(client):
    topic_id = _channel(client)
    first = _failure(client, topic_id)
    assert _dismiss(client, topic_id, "bob", first).status_code == 200
    assert _dismiss(client, topic_id, "bob", first).status_code == 200

    # The same teammate fails again: a new record, not covered by the old close.
    second = _failure(client, topic_id)
    assert _dismissed(client, topic_id, "bob") == [first]
    assert second not in _dismissed(client, topic_id, "bob")


def test_only_a_failure_row_of_this_conversation_can_be_closed(client):
    topic_id = _channel(client)
    message = _store(client, topic_id, meta=None, kind="message")
    warning = _store(
        client,
        topic_id,
        meta={"event_type": "turn_failed", "severity": "warning", "agent_handle": "x"},
    )
    other_room = _channel(client)
    elsewhere = _failure(client, other_room)

    for block_id in (message, warning, elsewhere, str(uuid.uuid4())):
        assert _dismiss(client, topic_id, "bob", block_id).status_code == 404
    assert _dismissed(client, topic_id, "bob") == []


def test_someone_outside_a_private_channel_cannot_close_or_list(client):
    topic_id = _channel(client, members_only=True)
    failed = _failure(client, topic_id)

    assert _dismiss(client, topic_id, "carol", failed).status_code in (403, 404)
    outsider = client.get(
        f"/topics/{topic_id}/failure-dismissals",
        headers=session_auth_headers("carol"),
    )
    assert outsider.status_code in (403, 404)


def test_an_ai_teammate_credential_closes_nothing(client):
    topic_id = _channel(client)
    failed = _failure(client, topic_id)
    r = client.post(
        f"/topics/{topic_id}/failure-dismissals",
        json={"block_id": failed},
        headers=room_agent_headers(client, topic_id),
    )
    assert r.status_code in (401, 403)
