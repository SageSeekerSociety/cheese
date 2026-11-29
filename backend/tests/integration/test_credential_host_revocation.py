"""A computer connected only for subscription logins loses its connection with
the last of them, and only when nothing else on the platform uses it."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import select

from app.domain.agent.device_hub import device_hub
from app.domain.agent.harness.claude_code import owner_login
from app.domain.device import credential_host
from app.domain.device.models import DeviceClaudeLoginRow
from app.domain.device.wiring import sql_device_service
from app.domain.environment.models import READY, Environment
from app.domain.topic.models import Topic
from tests.integration.conftest import session_auth_headers
from tests.integration.test_team_model_connections import path, setup_team


def _register(client, team, transport_token: str = "", *, report: bool = True) -> dict:
    """Bob adds a subscription login for the team on a computer, as
    `cheesehost claude login --ticket` does, and (``report``) the computer
    reports it logged in once he has signed in."""
    start = client.post(
        f"/connector/teams/{team}/claude-login", headers=session_auth_headers("bob")
    ).json()
    registered = client.post(
        "/connector/model-login/register",
        json={
            "ticket": start["ticket"],
            "computer_name": "laptop",
            "transport_token": transport_token,
        },
    )
    assert registered.status_code == 200, registered.text
    login = registered.json()
    if not report:
        return login

    async def reported():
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

    client.portal.call(reported)
    return login


def _remove(client, team, login: dict) -> None:
    """「解除」 on 「模型连接」, with the computer offline."""
    response = client.delete(
        f"/connector/teams/{team}/claude-logins/{login['login_id']}",
        headers=session_auth_headers("bob"),
    )
    assert response.status_code == 200, response.text


def _asked_who(client, token: str, *, understands_revoked: bool = True) -> int:
    """What the server answers the connector holding ``token`` when it asks
    whether its credential still stands; one built before revocation existed
    does not say it understands the answer."""
    headers = {"Authorization": f"Bearer {token}"}
    if understands_revoked:
        headers["X-Cheese-Revocable"] = "1"
    return client.get("/connector/device/me", headers=headers).status_code


def _listed(client, team) -> set[str]:
    connections = client.get(path(team), headers=session_auth_headers("bob")).json()
    return {c["id"] for c in connections["connections"]}


def test_removing_the_last_login_revokes_the_computers_connection(client):
    _, team, _, _ = setup_team(client)
    login = _register(client, team)
    assert login["credential_host"] is True
    assert _asked_who(client, login["token"]) == 200

    _remove(client, team, login)

    # Told apart from a token the server simply does not know.
    assert _asked_who(client, login["token"]) == 410
    assert _asked_who(client, "a-token-nobody-issued") == 401
    # An older connector is answered what it already reads as "approve again".
    assert _asked_who(client, login["token"], understands_revoked=False) == 401
    # Its link is turned away, and nothing of it is left on the page.
    response = client.get(
        "/connector/device/running-sessions",
        headers={"Authorization": f"Bearer {login['token']}"},
    )
    assert response.status_code == 401
    assert login["login_id"] not in _listed(client, team)


def test_removing_one_of_two_logins_keeps_the_connection_until_the_other_goes(
    client,
):
    _, team, _, _ = setup_team(client)
    first = _register(client, team)
    second = _register(client, team, transport_token=first["token"])
    assert second["device_id"] == first["device_id"]

    _remove(client, team, first)
    assert _asked_who(client, first["token"]) == 200
    assert second["login_id"] in _listed(client, team)

    _remove(client, team, second)
    assert _asked_who(client, first["token"]) == 410


def _reports(client, device_id: str, *logged_in: dict) -> None:
    """The computer reports only ``logged_in`` logged in: any other login is
    logged out there, or the computer could not say for it this time."""

    async def report():
        async with client.test_factory() as db:
            await owner_login.remember(
                db,
                device_id,
                [
                    owner_login.ClaudeLogin(
                        installed=True,
                        logged_in=True,
                        auth_method="claude.ai",
                        local_id=login["login_id"],
                    )
                    for login in logged_in
                ],
            )
            await db.commit()

    client.portal.call(report)


def _lapse(client, lapsed: dict, kept: dict) -> None:
    _reports(client, lapsed["device_id"], kept)


def _confirmed_long_ago(client, login: dict) -> None:
    async def back():
        async with client.test_factory() as db:
            row = await db.get(DeviceClaudeLoginRow, login["login_id"])
            row.confirmed_at = datetime.now(UTC) - credential_host.HOLD * 2
            await db.commit()

    client.portal.call(back)


def _machine_answers(client, login: dict) -> None:
    """The computer answers for its logins again (as it connects, or on
    重新检查)."""

    async def answer():
        async with client.test_factory() as db:
            await owner_login.release_if_wanted(db, device_hub, login["device_id"])

    client.portal.call(answer)


def test_a_login_that_lapsed_long_ago_does_not_hold_its_connection(client):
    """A login the computer has not reported logged in for long is not on
    「模型连接」, so its owner could never remove it: it does not keep the
    connection."""
    _, team, _, _ = setup_team(client)
    lapsed = _register(client, team)
    kept = _register(client, team, transport_token=lapsed["token"])
    _lapse(client, lapsed, kept)
    _confirmed_long_ago(client, lapsed)
    assert lapsed["login_id"] not in _listed(client, team)

    _remove(client, team, kept)
    assert _asked_who(client, lapsed["token"]) == 410


def test_a_login_reported_out_just_now_keeps_the_connection_until_its_hold_ends(
    client,
):
    """One report of a login as logged out (the computer could not say this
    time) does not let removing another login take the connection; once that
    login has gone unconfirmed for long, the computer's next answer does."""
    _, team, _, _ = setup_team(client)
    flaky = _register(client, team)
    kept = _register(client, team, transport_token=flaky["token"])
    _lapse(client, flaky, kept)

    _remove(client, team, kept)
    assert _asked_who(client, flaky["token"]) == 200

    _machine_answers(client, flaky)
    assert _asked_who(client, flaky["token"]) == 200

    _confirmed_long_ago(client, flaky)
    _machine_answers(client, flaky)
    assert _asked_who(client, flaky["token"]) == 410


