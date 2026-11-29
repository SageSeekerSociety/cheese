"""A login its owner removed stays removed, and a credential host can be revoked

Revision ID: 7c4e1d2a9b30
Revises: 3a127954382d
Create Date: 2026-11-29

`claude_logins.removed_at`: when its owner removed the login on 「模型连接」.
Unlike `revoked_at`, which is cleared once the machine has logged the login
out, it stays, so a login the owner removed is told apart from one that only
lapsed on the machine.

`model_credential_hosts.revoked_token_digest`: the digest a credential host
connected with before the platform revoked it, its last login removed and
nothing else using it. `token_digest` is cleared at the same moment, so
nothing connects with that token again; this column lets the connector be told
its credential was revoked rather than merely unknown.

Two nullable columns that the release still serving never reads.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries

from alembic import op

revision: str = "7c4e1d2a9b30"
down_revision: str | Sequence[str] | None = "3a127954382d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with_lock_retries("claude_logins, model_credential_hosts")
    op.add_column(
        "claude_logins",
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "model_credential_hosts",
        sa.Column("revoked_token_digest", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("model_credential_hosts", "revoked_token_digest")
    op.drop_column("claude_logins", "removed_at")
