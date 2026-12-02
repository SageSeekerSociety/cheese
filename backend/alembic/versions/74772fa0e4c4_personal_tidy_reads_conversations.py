"""assistant_rules.memory_tidy_cursor: where the personal tidy has read up to

Revision ID: 74772fa0e4c4
Revises: c7d2e9a4b1f6
Create Date: 2026-12-02

The tidy of a person's own memory (``assistant.memory_tidy``) now reads what
they said in their own 芝士's conversations. Where it has read up to is kept
on their rules row. It reads nothing said before this release: every person
who has a conversation gets a rules row whose read position starts now (a
person with no rules row yet gets one with the default rules, as the tidy and
the memory switch already make it); a person with no conversation yet has
nothing before now to skip, and keeps NULL, which reads all of theirs.

The previous release does not map the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "74772fa0e4c4"
down_revision: str | Sequence[str] | None = "c7d2e9a4b1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: `app.domain.assistant.gate.DEFAULT_ASK` as of this revision: the rules a
#: person has before they set any.
_DEFAULT_ASK = '["remove_member", "lower_role", "delete", "to_everyone"]'

#: The read position that starts now (`gate.tidy_cursor_from`).
_FROM_NOW = (
    "jsonb_build_object('cursor', NULL, 'pending_backlog', false, 'cutoff_at', "
    "to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"'))"
)


def upgrade() -> None:
    with_lock_retries("assistant_rules")
    op.add_column(
        "assistant_rules",
        sa.Column("memory_tidy_cursor", postgresql.JSONB(), nullable=True),
    )
    op.execute(
        f"UPDATE assistant_rules SET memory_tidy_cursor = {_FROM_NOW} "
        "WHERE memory_tidy_cursor IS NULL"
    )
    op.execute(
        "INSERT INTO assistant_rules "
        "(user_id, ask, allow_text, ask_text, memory, memory_tidy_cursor, "
        "created_at, updated_at) "
        f"SELECT DISTINCT c.user_id, '{_DEFAULT_ASK}'::jsonb, '', '', true, "
        f"{_FROM_NOW}, now(), now() "
        "FROM assistant_conversations c "
        "ON CONFLICT (user_id) DO NOTHING"
    )


def downgrade() -> None:
    with_lock_retries("assistant_rules")
    op.drop_column("assistant_rules", "memory_tidy_cursor")
