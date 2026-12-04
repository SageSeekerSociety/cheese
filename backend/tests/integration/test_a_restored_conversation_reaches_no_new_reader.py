"""A conversation is laid down only where nobody new can read it.

The deployment's session host is trusted with every member's content: any
conversation may land on it. Within one computer, as when a room is reopened
in a new generation, nobody new reads it either. A channel's or a task's
conversation lands on the computer holding the subscription login its
teammate runs on: the team subscription's computer is the team's, chosen by
its administrator, and an assistant's runs on its owner's own subscription on
its owner's computer, which everyone in the channel already accepts (owner
rulings 2026-11-30). Between two computers that are both one person's own,
only that person reads either. Nothing else: not a private chat onto a
subscription's computer, not a private chat from the session host onto any
computer, not from the session host, a team's computer or another person's
computer onto anyone's but by a subscription. Who enrolled a
computer does not decide it alone: one account can enroll the session host, a
team's computer and its own laptops, and a laptop an environment hands to
agents to run on is no longer only its owner's.
"""

import uuid
from datetime import UTC, datetime

import pytest

from app.core.config import settings
from app.domain.agent import session_restore
from app.domain.agent.harness import SessionRef
from app.domain.agent_instance.models import AgentInstance, OwnAgent
from app.domain.agent_session.services import AgentSessionService
from app.domain.device.models import DeviceClaudeLoginRow, ModelCredentialHost
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.team.services import team_service
from app.domain.topic.models import new_private_chat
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


def _login(db, host: str, *, team_id: int, owner_user_id: int | None, by: int):
    """A subscription logged in on ``host``: the team's when it has no
    owner, else that member's own."""
    login = DeviceClaudeLoginRow(
        host_id=host,
        owner_user_id=owner_user_id,
        logged_in_by_user_id=by,
        team_id=team_id,
        installed=True,
        logged_in=True,
        checked_at=datetime.now(UTC),
    )
    db.add(login)
    return login


async def _teammate(db, project: str, adder: int, login: DeviceClaudeLoginRow) -> str:
    """A teammate ``adder`` added to the project on ``login``; its session
    handle."""
    await db.flush()
    instance = AgentInstance(
        project_id=uuid.UUID(project),
        handle=f"own-{uuid.uuid4().hex[:8]}",
        configuration={},
        display_name="Claude Code",
    )
    db.add(instance)
    await db.flush()
    db.add(
        OwnAgent(
            instance_id=instance.id,
            owner_user_id=adder,
            harness="claude-code",
            login_id=login.id,
        )
    )
    return instance.handle


@pytest.fixture
def alice_machines(client, monkeypatch):
    """Alice enrolled the deployment's session host, two laptops of her own,
    a computer of a team she runs, and has a model login on a host she never
    enrolled; Bob has a laptop of his own, with his own subscription on it.
    Bob logged the team's subscription in on a computer that holds nothing
    else, and another team's on one more. The project seats the project's own
    agent, a teammate on the team's subscription, Bob's assistant on his own,
    a teammate of Alice's on Bob's own, and one on the other team's."""
    project = post_project(client, json={"name": "Hers"}, owner="alice").json()["data"]
    channel = client.post(
        "/topics",
        json={"project_id": project["id"], "title": "Ours"},
        headers=session_auth_headers("alice"),
    ).json()["data"]

    async def enroll():
        async with client.test_factory() as db:
            alice = await registered(db, "alice")
            bob = await registered(db, "bob")
            team = await shared_team_of(db, project["id"], joiner_user_id=bob)
            elsewhere = await enrollment_team(sql_device_service(db), bob)
            machines = {
                "center": await _enrolled(db, alice, "deployment session host"),
                "laptop": await _enrolled(db, alice, "laptop"),
                "other_laptop": await _enrolled(db, alice, "other laptop"),
                "team": await _enrolled(db, alice, "team box", team_id=team),
                "bobs": await _enrolled(db, bob, "bob's laptop"),
                "login_only": "alices-login-host",
                "team_login": "team-login-host",
                "elsewhere_login": "elsewhere-login-host",
            }
            for host in (
                "alices-login-host",
                "team-login-host",
                "elsewhere-login-host",
                # Bob's laptop's connection record, holding his subscription.
                machines["bobs"],
            ):
                db.add(ModelCredentialHost(id=host, name=host))
            await db.flush()
            _login(
                db,
                "alices-login-host",
                owner_user_id=alice,
                team_id=(await team_service(db).ensure_personal_team(alice)).id,
                by=alice,
            )
            bobs_own = _login(
                db, machines["bobs"], owner_user_id=bob, team_id=team, by=bob
            )
            seats = {
                "team_mate": await _teammate(
                    db,
                    project["id"],
                    alice,
                    _login(
                        db, "team-login-host", owner_user_id=None, team_id=team, by=bob
                    ),
                ),
                "assistant": await _teammate(db, project["id"], bob, bobs_own),
                # Alice's teammate seated on Bob's own subscription.
                "borrowed_mate": await _teammate(db, project["id"], alice, bobs_own),
                "elsewhere_mate": await _teammate(
                    db,
                    project["id"],
                    bob,
                    _login(
                        db,
                        "elsewhere-login-host",
                        owner_user_id=None,
                        team_id=elsewhere,
                        by=bob,
                    ),
                ),
            }
            private = new_private_chat(
                project_id=uuid.UUID(project["id"]), title="Alice", created_by="alice"
            )
            db.add(private)
            await db.commit()
            return machines, seats, private.id

    machines, seats, private = client.portal.call(enroll)
    monkeypatch.setattr(settings, "agent_session_device_id", machines["center"])
    machines["project"] = project["id"]
    machines["channel"] = channel["id"]
    machines["private"] = str(private)
    machines.update(seats)
    return machines


