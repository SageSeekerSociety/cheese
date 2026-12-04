"""Device-held team model connections and their latest check and usage."""

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.agent.owner_provider import OWNER_CHANNEL
from app.domain.agent_instance.models import PersonalModelResource
from app.domain.agent_session.services import AgentSessionService
from app.domain.device import claude_login
from app.domain.device.claude_login import computer_name
from app.domain.device.login_kind import FIRST_LOGIN
from app.domain.device.models import (
    DeviceClaudeLoginRow,
    DeviceRow,
    ModelCredentialHost,
)


async def of_team(
    db: AsyncSession, team_id: int, hub, viewer_user_id: int | None = None
) -> list[dict]:
    """The team's subscription logins in use, the most recently confirmed
    first. A removed one is gone from the list at once, whether or not its
    computer has logged it out yet (`owner_login.revoke`)."""
    rows = (
        await db.execute(
            select(
                DeviceClaudeLoginRow,
                DeviceRow.name,
                ModelCredentialHost.name,
            )
            .outerjoin(DeviceRow, DeviceRow.device_id == DeviceClaudeLoginRow.host_id)
            .outerjoin(
                ModelCredentialHost,
                ModelCredentialHost.id == DeviceClaudeLoginRow.host_id,
            )
            .where(
                or_(
                    DeviceClaudeLoginRow.team_id == team_id,
                    DeviceClaudeLoginRow.id.in_(
                        select(PersonalModelResource.login_id).where(
                            PersonalModelResource.team_id == team_id
                        )
                    ),
                ),
                DeviceClaudeLoginRow.logged_in.is_(True),
                DeviceClaudeLoginRow.revoked_at.is_(None),
            )
            # One machine's logins are confirmed in one answer: the first
            # login first, then the same order on every read.
            .order_by(
                DeviceClaudeLoginRow.checked_at.desc(),
                DeviceClaudeLoginRow.local_id != FIRST_LOGIN,
                DeviceClaudeLoginRow.local_id,
            )
        )
    ).all()
    used = await AgentSessionService(db).last_used_on(
        OWNER_CHANNEL, [row.host_id for row, *_ in rows]
    )

    def account_shown(login: DeviceClaudeLoginRow) -> bool:
        """Whether the viewer may see which Claude account a login is: a team's
        own subscription to the team, a member's personal one only to them,
        wherever it is stored or shared."""
        if login.owner_user_id is None:
            return login.team_id == team_id
        return login.owner_user_id == viewer_user_id

    return [
        {
            **claude_login.view(login),
            "owner_user_id": login.owner_user_id,
            "home_team_id": login.team_id,
            "allowed_models": login.allowed_models,
            "device_id": login.host_id,
            "device_name": computer_name(name, host_name, login.host_id),
            "account_email": login.account_email if account_shown(login) else None,
            "account_org": login.account_org if account_shown(login) else None,
            "online": hub.is_online(login.host_id),
            "last_used_at": used[login.host_id].isoformat()
            if login.host_id in used
            else None,
        }
        for login, name, host_name in rows
    ]
