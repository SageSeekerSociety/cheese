"""Connection records are reconciled with the devices before tokens are read from them alone

Revision ID: 0c24068a33a9
Revises: 09a00dc345e7
Create Date: 2026-11-29

From this release a connector's token is read from its connection record
(`model_credential_hosts`) alone (docs/plans/2026-11-29-execution-machines-and-subscriptions.md
§8, PR 5). f1de88e1b848 gave every device one, but the release still serving
while it ran wrote no records until the containers swapped (its docstring), so
three kinds of row may be left over, and each is put right here:

- a device holding a token with no record of its id (approved by that
  release): it gets one with its id, token digest and name, as f1de88e1b848
  gave the others;
- a device's record holding a digest other than the device's (a cloud
  machine that release bootstrapped again): the record takes the device's
  digest, the token the machine dials with now;
- a record whose device is gone, still holding a token, that nothing
  references (a cloud machine that release disposed of): it is revoked as
  b5e83c1f7a62 revokes one, by the same rule — its digest moves to
  `revoked_token_digest` and `token_digest` is cleared, so its connector is
  told it was revoked. Referenced, and left alone, is a record with a device
  with its id or digest; a login on it logged in, removed and still waiting
  for the machine to log it out, or registered or confirmed within the last
  day (`credential_host.HOLD`, one day, copied here as a migration imports
  nothing from `app`); or an environment on it not released, or that anything
  is still attached to.

A device whose digest sits on a record with another id stops the upgrade,
naming both ids: once tokens are read from records alone, that record would
answer for the device's token, the device would look offline, and revoking
the record would make the device's connector remove itself. No code path
writes that shape (a device's record always has its id), and there was none
on dev; one found here is a state to understand before going on, not one to
skip.

The release still serving reads tokens from `device` first (f1de88e1b848's
`owner_reads.token_holders`) and writes a device's record with its token
(`SqlDeviceRepository._write_connection`), so nothing it does undoes these,
and none of them changes what it answers: a revoked record is one no device
holds. Plain SQL, idempotent: each statement selects only rows not yet
reconciled.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0c24068a33a9"
down_revision: str | Sequence[str] | None = "09a00dc345e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    crossed = (
        op.get_bind()
        .execute(
            sa.text(
                """
                SELECT d.device_id, h.id
                FROM device AS d
                JOIN model_credential_hosts AS h
                  ON h.token_digest = d.token_digest AND h.id <> d.device_id
                """
            )
        )
        .all()
    )
    if crossed:
        pairs = ", ".join(
            f"device {device} / record {record}" for device, record in crossed
        )
        raise RuntimeError(
            "a device's token is held by a connection record with another id: " + pairs
        )
    op.execute(
        """
        INSERT INTO model_credential_hosts (id, token_digest, name)
        SELECT d.device_id, d.token_digest, d.name
        FROM device AS d
        WHERE d.token_digest IS NOT NULL
          AND NOT EXISTS (
            SELECT 1 FROM model_credential_hosts AS h WHERE h.id = d.device_id
          )
        """
    )
    op.execute(
        """
        UPDATE model_credential_hosts AS h
        SET token_digest = d.token_digest
        FROM device AS d
        WHERE d.device_id = h.id
          AND d.token_digest IS NOT NULL
          AND h.token_digest IS DISTINCT FROM d.token_digest
        """
    )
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
    """Downgrade puts nothing back: a revoked connector may already have
    removed itself on being told, and the records added or aligned are what
    the devices already held."""
    pass
