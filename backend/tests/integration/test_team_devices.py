"""Team enrollment, management and project isolation over the public API."""

import asyncio
from datetime import UTC, datetime

from sqlalchemy import select

from app.domain.device.wiring import sql_device_service
from app.domain.project.models import Project
from app.domain.team.repositories import TeamRepository
from app.domain.user.models import User
from tests.conftest import seed_user
from tests.integration.conftest import a_team


def setup_team(client):
    tokens = {
        name: {"Authorization": f"Bearer {seed_user(client, name)}"}
        for name in ("enroller", "admin", "member", "outsider")
    }

    async def seed():
        async with client.test_factory() as db:
            ids = dict(
                (
                    await db.execute(
                        select(User.username, User.id).where(User.username.in_(tokens))
                    )
                ).all()
            )
            team = await a_team(db)
            other = await a_team(db)
            repo = TeamRepository(db)
            await repo.add_member(team, ids["enroller"], 1)
            await repo.add_member(team, ids["admin"], 1)
            await repo.add_member(team, ids["member"], 2)
            await repo.add_member(other, ids["outsider"], 0)
            project = Project(team_id=team, name="Team work", owner_handle="admin")
            outside = Project(team_id=other, name="Other work", owner_handle="outsider")
            db.add_all([project, outside])
            await db.commit()
            return team, other, project.id, outside.id

    return tokens, asyncio.run(seed())


def enroll(client, headers, team_id=None):
    code = client.post(
        "/connector/auth/device/start", json={"device_name": "Computer"}
    ).json()["device_code"]
    response = client.post(
        "/connector/connect",
        headers=headers,
        json={"device_code": code, "team_id": team_id},
    )
    assert response.status_code == 200, response.text
    return response.json(), code


