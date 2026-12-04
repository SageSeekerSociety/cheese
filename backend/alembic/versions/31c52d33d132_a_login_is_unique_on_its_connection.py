"""A subscription login is unique on its connection record, not its device

Revision ID: 31c52d33d132
Revises: 0c24068a33a9
Create Date: 2026-11-29

A login names its machine by `claude_logins.host_id` alone, the connection
record (docs/plans/2026-11-29-execution-machines-and-subscriptions.md §3,
§8 row 6); from this release nothing writes `claude_logins.device_id`. So
what makes a login one of its own on a machine is `(host_id, local_id)`:
that unique constraint replaces `uq_claude_logins_device_id_local_id`.

Dropping the old one now is safe for the release still serving while this
runs: it writes `device_id` beside `host_id` on a login it registers, but
never names the constraint (no `ON CONFLICT` on it), and every `local_id` it
writes is a fresh ticket id, so it cannot meet the new one either. The
column itself goes in the next release (rule 4 of
.claude/rules/migrations.md); its foreign key stays until then.
"""

from collections.abc import Sequence

from migration_helpers import with_lock_retries

from alembic import op

revision: str = "31c52d33d132"
down_revision: str | Sequence[str] | None = "0c24068a33a9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW = "uq_claude_logins_host_id_local_id"
OLD = "uq_claude_logins_device_id_local_id"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            NEW,
            "claude_logins",
            ["host_id", "local_id"],
            unique=True,
            postgresql_concurrently=True,
            if_not_exists=True,
        )
    # The block above committed; these take claude_logins exclusively again.
    with_lock_retries("claude_logins")
    op.execute(
        f"ALTER TABLE claude_logins ADD CONSTRAINT {NEW} UNIQUE USING INDEX {NEW}"
    )
    op.drop_constraint(OLD, "claude_logins", type_="unique")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            OLD,
            "claude_logins",
            ["device_id", "local_id"],
            unique=True,
            postgresql_concurrently=True,
            if_not_exists=True,
        )
    with_lock_retries("claude_logins")
    op.execute(
        f"ALTER TABLE claude_logins ADD CONSTRAINT {OLD} UNIQUE USING INDEX {OLD}"
    )
    op.drop_constraint(NEW, "claude_logins", type_="unique")
