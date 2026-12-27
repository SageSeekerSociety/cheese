"""Credential hosts nothing references are revoked

Revision ID: b5e83c1f7a62
Revises: 7c4e1d2a9b30
Create Date: 2026-11-29

A computer connected only for subscription logins (`model_credential_hosts`)
whose execution machine was removed, or whose last login was removed before
the platform revoked such hosts, kept a working token that nothing on any page
shows. This revokes each one nothing references, as the lifecycle check
(`app/domain/device/credential_host.py`, `use_of` and `release`) does from
now on: its digest moves to `revoked_token_digest` and `token_digest` is
cleared, so its connector is told it was revoked and removes itself.

Referenced, and left alone, is a host with:
- an execution machine (`device`) with its id or its token digest;
- a login on it the machine reports logged in, or one removed and still
  waiting for the machine to log it out (`revoked_at`);
- a login registered or confirmed within the last day (`credential_host.HOLD`,
  one day; copied here, as a migration imports nothing from `app`);
- an environment placed on it that is not released, or that anything is still
  attached to.

Idempotent: a revoked host has no `token_digest` and is not selected again.
The release still serving reads both columns already (7c4e1d2a9b30).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b5e83c1f7a62"
down_revision: str | Sequence[str] | None = "7c4e1d2a9b30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE model_credential_hosts AS h
        SET revoked_token_digest = h.token_digest,
            token_digest = NULL,
            release_wanted_at = NULL
        WHERE h.token_digest IS NOT NULL
          AND NOT EXISTS (
            SELECT 1 FROM device AS d
            WHERE d.device_id = h.id OR d.token_digest = h.token_digest
          )
          AND NOT EXISTS (
            SELECT 1 FROM claude_logins AS l
            WHERE (l.host_id = h.id OR l.device_id = h.id)
              AND (
                l.logged_in
                OR l.revoked_at IS NOT NULL
                OR l.confirmed_at > now() - interval '1 day'
              )
          )
          AND NOT EXISTS (
            SELECT 1 FROM environments AS e
            WHERE e.device_id = h.id
              AND (
                e.status <> 'released'
                OR EXISTS (
                  SELECT 1 FROM environment_attachments AS a
                  WHERE a.environment_id = e.id
                )
              )
          )
        """
    )


def downgrade() -> None:
    """Downgrade hands no revoked token back: its connector may already have
    removed itself on being told, and the columns stay as 7c4e1d2a9b30 made
    them."""
    pass
