"""What a person reads before closing their account: what holds the closing,
and what the closing takes out of use.

Read from the same selection the closing acts on (``deletion.what_closing_stops``)
and the same check that refuses it (``deletion.teams_only_they_own``), so the
list never names something the closing leaves running, nor leaves out
something it stops.
"""

import uuid
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.account.deletion import teams_only_they_own, what_closing_stops
from app.domain.agent_instance.models import (
    AgentInstance,
    OwnAgent,
    PersonalModelResource,
)
from app.domain.project.models import Project
from app.domain.project.repositories import ProjectRepository
from app.domain.team.models import Team
from app.domain.user.models import User


async def close_preview(session: AsyncSession, user_id: int) -> dict:
    """``blocking_teams``: the teams to hand on or shut first, each with what
    holds it. ``model_connections``: each subscription, key or model service
    the closing stops, the teams using it and the AI teammates that stop with
    it. ``computers``: the machines of their own team that are removed."""
    blocking = await teams_only_they_own(session, user_id)
    stopped = await what_closing_stops(session, user_id)
    logins = stopped.logins_in_use
    login_ids = [login.id for login in logins]
    connection_ids = [row.id for row in stopped.connections]

    # Each connection's teams: the one it belongs to, then every team it is
    # shared into.
    homes = {login.team_id for login in logins} | {
        row.team_id for row in stopped.connections
    }
    shared = (
        await session.execute(
            select(
                PersonalModelResource.login_id,
                PersonalModelResource.account_connection_id,
                PersonalModelResource.team_id,
            ).where(
                PersonalModelResource.login_id.in_(login_ids)
                | PersonalModelResource.account_connection_id.in_(connection_ids)
            )
        )
    ).all()
    teams = {
        row.id: row
        for row in await session.execute(
            select(Team.id, Team.name, Team.personal_owner_user_id).where(
                Team.id.in_(homes | {row.team_id for row in shared}),
                Team.deleted_at.is_(None),
            )
        )
    }
    shared_into: dict[str | uuid.UUID, list[int]] = defaultdict(list)
    for login_id, connection_id, team_id in shared:
        shared_into[login_id or connection_id].append(team_id)

    def team_list(home: int | None, key: str | uuid.UUID) -> list[dict]:
        listed = [
            {
                "id": team_id,
                "name": teams[team_id].name,
                "personal": teams[team_id].personal_owner_user_id is not None,
            }
            for team_id in dict.fromkeys([home, *shared_into[key]])
            if team_id in teams
        ]
        # Their own team first, the shared ones by name.
        return sorted(listed, key=lambda t: (not t["personal"], t["name"], t["id"]))

    # The AI teammates still working on each of them, named only in the
    # projects the person can see: a teammate added on their subscription in
    # a project they left, or of a team they left, stops as well, but its
    # project is not theirs to read about.
    handle = await session.scalar(select(User.username).where(User.id == user_id))
    visible = {
        project.id
        for project in await ProjectRepository(session).list_visible_to(
            handle=handle, user_id=user_id
        )
    }
    on_connection: dict[str | uuid.UUID, list[dict]] = defaultdict(list)
    for agent in await session.execute(
        select(
            OwnAgent.login_id,
            OwnAgent.account_connection_id,
            AgentInstance.id,
            AgentInstance.display_name,
            AgentInstance.handle,
            Project.name.label("project"),
            Team.name.label("team"),
            Team.personal_owner_user_id,
        )
        .join(AgentInstance, AgentInstance.id == OwnAgent.instance_id)
        .join(Project, Project.id == AgentInstance.project_id)
        .join(Team, Team.id == Project.team_id)
        .where(
            OwnAgent.login_id.in_(login_ids)
            | OwnAgent.account_connection_id.in_(connection_ids),
            AgentInstance.is_active.is_(True),
            Project.id.in_(visible),
        )
        .order_by(AgentInstance.display_name, AgentInstance.id)
    ):
        on_connection[agent.login_id or agent.account_connection_id].append(
            {
                "id": str(agent.id),
                "name": agent.display_name or agent.handle,
                "project": agent.project,
                "team": agent.team,
                "team_personal": agent.personal_owner_user_id is not None,
            }
        )

    def personal(team_id: int | None, owner_user_id: int | None) -> bool:
        team = teams.get(team_id)
        return owner_user_id is not None or (
            team is not None and team.personal_owner_user_id is not None
        )

    connections = [
        {
            "id": login.id,
            "name": login.name,
            "kind": "subscription",
            "subscription_type": login.subscription_type,
            "model": None,
            "key_last4": None,
            "personal": personal(login.team_id, login.owner_user_id),
            "logged_in_by_you": not personal(login.team_id, login.owner_user_id)
            and login.logged_in_by_user_id == user_id,
            "teams": team_list(login.team_id, login.id),
            "assistants": on_connection[login.id],
        }
        for login in logins
    ] + [
        {
            "id": str(row.id),
            "name": row.name,
            "kind": row.kind,
            "subscription_type": None,
            "model": row.model,
            "key_last4": row.key_last4,
            "personal": True,
            "logged_in_by_you": False,
            "teams": team_list(row.team_id, row.id),
            "assistants": on_connection[row.id],
        }
        for row in stopped.connections
    ]
    return {
        "blocking_teams": [
            {
                "id": team.id,
                "handle": team.handle,
                "name": team.name,
                "has_other_members": team.has_other_members,
                "pending_invitations": team.pending_invitations,
                "open_to_join": team.open_to_join,
            }
            for team in blocking
        ],
        "model_connections": connections,
        "computers": [
            {"id": device.device_id, "name": device.name} for device in stopped.devices
        ],
    }
