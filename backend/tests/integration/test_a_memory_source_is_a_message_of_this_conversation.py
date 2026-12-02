"""A memory may name where it came from — one message, and a sentence quoted
from it — and the platform takes that only when it checks out: the message is
in the conversation the turn is in, and the quote is what that message says.
Who said it and when are read from the message, so a turn cannot write down
that someone said what they did not. A source that does not check out writes
nothing.

The memory tool and its sources are new, so none of these could be red
against main.
"""

import uuid

from sqlalchemy import select

from app.domain.block.models import Block, BlockKind
from tests.integration.conftest import post_project, session_auth_headers
from tests.support.memory_turns import open_turn

SAID = "以后周五下午不要发布，周末没人值班"


def _room(client, project, title="发布") -> str:
    made = client.post(
        "/topics",
        json={"project_id": project, "title": title},
        headers=session_auth_headers("alice"),
    )
    assert made.status_code == 200, made.text
    return made.json()["data"]["id"]


def _message(client, conversation) -> str:
    async def find():
        async with client.test_request_factory() as db:
            return await db.scalar(
                select(Block.id).where(
                    Block.conversation_id == uuid.UUID(conversation),
                    Block.kind == BlockKind.message,
                    Block.author == "alice",
                )
            )

    found = client.portal.call(find)
    assert found is not None
    return str(found)


def _note(**source):
    return {
        "action": "create",
        "scope": "team",
        "name": "no-friday-deploys",
        "type": "feedback",
        "description": "周五下午不发布",
        "body": "周五下午不发布：周末没人值班",
        **source,
    }


def _setup(client, tmp_path):
    project = post_project(client, {"name": "M"}, owner="alice").json()["data"]["id"]
    elsewhere = _room(client, project, "别处")
    earlier = open_turn(
        client, tmp_path / "elsewhere", elsewhere, author="alice", content=SAID
    )
    earlier.finish()
    room = _room(client, project)
    turn = open_turn(client, tmp_path, room, author="alice", content=SAID)
    return turn, _message(client, room), _message(client, elsewhere)


def test_a_quoted_message_of_this_conversation_is_kept_with_who_said_it(
    client, tmp_path
):
    turn, here, _ = _setup(client, tmp_path)
    try:
        made = turn.memory(**_note(source_ref=here, quote="周末没人值班"))
        read = turn.memory(action="read", scope="team", name="no-friday-deploys")
    finally:
        turn.finish()

    assert made.status_code == 200, made.text
    [source] = read.json()["data"]["provenance"]["sources"]
    assert (source["id"], source["author"], source["quote"]) == (
        here,
        "alice",
        "周末没人值班",
    )


def test_a_message_of_another_conversation_is_refused(client, tmp_path):
    turn, _, elsewhere = _setup(client, tmp_path)
    try:
        refused = turn.memory(**_note(source_ref=elsewhere, quote="周末没人值班"))
        read = turn.memory(action="read", scope="team", name="no-friday-deploys")
    finally:
        turn.finish()

    assert refused.status_code == 422, refused.text
    assert read.status_code == 404, read.text


def test_a_quote_the_message_does_not_say_is_refused(client, tmp_path):
    turn, here, _ = _setup(client, tmp_path)
    try:
        refused = turn.memory(**_note(source_ref=here, quote="周五照常发布"))
        read = turn.memory(action="read", scope="team", name="no-friday-deploys")
    finally:
        turn.finish()

    assert refused.status_code == 422, refused.text
    assert read.status_code == 404, read.text
