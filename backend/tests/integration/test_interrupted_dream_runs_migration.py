"""What e5a7c3d91b20 does to dream runs that were cut off before it.

The rules, as stated before the migration was written:

- a run still `running` long after its project's dream lock expired will never
  be closed, and is recorded as `interrupted`;
- a run young enough that the release still serving may be in the middle of
  it is left alone;
- runs that finished keep how they finished.
"""

import uuid

import asyncpg

from tests.integration.migration_replay import ReplayDatabase, database_at

BEFORE = "31c52d33d132"
AFTER = "e5a7c3d91b20"


def _seed(db: ReplayDatabase) -> dict[str, uuid.UUID]:
    async def work(conn: asyncpg.Connection) -> dict[str, uuid.UUID]:
        n = uuid.uuid4().int % 1_000_000
        team_id = await conn.fetchval(
            "INSERT INTO team (id, name, handle, intro, description, avatar_id,"
            " created_at, updated_at) VALUES ($1, $2, $2, '', '', 1, now(), now())"
            " RETURNING id",
            1_960_000_000 + n,
            f"dreams-{n}",
        )
        project = uuid.uuid4()
        await conn.execute(
            "INSERT INTO projects (id, name, ai_mode, settings, team_id,"
            " created_at, updated_at)"
            " VALUES ($1, 'p', 'auto', '{}', $2, now(), now())",
            project,
            team_id,
        )
        runs = {
            "cut_off": ("running", "interval '2 days'"),
            "in_flight": ("running", "interval '5 minutes'"),
            "failed": ("failed", "interval '3 days'"),
        }
        ids = {}
        for name, (status, age) in runs.items():
            ids[name] = await conn.fetchval(
                "INSERT INTO memory_dream_runs (id, project_id, status,"
                " tokens_at_start, started_at, summary, files_changed,"
                " created_at, updated_at) VALUES (gen_random_uuid(), $1, $2, 0,"
                f" now() - {age}, 'x', '[]', now(), now()) RETURNING id",
                project,
                status,
            )
        return ids

    return db.run(work)


def test_runs_cut_off_long_ago_are_interrupted_and_the_rest_are_untouched():
    with database_at(BEFORE) as db:
        ids = _seed(db)
        db.upgrade(AFTER)
        status = {
            name: db.fetchval(
                "SELECT status FROM memory_dream_runs WHERE id = $1", run_id
            )
            for name, run_id in ids.items()
        }

    assert status == {
        "cut_off": "interrupted",
        "in_flight": "running",
        "failed": "failed",
    }