def _session(machines, seat: str = "cheese", *, room: str = "channel", task=False):
    """``seat``'s conversation in ``room`` (the channel's line, or a task's in
    it)."""
    return SessionRef(
        uuid.UUID(machines["project"]),
        uuid.UUID(machines[room]),
        machines.get(seat, seat),
        harness="claude-code",
        inner_id=uuid.uuid4() if task else None,
    )


def _allows(client, machines, origin: str, target: str, session=None, **kwargs):
    """Whether ``session``'s conversation (the project's own agent's in the
    channel, unless named) on computer ``origin`` may land on ``target``."""

    async def ask():
        async with client.test_factory() as db:
            return await session_restore.may_land(
                db,
                session or _session(machines),
                machines.get(origin, origin),
                machines.get(target, target),
                **kwargs,
            )

    return client.portal.call(ask)


def test_the_session_hosts_conversation_does_not_reach_a_laptop_its_enroller_owns(
    client, alice_machines
):
    assert not _allows(client, alice_machines, "center", "laptop")


def test_a_team_computers_conversation_does_not_reach_its_enrollers_laptop(
    client, alice_machines
):
    assert not _allows(client, alice_machines, "team", "laptop")


def test_a_conversation_goes_on_between_two_laptops_of_one_person(
    client, alice_machines
):
    assert _allows(client, alice_machines, "laptop", "other_laptop")
    assert _allows(client, alice_machines, "other_laptop", "laptop")


def test_a_conversation_does_not_move_to_someone_elses_computer(client, alice_machines):
    assert not _allows(client, alice_machines, "laptop", "bobs")
    assert not _allows(client, alice_machines, "bobs", "laptop")


def test_a_host_with_only_a_model_login_is_nobodys_own(client, alice_machines):
    assert not _allows(client, alice_machines, "laptop", "login_only")
    assert not _allows(client, alice_machines, "login_only", "laptop")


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

    assert not _allows(client, alice_machines, "other_laptop", laptop)
    assert not _allows(client, alice_machines, laptop, "other_laptop")


@pytest.mark.parametrize("origin", ["laptop", "team", "bobs", "login_only"])
def test_any_conversation_lands_on_the_session_host(client, alice_machines, origin):
    assert _allows(client, alice_machines, origin, "center")


def test_a_conversation_stays_on_the_computer_it_was_on_in_a_reopened_room(
    client, alice_machines
):
    """A room reopened in a new generation on the same computer: whoever can
    read that computer read the conversation already."""
    assert _allows(client, alice_machines, "team", "team")


def test_a_former_session_hosts_conversation_does_not_reach_its_enrollers_laptop(
    client, alice_machines, monkeypatch
):
    """The deployment moved its session host. A conversation that ran on the
    old one was handed every member's content, and stays everyone's: it does
    not land on a laptop of whoever enrolled the old host, which now counts as
    their own computer."""
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")

    assert not _allows(
        client, alice_machines, "laptop", "other_laptop", from_session_host=True
    )
    # The same two laptops, the conversation never on the session host.
    assert _allows(client, alice_machines, "laptop", "other_laptop")


def test_a_conversation_not_known_to_have_kept_off_the_session_host_stays_put(
    client, alice_machines, monkeypatch
):
    """Its row was written before the platform recorded whether it ran on the
    session host (None), and the deployment has moved its session host since:
    it may have been handed every member's content, so it lands only on the
    session host or the computer it was on."""
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")

    def ask(origin, target):
        return _allows(client, alice_machines, origin, target, from_session_host=None)

    assert not ask("center", "laptop")
    assert not ask("laptop", "other_laptop")
    assert ask("center", "new-session-host")
    assert ask("center", "center")


