"""A computer connected for subscription logins loses its connection once
nothing on the platform uses it any more — its last login removed and logged
out there, its execution machine removed — and only then.

The computer is the shared stand-in (`tests.support.connected_computer`): a
test reads whether it is still online, which logins it still holds and
whether it removed itself, and what the server answers its token.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.core import background
from app.domain.agent.harness.claude_code import owner_login
from app.domain.device import credential_host
from app.domain.device.models import DeviceClaudeLoginRow
from app.domain.device.wiring import sql_device_service
from app.domain.environment import released as environment_released
from app.domain.environment import services as environment_rows
from app.domain.environment.models import READY, Environment
from app.domain.topic.models import Topic
from tests.integration.conftest import session_auth_headers
from tests.integration.test_a_removed_machine_is_disconnected import _until
from tests.integration.test_team_model_connections import path, setup_team
from tests.support.connected_computer import ConnectedComputer


@pytest.fixture
def computer(monkeypatch) -> ConnectedComputer:
    """The computer the logins are on, connected unless a test says not."""
    machine = ConnectedComputer()
    monkeypatch.setattr("app.api.routes.connector.connections.device_hub", machine)
    return machine


def _register(
    client,
    team,
    computer: ConnectedComputer,
    transport_token: str = "",
    *,
    report: bool = True,
) -> dict:
    """Bob adds a subscription login for the team on the computer, as
    `cheesehost claude login --ticket` does, and (``report``) the computer
    holds it logged in and says so once he has signed in."""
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
    computer.device_id = login["device_id"]
    if not report:
        return login
    computer.logged_in.add(login["login_id"])
    _reports(client, login["device_id"], login)
    return login


def _remove(client, team, login: dict) -> None:
    """「解除」 on 「模型连接」."""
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


def _rows(client, team) -> dict[str, dict]:
    connections = client.get(path(team), headers=session_auth_headers("bob")).json()
    return {c["id"]: c for c in connections["connections"]}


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
                        subscription_type="max",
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


def _machine_answers(client, computer: ConnectedComputer, login: dict) -> None:
    """The computer answers for its logins again (as it connects, or on
    重新检查)."""

    async def answer():
        async with client.test_factory() as db:
            await owner_login.release_if_wanted(db, computer, login["device_id"])

    client.portal.call(answer)


def _connects(client, computer: ConnectedComputer) -> None:
    """The computer comes back online, and the platform settles with it as
    with any machine that connects."""
    computer.online = True

    async def connected():
        await owner_login.refresh_on_connect(
            client.test_factory, computer, computer.device_id
        )

    client.portal.call(connected)


def test_removing_the_last_login_revokes_the_computers_connection_and_hangs_up(
    client, computer
):
    _, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    assert login["credential_host"] is True
    assert _asked_who(client, login["token"]) == 200

    _remove(client, team, login)

    # Logged out there first, then the connection goes.
    assert login["login_id"] not in computer.logged_in
    assert computer.removed_itself
    assert not computer.online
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
    assert login["login_id"] not in _rows(client, team)


def test_removing_one_of_two_logins_keeps_the_connection_until_the_other_goes(
    client, computer
):
    _, team, _, _ = setup_team(client)
    first = _register(client, team, computer)
    second = _register(client, team, computer, transport_token=first["token"])
    assert second["device_id"] == first["device_id"]

    _remove(client, team, first)
    assert _asked_who(client, first["token"]) == 200
    assert computer.online
    assert second["login_id"] in _rows(client, team)

    _remove(client, team, second)
    assert _asked_who(client, first["token"]) == 410


def test_a_login_that_lapsed_long_ago_does_not_hold_its_connection(client, computer):
    """A login the computer has not reported logged in for long is not on
    「模型连接」, so its owner could never remove it: it does not keep the
    connection."""
    _, team, _, _ = setup_team(client)
    lapsed = _register(client, team, computer)
    kept = _register(client, team, computer, transport_token=lapsed["token"])
    _lapse(client, lapsed, kept)
    _confirmed_long_ago(client, lapsed)
    assert lapsed["login_id"] not in _rows(client, team)

    _remove(client, team, kept)
    assert _asked_who(client, lapsed["token"]) == 410


def test_a_login_reported_out_just_now_keeps_the_connection_until_its_hold_ends(
    client, computer
):
    """One report of a login as logged out (the computer could not say this
    time) does not let removing another login take the connection; once that
    login has gone unconfirmed for long, the computer's next answer does."""
    _, team, _, _ = setup_team(client)
    flaky = _register(client, team, computer)
    kept = _register(client, team, computer, transport_token=flaky["token"])
    _lapse(client, flaky, kept)

    _remove(client, team, kept)
    assert _asked_who(client, flaky["token"]) == 200

    _machine_answers(client, computer, flaky)
    assert _asked_who(client, flaky["token"]) == 200

    _confirmed_long_ago(client, flaky)
    _machine_answers(client, computer, flaky)
    assert _asked_who(client, flaky["token"]) == 410


