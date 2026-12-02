"""assistant_rules.memory_cleared_at: when the person last cleared their memory

Revision ID: d8a3e5c1f7b2
Revises: c4f1a7e2d9b3
Create Date: 2026-12-02

A clear takes the memory's words off every answer the person's conversations
kept, but an answer still being written then is kept only after it: when it
is kept, it is kept without those words if the person cleared since it began
(``assistant.memory.kept``). Nobody has cleared under this column yet, so it
starts NULL; a clear before this release was handled by c4f1a7e2d9b3.

The previous release does not map the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries

from alembic import op

revision: str = "d8a3e5c1f7b2"
down_revision: str | Sequence[str] | None = "c4f1a7e2d9b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with_lock_retries("assistant_rules")
    op.add_column(
        "assistant_rules",
        sa.Column("memory_cleared_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    with_lock_retries("assistant_rules")
    op.drop_column("assistant_rules", "memory_cleared_at")
