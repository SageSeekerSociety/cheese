"""Closing an account: what of a person goes, and what stays.

The privacy policy promises that a closed account's personal information is
deleted or anonymised. What goes is everything that says who the person is or
lets anyone act as them: their address, password, profile, real-name record,
every way of signing in (sessions, trusted browsers, passkeys, second factor,
third-party logins), their personal team's devices and model connections,
their personal team's agents' access,
their saved integration secrets, their private assistant conversations, the
notifications addressed to them, and their places in teams, projects and rooms.

An account that is the only owner of a team someone else is in, or could
still enter by a pending invitation or by joining that needs no approval, is
not closed until it hands that team on or shuts that way in: nothing else
can ever give the team an owner again, as GitHub also requires before
deleting an account. A team nobody else is in or can enter does not hold it.

What stays is what other people still need: messages, documents and tasks
they wrote in shared rooms (shown as 「已注销用户」), records of who read
their real-name data, usage and billing records, and their consent records,
which the privacy policy says outlive the account.

The handle stays on the closed row and can never be taken again. Rooms,
rosters, reviews and routines refer to people by handle; a new account with
the same handle would inherit authority and authorship it never had.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import and_, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import ConflictError
from app.core.sentences import listing, say
from app.domain.admin.models import PlatformAdmin
from app.domain.agent_instance.models import (
    AccountConnection,
    AgentInstance,
    OwnAgent,
)
from app.domain.assistant.models import (
    AssistantChange,
    AssistantConversation,
    AssistantGateCheck,
    AssistantGatewayKey,
    AssistantProposal,
    AssistantRules,
)
from app.domain.block import message_reads
from app.domain.device.models import (
    DeviceClaudeLoginRow,
    DeviceRow,
    ModelCredentialHost,
)
from app.domain.integration.models import Integration
from app.domain.local_fs.models import LocalDirectoryGrantRow
from app.domain.notification.models import Notification
from app.domain.notification.push_models import PushSubscription
from app.domain.oauth.models import UserOAuthConnection
from app.domain.passkey.models import PasskeyCredential, PasskeyPrompt
from app.domain.project.models import Project, ProjectMember
from app.domain.team.models import (
    ApplicationType,
    Team,
    TeamMembershipApplication,
    TeamUserRelation,
)
from app.domain.team.protocol import (
    ApplicationStatus,
    TeamMemberRole,
    TeamVisibility,
)
from app.domain.topic.models import TopicMembership, TopicReadState
from app.domain.user.models import (
    User,
    UserBackupCode,
    UserProfile,
    UserRealNameIdentity,
    UserSession,
    UserTrustedDevice,
    UserTwoFactor,
)

#: What a closed account is called wherever a name is shown for it.
DELETED_NICKNAME = "已注销用户"


def tombstone_email(user_id: int) -> str:
    """An address nobody reads (``app.core.email.PLACEHOLDER_EMAIL_DOMAINS``),
    unique per account, so the person's real address is free to register
    again."""
    return f"deleted-{user_id}@placeholder.internal"


@dataclass(frozen=True)
class Closed:
    user_id: int
    handle: str
    # The machines their subscriptions were removed from, or their execution
    # machines were, as ``(machine id, credential host id or None)``: once the
    # closing commits, each logs those logins out and loses its connection if
    # nothing else uses it (`owner_login.settle_removed`).
    machines: list[tuple[str, str | None]] = field(default_factory=list)


@dataclass(frozen=True)
class OnlyOwned:
    """A team that holds the closing, and each thing that holds it: someone
    else is in it, someone is invited to it, or anyone who reaches it can
    join without approval."""

    id: int
    handle: str | None
    name: str
    has_other_members: bool
    pending_invitations: int
    open_to_join: bool


async def teams_only_they_own(session: AsyncSession, user_id: int) -> list[OnlyOwned]:
    """The teams ``user_id`` is the only owner of while someone else is in
    them or could still come in: a pending invitation, or joining with no
    approval by a public team's page or by its join link."""
    mine = aliased(TeamUserRelation)
    other = aliased(TeamUserRelation)
    someone_else = exists().where(
        other.team_id == Team.id,
        other.user_id != user_id,
        other.deleted_at.is_(None),
    )
    another_owner = someone_else.where(other.role == TeamMemberRole.OWNER)
    invited = (
        select(func.count())
        .where(
            TeamMembershipApplication.team_id == Team.id,
            TeamMembershipApplication.type == ApplicationType.INVITATION.value,
            TeamMembershipApplication.status == ApplicationStatus.PENDING.value,
            TeamMembershipApplication.deleted_at.is_(None),
        )
        .correlate(Team)
        .scalar_subquery()
    )
    # With approval on, a join only files a request, and nobody is left to
    # grant it. Off, whoever can reach the team is in: a public shared team by
    # its page, any team by its link.
    open_to_join = Team.join_approval.is_(False) & (
        Team.join_token.is_not(None)
        | (
            Team.personal_owner_user_id.is_(None)
            & (Team.visibility == TeamVisibility.PUBLIC.value)
        )
    )
    rows = await session.execute(
        select(
            Team.id,
            Team.handle,
            Team.name,
            someone_else.label("someone_else"),
            invited.label("invited"),
            open_to_join.label("open_to_join"),
        )
        .join(mine, mine.team_id == Team.id)
        .where(
            mine.user_id == user_id,
            mine.role == TeamMemberRole.OWNER,
            mine.deleted_at.is_(None),
            Team.deleted_at.is_(None),
            someone_else | (invited > 0) | open_to_join,
            ~another_owner,
        )
        .order_by(Team.name)
    )
    return [
        OnlyOwned(
            id=row.id,
            handle=row.handle,
            name=row.name,
            has_other_members=bool(row.someone_else),
            pending_invitations=int(row.invited),
            open_to_join=bool(row.open_to_join),
        )
        for row in rows
    ]


