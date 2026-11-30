"""Every enrolled device has a connection record

Revision ID: f1de88e1b848
Revises: 7c4e1d2a9b30
Create Date: 2026-11-29

A connector's connection to the platform — its identity and the one token it
dials with — becomes one row in `model_credential_hosts` for every connector,
not only for a computer connected for subscription logins
(docs/plans/2026-11-29-execution-machines-and-subscriptions.md §3, §4). From
this release the backend writes a device's record beside the device
(`SqlDeviceRepository`); this gives each device enrolled before it one: the
device's own id, token digest and name.

A device whose id already has a record (a computer whose subscription logins
were registered on its enrollment) keeps that record as it is. A device whose
digest sits on a record with another id gets none: that record already
answers for its token, and a second row with the same digest would break the
unique digest. There was none on dev when this was written.

Idempotent: a device with a record is not selected again. The release still
serving reads tokens from `device` first and never reads a record for a
device it found (`owner_reads.token_holders`), so the new rows change nothing
it answers.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f1de88e1b848"
down_revision: str | Sequence[str] | None = "7c4e1d2a9b30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO model_credential_hosts (id, token_digest, name)
        SELECT d.device_id, d.token_digest, d.name
        FROM device AS d
        WHERE NOT EXISTS (
            SELECT 1 FROM model_credential_hosts AS h WHERE h.id = d.device_id
          )
          AND (
            d.token_digest IS NULL
            OR NOT EXISTS (
              SELECT 1 FROM model_credential_hosts AS h
              WHERE h.token_digest = d.token_digest
            )
          )
        """
    )


def downgrade() -> None:
    """Downgrade keeps the records: the rows a device's own writes added since
    cannot be told from these, and an extra record is what the previous
    release already tolerates."""
    pass