def test_a_login_back_in_use_ends_the_wait_to_revoke(client, computer):
    _, team, _, _ = setup_team(client)
    flaky = _register(client, team, computer)
    kept = _register(client, team, computer, transport_token=flaky["token"])
    _lapse(client, flaky, kept)
    _remove(client, team, kept)
    # The computer reports it logged in again: in use, no longer waited on.
    _reports(client, flaky["device_id"], flaky)
    _machine_answers(client, computer, flaky)
    # Later it lapses for good, but nobody removed anything since.
    _reports(client, flaky["device_id"])
    _confirmed_long_ago(client, flaky)
    _machine_answers(client, computer, flaky)
    assert _asked_who(client, flaky["token"]) == 200


def test_a_login_being_signed_in_now_keeps_the_connection(client, computer):
    """Its owner is still in the browser signing in a second login on the same
    computer when the first is removed: the computer stays connected for it."""
    _, team, _, _ = setup_team(client)
    first = _register(client, team, computer)
    _register(client, team, computer, transport_token=first["token"], report=False)

    _remove(client, team, first)
    assert _asked_who(client, first["token"]) == 200


def test_a_sign_in_that_never_finished_does_not_hold_the_connection(client, computer):
    _, team, _, _ = setup_team(client)
    first = _register(client, team, computer)
    abandoned = _register(
        client, team, computer, transport_token=first["token"], report=False
    )
    _confirmed_long_ago(client, abandoned)

    _remove(client, team, first)
    assert _asked_who(client, first["token"]) == 410


def _place(client, project: str, device_id: str) -> uuid.UUID:
    """A room's environment is placed on the computer."""

    async def place():
        async with client.test_factory() as db:
            room = await db.scalar(
                select(Topic).where(Topic.project_id == uuid.UUID(project)).limit(1)
            )
            environment = Environment(
                id=uuid.uuid4(),
                topic_id=room.id,
                project_id=room.project_id,
                device_id=device_id,
                resource_id=str(uuid.uuid4()),
                room_resource_id=str(room.resource_id or room.id),
                choice={"kind": "self_hosted", "device_id": device_id},
                status=READY,
            )
            db.add(environment)
            await db.commit()
            return environment.id

    return client.portal.call(place)


@pytest.fixture
def let_go(client, computer):
    """What the platform installs at startup: a commit that lets an
    environment go lets go of a computer only it kept."""
    owner_login.let_go_when_environments_released(client.test_factory, computer)
    yield
    environment_released.install(None)


def _settled(client, change) -> None:
    """Run ``change`` in a session it commits, and wait out what its commit
    set going."""
    running = background.inflight_count()

    async def run():
        async with client.test_factory() as db:
            await change(db)
            await db.commit()

    client.portal.call(run)
    assert _until(lambda: background.inflight_count() <= running)


def _release_environment(client, environment_id: uuid.UUID, device_id: str) -> None:
    """Its sandbox on the computer is gone: the environment is released."""
    _settled(client, lambda db: environment_rows.release(db, environment_id, device_id))


def _forget_environment(client, environment_id: uuid.UUID) -> None:
    """Nobody is attached to the environment and no conversation points to
    it: it is deleted."""
    _settled(client, lambda db: environment_rows.forget_if_unused(db, environment_id))


def test_a_computer_an_environment_is_placed_on_keeps_its_connection(client, computer):
    project, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    _place(client, project, login["device_id"])

    _remove(client, team, login)
    assert _asked_who(client, login["token"]) == 200
    assert computer.online


def test_a_computer_only_an_environment_kept_goes_as_that_is_released(
    client, computer, let_go
):
    """Its last login removed, the computer stays connected for a room's
    environment on it; it is let go as soon as that environment is released,
    while still online, not when it next connects."""
    project, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    environment = _place(client, project, login["device_id"])
    _remove(client, team, login)
    assert computer.online

    _release_environment(client, environment, login["device_id"])

    assert _asked_who(client, login["token"]) == 410
    assert computer.removed_itself
    assert not computer.online


def test_a_computer_only_an_environment_kept_goes_as_that_is_deleted(
    client, computer, let_go
):
    project, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    environment = _place(client, project, login["device_id"])
    _remove(client, team, login)

    _forget_environment(client, environment)

    assert _asked_who(client, login["token"]) == 410
    assert not computer.online


