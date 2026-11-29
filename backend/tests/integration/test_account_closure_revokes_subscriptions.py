"""Closing an account takes the person's subscriptions out of use, and a
computer they connected only to hold those loses its connection with them."""

from sqlalchemy import select

from app.domain.account.deletion import close_account
from app.domain.agent.harness.claude_code import owner_login
from app.domain.user.models import User
from tests.integration.conftest import session_auth_headers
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


def _close(client, handle: str) -> None:
    async def close():
        async with client.test_factory() as db:
            user = await db.scalar(select(User).where(User.username == handle))
            assert await close_account(db, user.id) is not None
            await db.commit()

    client.portal.call(close)


def _usable_in(client, team) -> set[str]:
    listed = client.get(path(team), headers=session_auth_headers("bob")).json()
    return {
        c["id"]
        for c in listed["connections"]
        if c.get("logged_in") and not c.get("revoking")
    }


def test_closing_an_account_takes_its_subscriptions_and_their_computer_away(client):
    _, team, _, _ = setup_team(client)
    login = _personal_login_shared_into(client, team)
    token = {"Authorization": f"Bearer {login['token']}"}
    assert login["login_id"] in _usable_in(client, team)
    assert client.get("/connector/device/me", headers=token).status_code == 200

    _close(client, "carol")

    assert login["login_id"] not in _usable_in(client, team)
    assert client.get("/connector/device/me", headers=token).status_code != 200
    running = client.get("/connector/device/running-sessions", headers=token)
    assert running.status_code == 401
