"""Dream runs no process will close are recorded as interrupted

Revision ID: e5a7c3d91b20
Revises: c6d2a8e4f190
Create Date: 2026-11-30

A `memory_dream_runs` row is closed by the process that opened it, in the
same transaction that frees the project's dream lock. When that process ends
first — a release replaces the backend in the middle of a dream — nothing
closes the row, and it stays `running` for good: dev holds 30 of them, the
oldest from 2026-09-28. From this release the next `dream.claim` on the
project records such rows as `interrupted`; this settles the ones already
there, including those of projects that will never dream again.

Only rows older than the lock's lifetime (`dream.CLAIM_TTL`, six hours) are
settled: the release still serving while this runs may be in the middle of a
dream, and a younger row may be that one. An older one cannot be, because
the lock it held has expired and nothing may still be writing it. The release
still serving reads the new status as one more finished run that is not a
failure; it never writes one.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5a7c3d91b20"
down_revision: str | Sequence[str] | None = "c6d2a8e4f190"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Copied from app/domain/memory/dream.py rather than imported: a migration runs
# against whatever `app` has become. The six hours below are its `CLAIM_TTL`.
INTERRUPTED_SUMMARY = (
    "这次整理没有收尾：跑它的进程中途没了（多半是一次发布或重启），下一次整理开始时补记"
)


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE memory_dream_runs"
            " SET status = 'interrupted', summary = :summary, updated_at = now()"
            " WHERE status = 'running' AND started_at < now() - interval '6 hours'"
        ).bindparams(summary=INTERRUPTED_SUMMARY)
    )


def downgrade() -> None:
    """Leaves the settled rows `interrupted`: which ones were `running` before is
    not kept, and none of them was ever going to finish, so that is the true
    state under either release."""
