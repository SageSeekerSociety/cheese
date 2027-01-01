"""project_environments: shared project-level execution environment

Revision ID: a7c4e9b21d08
Revises: 190f9d9e2fe7
Create Date: 2026-12-30

Associates each project with its single shared execution environment
(container/workspace) where members share official files with per-person
isolated PTY shells.

``unsaid_tasks`` is no longer mapped or accessed by application code in this
release; per zero-downtime migration rules (.claude/rules/migrations.md), the
table itself is dropped in a follow-up migration after this release deploys.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries

from alembic import op

revision: str = "a7c4e9b21d08"
down_revision: str | Sequence[str] | None = "190f9d9e2fe7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with_lock_retries("projects, environments, cloud_hosts")
    op.create_table(
        "project_environments",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=True),
        sa.Column("left_host_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name="fk_project_environments_project_id_projects",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["environment_id"],
            ["environments.id"],
            name="fk_project_environments_environment_id_environments",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["left_host_id"],
            ["cloud_hosts.id"],
            name="fk_project_environments_left_host_id_cloud_hosts",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("project_id", name="pk_project_environments"),
    )
    op.create_index(
        "ix_project_environments_environment_id",
        "project_environments",
        ["environment_id"],
    )
    op.create_index(
        "ix_project_environments_left_host_id",
        "project_environments",
        ["left_host_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_project_environments_left_host_id",
        table_name="project_environments",
    )
    op.drop_index(
        "ix_project_environments_environment_id",
        table_name="project_environments",
    )
    op.drop_table("project_environments")
