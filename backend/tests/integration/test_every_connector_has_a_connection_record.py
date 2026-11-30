"""Every machine that connects to the platform has one connection record: its
id, the token it dials with, and its name — an enrolled execution machine as
much as a computer connected only for subscription logins
(docs/plans/2026-11-29-execution-machines-and-subscriptions.md §3).

So the record existing says nothing any more, and each way a machine goes
must take its record's token with it: a machine removed, disposed of by the
platform, or left by a closed account stops opening anything, unless
something still on that computer uses its connection. What is read back is
what the server answers the machine's token, and the record as stored.
"""

import asyncio
import threading
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text

from app.domain.device.models import (
    DeviceClaudeLoginRow,
    DeviceRow,
    HostedDeviceRow,
    ModelCredentialHost,
)
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.team.services import team_service
from app.domain.user.models import User
from app.domain.user.tokens import digest_token
from tests.conftest import seed_user
from tests.integration.conftest import session_auth_headers
from tests.integration.test_a_removed_machine_is_disconnected import (
    SETTLE_S,
    _bearer,
    _enroll,
    _until,
)
from tests.integration.test_account_closure_revokes_subscriptions import _close
from tests.integration.test_closing_an_account import (  # noqa: F401 - autouse: a closing is forgotten after each test
    _forget_closings,
)
from tests.integration.test_credential_host_revocation import (
    _asked_who,
    _connects,
    _place,
    _register,
    _release_environment,
    _remove_machine,
)
from tests.integration.test_team_model_connections import setup_team
from tests.support.connected_computer import ConnectedComputer


def _record(client, machine: str) -> tuple[str | None, str] | None:
    async def read():
        async with client.test_factory() as db:
            row = await db.get(ModelCredentialHost, machine)
            return (row.token_digest, row.name) if row is not None else None

    return client.portal.call(read)


def _opens(client, token: str) -> bool:
    return client.get("/connector/device/me", headers=_bearer(token)).status_code == 200


def test_an_enrolled_machine_has_a_record_of_its_token_and_name(client):
    owner = seed_user(client, "ines")
    machine = _enroll(client, owner)

    assert _record(client, machine["device_id"]) == (
        digest_token(machine["token"]),
        "lab-box",
    )

    renamed = client.patch(
        f"/connector/my/devices/{machine['device_id']}",
        json={"name": "bench"},
        headers=_bearer(owner),
    )
    assert renamed.status_code == 200, renamed.text
    assert _record(client, machine["device_id"]) == (
        digest_token(machine["token"]),
        "bench",
    )


def test_an_enrolled_machines_token_is_issued_once(client):
    """A machine a person enrolled is handed its token once: asked again, the
    server issues none, and the token it holds keeps working."""
    owner = seed_user(client, "noor")
    machine = _enroll(client, owner)

    async def again():
        async with client.test_factory() as db:
            token = await sql_device_service(db).issue_token(machine["device_id"])
            await db.commit()
            return token

    assert client.portal.call(again) is None
    assert _opens(client, machine["token"])
    assert _record(client, machine["device_id"]) == (
        digest_token(machine["token"]),
        "lab-box",
    )


def _cloud_machine(client) -> tuple[str, int, str]:
    async def open_one():
        async with client.test_factory() as db:
            owner = await db.scalar(select(User).where(User.username == "pool"))
            devices = sql_device_service(db)
            device = await devices.approve(
                await devices.start("pool-host"),
                owner_user_id=owner.id,
                team_id=(await team_service(db).ensure_personal_team(owner.id)).id,
                supply=Supply.cloud,
                name="pool-host",
            )
            token = await devices.bootstrap_token(device.device_id)
            await db.commit()
            return device.device_id, owner.id, token

    seed_user(client, "pool")
    return client.portal.call(open_one)


def test_a_cloud_machine_bootstrapped_again_dials_with_its_latest_token_only(client):
    machine, _owner, first = _cloud_machine(client)

    async def again():
        async with client.test_factory() as db:
            token = await sql_device_service(db).bootstrap_token(machine)
            await db.commit()
            return token

    latest = client.portal.call(again)

    assert _record(client, machine) == (digest_token(latest), "pool-host")
    assert _opens(client, latest)
    assert not _opens(client, first)


def test_a_cloud_machine_the_platform_disposes_of_opens_nothing(client):
    machine, owner, token = _cloud_machine(client)
    assert _opens(client, token)

    async def dispose():
        async with client.test_factory() as db:
            await sql_device_service(db).delete_platform_provisioned(
                machine, actor_user_id=owner
            )
            await db.commit()

    client.portal.call(dispose)

    assert not _opens(client, token)


def test_a_removed_machine_with_nothing_on_it_opens_nothing(client):
    owner = seed_user(client, "kemal")
    machine = _enroll(client, owner)
    assert _opens(client, machine["token"])

    removed = client.delete(
        f"/connector/my/devices/{machine['device_id']}", headers=_bearer(owner)
    )
    assert removed.status_code == 200, removed.text

    # Settled just after the removal answers.
    assert _until(lambda: not _opens(client, machine["token"]))


def test_a_closed_accounts_own_machine_opens_nothing(client, monkeypatch):
    owner = seed_user(client, "dora")
    machine = _enroll(client, owner)
    assert _opens(client, machine["token"])

    _close(client, monkeypatch, "dora")

    # Its connection is let go just after the closing commits.
    assert _until(lambda: not _opens(client, machine["token"]))


