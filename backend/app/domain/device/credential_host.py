"""Revoking a model-credential host once nothing uses it.

A ``ModelCredentialHost`` is a computer that connects to the platform only to
hold subscription logins (`agent.credential_login`): it has no execution
enrollment, so once its owner has removed the last of them on 「模型连接」 it
holds nothing the page shows, and nothing there can take its connection away.
So the platform takes it away itself, when — and only when — nothing on the
platform still uses that computer:

- an enrolled execution device on the same token or id (a machine shown on
  「我的设备」, a self-hosted or whole-machine environment) — enrollment is
  its own thing, and a login removed on it never touches it;
- a login on it, of any harness, that the machine reports logged in;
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

The check runs when its owner removes a login. When only the last kind kept
the host, it is marked (``release_wanted_at``) and checked again each time the
machine answers for its logins (`owner_login.remember`), so the connection
goes once the hold runs out; a login in use again clears the mark. A host
that never had a login removed is never marked, so hosts left as they were
before this check existed stay as they are.

Revoking clears the host's ``token_digest``, so its token opens nothing, and
keeps the digest in ``revoked_token_digest``, so its connector is told the
credential was revoked (`GET /connector/device/me` answers 410) rather than
merely unknown, and removes itself instead of dialling again forever.
"""

import enum
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, or_, select, update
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
    #: Only a login inside its `HOLD` keeps it, for now.
    held = "held"
    #: Nothing does.
    free = "free"


def _on(host_id: str):
    return or_(
        DeviceClaudeLoginRow.host_id == host_id,
        DeviceClaudeLoginRow.device_id == host_id,
    )


async def use_of(session: AsyncSession, host: ModelCredentialHost) -> Use:
    """What still uses this host (module doc)."""
    enrolled = select(DeviceRow.device_id).where(
        or_(
            DeviceRow.device_id == host.id,
            DeviceRow.token_digest == host.token_digest,
        )
    )
    # A login being removed (``revoked_at``) holds nothing.
    kept = (_on(host.id), DeviceClaudeLoginRow.revoked_at.is_(None))
    live = select(DeviceClaudeLoginRow.id).where(
        *kept, DeviceClaudeLoginRow.logged_in.is_(True)
    )
    placed = select(Environment.id).where(
        Environment.device_id == host.id,
        or_(
            Environment.status != RELEASED,
            exists().where(EnvironmentAttachment.environment_id == Environment.id),
        ),
    )
    recent = select(DeviceClaudeLoginRow.id).where(
        *kept, DeviceClaudeLoginRow.confirmed_at > datetime.now(UTC) - HOLD
    )
    used, held = (
        await session.execute(
            select(or_(exists(enrolled), exists(live), exists(placed)), exists(recent))
        )
    ).one()
    return Use.used if used else Use.held if held else Use.free


async def release(session: AsyncSession, host_id: str) -> bool:
    """Revoke the host's credential if nothing uses it any more; True when it
    was revoked now. Only a recent login keeping it marks it to be checked
    again (module doc). A removal still waiting for the machine to log a login
    out is settled with it: the machine will not connect again to do it, and
    the login is out of use already."""
    host = await session.get(
        ModelCredentialHost, host_id, with_for_update=True, populate_existing=True
    )
    if host is None or host.token_digest is None:
        await session.commit()
        return False
    use = await use_of(session, host)
    if use is not Use.free:
        host.release_wanted_at = datetime.now(UTC) if use is Use.held else None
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