@dataclass(frozen=True)
class Stopped:
    """What closing ``user_id``'s account takes out of use: the subscription
    logins it revokes, the platform-kept keys and model services of their
    own team it deletes, and their own team's execution machines it removes.
    One reading, for the closing and for the list shown before it
    (``close_preview``), so the list says what the closing does."""

    logins: list[DeviceClaudeLoginRow]
    connections: list[AccountConnection]
    devices: list[DeviceRow]

    @property
    def logins_in_use(self) -> list[DeviceClaudeLoginRow]:
        """The logins someone can use now, the ones the closing stops. The
        rest — not logged in yet, or logged out on their machine — are
        revoked too, so none comes back for a closed account, but nothing
        runs on them and no page lists them."""
        return [login for login in self.logins if login.logged_in]


async def what_closing_stops(session: AsyncSession, user_id: int) -> Stopped:
    """Their subscription logins — their personal ones, and the team
    connections they logged in — wherever they are stored or shared; the keys
    and model services kept for their own team; and their own team's
    machines. The machines they enrolled into a shared team, and a shared
    team's keys, outlive them."""
    personal_teams = select(Team.id).where(Team.personal_owner_user_id == user_id)
    logins = await session.scalars(
        select(DeviceClaudeLoginRow)
        .where(
            or_(
                DeviceClaudeLoginRow.owner_user_id == user_id,
                DeviceClaudeLoginRow.team_id.in_(personal_teams),
                # A team connection's subscription is the person's who
                # logged it in: it goes with them. The team's execution
                # machines and its other connections stay.
                and_(
                    DeviceClaudeLoginRow.owner_user_id.is_(None),
                    DeviceClaudeLoginRow.logged_in_by_user_id == user_id,
                ),
            ),
            DeviceClaudeLoginRow.revoked_at.is_(None),
        )
        .order_by(DeviceClaudeLoginRow.checked_at.desc(), DeviceClaudeLoginRow.id)
    )
    connections = await session.scalars(
        select(AccountConnection)
        .where(AccountConnection.team_id.in_(personal_teams))
        .order_by(AccountConnection.created_at, AccountConnection.id)
    )
    devices = await session.scalars(
        select(DeviceRow)
        .where(DeviceRow.team_id.in_(personal_teams))
        .order_by(DeviceRow.created_at, DeviceRow.device_id)
    )
    return Stopped(
        logins=list(logins.all()),
        connections=list(connections.all()),
        devices=list(devices.all()),
    )


