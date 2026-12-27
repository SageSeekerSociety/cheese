"""Before tokens are read from connection records alone, the records are put
right where the release serving through the previous deploy left them out of
step with the devices (migration 0c24068a33a9): a device it approved has a
record, a cloud machine it bootstrapped again dials with its current token,
and the record of a cloud machine it disposed of opens nothing.

Seeded with raw SQL at the revision before it; what is read back is each
connection record's token.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from tests.integration.migration_replay import database_at, seed_room

BEFORE = "09a00dc345e7"
AFTER = "0c24068a33a9"


def _device(db, team: int, name: str, digest: str | None) -> str:
    device = uuid.uuid4().hex[:12]
    db.execute(
        "INSERT INTO device (device_id, name, token_digest, team_id, created_at,"
        " supply) VALUES ($1, $2, $3, $4, now(), 'cloud')",
        device,
        name,
        digest,
        team,
    )
    return device


def _record(db, record: str, digest: str | None, name: str) -> None:
    db.execute(
        "INSERT INTO model_credential_hosts (id, token_digest, name)"
        " VALUES ($1, $2, $3)",
        record,
        digest,
        name,
    )


def _login(db, record: str, **at) -> None:
    db.execute(
        "INSERT INTO claude_logins (id, local_id, host_id, installed, logged_in,"
        " checked_at, revoked_at, confirmed_at)"
        " VALUES ($1, $1, $2, true, false, now(), $3, $4)",
        uuid.uuid4().hex,
        record,
        at.get("revoked_at"),
        at.get("confirmed_at"),
    )


def _records(db) -> dict[str, tuple]:
    return {
        row["id"]: (row["token_digest"], row["revoked_token_digest"], row["name"])
        for row in db.fetch(
            "SELECT id, token_digest, revoked_token_digest, name"
            " FROM model_credential_hosts"
        )
    }


def test_records_are_reconciled_with_the_devices():
    with database_at(BEFORE) as db:
        project, room = seed_room(db)
        team = db.fetchval("SELECT team_id FROM projects WHERE id = $1", project)
        s = uuid.uuid4().hex[:8]

        # Approved by the previous release: no record.
        approved = _device(db, team, "new box", f"approved-{s}")
        # Bootstrapped again by it: its record holds the token replaced.
        rebooted = _device(db, team, "pool-host", f"new-{s}")
        _record(db, rebooted, f"old-{s}", "pool-host")
        # Disposed of by it: the device is gone, its record is not.
        disposed = uuid.uuid4().hex[:12]
        _record(db, disposed, f"disposed-{s}", "gone-host")
        # In step already.
        steady = _device(db, team, "steady", f"steady-{s}")
        _record(db, steady, f"steady-{s}", "steady")
        # A computer that only stores subscriptions, one of them logged in.
        computer = uuid.uuid4().hex
        _record(db, computer, f"computer-{s}", "laptop")
        db.execute(
            "INSERT INTO claude_logins (id, local_id, host_id, installed,"
            " logged_in, checked_at, confirmed_at)"
            " VALUES ($1, $1, $2, true, true, now(), $3)",
            uuid.uuid4().hex,
            computer,
            datetime.now(UTC) - timedelta(days=3),
        )

        # Disposed of too, but still referenced: a removed login waiting for
        # the machine to log it out, a login being signed in right now, an
        # environment placed on it.
        now = datetime.now(UTC)
        waiting = uuid.uuid4().hex[:12]
        _record(db, waiting, f"waiting-{s}", "waiting")
        _login(db, waiting, revoked_at=now - timedelta(days=3))
        signing = uuid.uuid4().hex[:12]
        _record(db, signing, f"signing-{s}", "signing")
        _login(db, signing, confirmed_at=now - timedelta(hours=1))
        placed = uuid.uuid4().hex[:12]
        _record(db, placed, f"placed-{s}", "placed")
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
        after = _records(db)

        assert after[approved] == (f"approved-{s}", None, "new box")
        assert after[rebooted] == (f"new-{s}", None, "pool-host")
        assert after[disposed] == (None, f"disposed-{s}", "gone-host")
        assert after[steady] == (f"steady-{s}", None, "steady")
        assert after[computer] == (f"computer-{s}", None, "laptop")
        assert after[waiting] == (f"waiting-{s}", None, "waiting")
        assert after[signing] == (f"signing-{s}", None, "signing")
        assert after[placed] == (f"placed-{s}", None, "placed")

        # Run again, it changes nothing.
        db.downgrade(BEFORE)
        db.upgrade(AFTER)
        assert _records(db) == after


def test_a_device_token_held_by_a_record_with_another_id_stops_the_upgrade():
    """That record would answer for the device's token once tokens are read
    from records alone; the upgrade names both instead of going on."""
    with database_at(BEFORE) as db:
        project, _room = seed_room(db)
        team = db.fetchval("SELECT team_id FROM projects WHERE id = $1", project)
        s = uuid.uuid4().hex[:8]
        device = _device(db, team, "box", f"crossed-{s}")
        other = uuid.uuid4().hex
        _record(db, other, f"crossed-{s}", "computer")

        with pytest.raises(AssertionError, match=f"device {device} / record {other}"):
            db.upgrade(AFTER)
