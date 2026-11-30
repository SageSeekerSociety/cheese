"""Fill in who logged in each subscription login registered before it was kept

Revision ID: 09a00dc345e7
Revises: b8ae66154bc3
Create Date: 2026-11-29

`claude_logins.logged_in_by_user_id` (b8ae66154bc3) is given, for the logins
registered before it, the person who logged each in where that can be known
(docs/plans/2026-11-29-execution-machines-and-subscriptions.md §5):
- a personal connection: its `owner_user_id`, the person it belongs to;
- a team connection on a machine that is a self-hosted device with the same
  id: that device's `owner_user_id`, the person who enrolled it. An
  inference: the login was registered with that enrollment's token, which
  that person holds. A cloud device's owner is the platform's own host-pool
  user, never the person who logged in;
- any other: left NULL. A wrong guess would put someone else's private notes
  into a session once owners are read from here, and NULL brings nobody's.

Its own migration, so these rows are written after b8ae66154bc3 has let go
of its lock on `user`. Plain SQL: there were 18 logins on dev. Idempotent:
only rows still NULL are filled. Nothing reads the column in this release.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "09a00dc345e7"
down_revision: str | Sequence[str] | None = "b8ae66154bc3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE claude_logins AS l
        SET logged_in_by_user_id = l.owner_user_id
        WHERE l.logged_in_by_user_id IS NULL
          AND l.owner_user_id IS NOT NULL
        """
    )
    op.execute(
        """
        UPDATE claude_logins AS l
        SET logged_in_by_user_id = d.owner_user_id
        FROM device AS d
        WHERE l.logged_in_by_user_id IS NULL
          AND l.owner_user_id IS NULL
          AND d.device_id = coalesce(l.host_id, l.device_id)
          AND d.supply = 'self_hosted'
        """
    )


def downgrade() -> None:
    """Downgrade leaves the values: b8ae66154bc3's downgrade drops the column."""
    pass
