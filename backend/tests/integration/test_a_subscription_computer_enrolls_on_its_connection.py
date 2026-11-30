"""A computer connected only for subscription logins can later be enrolled as
an execution machine on the same connection: its connector carries the token
it already holds through the device flow, and once a team admin approves, the
execution machine has the computer's id and the computer goes on dialling with
its one token — no second token, no second connection record — so the
platform knows the two are the same computer
(docs/plans/2026-11-29-execution-machines-and-subscriptions.md §1, §6).

A token that names no such computer (unknown, revoked, or already an
execution machine's) changes nothing about the flow: a new machine is
enrolled and handed a token of its own.

What is read back is what the server answers the connector, the machine and
logins as stored, and whether the token still opens the control channel.
"""

import pytest
from sqlalchemy import func, select

from app.domain.device.models import (
    DeviceClaudeLoginRow,
    DeviceRow,
    ModelCredentialHost,
)
from app.domain.environment.models import Environment
from app.domain.user.models import User
from tests.integration.conftest import session_auth_headers
from tests.integration.test_a_removed_machine_is_disconnected import (
    _bearer,
    _no_recovery,
)
from tests.integration.test_credential_host_revocation import (
    _device_token,
    _place,
    _register,
    _remove_machine,
)
from tests.integration.test_team_model_connections import setup_team
from tests.support.connected_computer import ConnectedComputer


@pytest.fixture
def computer(monkeypatch) -> ConnectedComputer:
    """The computer the subscription logins are on, connected."""
    machine = ConnectedComputer()
    monkeypatch.setattr("app.api.routes.connector.connections.device_hub", machine)
    return machine


def _me(client, token: str):
    return client.get("/connector/device/me", headers=_bearer(token))


def _start(client, token: str | None) -> str:
    """`link connect` starting the device flow, carrying the token this
    profile holds (or none)."""
    response = client.post(
        "/connector/auth/device/start",
        json={"device_name": "laptop"},
        headers=_bearer(token) if token else {},
    )
    assert response.status_code == 200, response.text
    return response.json()["device_code"]


