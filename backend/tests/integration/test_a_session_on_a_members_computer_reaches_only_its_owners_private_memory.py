"""A session that runs on a member's own computer reaches no private memory
but that member's (plan §2.2, matrix B): whoever reads the computer's disk
reads whatever the session was given. In another person's private chat with
an agent running there, that person's private memory is refused, and nothing
of it is said in the refusal; in the computer owner's own private chat with
the same agent, the owner's is reached.

The memory tool is new, so this could not be red against main.
"""

from tests.integration.conftest import session_auth_headers
from tests.integration.test_private_notes_follow_the_machines_owner import (
    _added_by,
    _logged_in,
)
from tests.integration.test_team_model_connections import setup_team
from tests.support.memory_turns import open_turn, remember

SECRET = "alice-moving-to-berlin"
SECRET_BODY = "她下个月搬去柏林，还没告诉团队"


def _private_chat(client, project, who, agent) -> str:
    found = client.get(
        f"/projects/{project}/private-chat",
        params={"user_handle": who, "agent_handle": agent},
        headers=session_auth_headers(who),
    )
    assert found.status_code == 200, found.text
    return found.json()["data"]["id"]


def test_in_someone_elses_private_chat_their_private_memory_is_refused(
    client, tmp_path
):
    """Bob logged the team subscription in on his laptop; Carol added an agent
    on it. Alice's private chat with that agent runs on Bob's laptop."""
    project, team, _device, _login = setup_team(client)
    project = project["id"] if isinstance(project, dict) else project
    login = _logged_in(client, team, "bob", computer="bobs-laptop")
    instance = _added_by(client, project, "carol", login["login_id"])
    remember(client, project, name=SECRET, body=SECRET_BODY, owner="alice")
    remember(client, project, name="bob-on-call", body="鲍勃这周值班", owner="bob")

    async def handle():
        from app.domain.agent_instance.models import AgentInstance

        async with client.test_request_factory() as db:
            return (await db.get(AgentInstance, instance)).handle

    agent = client.portal.call(handle)

    alices = open_turn(
        client,
        tmp_path / "alice",
        _private_chat(client, project, "alice", agent),
        author="alice",
    )
    try:
        refused = [
            alices.memory(action="list", scope="private"),
            alices.memory(action="read", scope="private", name=SECRET),
            alices.memory(
                action="create",
                scope="private",
                name="alice-new",
                type="user",
                description="新的",
                body="新的一条",
            ),
        ]
        heard = alices.screen.told
    finally:
        alices.finish()

    for answer in refused:
        assert answer.status_code == 403, answer.text
        assert SECRET not in answer.text
        assert SECRET_BODY not in answer.text
    assert SECRET not in heard

    bobs = open_turn(
        client,
        tmp_path / "bob",
        _private_chat(client, project, "bob", agent),
        author="bob",
    )
    try:
        own = bobs.memory(action="read", scope="private", name="bob-on-call")
    finally:
        bobs.finish()
    assert own.status_code == 200, own.text
