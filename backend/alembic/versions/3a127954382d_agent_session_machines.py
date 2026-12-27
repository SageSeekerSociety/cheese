"""Every machine a conversation's sessions were placed on, per room generation

Revision ID: 3a127954382d
Revises: 3918c99203cd
Create Date: 2026-11-28

`agent_session_machines` records each machine a session of a conversation was
placed on in one generation of its room, the ones it has since moved away
from included: a session row keeps only its current place, and the machine a
session left still holds what its seats wrote in the room's home there. A
room's cleanup keeps the transcripts on every machine named here. A new
table, which the release still serving during the deploy never reads; the
lock is taken on `conversations`, which its foreign key points at.

Each session's place when the migration runs is recorded as one of its
machines: the release before kept that place alone, and a session that moves
after the deploy would otherwise leave the machine it ran on unrecorded, with
what its seats wrote in the room's home there. One row per session at most,
into the new table, which nothing else writes yet.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries

from alembic import op

revision: str = "3a127954382d"
down_revision: str | Sequence[str] | None = "3918c99203cd"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with_lock_retries("conversations")
    op.create_table(
        "agent_session_machines",
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("resource_id", sa.String(64), nullable=False),
        sa.Column("device_id", sa.String(64), nullable=False),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            ondelete="CASCADE",
            name="fk_agent_session_machines_conversation_id_conversations",
        ),
        sa.PrimaryKeyConstraint("conversation_id", "resource_id", "device_id"),
    )
    op.execute(
        """
        INSERT INTO agent_session_machines
            (conversation_id, resource_id, device_id, placed_at)
        SELECT conversation_id,
               runtime_location->>'resource_id',
               runtime_location->>'device_id',
               COALESCE(placed_at, now())
        FROM agent_sessions
        WHERE length(runtime_location->>'device_id') BETWEEN 1 AND 64
          AND length(runtime_location->>'resource_id') BETWEEN 1 AND 64
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_table("agent_session_machines")