def _approve(client, code: str, team: int) -> dict:
    """A team admin approving the machine for the team on 「/connect」."""
    response = client.post(
        "/connector/connect",
        json={"device_code": code, "team_id": team},
        headers=session_auth_headers("bob"),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _poll(client, code: str, token: str | None):
    return client.post(
        "/connector/auth/device/poll",
        json={"device_code": code},
        headers=_bearer(token) if token else {},
    )


def _read(client, query):
    async def read():
        async with client.test_factory() as db:
            return await query(db)

    return client.portal.call(read)


def _machine(client, device_id: str) -> tuple[int, int | None] | None:
    async def query(db):
        row = await db.get(DeviceRow, device_id)
        return (row.team_id, row.owner_user_id) if row is not None else None

    return _read(client, query)


def _records(client) -> int:
    async def query(db):
        return await db.scalar(select(func.count()).select_from(ModelCredentialHost))

    return _read(client, query)


def _logins_on(client, host: str) -> list[tuple]:
    async def query(db):
        rows = await db.scalars(
            select(DeviceClaudeLoginRow)
            .where(DeviceClaudeLoginRow.host_id == host)
            .order_by(DeviceClaudeLoginRow.id)
        )
        return [
            (r.id, r.team_id, r.owner_user_id, r.logged_in, r.revoked_at) for r in rows
        ]

    return _read(client, query)


def _bob(client) -> int:
    async def query(db):
        return await db.scalar(select(User.id).where(User.username == "bob"))

    return _read(client, query)


def test_a_subscription_computer_is_enrolled_on_its_own_connection(
    client, computer: ConnectedComputer, monkeypatch
):
    _no_recovery(monkeypatch)
    _, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    token, host = login["token"], login["device_id"]
    assert login["credential_host"] is True
    before = _me(client, token)
    assert before.status_code == 200, before.text
    assert before.json()["enrolled"] is False
    records, logins = _records(client), _logins_on(client, host)

    code = _start(client, token)
    approved = _approve(client, code, team)
    polled = _poll(client, code, token)

    assert approved["device_id"] == host
    assert polled.status_code == 200, polled.text
    answer = polled.json()
    assert answer["status"] == "approved"
    assert answer["device_id"] == host
    assert answer["token_kept"] is True
    assert "token" not in answer
    # The execution machine is the computer, enrolled into the team by the
    # admin who approved it.
    assert _machine(client, host) == (team, _bob(client))
    after = _me(client, token)
    assert after.status_code == 200, after.text
    assert after.json() == {"device_id": host, "name": "laptop", "enrolled": True}
    with client.websocket_connect("/connector/agent", headers=_bearer(token)) as ws:
        assert ws.receive_json()["t"] == "welcome"
    # One computer, one connection; the subscription on it is as it was.
    assert _records(client) == records
    assert _logins_on(client, host) == logins


def test_a_poll_without_the_computers_token_gets_no_token(
    client, computer: ConnectedComputer
):
    """Whoever else holds the code — it is in the approval link — cannot take
    the computer's connection: they are handed no token, the computer's own
    keeps working, and the computer's own poll still completes."""
    _, team, _, _ = setup_team(client)
    login = _register(client, team, computer)
    token, host = login["token"], login["device_id"]
    code = _start(client, token)
    _approve(client, code, team)

    stranger = _poll(client, code, None)

    assert "token" not in stranger.json()
    assert _me(client, token).json()["enrolled"] is True
    own = _poll(client, code, token).json()
    assert (own["device_id"], own["token_kept"]) == (host, True)


def _held(client, computer: ConnectedComputer, team: int, held: str) -> str:
    """A token that names no subscription-only computer."""
    if held == "unknown":
        return "a-token-nobody-issued"
    if held == "enrolled":
        code = _start(client, None)
        _approve(client, code, team)
        return _poll(client, code, None).json()["token"]
    # A subscription computer whose connection the platform revoked.
    login = _register(client, team, computer)

    async def revoke(db):
        record = await db.get(ModelCredentialHost, login["device_id"])
        record.revoked_token_digest, record.token_digest = record.token_digest, None
        await db.commit()

    _read(client, revoke)
    return login["token"]


@pytest.mark.parametrize("held", ["unknown", "revoked", "enrolled"])
def test_any_other_token_enrolls_a_new_machine(
    client, computer: ConnectedComputer, held: str
):
    _, team, _, _ = setup_team(client)
    token = _held(client, computer, team, held)
    earlier = _me(client, token).json().get("device_id")

    code = _start(client, token)
    approved = _approve(client, code, team)
    polled = _poll(client, code, token)

    assert polled.status_code == 200, polled.text
    answer = polled.json()
    assert answer["device_id"] == approved["device_id"] != earlier
    assert answer["token"] and answer["token"] != token
    assert "token_kept" not in answer
    assert _me(client, answer["token"]).json() == {
        "device_id": answer["device_id"],
        "name": "laptop",
        "enrolled": True,
    }


def test_a_machine_removed_with_an_environment_on_it_comes_back_under_a_new_id(
    client, computer: ConnectedComputer
):
    """An execution machine removed while a room's environment was still
    placed on it keeps its connection (a subscription login uses it).
    Enrolled again — here into another team — it is a new machine with an id
    of its own: the environment names the old machine by id alone, and must
    not reach whoever enrolls the computer next."""
    project, team, device, _ = setup_team(client)
    token = _device_token(client, device)
    environment = _place(client, project, device)
    _remove_machine(client, device)
    assert _me(client, token).json()["enrolled"] is False

    code = _start(client, token)
    connect = client.post(
        "/connector/connect",
        json={"device_code": code},
        headers=session_auth_headers("bob"),
    )
    assert connect.status_code == 200, connect.text
    polled = _poll(client, code, token).json()

    assert connect.json()["team_id"] != team
    assert polled["device_id"] == connect.json()["device_id"] != device
    assert polled["token"] and polled["token"] != token
    # The old machine stays gone: its environment's machine is enrolled
    # nowhere, and the subscription keeps the old connection.
    assert _machine(client, device) is None
    assert _environment_machine(client, environment) == device
    assert _me(client, token).json() == {
        "device_id": device,
        "name": "Team executor",
        "enrolled": False,
    }


def _environment_machine(client, environment_id) -> str | None:
    async def query(db):
        row = await db.get(Environment, environment_id)
        return row.device_id

    return _read(client, query)
