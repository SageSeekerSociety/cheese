"""Validate the project doc_edit_policy check constraint

Revision ID: 9a4d3e0b2f5c
Revises: 8f3c2d9a1e4b
Create Date: 2026-12-30

Validates ``ck_projects_doc_edit_policy`` (added NOT VALID in ``8f3c2d9a1e4b``)
in its own revision so an interrupted validation can be safely retried without
re-running ``ADD COLUMN``.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9a4d3e0b2f5c"
down_revision: str | Sequence[str] | None = "8f3c2d9a1e4b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK = "ck_projects_doc_edit_policy"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE projects VALIDATE CONSTRAINT {_CHECK}")


def downgrade() -> None:
    """Validation cannot be undone in PostgreSQL; the validated constraint stays
    in place until ``8f3c2d9a1e4b`` drops both the constraint and the column."""