def test_a_login_back_in_use_ends_the_wait_to_revoke(client):
    _, team, _, _ = setup_team(client)
    flaky = _register(client, team)
    kept = _register(client, team, transport_token=flaky["token"])
    _lapse(client, flaky, kept)
    _remove(client, team, kept)
    # The computer reports it logged in again: in use, no longer waited on.
    _reports(client, flaky["device_id"], flaky)
    _machine_answers(client, flaky)
    # Later it lapses for good, but nobody removed anything since.
    _reports(client, flaky["device_id"])
    _confirmed_long_ago(client, flaky)
    _machine_answers(client, flaky)
    assert _asked_who(client, flaky["token"]) == 200


def test_a_login_being_signed_in_now_keeps_the_connection(client):
    """Its owner is still in the browser signing in a second login on the same
    computer when the first is removed: the computer stays connected for it."""
    _, team, _, _ = setup_team(client)
    first = _register(client, team)
    _register(client, team, transport_token=first["token"], report=False)

    _remove(client, team, first)
    assert _asked_who(client, first["token"]) == 200


def test_a_sign_in_that_never_finished_does_not_hold_the_connection(client):
    _, team, _, _ = setup_team(client)
    first = _register(client, team)
    abandoned = _register(client, team, transport_token=first["token"], report=False)

    async def long_ago():
        async with client.test_factory() as db:
            row = await db.get(DeviceClaudeLoginRow, abandoned["login_id"])
            row.confirmed_at = datetime.now(UTC) - credential_host.HOLD * 2
            await db.commit()

    client.portal.call(long_ago)
    _remove(client, team, first)
    assert _asked_who(client, first["token"]) == 410


def test_a_computer_an_environment_is_placed_on_keeps_its_connection(client):
    project, team, _, _ = setup_team(client)
    login = _register(client, team)

    async def place():
        async with client.test_factory() as db:
            room = await db.scalar(
                select(Topic).where(Topic.project_id == uuid.UUID(project)).limit(1)
            )
            db.add(
                Environment(
                    id=uuid.uuid4(),
                    topic_id=room.id,
                    project_id=room.project_id,
                    device_id=login["device_id"],
                    resource_id=str(uuid.uuid4()),
                    room_resource_id=str(room.resource_id or room.id),
                    choice={"kind": "self_hosted", "device_id": login["device_id"]},
                    status=READY,
                )
            )
            await db.commit()

    client.portal.call(place)
    _remove(client, team, login)
    assert _asked_who(client, login["token"]) == 200


def test_a_login_removed_on_an_enrolled_machine_leaves_its_enrollment(client):
    _, team, device, _ = setup_team(client)

    async def token():
        async with client.test_factory() as db:
            issued = await sql_device_service(db).issue_token(device)
            await db.commit()
            return issued

    device_token = client.portal.call(token)
    login = _register(client, team, transport_token=device_token)
    assert login["credential_host"] is False

    _remove(client, team, login)
    assert _asked_who(client, device_token) == 200


def test_removing_the_last_login_on_a_connected_computer_revokes_it_and_hangs_up(
    client, monkeypatch
):
    """The computer is online: its machine logs the login out at once, which
    clears the removal, and the connection still goes."""
    _, team, _, _ = setup_team(client)
    login = _register(client, team)
    linked = {login["device_id"]}

    async def ran(device, argv, **_kwargs):
        return {"exit": 0, "stdout": "", "stderr": ""}

    async def hang_up(device):
        linked.discard(device)

    hub = SimpleNamespace(
        is_online=lambda device: device in linked,
        exec=AsyncMock(side_effect=ran),
        disconnect_device=hang_up,
    )
    monkeypatch.setattr("app.api.routes.connector.connections.device_hub", hub)

    _remove(client, team, login)

    assert _asked_who(client, login["token"]) == 410
    assert login["device_id"] not in linked