def test_releasing_its_environment_asks_the_computer_before_letting_it_go(
    client, computer, let_go
):
    """The platform last heard a subscription on the computer as logged out,
    long ago; the computer still holds it logged in. Releasing the
    environment that kept the computer asks it first, and the subscription
    keeps its connection."""
    project, team, _, _ = setup_team(client)
    working = _register(client, team, computer)
    removed = _register(client, team, computer, transport_token=working["token"])
    environment = _place(client, project, working["device_id"])
    _lapse(client, working, removed)
    _confirmed_long_ago(client, working)
    _remove(client, team, removed)
    assert working["login_id"] in computer.logged_in

    _release_environment(client, environment, working["device_id"])

    assert _asked_who(client, working["token"]) == 200
    assert computer.online
    assert _rows(client, team)[working["login_id"]]["logged_in"] is True


def test_releasing_one_of_two_environments_keeps_the_computer(client, computer, let_go):
    project, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    first = _place(client, project, login["device_id"])
    _place(client, project, login["device_id"])
    _remove(client, team, login)

    _release_environment(client, first, login["device_id"])

    assert _asked_who(client, login["token"]) == 200
    assert computer.online


def _device_token(client, device: str) -> str:
    async def token():
        async with client.test_factory() as db:
            issued = await sql_device_service(db).issue_token(device)
            await db.commit()
            return issued

    return client.portal.call(token)


def test_a_login_removed_on_an_enrolled_machine_leaves_its_enrollment(client, computer):
    _, team, device, _ = setup_team(client)
    device_token = _device_token(client, device)
    login = _register(client, team, computer, transport_token=device_token)
    assert login["credential_host"] is False

    _remove(client, team, login)
    assert _asked_who(client, device_token) == 200
    assert computer.online


# The computer is away when its last login is removed.


def test_removing_the_last_login_on_an_offline_computer_waits_for_it(client, computer):
    """Its Claude login is still on the computer, and only the computer can
    log it out: its connection stays until it comes back to do so, while the
    login is gone from the team's list at once."""
    _, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    computer.online = False

    _remove(client, team, login)

    assert _asked_who(client, login["token"]) == 200
    assert login["login_id"] not in _rows(client, team)


def test_an_offline_removal_is_logged_out_when_the_computer_connects(client, computer):
    _, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    computer.online = False
    _remove(client, team, login)

    _connects(client, computer)

    assert login["login_id"] not in computer.logged_in
    assert _asked_who(client, login["token"]) == 410
    assert computer.removed_itself
    assert not computer.online
    assert login["login_id"] not in _rows(client, team)


# An execution machine on the same computer is removed.


def _remove_machine(client, device: str) -> None:
    """「移除」 on 「算力」, and what it sets going once it answers has run."""
    running = background.inflight_count()
    response = client.delete(
        f"/connector/my/devices/{device}", headers=session_auth_headers("bob")
    )
    assert response.status_code == 200, response.text
    assert _until(lambda: background.inflight_count() <= running)


def test_removing_a_machine_whose_subscriptions_are_gone_revokes_its_connection(
    client, computer
):
    """It once held a subscription, removed (and logged out there) since: once
    the execution machine goes too, nothing uses the computer's connection."""
    _, team, device, seeded = setup_team(client)
    device_token = _device_token(client, device)
    login = _register(client, team, computer, transport_token=device_token)
    computer.logged_in.add("default")
    _remove(client, team, login)
    _remove(client, team, {"login_id": seeded})
    assert computer.logged_in == set()
    assert _asked_who(client, device_token) == 200

    _remove_machine(client, device)

    assert _asked_who(client, device_token) != 200
    assert not computer.online


def test_removing_a_machine_leaves_a_subscription_on_it_working(client, computer):
    _, team, device, _ = setup_team(client)
    device_token = _device_token(client, device)
    login = _register(client, team, computer, transport_token=device_token)

    _remove_machine(client, device)

    assert _asked_who(client, device_token) == 200
    assert computer.online
    row = _rows(client, team)[login["login_id"]]
    assert row["logged_in"] is True


def test_a_machine_removed_under_an_environment_goes_once_that_is_released(
    client, computer, let_go
):
    """Removed while a room's environment was still on it, the computer keeps
    its connection for that environment; releasing it takes the connection
    away at once, the computer still online."""
    project, team, device, seeded = setup_team(client)
    device_token = _device_token(client, device)
    login = _register(client, team, computer, transport_token=device_token)
    computer.logged_in.add("default")
    _remove(client, team, login)
    _remove(client, team, {"login_id": seeded})
    environment = _place(client, project, device)

    _remove_machine(client, device)
    assert _asked_who(client, device_token) == 200
    assert computer.online

    _release_environment(client, environment, device)

    assert _asked_who(client, device_token) != 200
    assert not computer.online


def test_an_offline_removal_logged_out_goes_even_if_the_computer_cannot_answer(
    client, computer
):
    """The computer logs the removed login out as it connects, then cannot
    answer for its logins this time: the logout is done, and the connection
    goes with it."""
    _, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    computer.online = False
    _remove(client, team, login)
    computer.answers = False

    _connects(client, computer)

    assert login["login_id"] not in computer.logged_in
    assert _asked_who(client, login["token"]) == 410
    assert not computer.online
