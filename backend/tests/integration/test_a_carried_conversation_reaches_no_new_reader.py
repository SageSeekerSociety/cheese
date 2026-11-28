"""A conversation is carried only where nobody new can read it.

The deployment's session host is trusted with every member's content: any
conversation may move onto it. Off it, a conversation moves only between two
computers that are both one person's own: enrolled into that person's personal
team and handed to no agent to run on without isolation. Who enrolled a
computer decides nothing: one account can enroll the session host, a team's
computer and its own laptop, and none of what a session on the first two was
given is that account's to read.
"""

import uuid

import pytest

from app.core.config import settings
from app.domain.agent import session_carry
from app.domain.agent_session.services import AgentSessionService
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.topic.models import Topic
from tests.integration.conftest import (
    post_project,
    registered,
    session_auth_headers,
    shared_team_of,
)
from tests.support.devices import enrollment_team

CENTER = "center"


async def _enrolled(db, owner_id: int, name: str, *, team_id: int | None = None):
    devices = sql_device_service(db)
    device = await devices.approve(
        await devices.start(name),
        owner_user_id=owner_id,
        supply=Supply.self_hosted,
        team_id=team_id or await enrollment_team(devices, owner_id),
    )
    return device.device_id


@pytest.fixture
def alice_machines(client, monkeypatch):
    """Alice enrolled the deployment's session host, two laptops of her own,
    and a computer of a team she runs; the session host is ``CENTER``."""
    project = post_project(client, json={"name": "Hers"}, owner="alice").json()["data"]

    async def enroll():
        async with client.test_factory() as db:
            alice = await registered(db, "alice")
            bob = await registered(db, "bob")
            team = await shared_team_of(db, project["id"], joiner_user_id=bob)
            machines = {
                "center": await _enrolled(db, alice, "deployment session host"),
                "laptop": await _enrolled(db, alice, "laptop"),
                "other_laptop": await _enrolled(db, alice, "other laptop"),
                "team": await _enrolled(db, alice, "team box", team_id=team),
                "bobs": await _enrolled(db, bob, "bob's laptop"),
            }
            await db.commit()
            return machines

    machines = client.portal.call(enroll)
    monkeypatch.setattr(settings, "agent_session_device_id", machines["center"])
    return machines


def _allows(client, origin: str, target: str) -> bool:
    async def ask():
        async with client.test_factory() as db:
            return await session_carry.exposure_allows(db, origin, target)

    return client.portal.call(ask)


def test_the_session_hosts_conversation_does_not_reach_a_laptop_its_enroller_owns(
    client, alice_machines
):
    assert not _allows(client, alice_machines["center"], alice_machines["laptop"])


def test_a_team_computers_conversation_does_not_reach_its_enrollers_laptop(
    client, alice_machines
):
    assert not _allows(client, alice_machines["team"], alice_machines["laptop"])


def test_a_conversation_moves_between_two_computers_of_ones_own(client, alice_machines):
    assert _allows(client, alice_machines["laptop"], alice_machines["other_laptop"])


def test_a_conversation_does_not_move_to_someone_elses_computer(client, alice_machines):
    assert not _allows(client, alice_machines["laptop"], alice_machines["bobs"])


@pytest.mark.parametrize("origin", ["laptop", "team", "bobs"])
def test_any_conversation_moves_onto_the_session_host(client, alice_machines, origin):
    assert _allows(client, alice_machines[origin], alice_machines["center"])


def test_a_machine_holding_only_a_model_login_is_nobodys_own_computer(
    client, alice_machines
):
    """A model-credential host has no device row: nothing says whose it is."""
    login_only = f"host-{uuid.uuid4().hex[:8]}"

    assert not _allows(client, alice_machines["laptop"], login_only)
    assert not _allows(client, login_only, alice_machines["laptop"])


def test_a_laptop_handed_to_agents_to_run_on_is_not_ones_own_any_more(
    client, alice_machines
):
    """Alice made her laptop an agent's self-hosted environment: that agent's
    commands run there without isolation, and can read what is on its disk."""
    project = post_project(client, json={"name": "Shared"}, owner="alice").json()[
        "data"
    ]
    room = client.post(
        "/topics",
        json={"project_id": project["id"], "title": "Work"},
        headers=session_auth_headers("alice"),
    ).json()["data"]

    async def hand_over():
        async with client.test_factory() as db:
            topic = await db.get(Topic, uuid.UUID(room["id"]))
            await AgentSessionService(db).set_environment(
                topic.id,
                "cheese",
                {"kind": "self_hosted", "device_id": alice_machines["laptop"]},
                chosen_by=None,
            )
            await db.commit()

    client.portal.call(hand_over)

    assert not _allows(client, alice_machines["laptop"], alice_machines["other_laptop"])
    assert not _allows(client, alice_machines["other_laptop"], alice_machines["laptop"])


def test_a_conversation_stays_on_the_computer_it_was_on_in_a_reopened_room(
    client, alice_machines
):
    """A room reopened in a new generation on the same computer: whoever can
    read that computer read the conversation already."""
    assert _allows(client, alice_machines["team"], alice_machines["team"])
