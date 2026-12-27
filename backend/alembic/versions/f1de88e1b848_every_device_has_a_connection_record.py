"""Every enrolled device has a connection record

Revision ID: f1de88e1b848
Revises: b5e83c1f7a62
Create Date: 2026-11-29

A connector's connection to the platform — its identity and the one token it
dials with — becomes one row in `model_credential_hosts` for every connector,
not only for a computer connected for subscription logins
(docs/plans/2026-11-29-execution-machines-and-subscriptions.md §3, §4). From
this release the backend writes a device's record wherever it sets the
device's token (`SqlDeviceRepository`); this gives each device enrolled before
it one: the device's own id, token digest and name.

A device with no token yet (approved, its code not polled) gets none: its
record is written when its token is. A device whose id already has a record
(a computer whose subscription logins were registered on its enrollment)
keeps that record as it is. A device whose digest sits on a record with
another id gets none: that record already answers for its token, and a
second row with the same digest would break the unique digest. There was
none of either on dev when this was written.

Idempotent: a device with a record is not selected again. The release still
serving reads tokens from `device` first and never reads a record for a
device it found (`owner_reads.token_holders`), so the new rows change nothing
it answers.

That release keeps serving while this runs, and until the containers swap it
writes no records, so the backfill does not stay complete through the
deploy: a device it approves gets no record; `bootstrap_token` on a cloud
machine leaves the machine's record on the digest it replaced; and
`delete_platform_provisioned` deletes a cloud device and leaves its record,
whose token then still opens a connection (`owner_reads.token_holders`) and
keeps `room_cleanup.retire._machine_gone` false for it. Nothing reads tokens
from records alone in this release, so the first two change nothing yet; the
change that moves those reads (PR 5 of the plan) first reconciles the rows.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f1de88e1b848"
down_revision: str | Sequence[str] | None = "b5e83c1f7a62"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO model_credential_hosts (id, token_digest, name)
        SELECT d.device_id, d.token_digest, d.name
        FROM device AS d
        WHERE d.token_digest IS NOT NULL
          AND NOT EXISTS (
            SELECT 1 FROM model_credential_hosts AS h WHERE h.id = d.device_id
          )
          AND NOT EXISTS (
            SELECT 1 FROM model_credential_hosts AS h
            WHERE h.token_digest = d.token_digest
          )
        """
    )


def downgrade() -> None:
    """Downgrade keeps the records: the rows a device's own writes added since
    cannot be told from these, and an extra record is what the previous
    release already tolerates."""
    pass
