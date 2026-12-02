"""memory_dream_states: per-scope cursors and a lease token

Revision ID: c7d2e9a4b1f6
Revises: 8ae3b3eb6a46
Create Date: 2026-12-02

The memory consolidation (dream) now reads what was said in the project's
conversations. Each scope (``team``, ``private:<handle>``) keeps where it read
up to, whether a backlog is left and its own failure streak in
``scope_cursors``; ``lease_token`` is renewed on every claim so a scope's
commit can check, under the row lock, that the claim is still its own. Both
are added with defaults the previous release never reads.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c7d2e9a4b1f6"
down_revision: str | Sequence[str] | None = "8ae3b3eb6a46"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with_lock_retries("memory_dream_states")
    op.add_column(
        "memory_dream_states",
        sa.Column(
            "scope_cursors",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "memory_dream_states", sa.Column("lease_token", sa.Uuid(), nullable=True)
    )


def downgrade() -> None:
    with_lock_retries("memory_dream_states")
    op.drop_column("memory_dream_states", "lease_token")
    op.drop_column("memory_dream_states", "scope_cursors")
