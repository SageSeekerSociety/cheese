"""Whose computer a teammate on a Claude subscription runs on.

Its sessions, and so the conversation of every room it sits in, are kept on the
computer the subscription is stored on, and a private channel tells its members
whose computer that is (owner ruling 2026-11-30): an enrolled device's owner;
for a computer connected only to hold logins, whoever logged in on it. A
computer nobody is known to own goes by the one name it has everywhere: its
「设备」 page name, else the name it was connected under, else its id (owner
ruling 2026-11-30: a computer's name or id is not hidden from the team). A
teammate on a key the platform holds keeps nothing on anyone's computer."""

import uuid
from datetime import UTC, datetime

import pytest

from app.domain.agent_instance.models import AccountConnection, AgentInstance, OwnAgent
from app.domain.agent_instance.own import subscription_computers
from app.domain.device.models import (
    DeviceClaudeLoginRow,
    DeviceRow,
    ModelCredentialHost,
)
from app.domain.project.models import Project
from app.domain.team.services import team_service
from app.domain.topic.models import Topic
from tests.integration.conftest import registered
from tests.turn_log import a_topic

pytestmark = pytest.mark.anyio


async def _teammate(session, project, adder_id, connection: dict) -> uuid.UUID:
    agent = AgentInstance(
        project_id=project.id,
        handle=f"own-{uuid.uuid4().hex[:8]}",
        configuration={},
        display_name="Claude Code",
    )
    session.add(agent)
    await session.flush()
    session.add(
        OwnAgent(
            instance_id=agent.id,
            owner_user_id=adder_id,
            harness="claude-code",
            **connection,
        )
    )
    await session.flush()
    return agent.id


async def _login_on(session, project, host: str, *, logged_in_by=None) -> dict:
    login = DeviceClaudeLoginRow(
        team_id=project.team_id,
        host_id=host,
        local_id=f"l-{uuid.uuid4().hex[:6]}",
        installed=True,
        logged_in=True,
        auth_method="claude.ai",
        checked_at=datetime.now(UTC),
        logged_in_by_user_id=logged_in_by,
    )
    session.add(login)
    await session.flush()
    return {"login_id": login.id}


async def _computer(
    session, project, name: str, *, enrolled_owner=None, enrolled=True, team_id=None
):
    host = f"host-{uuid.uuid4().hex[:8]}"
    if enrolled:
        session.add(
            DeviceRow(
                device_id=host,
                name=name,
                team_id=team_id or project.team_id,
                owner_user_id=enrolled_owner,
                created_at=datetime.now(UTC),
            )
        )
    session.add(ModelCredentialHost(id=host, name=name))
    await session.flush()
    return host


async def test_a_teammate_is_attributed_to_the_computer_its_subscription_is_on(
    db_factory,
):
    topic_id = await a_topic(db_factory)
    async with db_factory() as session:
        topic = await session.get(Topic, topic_id)
        project = await session.get(Project, topic.project_id)
        zhang = await registered(session, "zhang")
        li = await registered(session, "li")
        adder = await registered(session, "adder")

        owned = await _computer(session, project, "张的 MacBook", enrolled_owner=zhang)
        on_owned = await _teammate(
            session, project, adder, await _login_on(session, project, owned)
        )
        shared = await _computer(session, project, "实验室工作站")
        on_shared = await _teammate(
            session, project, adder, await _login_on(session, project, shared)
        )
        bare = await _computer(session, project, "li-laptop", enrolled=False)
        on_bare = await _teammate(
            session,
            project,
            adder,
            await _login_on(session, project, bare, logged_in_by=li),
        )
        nobody = await _computer(session, project, "某台笔记本", enrolled=False)
        on_nobody = await _teammate(
            session, project, adder, await _login_on(session, project, nobody)
        )
        elsewhere_team = await team_service(session).ensure_personal_team(li)
        elsewhere = await _computer(
            session, project, "别队的机器", team_id=elsewhere_team.id
        )
        on_elsewhere = await _teammate(
            session, project, adder, await _login_on(session, project, elsewhere)
        )
        key = AccountConnection(
            team_id=project.team_id,
            owner_user_id=None,
            kind="api_key",
            key="sealed",
            key_last4="ABCD",
        )
        session.add(key)
        await session.flush()
        on_key = await _teammate(
            session, project, adder, {"account_connection_id": key.id}
        )

        found = await subscription_computers(
            session,
            [on_owned, on_shared, on_bare, on_nobody, on_elsewhere, on_key],
        )

    assert {i: (c.owner_user_id, c.name) for i, c in found.items()} == {
        on_owned: (zhang, "张的 MacBook"),
        on_shared: (None, "实验室工作站"),
        on_bare: (li, "li-laptop"),
        on_nobody: (None, "某台笔记本"),
        on_elsewhere: (None, "别队的机器"),
    }
