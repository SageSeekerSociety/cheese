"""Closing an account takes the person's subscriptions out of use, and a
computer they connected only to hold those loses its connection with them."""

from app.domain.agent.harness.claude_code import owner_login
from tests.integration.conftest import session_auth_headers, sign_in
from tests.integration.test_a_removed_machine_is_disconnected import _until
from tests.integration.test_closing_an_account import (  # noqa: F401 - autouse: a closing is forgotten after each test
    _forget_closings,
)
from tests.integration.test_personal_model_resources import personal_team
from tests.integration.test_team_model_connections import path, setup_team


def _personal_login_shared_into(client, team) -> dict:
    """Carol logs a subscription into her own team on her laptop, as
    `cheesehost claude login --ticket` does, the laptop reports it logged in,
    and she shares it into ``team``."""
    home = personal_team(client, "carol")
    start = client.post(
        f"/connector/teams/{home}/claude-login", headers=session_auth_headers("carol")
    ).json()
    registered = client.post(
        "/connector/model-login/register",
        json={"ticket": start["ticket"], "computer_name": "laptop"},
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
    shared = client.put(
        f"/connector/teams/{team}/personal-model-resources/{login['login_id']}",
        headers=session_auth_headers("carol"),
    )
    assert shared.status_code == 200, shared.text
    return login


def _close(client, monkeypatch, handle: str) -> None:
    """A platform admin closes the account (`DELETE /admin/users/{handle}`)."""
    from app.core.config import settings

    admin = sign_in(client, "ops-closer")
    monkeypatch.setattr(settings, "platform_admin_handles", [admin.handle])
    closed = client.request(
        "DELETE",
        f"/admin/users/{handle}",
        headers={"Authorization": f"Bearer {admin.token}"},
    )
    assert closed.status_code == 200, closed.text


def _usable_in(client, team) -> set[str]:
    listed = client.get(path(team), headers=session_auth_headers("bob")).json()
    return {
        c["id"]
        for c in listed["connections"]
        if c.get("logged_in") and not c.get("revoking")
    }


def test_closing_an_account_takes_its_subscriptions_and_their_computer_away(
    client, monkeypatch
):
    _, team, _, _ = setup_team(client)
    login = _personal_login_shared_into(client, team)
    token = {"Authorization": f"Bearer {login['token']}"}
    assert login["login_id"] in _usable_in(client, team)
    assert client.get("/connector/device/me", headers=token).status_code == 200

    _close(client, monkeypatch, "carol")

    assert login["login_id"] not in _usable_in(client, team)
    # The computer is let go just after the closing commits.
    assert _until(
        lambda: client.get("/connector/device/me", headers=token).status_code != 200
    )
    running = client.get("/connector/device/running-sessions", headers=token)
    assert running.status_code == 401


def test_a_machine_that_cannot_be_reached_does_not_fail_the_closing(
    client, monkeypatch
):
    """The account is closed once the closing commits; a hub that cannot hang
    up on a machine does not turn that into an error for the person."""
    from app.domain.agent.device_hub import device_hub

    async def unreachable(_device_id):
        raise RuntimeError("connection owner unreachable")

    monkeypatch.setattr(device_hub, "disconnect_device", unreachable)
    _, team, _, _ = setup_team(client)
    login = _personal_login_shared_into(client, team)
    token = {"Authorization": f"Bearer {login['token']}"}

    _close(client, monkeypatch, "carol")

    assert _until(
        lambda: client.get("/connector/device/me", headers=token).status_code != 200
    )


def test_closing_an_account_hangs_up_on_its_own_teams_connected_machine(
    client, monkeypatch
):
    from app.domain.agent.device_hub import device_hub
    from tests.conftest import seed_user
    from tests.integration.test_a_removed_machine_is_disconnected import (
        _bearer,
        _enroll,
        _no_recovery,
        answer_revoked,
    )

    _no_recovery(monkeypatch)
    owner = seed_user(client, "dora")
    machine = _enroll(client, owner)
    with client.websocket_connect(
        "/connector/agent", headers=_bearer(machine["token"])
    ) as ws:
        assert ws.receive_json()["t"] == "welcome"
        assert device_hub.is_online(machine["device_id"])

        _close(client, monkeypatch, "dora")

        # Nothing else uses its connection: told to remove itself, then hung up on.
        answer_revoked(ws)
        assert _until(lambda: not device_hub.is_online(machine["device_id"]))
        frame = ws.receive()
        assert frame["type"] == "websocket.close"
        assert frame["code"] == 1008


def test_closing_an_account_takes_the_team_subscriptions_it_logged_in(
    client, monkeypatch
):
    """Bob logs a team subscription in on his laptop for a shared team, Alice
    logs in another; Bob's account is closed. His subscription goes out of use
    and his laptop, used for nothing else, loses its connection; Alice's
    stays, and so does the team's execution machine."""
    from app.domain.device.models import DeviceRow
    from tests.integration.test_private_notes_follow_the_machines_owner import (
        _logged_in,
    )

    _, team, device, _ = setup_team(client)
    bobs = _logged_in(client, team, "bob", computer="bobs-laptop")
    alices = _logged_in(client, team, "alice", computer="alices-laptop")
    token = {"Authorization": f"Bearer {bobs['token']}"}

    def usable() -> set[str]:
        listed = client.get(path(team), headers=session_auth_headers("alice")).json()
        return {
            c["id"]
            for c in listed["connections"]
            if c.get("logged_in") and not c.get("revoking")
        }

    assert {bobs["login_id"], alices["login_id"]} <= usable()

    _close(client, monkeypatch, "bob")

    assert bobs["login_id"] not in usable()
    assert alices["login_id"] in usable()
    assert _until(
        lambda: client.get("/connector/device/me", headers=token).status_code != 200
    )

    async def machine_kept():
        async with client.test_factory() as db:
            return await db.get(DeviceRow, device) is not None

    assert client.portal.call(machine_kept)