class SilentComputer(ConnectedComputer):
    """A connected computer whose connector never answers when told its
    credential was revoked, until the test lets it."""

    def __init__(self) -> None:
        super().__init__()
        self.told: asyncio.Event | None = None

    async def exec(self, device_id: str, argv: list[str], **kwargs) -> dict:
        if argv[:3] == ["cheesehost", "link", "revoked"]:
            self.told = asyncio.Event()
            await self.told.wait()
            return {"exit": 1, "stdout": "", "stderr": "no answer"}
        return await super().exec(device_id, argv, **kwargs)


def test_removing_a_machine_does_not_wait_for_its_connector(client, monkeypatch):
    """The person removing a connected machine gets their answer at once,
    though its connector never answers being told to remove itself; its
    token stops working all the same."""
    silent = SilentComputer()
    monkeypatch.setattr("app.api.routes.connector.connections.device_hub", silent)
    owner = seed_user(client, "lior")
    machine = _enroll(client, owner)
    silent.device_id = machine["device_id"]
    responses = []
    removal = threading.Thread(
        target=lambda: responses.append(
            client.delete(
                f"/connector/my/devices/{machine['device_id']}",
                headers=_bearer(owner),
            )
        )
    )
    removal.start()
    removal.join(SETTLE_S)
    try:
        assert responses, "the removal waited for the connector"
        assert responses[0].status_code == 200, responses[0].text
        assert _until(lambda: not _opens(client, machine["token"]))
    finally:

        async def answer():
            if silent.told is not None:
                silent.told.set()

        assert _until(lambda: silent.told is not None)
        client.portal.call(answer)
        removal.join(SETTLE_S)


@pytest.fixture
def computer(monkeypatch) -> ConnectedComputer:
    machine = ConnectedComputer()
    monkeypatch.setattr("app.api.routes.connector.connections.device_hub", machine)
    return machine


def test_a_machine_removed_under_an_environment_goes_once_that_is_released(
    client, computer
):
    """An execution machine that never held a subscription, removed while a
    room's environment is still on it: its connection stays for that
    environment, and once it is released the machine's next connection takes
    the connection away."""
    project, team, _, _ = setup_team(client)

    async def enroll():
        async with client.test_factory() as db:
            bob = await db.scalar(select(User).where(User.username == "bob"))
            devices = sql_device_service(db)
            device = await devices.approve(
                await devices.start("lab-box"),
                owner_user_id=bob.id,
                team_id=team,
                supply=Supply.self_hosted,
            )
            token = await devices.issue_token(device.device_id)
            await db.commit()
            return device.device_id, token

    device, token = client.portal.call(enroll)
    computer.device_id = device
    environment = _place(client, project, device)

    _remove_machine(client, device)
    assert _asked_who(client, token) == 200
    assert computer.online

    _release_environment(client, environment, device)
    _connects(client, computer)

    assert _asked_who(client, token) != 200
    assert not computer.online


def test_a_login_records_who_logged_it_in(client):
    _, team, _, _ = setup_team(client)
    start = client.post(
        f"/connector/teams/{team}/claude-login", headers=session_auth_headers("bob")
    ).json()
    registered = client.post(
        "/connector/model-login/register",
        json={"ticket": start["ticket"], "computer_name": "laptop"},
    )
    assert registered.status_code == 200, registered.text

    async def read():
        async with client.test_factory() as db:
            login = await db.scalar(
                select(DeviceClaudeLoginRow).where(
                    DeviceClaudeLoginRow.local_id == registered.json()["login_id"]
                )
            )
            bob = await db.scalar(select(User.id).where(User.username == "bob"))
            return login.owner_user_id, login.logged_in_by_user_id, bob

    owner, logged_in_by, bob = client.portal.call(read)
    # A team connection: nobody's own, logged in by Bob.
    assert owner is None
    assert logged_in_by == bob


def test_a_device_token_no_record_holds_opens_nothing_and_a_login_gets_its_own(
    client, monkeypatch
):
    """A device whose token no connection record holds (one enrolled before
    records were written that migration 0c24068a33a9 did not reach, its
    digest left in the device's own column, which nothing reads) is
    renamed, then a subscription is logged in with that token: the token
    opens nothing, as tokens are read from connection records alone, and the
    login is registered on a connection of its own with a token of its own."""
    _, team, _, _ = setup_team(client)

    async def enrolled_before():
        async with client.test_factory() as db:
            bob = await db.scalar(select(User).where(User.username == "bob"))
            db.add(
                DeviceRow(
                    device_id="old-box",
                    name="old box",
                    team_id=team,
                    owner_user_id=bob.id,
                    created_at=datetime.now(UTC),
                    supply=Supply.self_hosted,
                )
            )
            await db.flush()
            db.add(HostedDeviceRow(device_id="old-box", owner_user_id=bob.id))
            # No model maps the column any more; the database keeps it until
            # it is dropped.
            await db.execute(
                text("UPDATE device SET token_digest = :digest WHERE device_id = :id"),
                {"digest": digest_token("old-box-token"), "id": "old-box"},
            )
            await db.commit()

    client.portal.call(enrolled_before)
    renamed = client.patch(
        "/connector/my/devices/old-box",
        json={"name": "bench"},
        headers=session_auth_headers("bob"),
    )
    assert renamed.status_code == 200, renamed.text

    computer = ConnectedComputer()
    monkeypatch.setattr("app.api.routes.connector.connections.device_hub", computer)
    login = _register(client, team, computer, transport_token="old-box-token")

    assert not _opens(client, "old-box-token")
    assert login["device_id"] != "old-box"
    assert login["token"] != "old-box-token"
    assert _opens(client, login["token"])
    assert _record(client, "old-box") is None
