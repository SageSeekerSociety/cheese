"""A connection nothing references is revoked once (migration b5e83c1f7a62).

A computer's connection for subscription logins kept a working token after
its execution machine, or its last login, was removed: its connector stayed
connected as a computer no page shows. The migration revokes each such
connection, and none that something on the platform still uses — the same
rule the platform applies from now on as things are removed.

Seeded with raw SQL at the revision before it; what is read back is whether
each connection's token still opens anything.
"""

import uuid
from datetime import UTC, datetime, timedelta

from tests.integration.migration_replay import database_at, seed_room

BEFORE = "7c4e1d2a9b30"
AFTER = "b5e83c1f7a62"


def _host(db, name: str) -> str:
    host = uuid.uuid4().hex
    db.execute(
        "INSERT INTO model_credential_hosts (id, token_digest, name)"
        " VALUES ($1, $2, $3)",
        host,
        f"digest-{name}",
        name,
    )
    return host


def _login(db, host: str, *, logged_in=False, revoked_at=None, confirmed_at=None):
    login = uuid.uuid4().hex
    db.execute(
        "INSERT INTO claude_logins (id, local_id, host_id, installed, logged_in,"
        " checked_at, revoked_at, confirmed_at)"
        " VALUES ($1, $1, $2, true, $3, now(), $4, $5)",
        login,
        host,
        logged_in,
        revoked_at,
        confirmed_at,
    )


def _revoked(db, host: str) -> bool:
    row = db.fetchrow(
        "SELECT token_digest, revoked_token_digest FROM model_credential_hosts"
        " WHERE id = $1",
        host,
    )
    return row["token_digest"] is None and row["revoked_token_digest"] is not None


def test_only_connections_nothing_uses_are_revoked():
    with database_at(BEFORE) as db:
        project, room = seed_room(db)
        team = db.fetchval("SELECT team_id FROM projects WHERE id = $1", project)
        now = datetime.now(UTC)

        # Its execution machine was removed and its login long since was.
        orphan = _host(db, "orphan")
        _login(db, orphan, confirmed_at=now - timedelta(days=3))
        # Never had a login left at all.
        empty = _host(db, "empty")

        # Its execution machine is still enrolled.
        enrolled = _host(db, "enrolled")
        db.execute(
            "INSERT INTO device (device_id, name, team_id, created_at)"
            " VALUES ($1, 'box', $2, now())",
            enrolled,
            team,
        )
        # A subscription on it is logged in.
        live = _host(db, "live")
        _login(db, live, logged_in=True, confirmed_at=now - timedelta(days=3))
        # A login removed there waits for the machine to log it out.
        waiting = _host(db, "waiting")
        _login(db, waiting, revoked_at=now - timedelta(days=3))
        # Its owner is signing a login in right now.
        recent = _host(db, "recent")
        _login(db, recent, confirmed_at=now - timedelta(hours=1))
        # An environment is placed on it.
        placed = _host(db, "placed")
        db.execute(
            "INSERT INTO environments (id, topic_id, project_id, device_id,"
            " resource_id, room_resource_id, choice, status, created_at, updated_at)"
            " VALUES ($1, $2, $3, $4, $5, $6, '{}', 'ready', now(), now())",
            uuid.uuid4(),
            room,
            project,
            placed,
            str(uuid.uuid4()),
            str(room),
        )

        db.upgrade(AFTER)

        assert _revoked(db, orphan)
        assert _revoked(db, empty)
        for kept in (enrolled, live, waiting, recent, placed):
            assert not _revoked(db, kept)
        # Told apart from an unknown token: its old digest is kept.
        assert (
            db.fetchval(
                "SELECT revoked_token_digest FROM model_credential_hosts WHERE id = $1",
                orphan,
            )
            == "digest-orphan"
        )
