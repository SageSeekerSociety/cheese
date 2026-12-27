"""failure_dismissals: red failure rows a person closed

Revision ID: 190f9d9e2fe7
Revises: d8a3e5c1f7b2
Create Date: 2026-12-10

One row per (conversation, person, failure block): the person clicked × on
that failure's red row at the top of the conversation, and it stays hidden for
them on every device. ``block_id`` carries no foreign key so that neither this
migration nor any write here locks ``blocks``; the conversation key takes the
rows when the conversation goes.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries

from alembic import op

revision: str = "190f9d9e2fe7"
down_revision: str | Sequence[str] | None = "d8a3e5c1f7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The new foreign key points at ``conversations``, written by the live backend.
    with_lock_retries("conversations")
    op.create_table(
        "failure_dismissals",
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("person", sa.String(length=64), nullable=False),
        sa.Column("block_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name="fk_failure_dismissals_conversation_id_conversations",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "conversation_id", "person", "block_id", name="pk_failure_dismissals"
        ),
    )


def downgrade() -> None:
    op.drop_table("failure_dismissals")
