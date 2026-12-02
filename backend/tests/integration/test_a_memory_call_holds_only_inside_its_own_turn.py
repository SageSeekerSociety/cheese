"""`cheese_memory` acts only for the turn the session is working on right now:
the session's own credential, from the launch the turn was handed to, on the
host it was handed to, while the turn is open. A credential lasts the whole
session; what it may reach in memory is decided per turn, so the credential
alone reaches nothing.

The endpoint is new with the memory tool (no earlier revision had it), so
these were never red against main: they are first-version behaviour tests.
"""

import pytest

from app.core import credentials
from app.core.credentials import Kind
from app.core.sandbox_auth import (
    for_a_machine,
    mint_environment_credential,
    scoped_token_claims,
)
from app.domain.agent.harness.channel import mint_session_token
from app.domain.room_task.progress import RUN_HEADER
from tests.integration.conftest import post_project, session_auth_headers
from tests.support.environments import remember_place
from tests.support.memory_turns import open_turn, remember

SECRET = "release-freeze-plan"


def _room(client) -> tuple[str, str]:
    project = post_project(client, {"name": "M"}, owner="alice").json()["data"]
    room = client.post(
        "/topics",
        json={"project_id": project["id"], "title": "发布"},
        headers=session_auth_headers("alice"),
    ).json()["data"]["id"]
    remember(client, project["id"], name=SECRET, body="周五之后不合并非关键 PR")
    return project["id"], room


def _read(turn, headers=None):
    return turn.memory(headers, action="read", scope="team", name=SECRET)


def test_the_open_turn_reads_its_project_memory(client, tmp_path):
    _, room = _room(client)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        read = _read(turn)
        assert read.status_code == 200, read.text
        assert read.json()["data"]["body"] == "周五之后不合并非关键 PR"
        assert read.json()["data"]["resolved_scope"] == "team"
        assert read.json()["data"]["resolved_owner"] is None
    finally:
        turn.finish()


def test_a_call_after_the_turn_ended_is_refused(client, tmp_path):
    _, room = _room(client)
    turn = open_turn(client, tmp_path, room, author="alice")
    headers = turn.headers()
    turn.finish()

    late = _read(turn, headers)

    assert late.status_code == 403, late.text
    assert SECRET not in late.text


def test_a_call_from_another_launch_of_the_seat_is_refused(client, tmp_path):
    """The seat's earlier (or later) runner holds the same credential; it is
    not the run this turn was handed to."""
    _, room = _room(client)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        other = _read(turn, turn.headers(epoch=turn.epoch + 1))
        unnamed = _read(
            turn,
            {k: v for k, v in turn.headers().items() if k != RUN_HEADER},
        )
    finally:
        turn.finish()

    assert other.status_code == 403, other.text
    assert unnamed.status_code == 403, unnamed.text


def test_a_credential_from_an_earlier_launch_of_the_seat_is_refused(client, tmp_path):
    """Whoever kept the credential an earlier launch of the seat was handed —
    the computer the session has since left — cannot call with it, even
    naming the run this turn was handed to."""
    _, room = _room(client)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        current = turn.headers()
        claims = scoped_token_claims(current["Authorization"].removeprefix("Bearer "))
        assert claims is not None
        earlier = credentials.mint(
            Kind.AGENT, {**claims, "iat": claims["iat"] - 3600}
        )
        refused = _read(turn, {**current, "Authorization": f"Bearer {earlier}"})
        taken = _read(turn, current)
    finally:
        turn.finish()

    assert refused.status_code == 403, refused.text
    assert taken.status_code == 200, taken.text


def test_a_call_after_the_session_moved_to_another_host_is_refused(client, tmp_path):
    _, room = _room(client)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:

        async def moved():
            from sqlalchemy import select

            from app.domain.agent_session.models import AgentSession

            async with client.test_request_factory() as db:
                row = await db.scalar(
                    select(AgentSession).where(
                        AgentSession.conversation_id == turn.screen.working[0]
                    )
                )
                await remember_place(
                    db,
                    conversation_id=row.conversation_id,
                    agent_handle=row.agent_handle,
                    harness=row.harness,
                    runtime_location={
                        "device_id": "another-host",
                        "channel": "stub-session",
                        "resource_id": turn.conversation_id,
                    },
                )
                await db.commit()

        client.portal.call(moved)
        refused = _read(turn)
    finally:
        turn.finish()

    assert refused.status_code == 403, refused.text
    assert SECRET not in refused.text


def test_a_credential_handed_to_an_execution_machine_is_refused(client, tmp_path):
    project, room = _room(client)
    turn = open_turn(client, tmp_path, room, author="alice")
    run = turn.headers()[RUN_HEADER]
    session = mint_session_token(project, room, turn.seat)
    machine = for_a_machine(session)
    environment = mint_environment_credential(
        project_id=project,
        conversation_id=room,
        resource_id=room,
        environment_id="env-1",
        lease_generation="1",
        scratch=False,
    )
    try:
        answers = [
            _read(turn, {"Authorization": f"Bearer {token}", RUN_HEADER: run})
            for token in (machine, environment)
        ]
    finally:
        turn.finish()

    # The machine's copy is turned away by the credential layer before any
    # route (401); the environment's by the memory route itself (403).
    for answer in answers:
        assert answer.status_code in (401, 403), answer.text
        assert SECRET not in answer.text


def test_a_persons_own_credential_is_refused(client, tmp_path):
    _, room = _room(client)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        person = _read(
            turn,
            {**session_auth_headers("alice"), RUN_HEADER: turn.headers()[RUN_HEADER]},
        )
    finally:
        turn.finish()

    assert person.status_code == 403, person.text


def test_a_seat_with_no_open_turn_is_refused(client):
    """The seat's credential, with no turn ever started for it."""
    project, room = _room(client)
    headers = {
        "Authorization": f"Bearer {mint_session_token(project, room, 'cheese')}",
        RUN_HEADER: "claude-code/1/1",
    }

    refused = client.post(
        f"/topics/{room}/memory/agent",
        json={"action": "read", "scope": "team", "name": SECRET},
        headers=headers,
    )

    assert refused.status_code == 403, refused.text
    assert SECRET not in refused.text


@pytest.mark.parametrize("scope", [None, "", "all"])
def test_a_call_names_exactly_one_scope(client, tmp_path, scope):
    """No call reaches both the team's memory and a person's at once."""
    _, room = _room(client)
    turn = open_turn(client, tmp_path, room, author="alice")
    call = {"action": "list"}
    if scope is not None:
        call["scope"] = scope
    try:
        refused = turn.memory(**call)
    finally:
        turn.finish()

    assert refused.status_code in (400, 422), refused.text
    assert SECRET not in refused.text
