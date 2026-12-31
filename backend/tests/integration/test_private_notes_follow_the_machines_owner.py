"""A member's own agent runs its session on the computer its subscription is
stored on, and the person who reads that computer's disk is the only one
whose private notes the session may carry
(docs/plans/2026-11-29-execution-machines-and-subscriptions.md §5): the
execution machine's owner when the computer is enrolled as one, else whoever
logged in the subscription — not whoever added the agent to the project."""

import uuid

from sqlalchemy import select

from app.domain.agent.harness.claude_code import owner_login
from app.domain.agent.turn_speakers import private_memory_for, talk_notes_for
from app.domain.agent_instance.models import AgentInstance, OwnAgent
from app.domain.user.models import User
from tests.integration.conftest import session_auth_headers
from tests.integration.test_team_model_connections import setup_team


def _logged_in(client, team: int, who: str, *, computer: str, token: str = ""):
    """``who`` logs a team subscription in on a computer (`cheesehost claude
    login --ticket`), carrying that computer's token when it has one, and the
    computer reports it logged in."""
    start = client.post(
        f"/connector/teams/{team}/claude-login", headers=session_auth_headers(who)
    ).json()
    registered = client.post(
        "/connector/model-login/register",
        json={
            "ticket": start["ticket"],
            "transport_token": token,
            "computer_name": computer,
        },
    )
    assert registered.status_code == 200, registered.text
    login = registered.json()

    async def report():
        async with client.test_factory() as db:
            await owner_login.remember(
                db,
                login["device_id"],
                [
                    owner_login.ClaudeLogin(
                        installed=True,
                        logged_in=True,
                        auth_method="claude.ai",
                        subscription_type="max",
                        local_id=login["login_id"],
                    )
                ],
            )
            await db.commit()

    client.portal.call(report)
    return login


def _added_by(client, project: str, adder: str, login_id: str) -> uuid.UUID:
    """``adder`` adds an own agent on that subscription to the project."""

    async def add():
        async with client.test_factory() as db:
            person = await db.scalar(select(User).where(User.username == adder))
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
                    owner_user_id=person.id,
                    harness="claude-code",
                    login_id=login_id,
                )
            )
            await db.commit()
            return instance.id

    return client.portal.call(add)


def _carried(client, instance: uuid.UUID) -> dict:
    async def ask():
        async with client.test_factory() as db:
            return {
                "private": {
                    who: await private_memory_for(db, instance, private_owner=who)
                    for who in ("alice", "bob", "carol")
                },
                "talk": await talk_notes_for(db, instance, ["alice", "bob", "carol"]),
            }

    return client.portal.call(ask)


def test_on_a_computer_that_only_stores_subscriptions_it_carries_the_notes_of_who_logged_in(
    client,
):
    """Bob logs a team subscription in on his laptop, which is no execution
    machine; Carol adds an own agent on it. Bob's private chat carries his
    notes; Carol's and Alice's carry none, and a shared place only Bob's."""
    project, team, _device, _login = setup_team(client)
    login = _logged_in(client, team, "bob", computer="bobs-laptop")
    assert login["credential_host"] is True

    carried = _carried(client, _added_by(client, project, "carol", login["login_id"]))

    assert carried == {
        "private": {"alice": None, "bob": "bob", "carol": None},
        "talk": ["bob"],
    }


def test_on_an_execution_machine_it_carries_its_owners_notes(client):
    """Alice enrolls her machine as an execution machine; Bob logs a team
    subscription in on it, and Carol adds an own agent on that. The machine
    is Alice's: her notes, nobody else's."""
    from tests.conftest import seed_user
    from tests.integration.test_a_removed_machine_is_disconnected import _enroll

    project, team, _device, _login = setup_team(client)
    machine = _enroll(client, seed_user(client, "alice"))

    login = _logged_in(client, team, "bob", computer="lab", token=machine["token"])
    assert login["device_id"] == machine["device_id"]

    carried = _carried(client, _added_by(client, project, "carol", login["login_id"]))

    assert carried == {
        "private": {"alice": "alice", "bob": None, "carol": None},
        "talk": ["alice"],
    }


def test_a_subscription_nobody_is_known_to_have_logged_in_carries_no_ones_notes(
    client,
):
    """A login registered before who logged it in was kept, on a computer that
    is no execution machine, carries nobody's notes."""
    from app.domain.device.models import DeviceClaudeLoginRow

    project, team, _device, _login = setup_team(client)
    login = _logged_in(client, team, "bob", computer="old-laptop")

    async def forget():
        async with client.test_factory() as db:
            row = await db.get(DeviceClaudeLoginRow, login["login_id"])
            row.logged_in_by_user_id = None
            await db.commit()

    client.portal.call(forget)
    carried = _carried(client, _added_by(client, project, "carol", login["login_id"]))

    assert carried == {
        "private": {"alice": None, "bob": None, "carol": None},
        "talk": [],
    }
