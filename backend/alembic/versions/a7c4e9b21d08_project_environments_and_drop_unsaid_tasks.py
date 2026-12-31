"""project_environments: shared project-level execution environment; drop unsaid_tasks

Revision ID: a7c4e9b21d08
Revises: 190f9d9e2fe7
Create Date: 2026-12-30

Project files are edited directly in the project's official version rather than
opening hidden unsaid tasks (#5414), so ``unsaid_tasks`` is removed. Alongside
it, ``project_environments`` associates each project with its single shared
execution environment (container/workspace) where members share official files
with per-person isolated PTY shells.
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
    with_lock_retries("projects")
    with_lock_retries("environments")
    with_lock_retries("cloud_hosts")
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
    with_lock_retries("unsaid_tasks")
    op.drop_table("unsaid_tasks")


def downgrade() -> None:
    with_lock_retries("tasks")
    op.create_table(
        "unsaid_tasks",
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            ondelete="CASCADE",
            name="fk_unsaid_tasks_task_id_tasks",
        ),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.drop_index(
        "ix_project_environments_left_host_id",
        table_name="project_environments",
    )
    op.drop_index(
        "ix_project_environments_environment_id",
        table_name="project_environments",
    )
    op.drop_table("project_environments")