@pytest.mark.parametrize("task", [False, True], ids=["channel", "task"])
@pytest.mark.parametrize("origin", ["center", "laptop", "team"])
def test_a_channel_conversation_lands_on_its_team_subscriptions_computer(
    client, alice_machines, origin, task
):
    """A teammate on the team's subscription, in a channel or a task: the
    computer that subscription is stored on is the team's, chosen by its
    administrator, so the conversation goes on there from wherever it ran,
    the session host included."""
    session = _session(alice_machines, "team_mate", task=task)

    assert _allows(
        client, alice_machines, origin, "team_login", session, from_session_host=None
    )
    assert _allows(client, alice_machines, origin, "team_login", session)


def test_a_team_subscriptions_conversation_lands_on_no_other_computer(
    client, alice_machines
):
    """The same teammate's channel conversation does not go onto a computer
    that does not hold its subscription: not someone's laptop, not a
    computer of the team."""
    session = _session(alice_machines, "team_mate")

    assert not _allows(client, alice_machines, "laptop", "bobs", session)
    assert not _allows(
        client, alice_machines, "center", "team", session, from_session_host=True
    )


def test_a_private_chat_does_not_land_on_its_team_subscriptions_computer(
    client, alice_machines
):
    """Alice's private chat with that teammate carried her whole private
    memory on the session host: the team's computer is not hers, so it starts
    a new conversation there."""
    session = _session(alice_machines, "team_mate", room="private")

    assert not _allows(
        client, alice_machines, "center", "team_login", session, from_session_host=True
    )
    assert not _allows(client, alice_machines, "laptop", "team_login", session)


@pytest.mark.parametrize("task", [False, True], ids=["channel", "task"])
@pytest.mark.parametrize("origin", ["center", "laptop", "team"])
def test_an_assistants_conversation_lands_on_its_owners_computer(
    client, alice_machines, origin, task
):
    """Bob's assistant runs on his own subscription, stored on his laptop.
    Everyone in the channel already accepts that it runs there, so its
    channel or task conversation goes on there from wherever it ran, the
    session host included."""
    session = _session(alice_machines, "assistant", task=task)

    assert _allows(
        client, alice_machines, origin, "bobs", session, from_session_host=True
    )
    assert _allows(
        client, alice_machines, origin, "bobs", session, from_session_host=None
    )
    assert _allows(client, alice_machines, origin, "bobs", session)


def test_an_assistants_conversation_lands_on_no_other_computer(client, alice_machines):
    """The same assistant's channel conversation does not go onto a computer
    that does not hold its subscription: not another member's laptop, not a
    computer of the team, not one holding the team's subscription."""
    session = _session(alice_machines, "assistant")

    for target in ("laptop", "team", "team_login"):
        assert not _allows(
            client, alice_machines, "center", target, session, from_session_host=True
        )
        assert not _allows(client, alice_machines, "bobs", target, session)


def test_a_private_chat_with_an_assistant_does_not_land_on_its_owners_computer(
    client, alice_machines
):
    """Alice's private chat with Bob's assistant carried her whole private
    memory on the session host: Bob's laptop is not hers, so it starts a new
    conversation there."""
    session = _session(alice_machines, "assistant", room="private")

    assert not _allows(
        client, alice_machines, "center", "bobs", session, from_session_host=True
    )
    assert not _allows(client, alice_machines, "laptop", "bobs", session)


def test_only_its_owners_teammate_takes_a_conversation_to_a_personal_subscription(
    client, alice_machines
):
    """A teammate of Alice's seated on Bob's own subscription is no assistant
    of Bob's: its channel conversation does not go onto his laptop."""
    session = _session(alice_machines, "borrowed_mate")

    assert not _allows(
        client, alice_machines, "center", "bobs", session, from_session_host=True
    )
    assert not _allows(client, alice_machines, "laptop", "bobs", session)


def test_a_conversation_does_not_land_on_another_teams_subscription(
    client, alice_machines
):
    """A teammate seated on a subscription of a team the project is not in:
    that computer is no computer of this project's team."""
    session = _session(alice_machines, "elsewhere_mate")

    assert not _allows(client, alice_machines, "laptop", "elsewhere_login", session)


def test_only_the_teammate_on_it_takes_its_conversation_to_a_team_subscription(
    client, alice_machines
):
    """The project's own agent runs on no subscription: the computer holding
    the team's is not where its conversation goes."""
    assert not _allows(
        client, alice_machines, "laptop", "team_login", from_session_host=False
    )
