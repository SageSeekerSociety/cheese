"""A subscription login records who logged it in

Revision ID: b8ae66154bc3
Revises: f1de88e1b848
Create Date: 2026-11-29

`claude_logins.logged_in_by_user_id` is the person whose ticket registered
the login: the subscription's owner
(docs/plans/2026-11-29-execution-machines-and-subscriptions.md §3, §5). A
team connection (`owner_user_id` NULL) recorded nobody until now; from this
release `credential_login.register` writes it. The logins registered before
are filled in by the next migration (09a00dc345e7), once this one's locks
are let go. Nothing reads the column in the release that adds it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries

from alembic import op

revision: str = "b8ae66154bc3"
down_revision: str | Sequence[str] | None = "f1de88e1b848"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK = "fk_claude_logins_logged_in_by_user_id_user"
INDEX = "ix_claude_logins_logged_in_by_user_id"


def upgrade() -> None:
    with_lock_retries('claude_logins, "user"')
    op.add_column(
        "claude_logins",
        sa.Column("logged_in_by_user_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        FK,
        "claude_logins",
        "user",
        ["logged_in_by_user_id"],
        ["id"],
        ondelete="SET NULL",
        postgresql_not_valid=True,
    )
    with op.get_context().autocommit_block():
        op.create_index(
            INDEX,
            "claude_logins",
            ["logged_in_by_user_id"],
            postgresql_concurrently=True,
            if_not_exists=True,
        )
        op.execute(f"ALTER TABLE claude_logins VALIDATE CONSTRAINT {FK}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            INDEX,
            table_name="claude_logins",
            postgresql_concurrently=True,
            if_exists=True,
        )
    with_lock_retries('claude_logins, "user"')
    op.drop_constraint(FK, "claude_logins", type_="foreignkey")
    op.drop_column("claude_logins", "logged_in_by_user_id")
