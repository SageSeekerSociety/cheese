"""Drop device.token_digest and claude_logins.device_id

Revision ID: c6d2a8e4f190
Revises: 31c52d33d132
Create Date: 2026-11-30

A connector's token is kept on its connection record
(`model_credential_hosts.token_digest`) alone, and a subscription login names
its machine by `claude_logins.host_id` alone
(docs/plans/2026-11-29-execution-machines-and-subscriptions.md §8 rows 5-7).
`31c52d33d132`'s release stopped writing and mapping `device.token_digest`
and `claude_logins.device_id`, and it is the one serving while this runs, so
the columns go now (rule 4 of .claude/rules/migrations.md).

The trigger `device_token_digest_rollout` that `a9c3e5f7b1d2` put on `device`
fills `token_digest` whenever a row is written with `device.token`; once the
column is gone every such write fails, so it is dropped first. Its function
stays: the same-named trigger on `model_credential_hosts`, whose
`token_digest` stays, still runs it. deploy/migration-touches.py reads a
`DROP TRIGGER` as touching everything, so the deploy releases the
device-connection owner across this migration once.

Postgres drops a column's own index and constraints with it: the unique index
`ix_device_token_digest` and the foreign key
`fk_claude_logins_device_id_device` go with their columns.

The downgrade puts the columns back nullable and empty, with their index,
foreign key and trigger. It does not restore the values: every device's
digest is on its connection record and every login's `device_id` equalled
its `host_id`, and no code that a downgrade to `31c52d33d132` serves reads
them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries

from alembic import op

revision: str = "c6d2a8e4f190"
down_revision: str | Sequence[str] | None = "31c52d33d132"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # claude_logins.device_id's foreign key, dropped with the column, points
    # at device.
    with_lock_retries("device, claude_logins")
    op.execute("DROP TRIGGER device_token_digest_rollout ON device")
    op.drop_column("device", "token_digest")
    op.drop_column("claude_logins", "device_id")


def downgrade() -> None:
    with_lock_retries("device, claude_logins")
    op.add_column("device", sa.Column("token_digest", sa.String(64), nullable=True))
    op.create_index("ix_device_token_digest", "device", ["token_digest"], unique=True)
    op.execute(
        "CREATE TRIGGER device_token_digest_rollout BEFORE INSERT OR UPDATE OF token"
        " ON device FOR EACH ROW EXECUTE FUNCTION device_token_digest_rollout()"
    )
    op.add_column("claude_logins", sa.Column("device_id", sa.String(64), nullable=True))
    op.create_foreign_key(
        "fk_claude_logins_device_id_device",
        "claude_logins",
        "device",
        ["device_id"],
        ["device_id"],
        ondelete="SET NULL",
    )
