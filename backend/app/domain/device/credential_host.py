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
- a login on it, of any harness, that its owner has not removed: a live one,
  a lapsed one its owner may log in again, one being registered right now;
- an environment placed on it that is not released, or that sessions are
  still attached to (a placement may bring a released one back there).

Revoking clears the host's ``token_digest``, so its token opens nothing, and
keeps the digest in ``revoked_token_digest``, so its connector is told the
credential was revoked (`GET /connector/device/me` answers 410) rather than
merely unknown, and removes itself instead of dialling again forever.
"""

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


def _on(host_id: str):
    return or_(
        DeviceClaudeLoginRow.host_id == host_id,
        DeviceClaudeLoginRow.device_id == host_id,
    )


async def in_use(session: AsyncSession, host: ModelCredentialHost) -> bool:
    """Whether anything on the platform still uses this host (module doc)."""
    enrolled = select(DeviceRow.device_id).where(
        or_(
            DeviceRow.device_id == host.id,
            DeviceRow.token_digest == host.token_digest,
        )
    )
    held = select(DeviceClaudeLoginRow.id).where(
        _on(host.id),
        DeviceClaudeLoginRow.revoked_at.is_(None),
        or_(
            DeviceClaudeLoginRow.logged_in.is_(True),
            DeviceClaudeLoginRow.removed_at.is_(None),
        ),
    )
    placed = select(Environment.id).where(
        Environment.device_id == host.id,
        or_(
            Environment.status != RELEASED,
            exists().where(EnvironmentAttachment.environment_id == Environment.id),
        ),
    )
    return bool(
        await session.scalar(
            select(or_(exists(enrolled), exists(held), exists(placed)))
        )
    )


async def release(session: AsyncSession, host_id: str) -> bool:
    """Revoke the host's credential if nothing uses it any more; True when it
    was revoked now. A removal still waiting for the machine to log a login
    out is settled with it: the machine will not connect again to do it, and
    the login is out of use already."""
    host = await session.get(ModelCredentialHost, host_id, with_for_update=True)
    if host is None or host.token_digest is None or await in_use(session, host):
        return False
    host.revoked_token_digest, host.token_digest = host.token_digest, None
    await session.execute(
        update(DeviceClaudeLoginRow)
        .where(_on(host_id), DeviceClaudeLoginRow.revoked_at.is_not(None))
        .values(revoked_at=None, logged_in=False)
    )
    await session.commit()
    return True
