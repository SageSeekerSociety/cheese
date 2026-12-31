"""A project chooses how AI teammates' document edits take effect

Revision ID: 8f3c2d9a1e4b
Revises: 190f9d9e2fe7
Create Date: 2026-12-30

Adds ``projects.doc_edit_policy`` (default ``suggest_human_edited``) so each
project can decide whether AI document edits apply directly on AI-authored
unmodified docs and suggest on human-edited ones (default), always require
acceptance as suggestions (``always_suggest``), or always apply directly
(``always_direct``). Existing rows receive the default via ``server_default``;
the previous release does not map the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries

from alembic import op

revision: str = "8f3c2d9a1e4b"
down_revision: str | Sequence[str] | None = "190f9d9e2fe7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK = "ck_projects_doc_edit_policy"
_CHECK_EXPR = (
    "doc_edit_policy IN ('suggest_human_edited', 'always_suggest', 'always_direct')"
)


def upgrade() -> None:
    with_lock_retries("projects")
    op.add_column(
        "projects",
        sa.Column(
            "doc_edit_policy",
            sa.String(24),
            nullable=False,
            server_default="suggest_human_edited",
        ),
    )
    op.create_check_constraint(
        _CHECK,
        "projects",
        _CHECK_EXPR,
        postgresql_not_valid=True,
    )
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE projects VALIDATE CONSTRAINT {_CHECK}")


def downgrade() -> None:
    with_lock_retries("projects")
    op.drop_constraint(_CHECK, "projects", type_="check")
    op.drop_column("projects", "doc_edit_policy")
