"""Every device enrolled before connection records covered every connector
gets one (migration f1de88e1b848): its own id, token digest and name.

Seeded with raw SQL at the revision before it; what is read back is the
connection record each device ends up with.
"""

import uuid

from tests.integration.migration_replay import database_at, seed_room

BEFORE = "b5e83c1f7a62"
AFTER = "f1de88e1b848"


def _device(db, team: int, name: str, digest: str | None) -> str:
    device = uuid.uuid4().hex[:12]
    db.execute(
        "INSERT INTO device (device_id, name, token_digest, team_id, created_at,"
        " supply) VALUES ($1, $2, $3, $4, now(), 'self_hosted')",
        device,
        name,
        digest,
        team,
    )
    return device


def _host(db, host: str, digest: str, name: str) -> None:
    db.execute(
        "INSERT INTO model_credential_hosts (id, token_digest, name)"
        " VALUES ($1, $2, $3)",
        host,
        digest,
        name,
    )


def _records(db) -> dict[str, tuple]:
    return {
        row["id"]: (row["token_digest"], row["name"])
        for row in db.fetch("SELECT id, token_digest, name FROM model_credential_hosts")
    }


def test_each_device_gets_a_record_of_its_own_token_unless_one_answers_for_it():
    with database_at(BEFORE) as db:
        project, _room = seed_room(db)
        team = db.fetchval("SELECT team_id FROM projects WHERE id = $1", project)
        suffix = uuid.uuid4().hex[:8]

        plain = _device(db, team, "workstation", f"plain-{suffix}")
        # Approved, its token not taken yet.
        tokenless = _device(db, team, "new box", None)
        # Its subscription logins were registered on the enrollment.
        twin = _device(db, team, "laptop", f"twin-{suffix}")
        _host(db, twin, f"twin-{suffix}", "laptop (as registered)")
        # Its token already answers through a record with another id.
        shared = _device(db, team, "shared", f"shared-{suffix}")
        other = uuid.uuid4().hex
        _host(db, other, f"shared-{suffix}", "computer")

        db.upgrade(AFTER)
        after = _records(db)

        assert after[plain] == (f"plain-{suffix}", "workstation")
        # Its record is written when its token is.
        assert tokenless not in after
        assert after[twin] == (f"twin-{suffix}", "laptop (as registered)")
        assert shared not in after
        assert after[other] == (f"shared-{suffix}", "computer")

        # Run again, it adds nothing and changes nothing.
        db.downgrade(BEFORE)
        db.upgrade(AFTER)
        assert _records(db) == after
