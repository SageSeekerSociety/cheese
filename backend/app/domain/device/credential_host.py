"""Revoking a model-credential host once nothing uses it.

A ``ModelCredentialHost`` is a computer's connection to the platform for the
subscription logins it holds (`agent.credential_login`), apart from any
execution enrollment on it. Once the last of those logins is removed on
「模型连接」, and the execution machine on it (if any) is removed on 「算力」,
it holds nothing a page shows, and nothing there can take its connection
away. So the platform takes it away itself, when — and only when — nothing on
the platform still uses that computer:

- an enrolled execution device with its id (a machine shown on
  「算力」, a self-hosted or whole-machine environment) — enrollment is its
  own thing, and a login removed on it never touches it;
- a login on it, of any harness, that the machine reports logged in;
- a login its owner removed that the machine has not logged out yet: it was
  away when the login was removed, and logs it out as it next connects. Until
  then the computer keeps its connection so it can (``Use.waiting``); its
  owner may instead revoke it at once and leave that login on the machine
  (`release` with ``now``);
- an environment placed on it that is not released, or that sessions are
  still attached to (a placement may bring a released one back there);
- for a while (`HOLD`), a login its owner has not removed that was registered
  or last reported logged in recently: one whose owner is still signing in
  in the browser, or one the machine reported logged out only because it
  could not answer this time (its pinned Claude Code not downloaded yet after
  a release, an unreadable `auth status`). Past that, a login that lapsed on
  the machine no longer holds it: 「模型连接」 does not show such a login, so
  its owner could never remove it, and the host would keep a connection
  nobody can see.

The check runs when its owner removes a login and when an execution machine
on the same connection is removed. When only a removal waiting for the
machine, an environment placed on it, or a recent login kept the host, it is
marked (``release_wanted_at``) and checked again each time the machine
answers for its logins (`owner_login.refresh`) — after it has logged out what
was removed — so the connection goes once nothing is left to wait for; an
enrollment or a login in use again clears the mark. As soon as a commit
lets an environment go (`environment.released`), a marked host nothing in
the database uses any more (`freed`) is asked for its logins then, if it is
online, as if it had just connected: an online computer an environment kept
is not left connected until it next dials. Hosts nothing referenced
before this check existed were revoked once (migration ``b5e83c1f7a62``).

Revoking clears the host's ``token_digest``, so its token opens nothing, and
keeps the digest in ``revoked_token_digest``, so its connector is told the
credential was revoked (`GET /connector/device/me` answers 410) rather than
merely unknown, and removes itself instead of dialling again forever.
"""

import enum
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnExpressionArgument, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.device.models import (
    DeviceClaudeLoginRow,
    DeviceRow,
    ModelCredentialHost,
)
from app.domain.environment.models import (
    RELEASED,
    Environment,
    EnvironmentAttachment,
)

#: How long a login registered on the host, or last reported logged in there,
#: keeps it after the machine stops reporting it logged in (module doc).
HOLD = timedelta(days=1)


class Use(enum.Enum):
    #: Something on the platform uses the host.
    used = "used"
    #: A removed login waits for the machine to log it out.
    waiting = "waiting"
    #: An environment placed on it keeps it until that is released.
    placed = "placed"
    #: Only a login inside its `HOLD` keeps it, for now.
    held = "held"
    #: Nothing does.
    free = "free"


def _on(host_id: str):
    return DeviceClaudeLoginRow.host_id == host_id


def placed_on(machine_id: ColumnExpressionArgument[str] | str):
    """The environments placed on the machine with this id that are not
    released, or that sessions are still attached to: a placement may bring
    a released one back there."""
    return select(Environment.id).where(
        Environment.device_id == machine_id,
        or_(
            Environment.status != RELEASED,
            exists().where(EnvironmentAttachment.environment_id == Environment.id),
        ),
    )


async def use_of(
    session: AsyncSession, host: ModelCredentialHost, *, now: bool = False
) -> Use:
    """What still uses this host (module doc). ``now``: a removal waiting for
    the machine to log a login out does not keep it."""
    # An enrolled machine's connection record has the device's id.
    enrolled = select(DeviceRow.device_id).where(DeviceRow.device_id == host.id)
    # A login being removed (``revoked_at``) holds nothing.
    kept = (_on(host.id), DeviceClaudeLoginRow.revoked_at.is_(None))
    live = select(DeviceClaudeLoginRow.id).where(
        *kept, DeviceClaudeLoginRow.logged_in.is_(True)
    )
    placed = placed_on(host.id)
    pending = select(DeviceClaudeLoginRow.id).where(
        _on(host.id), DeviceClaudeLoginRow.revoked_at.is_not(None)
    )
    recent = select(DeviceClaudeLoginRow.id).where(
        *kept, DeviceClaudeLoginRow.confirmed_at > datetime.now(UTC) - HOLD
    )
    used, waiting, environment, held = (
        await session.execute(
            select(
                or_(exists(enrolled), exists(live)),
                exists(pending),
                exists(placed),
                exists(recent),
            )
        )
    ).one()
    if used:
        return Use.used
    if waiting and not now:
        return Use.waiting
    if environment:
        return Use.placed
    return Use.held if held else Use.free


async def release(session: AsyncSession, host_id: str, *, now: bool = False) -> bool:
    """Revoke the host's credential if nothing uses it any more; True when it
    was revoked now. Only an enrollment or a login in use leaves it unmarked;
    anything else keeping it marks it to be checked again (module doc).

    ``now`` is its owner choosing not to wait for the machine to come back
    and log a removed login out: a removal still waiting does not keep the
    host, and is settled with it — the machine will not connect again to
    carry it out, and the login is out of use already."""
    host = await session.get(
        ModelCredentialHost, host_id, with_for_update=True, populate_existing=True
    )
    if host is None or host.token_digest is None:
        await session.commit()
        return False
    use = await use_of(session, host, now=now)
    if use is not Use.free:
        host.release_wanted_at = None if use is Use.used else datetime.now(UTC)
        # Also ends the transaction holding the host's lock.
        await session.commit()
        return False
    host.revoked_token_digest, host.token_digest = host.token_digest, None
    host.release_wanted_at = None
    await session.execute(
        update(DeviceClaudeLoginRow)
        .where(_on(host_id), DeviceClaudeLoginRow.revoked_at.is_not(None))
        .values(revoked_at=None, logged_in=False)
    )
    await session.commit()
    return True


async def release_wanted(session: AsyncSession, host_id: str) -> bool:
    """Whether a removal left this host to be checked again (module doc)."""
    return (
        await session.scalar(
            select(ModelCredentialHost.release_wanted_at).where(
                ModelCredentialHost.id == host_id
            )
        )
        is not None
    )


async def freed(session: AsyncSession) -> list[str]:
    """The marked hosts (``release_wanted_at``), still holding a token, that
    nothing on the platform uses any more as the database has them: what an
    environment let go may have been the last to keep (module doc). Only the
    machine's own answer settles them (`owner_login.release_freed`)."""
    marked = await session.scalars(
        select(ModelCredentialHost).where(
            ModelCredentialHost.release_wanted_at.is_not(None),
            ModelCredentialHost.token_digest.is_not(None),
            ~exists(placed_on(ModelCredentialHost.id)),
        )
    )
    return [host.id for host in marked if await use_of(session, host) is Use.free]
