"""A subscription login registered before logins recorded who logged them in
is given that person where it can be known (migration 09a00dc345e7): the
owner of a personal connection; for a team connection on a machine a person
enrolled, that person; nobody otherwise, a cloud machine's platform owner
included.

Seeded with raw SQL at the revision before it; what is read back is who each
login is recorded as logged in by.
"""

import uuid

from tests.integration.migration_replay import database_at, seed_room

BEFORE = "b8ae66154bc3"
AFTER = "09a00dc345e7"


def _person(db, name: str) -> int:
    return db.fetchval(
        'INSERT INTO "user" (username, email, created_at, updated_at)'
        " VALUES ($1::varchar, $1::varchar || '@example.test', now(), now())"
        " RETURNING id",
        f"{name}-{uuid.uuid4().hex[:8]}",
    )


def _host(db, name: str) -> str:
    host = uuid.uuid4().hex[:12]
    db.execute(
        "INSERT INTO model_credential_hosts (id, token_digest, name)"
        " VALUES ($1, $2, $3)",
        host,
        f"digest-{host}",
        name,
    )
    return host


def _login(db, host: str, team: int, owner: int | None) -> str:
    login = uuid.uuid4().hex
    db.execute(
        "INSERT INTO claude_logins (id, local_id, host_id, team_id, owner_user_id,"
        " installed, logged_in, checked_at)"
        " VALUES ($1, $1, $2, $3, $4, true, true, now())",
        login,
        host,
        team,
        owner,
    )
    return login


def _logged_in_by(db, login: str) -> int | None:
    return db.fetchval(
        "SELECT logged_in_by_user_id FROM claude_logins WHERE id = $1", login
    )


def test_a_login_is_given_who_logged_it_in_only_where_that_is_known():
    with database_at(BEFORE) as db:
        project, _room = seed_room(db)
        team = db.fetchval("SELECT team_id FROM projects WHERE id = $1", project)
        carol, dora = _person(db, "carol"), _person(db, "dora")

        personal = _login(db, _host(db, "carol's laptop"), team, carol)
        enrolled = _host(db, "lab box")
        db.execute(
            "INSERT INTO device (device_id, name, token_digest, team_id,"
            " owner_user_id, created_at, supply)"
            " VALUES ($1, 'lab box', $2, $3, $4, now(), 'self_hosted')",
            enrolled,
            f"digest-{enrolled}",
            team,
            dora,
        )
        on_enrolled = _login(db, enrolled, team, None)
        pool = _person(db, "pool")
        cloud = _host(db, "pool host")
        db.execute(
            "INSERT INTO device (device_id, name, token_digest, team_id,"
            " owner_user_id, created_at, supply)"
            " VALUES ($1, 'pool host', $2, $3, $4, now(), 'cloud')",
            cloud,
            f"digest-{cloud}",
            team,
            pool,
        )
        on_cloud = _login(db, cloud, team, None)
        elsewhere = _login(db, _host(db, "a computer"), team, None)

        db.upgrade(AFTER)

        assert _logged_in_by(db, personal) == carol
        assert _logged_in_by(db, on_enrolled) == dora
        assert _logged_in_by(db, elsewhere) is None
        assert _logged_in_by(db, on_cloud) is None
