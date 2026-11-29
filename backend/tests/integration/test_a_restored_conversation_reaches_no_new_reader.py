"""A conversation is laid down only where nobody new can read it.

The deployment's session host is trusted with every member's content: any
conversation may land on it. Within one computer, as when a room is reopened
in a new generation, nobody new reads it either. Between two computers that
are both one person's own, only that person reads either. Nothing else: not
from the session host, a team's computer or another person's computer onto
anyone's. Who enrolled a computer does not decide it alone: one account can
enroll the session host, a team's computer and its own laptops, and a laptop
an environment hands to agents to run on is no longer only its owner's.
"""

import uuid
from datetime import UTC, datetime

import pytest

from app.core.config import settings
from app.domain.agent import session_restore
from app.domain.agent_session.services import AgentSessionService
from app.domain.device.models import DeviceClaudeLoginRow, ModelCredentialHost
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.team.services import team_service
from tests.integration.conftest import (
    post_project,
    registered,
    session_auth_headers,
    shared_team_of,
)
from tests.support.devices import enrollment_team
from tests.support.environments import give_environment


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
    a computer of a team she runs, and has a model login on a host she never
    enrolled; Bob has a laptop of his own."""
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
                "login_only": "alices-login-host",
            }
            db.add(ModelCredentialHost(id="alices-login-host", name="login host"))
            await db.flush()
            db.add(
                DeviceClaudeLoginRow(
                    host_id="alices-login-host",
                    owner_user_id=alice,
                    team_id=(await team_service(db).ensure_personal_team(alice)).id,
                    installed=True,
                    logged_in=True,
                    checked_at=datetime.now(UTC),
                )
            )
            await db.commit()
            return machines

    machines = client.portal.call(enroll)
    monkeypatch.setattr(settings, "agent_session_device_id", machines["center"])
    machines["project"] = project["id"]
    return machines


def _allows(client, origin: str, target: str) -> bool:
    async def ask():
        async with client.test_factory() as db:
            return await session_restore.may_land(db, origin, target)

    return client.portal.call(ask)


def test_the_session_hosts_conversation_does_not_reach_a_laptop_its_enroller_owns(
    client, alice_machines
):
    assert not _allows(client, alice_machines["center"], alice_machines["laptop"])


def test_a_team_computers_conversation_does_not_reach_its_enrollers_laptop(
    client, alice_machines
):
    assert not _allows(client, alice_machines["team"], alice_machines["laptop"])


def test_a_conversation_goes_on_between_two_laptops_of_one_person(
    client, alice_machines
):
    assert _allows(client, alice_machines["laptop"], alice_machines["other_laptop"])
    assert _allows(client, alice_machines["other_laptop"], alice_machines["laptop"])


def test_a_conversation_does_not_move_to_someone_elses_computer(client, alice_machines):
    assert not _allows(client, alice_machines["laptop"], alice_machines["bobs"])
    assert not _allows(client, alice_machines["bobs"], alice_machines["laptop"])


def test_a_host_with_only_a_model_login_is_nobodys_own(client, alice_machines):
    assert not _allows(client, alice_machines["laptop"], alice_machines["login_only"])
    assert not _allows(client, alice_machines["login_only"], alice_machines["laptop"])


def test_a_laptop_an_agent_works_on_without_isolation_is_not_its_owners_alone(
    client, alice_machines
):
    """Alice's laptop is the self-hosted environment an agent in her project
    is attached to now: that agent reads what is left on its disk, so neither
    of her laptops hands a conversation to or takes one from it."""
    project = alice_machines["project"]
    laptop = alice_machines["laptop"]
    topic = client.post(
        "/topics",
        json={"project_id": project, "title": "On the laptop"},
        headers=session_auth_headers("alice"),
    ).json()["data"]

    async def attach():
        async with client.test_factory() as db:
            row = await AgentSessionService(db).ensure(
                uuid.UUID(topic["id"]), "cheese", harness="claude-code"
            )
            await give_environment(
                db,
                row,
                {"device_id": laptop, "status": "ready"},
                choice={"kind": "self_hosted", "device_id": laptop},
            )
            await db.commit()

    client.portal.call(attach)

    assert not _allows(client, alice_machines["other_laptop"], laptop)
    assert not _allows(client, laptop, alice_machines["other_laptop"])


@pytest.mark.parametrize("origin", ["laptop", "team", "bobs", "login_only"])
def test_any_conversation_lands_on_the_session_host(client, alice_machines, origin):
    assert _allows(client, alice_machines[origin], alice_machines["center"])


def test_a_conversation_stays_on_the_computer_it_was_on_in_a_reopened_room(
    client, alice_machines
):
    """A room reopened in a new generation on the same computer: whoever can
    read that computer read the conversation already."""
    assert _allows(client, alice_machines["team"], alice_machines["team"])


def test_a_former_session_hosts_conversation_does_not_reach_its_enrollers_laptop(
    client, alice_machines, monkeypatch
):
    """The deployment moved its session host. A conversation that ran on the
    old one was handed every member's content, and stays everyone's: it does
    not land on a laptop of whoever enrolled the old host, which now counts as
    their own computer."""
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")

    async def ask(**kwargs):
        async with client.test_factory() as db:
            return await session_restore.may_land(
                db, alice_machines["laptop"], alice_machines["other_laptop"], **kwargs
            )

    assert not client.portal.call(lambda: ask(from_session_host=True))
    # The same two laptops, the conversation never on the session host.
    assert client.portal.call(ask)


def test_a_conversation_not_known_to_have_kept_off_the_session_host_stays_put(
    client, alice_machines, monkeypatch
):
    """Its row was written before the platform recorded whether it ran on the
    session host (None), and the deployment has moved its session host since:
    it may have been handed every member's content, so it lands only on the
    session host or the computer it was on."""
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")
    old_host, laptop = alice_machines["center"], alice_machines["laptop"]

    async def ask(origin, target):
        async with client.test_factory() as db:
            return await session_restore.may_land(
                db, origin, target, from_session_host=None
            )

    assert not client.portal.call(lambda: ask(old_host, laptop))
    assert not client.portal.call(lambda: ask(laptop, alice_machines["other_laptop"]))
    assert client.portal.call(lambda: ask(old_host, "new-session-host"))
    assert client.portal.call(lambda: ask(old_host, old_host))