async def close_account(session: AsyncSession, user_id: int) -> Closed | None:
    """Close the account in the caller's transaction; None when there is no
    live account by that id. Refused (409) while it is the only owner of a
    team someone else is in or could still enter (``teams_only_they_own``). The caller commits, then calls
    ``app.core.deleted_accounts.mark_deleted`` so access tokens already issued
    stop working before they expire."""
    user = await session.scalar(
        select(User).where(User.id == user_id, User.deleted_at.is_(None))
    )
    if user is None:
        return None
    owned = await teams_only_they_own(session, user_id)
    if owned:
        raise ConflictError(
            say(
                "accountCloseOwnsTeams",
                teams=listing([team.name for team in owned], quoted=True),
            )
        )
    now = datetime.now(UTC)
    handle = user.username

    # Who they are.
    user.email = tombstone_email(user_id)
    user.email_domain = None
    user.hashed_password = None
    user.language = None
    user.timezone = None
    user.updated_at = now
    user.deleted_at = now
    await session.execute(
        update(UserProfile)
        .where(UserProfile.user_id == user_id, UserProfile.deleted_at.is_(None))
        .values(
            nickname=DELETED_NICKNAME,
            intro="",
            avatar_id=1,
            updated_at=now,
            deleted_at=now,
        )
    )
    await session.execute(
        update(UserRealNameIdentity)
        .where(UserRealNameIdentity.user_id == user_id)
        .values(
            real_name="",
            student_id="",
            grade="",
            major="",
            class_name="",
            updated_at=now,
            deleted_at=now,
        )
    )

    # Every way of signing in or acting as them.
    for model in (
        UserSession,
        UserTrustedDevice,
        UserTwoFactor,
        UserBackupCode,
        UserOAuthConnection,
        PasskeyCredential,
        PasskeyPrompt,
        PushSubscription,
        AssistantGatewayKey,
    ):
        await session.execute(delete(model).where(model.user_id == user_id))
    # Their machines and subscriptions (``what_closing_stops``): their
    # logins are removed wherever they are stored or shared, their own team's
    # keys and machines go; the logins on a machine are logged out, and a
    # computer connected only for them loses its connection, once this
    # commits (``Closed.machines``). A login keeps its row: teammates and
    # links that name it stay readable.
    await session.execute(
        delete(LocalDirectoryGrantRow).where(
            LocalDirectoryGrantRow.owner_user_id == user_id
        )
    )
    stopped = await what_closing_stops(session, user_id)
    machines = {
        (login.host_id, login.host_id) for login in stopped.logins if login.host_id
    }
    for login in stopped.logins:
        login.revoked_at, login.logged_in, login.name = now, False, None
        # Removed, it no longer keeps its host (`credential_host.HOLD`), as
        # in `owner_login.revoke`.
        login.confirmed_at = None
    devices = [device.device_id for device in stopped.devices]
    hosts = set(
        await session.scalars(
            select(ModelCredentialHost.id).where(ModelCredentialHost.id.in_(devices))
        )
    )
    machines |= {(device, device if device in hosts else None) for device in devices}
    await session.execute(delete(DeviceRow).where(DeviceRow.device_id.in_(devices)))
    # Their own team's keys go; shared team resources outlive the member.
    await session.execute(
        delete(AccountConnection).where(
            AccountConnection.id.in_([row.id for row in stopped.connections])
        )
    )
    # Retire personal-team agents; shared-team agents keep working.
    own = (
        select(OwnAgent.instance_id)
        .join(AgentInstance, AgentInstance.id == OwnAgent.instance_id)
        .join(Project, Project.id == AgentInstance.project_id)
        .join(Team, Team.id == Project.team_id)
        .where(Team.personal_owner_user_id == user_id)
    )
    await session.execute(
        update(AgentInstance).where(AgentInstance.id.in_(own)).values(is_active=False)
    )
    await session.execute(
        delete(Integration).where(Integration.owner_user_id == user_id)
    )
    await session.execute(
        delete(AssistantConversation).where(AssistantConversation.user_id == user_id)
    )
    await session.execute(
        delete(AssistantChange).where(AssistantChange.user_id == user_id)
    )
    await session.execute(
        delete(AssistantProposal).where(AssistantProposal.user_id == user_id)
    )
    await session.execute(
        delete(AssistantGateCheck).where(AssistantGateCheck.user_id == user_id)
    )
    await session.execute(
        delete(AssistantRules).where(AssistantRules.user_id == user_id)
    )
    await session.execute(
        delete(Notification).where(
            or_(
                Notification.receiver_id == user_id,
                Notification.recipient_handle == handle,
            )
        )
    )

    # Their places: what they wrote stays, their seat does not.
    await session.execute(
        update(TeamUserRelation)
        .where(
            TeamUserRelation.user_id == user_id, TeamUserRelation.deleted_at.is_(None)
        )
        .values(deleted_at=now, updated_at=now)
    )
    await session.execute(
        delete(ProjectMember).where(ProjectMember.user_handle == handle)
    )
    await session.execute(
        delete(TopicMembership).where(TopicMembership.member_handle == handle)
    )
    await session.execute(
        delete(TopicReadState).where(TopicReadState.user_handle == handle)
    )
    await message_reads.forget_reader(session, handle)
    await session.execute(delete(PlatformAdmin).where(PlatformAdmin.handle == handle))
    await session.flush()
    return Closed(
        user_id=user_id,
        handle=handle,
        machines=sorted(
            (m for m in machines if m[0]), key=lambda m: (m[0], m[1] or "")
        ),
    )


async def closed_handles(session: AsyncSession, handles: list[str]) -> list[str]:
    """Which of ``handles`` belong to closed accounts."""
    wanted = sorted({h for h in handles if h})
    if not wanted:
        return []
    rows = await session.scalars(
        select(User.username).where(
            User.username.in_(wanted), User.deleted_at.is_not(None)
        )
    )
    return sorted(set(rows))
