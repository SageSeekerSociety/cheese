"""A conversation is carried only where nobody new can read it.

The deployment's session host is trusted with every member's content: any
conversation may move onto it. Within one computer, as when a room is reopened
in a new generation, nobody new reads it either. Nothing else is carried: not
from the session host, a team's computer or one person's laptop onto anyone's
computer. Who enrolled a computer decides nothing: one account can enroll the
session host, a team's computer and its own laptops.
"""

import pytest

from app.core.config import settings
from app.domain.agent import session_carry
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from tests.integration.conftest import (
    post_project,
    registered,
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


def _allows(origin: str, target: str) -> bool:
    return session_carry.exposure_allows(origin, target)


def test_the_session_hosts_conversation_does_not_reach_a_laptop_its_enroller_owns(
    alice_machines,
):
    assert not _allows(alice_machines["center"], alice_machines["laptop"])


def test_a_team_computers_conversation_does_not_reach_its_enrollers_laptop(
    alice_machines,
):
    assert not _allows(alice_machines["team"], alice_machines["laptop"])


def test_a_conversation_does_not_move_between_two_laptops_of_one_person(
    alice_machines,
):
    """Who reads a laptop's disk is not settled by who enrolled it."""
    assert not _allows(alice_machines["laptop"], alice_machines["other_laptop"])


def test_a_conversation_does_not_move_to_someone_elses_computer(alice_machines):
    assert not _allows(alice_machines["laptop"], alice_machines["bobs"])


@pytest.mark.parametrize("origin", ["laptop", "team", "bobs"])
def test_any_conversation_moves_onto_the_session_host(alice_machines, origin):
    assert _allows(alice_machines[origin], alice_machines["center"])


def test_a_former_session_host_does_not_become_a_way_onto_a_laptop(
    alice_machines, monkeypatch
):
    """The deployment moved its session host: the conversations the old one
    held are still everyone's, and do not go to the laptop of whoever
    enrolled it."""
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")
    assert not _allows(alice_machines["center"], alice_machines["other_laptop"])


def test_a_conversation_stays_on_the_computer_it_was_on_in_a_reopened_room(
    alice_machines,
):
    """A room reopened in a new generation on the same computer: whoever can
    read that computer read the conversation already."""
    assert _allows(alice_machines["team"], alice_machines["team"])