def test_team_admin_can_manage_another_members_enrollment(client):
    headers, (team, _, _, _) = setup_team(client)
    device, _ = enroll(client, headers["enroller"], team)
    renamed = client.patch(
        f"/connector/my/devices/{device['device_id']}",
        headers=headers["admin"],
        json={"name": "Team computer"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Team computer"


def test_enroller_loses_management_when_leaving_and_leaves_resource_with_team(client):
    headers, (team, _, project, outside) = setup_team(client)
    device, code = enroll(client, headers["enroller"], team)
    did = device["device_id"]

    async def leave():
        async with client.test_factory() as db:
            user = await db.scalar(select(User.id).where(User.username == "enroller"))
            relation = await TeamRepository(db).get_member_relation(team, user)
            relation.deleted_at = datetime.now(UTC)
            await db.commit()

    asyncio.run(leave())
    for name in ("enroller", "member", "outsider"):
        response = client.patch(
            f"/connector/my/devices/{did}", headers=headers[name], json={"name": "No"}
        )
        assert response.status_code == 403, (name, response.text)
    listed = client.get(f"/connector/teams/{team}/devices", headers=headers["admin"])
    assert [d["device_id"] for d in listed.json()["devices"]] == [did]
    assert listed.json()["can_manage"] is True
    member_view = client.get(
        f"/connector/teams/{team}/devices", headers=headers["member"]
    )
    assert member_view.json()["can_manage"] is False
    assert (
        client.get(
            f"/connector/teams/{team}/devices", headers=headers["enroller"]
        ).status_code
        == 403
    )

    async def routing():
        async with client.test_factory() as db:
            service = sql_device_service(db)
            return await service.serves_project(
                did, project
            ), await service.serves_project(did, outside)

    assert asyncio.run(routing()) == (True, False)
    for name in ("enroller", "member", "outsider"):
        assert (
            client.delete(
                f"/connector/my/devices/{did}", headers=headers[name]
            ).status_code
            == 403
        )
    assert (
        client.delete(
            f"/connector/my/devices/{did}", headers=headers["admin"]
        ).status_code
        == 200
    )
    poll = client.post("/connector/auth/device/poll", json={"device_code": code})
    assert poll.json() == {"status": "pending"}


def test_remaining_admin_can_revoke_the_departed_enrollers_directory_grant(client):
    headers, (team, _, _, _) = setup_team(client)
    device, _ = enroll(client, headers["enroller"], team)
    path = f"/connector/my/devices/{device['device_id']}/directories"
    granted = client.post(
        path,
        headers=headers["enroller"],
        json={"path": "/home/team/work", "platform": "linux", "scope": "user"},
    )
    assert granted.status_code == 200, granted.text
    grant_id = granted.json()["id"]

    async def leave():
        async with client.test_factory() as db:
            user = await db.scalar(select(User.id).where(User.username == "enroller"))
            relation = await TeamRepository(db).get_member_relation(team, user)
            relation.deleted_at = datetime.now(UTC)
            await db.commit()

    asyncio.run(leave())
    listed = client.get(path, headers=headers["admin"])
    assert [g["id"] for g in listed.json()["directories"]] == [grant_id]
    assert (
        client.delete(f"{path}/{grant_id}", headers=headers["enroller"]).status_code
        == 404
    )
    removed = client.delete(f"{path}/{grant_id}", headers=headers["admin"])
    assert removed.status_code == 200, removed.text
    assert client.get(path, headers=headers["admin"]).json()["directories"] == []


def test_personal_default_and_independent_second_team_enrollment(client):
    headers, (team, other, _, _) = setup_team(client)
    personal, _ = enroll(client, headers["enroller"])
    shared, _ = enroll(client, headers["enroller"], team)
    assert personal["team_id"] != shared["team_id"]
    assert personal["device_id"] != shared["device_id"]
    assert shared["team_id"] == team
    code = client.post("/connector/auth/device/start", json={}).json()["device_code"]
    for actor, tid in (("member", team), ("enroller", other)):
        response = client.post(
            "/connector/connect",
            headers=headers[actor],
            json={"device_code": code, "team_id": tid},
        )
        assert response.status_code == 403, response.text


def test_desktop_enrollments_list_only_current_teams_with_the_raw_device_shape(client):
    headers, (team, other, _, _) = setup_team(client)
    shared, _ = enroll(client, headers["enroller"], team)
    private, _ = enroll(client, headers["outsider"], other)

    listed = client.get("/connector/my/team-devices", headers=headers["member"])

    assert listed.status_code == 200, listed.text
    [device] = listed.json()["devices"]
    assert device == {
        "device_id": shared["device_id"],
        "name": "Computer",
        "online": False,
        "team_id": team,
        "last_seen_at": None,
        "screens": [],
    }
    outside = client.get("/connector/my/team-devices", headers=headers["outsider"])
    assert [d["device_id"] for d in outside.json()["devices"]] == [private["device_id"]]
    assert client.get("/connector/my/team-devices").status_code == 401


def test_team_lending_endpoints_are_gone(client):
    headers, (team, _, _, _) = setup_team(client)
    device, _ = enroll(client, headers["enroller"], team)
    did = device["device_id"]
    assert client.post(
        f"/connector/my/devices/{did}/teams",
        headers=headers["enroller"],
        json={"team_id": team},
    ).status_code in (404, 405)
    assert client.delete(
        f"/connector/my/devices/{did}/teams/{team}", headers=headers["enroller"]
    ).status_code in (404, 405)


def test_closing_the_enroller_keeps_the_shared_teams_device(client):
    from app.domain.account.deletion import close_account

    headers, (team, _, project, _) = setup_team(client)
    shared, _ = enroll(client, headers["enroller"], team)
    personal, _ = enroll(client, headers["enroller"])

    async def close_and_read():
        async with client.test_factory() as db:
            user = await db.scalar(select(User.id).where(User.username == "enroller"))
            await close_account(db, user)
            await db.commit()
        async with client.test_factory() as db:
            devices = sql_device_service(db)
            return (
                await devices.serves_project(shared["device_id"], project),
                await devices.get_device(personal["device_id"]),
            )

    assert asyncio.run(close_and_read()) == (True, None)
    listed = client.get(f"/connector/teams/{team}/devices", headers=headers["admin"])
    assert [d["device_id"] for d in listed.json()["devices"]] == [shared["device_id"]]


def test_device_lists_do_not_include_model_or_project_work_summaries(client):
    headers, (team, _, _, _) = setup_team(client)
    device, _ = enroll(client, headers["enroller"], team)
    for endpoint in (
        f"/connector/teams/{team}/devices",
        "/connector/my/team-devices",
        "/connector/my/devices",
    ):
        response = client.get(
            endpoint,
            headers=headers["admin"]
            if endpoint != "/connector/my/devices"
            else headers["enroller"],
        )
        assert response.status_code == 200, response.text
        [row] = response.json()["devices"]
        assert row["device_id"] == device["device_id"]
        assert not {"logins", "claude_code", "in_use"} & row.keys()


def _said(client, device_id, key, **params):
    """The machine answered that it cannot give a session a sandbox, and why."""
    from app.domain.device import sandbox

    async def record():
        async with client.test_factory() as db:
            await sql_device_service(db).record_sandbox_check(
                device_id,
                isolates=False,
                reason=sandbox.kept({"key": key, "params": params}),
            )
            await db.commit()

    asyncio.run(record())


APPARMOR_FIX = (
    'sudo "$(command -v cheesehost)" --profile team-12 sandbox allow --user alice'
)


def test_team_admins_read_why_a_machine_cannot_isolate_and_the_command_that_fixes_it(
    client,
):
    """The devices page and the approval page show a team's administrators why
    a machine cannot give a session a sandbox, with the command to run on it,
    filled in with the account and profile the machine reported. A member who
    does not manage the team's machines is shown neither."""
    headers, (team, _, _, _) = setup_team(client)
    device, _ = enroll(client, headers["enroller"], team)
    did = device["device_id"]

    def listed(who):
        rows = client.get(f"/connector/teams/{team}/devices", headers=headers[who])
        return rows.json()["devices"][0]

    assert listed("admin")["sandbox"] is None
    unanswered = client.get(
        f"/connector/my/devices/{did}/sandbox", headers=headers["admin"]
    )
    assert unanswered.status_code == 200, unanswered.text
    assert unanswered.json() is None

    _said(client, did, "sandboxAppArmor", user="alice", profile="team-12")
    shown = listed("admin")["sandbox"]
    assert shown["isolates"] is False
    assert shown["reason"]["key"] == "sandboxAppArmor"
    assert shown["command"] == APPARMOR_FIX
    read = client.get(f"/connector/my/devices/{did}/sandbox", headers=headers["admin"])
    assert read.json()["command"] == APPARMOR_FIX

    assert "sandbox" not in listed("member")
    refused = client.get(
        f"/connector/my/devices/{did}/sandbox", headers=headers["member"]
    )
    assert refused.status_code == 403


def test_a_machine_with_no_command_to_run_gets_none(client):
    """Windows has no sandbox mode and nothing to run that adds one."""
    headers, (team, _, _, _) = setup_team(client)
    device, _ = enroll(client, headers["enroller"], team)
    _said(client, device["device_id"], "sandboxNoneOnWindows", system="win32")
    shown = client.get(
        f"/connector/my/devices/{device['device_id']}/sandbox",
        headers=headers["admin"],
    ).json()
    assert shown["isolates"] is False
    assert shown["command"] is None


def test_the_connector_reads_its_own_answer_in_english(client):
    """`cheesehost link connect` reads, with the machine's own credential, what
    the machine answered: the reason in English and the command that fixes it."""
    headers, (team, _, _, _) = setup_team(client)
    device, code = enroll(client, headers["enroller"], team)
    token = client.post(
        "/connector/auth/device/poll", json={"device_code": code}
    ).json()["token"]
    machine = {"Authorization": f"Bearer {token}"}

    assert client.get("/connector/device/sandbox", headers=machine).json() is None
    _said(
        client, device["device_id"], "sandboxAppArmor", user="alice", profile="team-12"
    )
    answer = client.get("/connector/device/sandbox", headers=machine).json()
    assert answer["isolates"] is False
    assert answer["reason"].startswith(
        "The system's AppArmor policy blocks sandbox mode."
    )
    assert answer["command"] == APPARMOR_FIX
    stranger = client.get(
        "/connector/device/sandbox", headers={"Authorization": "Bearer nobody"}
    )
    assert stranger.status_code == 401
