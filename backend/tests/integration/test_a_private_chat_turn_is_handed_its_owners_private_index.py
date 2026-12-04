"""A turn in a person's private chat is handed the index of that person's
private memory with its input, as words only that person may read in the
session's records — never in the system prompt or anything the room could
read (plan §3.2, 1A). Once every private memory of theirs is gone, the next
turn is told the index it was given is cleared. Nobody else's turn is ever
handed it.

The index used to be a file the session was pointed at; handing it over is
new with this change, so these could not be red against main as written.
"""

import uuid

from app.domain.session_record.service import read
from tests.integration.conftest import (
    join_project_team,
    post_project,
    session_auth_headers,
)
from tests.support.memory_turns import open_turn, remember, speak

ENTRY = "alice-likes-tables"
DESCRIBED = "对比方案时她要表格"
CLEARED = "当前私人记忆已清空"


def _project(client) -> str:
    project = post_project(client, {"name": "M"}, owner="alice").json()["data"]["id"]
    join_project_team(client, project, "bob")
    remember(
        client,
        project,
        name=ENTRY,
        body="对比用表格",
        description=DESCRIBED,
        owner="alice",
    )
    return project


def _private_chat(client, project, who) -> str:
    found = client.get(
        f"/projects/{project}/private-chat",
        params={"user_handle": who},
        headers=session_auth_headers(who),
    )
    assert found.status_code == 200, found.text
    return found.json()["data"]["id"]


def _recorded(client, conversation, reader) -> str:
    async def page():
        async with client.test_request_factory() as db:
            return await read(db, uuid.UUID(conversation), reader=reader)

    return str([item["record"] for item in client.portal.call(page).items])


def test_her_private_chat_is_handed_her_index_only_she_may_read(client, tmp_path):
    project = _project(client)
    chat = _private_chat(client, project, "alice")

    turn = open_turn(client, tmp_path, chat, author="alice")
    heard, system = turn.screen.last_prompt, turn.screen.last_system_prompt
    turn.finish()

    assert ENTRY in heard and DESCRIBED in heard
    assert ENTRY not in system
    assert ENTRY in _recorded(client, chat, "alice")
    assert ENTRY not in _recorded(client, chat, "bob")
    assert DESCRIBED not in _recorded(client, chat, "bob")


def test_once_her_private_memory_is_all_gone_the_next_turn_is_told_it_is_cleared(
    client, tmp_path
):
    project = _project(client)
    chat = _private_chat(client, project, "alice")
    turn = open_turn(client, tmp_path, chat, author="alice")
    gone = turn.memory(action="delete", scope="private", name=ENTRY, expected_version=1)
    turn.finish()
    assert gone.status_code == 200, gone.text

    after = speak(
        client, turn.service, turn.screen, chat, author="alice", content="继续"
    )
    heard = after.screen.last_prompt
    after.finish()

    assert CLEARED in heard
    assert ENTRY not in heard


def test_nobody_elses_turn_is_handed_her_index(client, tmp_path):
    project = _project(client)
    bobs_chat = _private_chat(client, project, "bob")
    room = client.post(
        "/topics",
        json={"project_id": project, "title": "发布"},
        headers=session_auth_headers("alice"),
    ).json()["data"]["id"]

    for where, who in ((bobs_chat, "bob"), (room, "bob"), (room, "alice")):
        turn = open_turn(client, tmp_path / f"{who}-{where}", where, author=who)
        told = turn.screen.told
        turn.finish()
        assert ENTRY not in told, (where, who)
        assert DESCRIBED not in told, (where, who)
