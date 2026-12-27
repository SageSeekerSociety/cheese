"""Before closing their account a person reads what holds the closing and
what the closing takes out of use (`GET /users/me/close-preview`), and that
list is exactly what the closing then stops: nothing it names keeps running,
and nothing it leaves out is stopped."""

import uuid

from sqlalchemy import select

from app.domain.agent_instance.models import AccountConnection
from app.domain.device.models import DeviceClaudeLoginRow, DeviceRow
from tests.conftest import seed_user
from tests.integration.conftest import sign_in
from tests.integration.test_account_closure_revokes_subscriptions import (
    _close,
    _personal_login_shared_into,
)
from tests.integration.test_closing_an_account import (  # noqa: F401 - autouse: a closing is forgotten after each test
    _auth,
    _forget_closings,
    _handle,
    _shared_team,
    _user_id,
)
from tests.integration.test_personal_model_resources import personal_team
from tests.integration.test_private_notes_follow_the_machines_owner import (
    _added_by,
    _logged_in,
)
from tests.integration.test_team_devices import enroll
from tests.integration.test_team_model_connections import (
    keep,
    setup_team,
)
from tests.integration.test_team_model_connections import service as service


def _preview(client, headers) -> dict:
    response = client.get("/users/me/close-preview", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_the_list_before_closing_is_what_the_closing_stops(
    client, service, monkeypatch
):
    """Bob, an admin of Alice's team: his own subscription shared into it,
    a team subscription he logged in for it, a key kept for his own team, a
    machine in his own team and one he enrolled into the shared team."""
    project, team, _, alices_login = setup_team(client)
    bob = {"Authorization": f"Bearer {seed_user(client, 'bob')}"}
    own = _personal_login_shared_into(client, team, who="bob")
    logged_for_team = _logged_in(client, team, "bob", computer="bobs-laptop")
    key = keep(client, personal_team(client, "bob"), who="bob")
    own_machine, _ = enroll(client, bob)
    shared_machine, _ = enroll(client, bob, team)
    teammate = _added_by(client, project, "bob", own["login_id"])

    preview = _preview(client, bob)

    assert preview["blocking_teams"] == []
    listed = {c["id"]: c for c in preview["model_connections"]}
    assert set(listed) == {own["login_id"], logged_for_team["login_id"], key}
    mine = listed[own["login_id"]]
    assert (mine["kind"], mine["personal"], mine["logged_in_by_you"]) == (
        "subscription",
        True,
        False,
    )
    assert [(t["name"], t["personal"]) for t in mine["teams"]][1:] == [
        ("Model lab", False)
    ]
    assert mine["teams"][0]["personal"] is True
    assert [a["id"] for a in mine["assistants"]] == [str(teammate)]
    teams_own = listed[logged_for_team["login_id"]]
    assert (teams_own["personal"], teams_own["logged_in_by_you"]) == (False, True)
    assert [t["name"] for t in teams_own["teams"]] == ["Model lab"]
    assert listed[key]["kind"] == "api_key"
    assert [c["id"] for c in preview["computers"]] == [own_machine["device_id"]]

    def in_use() -> tuple[set[str], set[str], bool]:
        """The subscription logins still usable, which of Bob's two machines
        are still enrolled, and whether his key is still kept."""

        async def read():
            async with client.test_factory() as db:
                logins = set(
                    await db.scalars(
                        select(DeviceClaudeLoginRow.id).where(
                            DeviceClaudeLoginRow.logged_in.is_(True),
                            DeviceClaudeLoginRow.revoked_at.is_(None),
                        )
                    )
                )
                machines = set(
                    await db.scalars(
                        select(DeviceRow.device_id).where(
                            DeviceRow.device_id.in_(
                                [own_machine["device_id"], shared_machine["device_id"]]
                            )
                        )
                    )
                )
                kept = await db.get(AccountConnection, uuid.UUID(key)) is not None
                return logins, machines, kept

        return client.portal.call(read)

    logins_before, machines_before, _ = in_use()
    _close(client, monkeypatch, "bob")
    logins_after, machines_after, key_kept = in_use()
    assert logins_before - logins_after == {
        c["id"] for c in preview["model_connections"] if c["kind"] == "subscription"
    }
    assert alices_login in logins_after
    assert not key_kept
    assert machines_before - machines_after == {c["id"] for c in preview["computers"]}
    assert shared_machine["device_id"] in machines_after


def test_each_team_that_holds_the_closing_says_what_holds_it(client):
    owner = sign_in(client, _handle("lead"))
    member = sign_in(client, _handle("member"))
    invited = sign_in(client, _handle("invited"))
    crowded, _ = _shared_team(client, owner.handle, member.handle)
    open_one, _ = _shared_team(client, owner.handle)
    quiet, _ = _shared_team(client, owner.handle)
    sent = client.post(
        f"/teams/{open_one}/invitations",
        json={"userId": _user_id(client, invited.handle)},
        headers=_auth(owner.token),
    )
    assert sent.status_code == 201, sent.text
    opened = client.patch(
        f"/teams/{open_one}/join-link",
        json={"approval": False},
        headers=_auth(owner.token),
    )
    assert opened.status_code == 200, opened.text

    blocking = {
        team["id"]: team
        for team in _preview(client, _auth(owner.token))["blocking_teams"]
    }

    assert set(blocking) == {crowded, open_one}
    assert quiet not in blocking
    assert {
        k: blocking[crowded][k]
        for k in ("has_other_members", "pending_invitations", "open_to_join")
    } == {"has_other_members": True, "pending_invitations": 0, "open_to_join": False}
    assert {
        k: blocking[open_one][k]
        for k in ("has_other_members", "pending_invitations", "open_to_join")
    } == {"has_other_members": False, "pending_invitations": 1, "open_to_join": True}
    assert blocking[crowded]["handle"]


def test_a_teammate_in_a_project_they_left_is_not_named(client):
    """Alice adds a teammate on the team subscription Bob logged in. The list
    names it while Bob is in its project; once he has left that project the
    subscription is still listed, as closing still stops it, but the
    teammate and its project are not named to him."""
    from app.domain.project.models import ProjectMemberExclusion

    project, team, _, _ = setup_team(client)
    bob = {"Authorization": f"Bearer {seed_user(client, 'bob')}"}
    login = _logged_in(client, team, "bob", computer="bobs-laptop")["login_id"]
    teammate = _added_by(client, project, "alice", login)

    def named() -> list[str]:
        listed = {c["id"]: c for c in _preview(client, bob)["model_connections"]}
        return [a["id"] for a in listed[login]["assistants"]]

    assert named() == [str(teammate)]

    async def leave():
        async with client.test_factory() as db:
            db.add(
                ProjectMemberExclusion(project_id=uuid.UUID(project), user_handle="bob")
            )
            await db.commit()

    client.portal.call(leave)

    assert named() == []
