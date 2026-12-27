"""74772fa0e4c4: the personal tidy reads nothing said before the release.

The tidy of a person's own memory starts reading their conversations with this
release. The rules, as a person would state them:

- Someone who already had conversations has their reading start at the
  release, whether or not they had set any rules before; one who had set rules
  keeps them.
- Someone with no conversation yet has nothing to skip.
"""

import json
import uuid
from datetime import UTC, datetime

from tests.integration.migration_replay import ReplayDatabase, database_at

BEFORE = "c7d2e9a4b1f6"
AFTER = "74772fa0e4c4"


def _person(db: ReplayDatabase, handle: str) -> int:
    return db.fetchval(
        'INSERT INTO "user" (username, email, created_at, updated_at)'
        " VALUES ($1::varchar, $1::varchar || '@example.test', now(), now())"
        " RETURNING id",
        handle,
    )


def _conversation(db: ReplayDatabase, user_id: int) -> None:
    db.execute(
        "INSERT INTO assistant_conversations (id, user_id, place_kind, place_id,"
        " title, last_active_at, created_at, updated_at)"
        " VALUES ($1, $2, 'home', '', '', now(), now(), now())",
        uuid.uuid4(),
        user_id,
    )


def test_reading_starts_at_the_release_for_everyone_who_had_talked():
    with database_at(BEFORE) as db:
        talked = _person(db, "talked")
        _conversation(db, talked)
        _conversation(db, talked)
        set_rules = _person(db, "set-rules")
        _conversation(db, set_rules)
        db.execute(
            "INSERT INTO assistant_rules (user_id, ask, allow_text, ask_text, memory,"
            " created_at, updated_at)"
            " VALUES ($1, '[\"delete\"]'::jsonb, '别发群公告', '', false, now(), now())",
            set_rules,
        )
        silent = _person(db, "silent")
        before = datetime.now(UTC)

        db.upgrade(AFTER)

        rows = {
            r["user_id"]: r
            for r in db.fetch(
                "SELECT user_id, ask, allow_text, memory, memory_tidy_cursor"
                " FROM assistant_rules"
            )
        }
        assert silent not in rows
        for user_id in (talked, set_rules):
            cursor = json.loads(rows[user_id]["memory_tidy_cursor"])
            assert cursor["cursor"] is None
            assert datetime.fromisoformat(cursor["cutoff_at"]) >= before.replace(
                microsecond=0
            )
        assert json.loads(rows[set_rules]["ask"]) == ["delete"]
        assert rows[set_rules]["allow_text"] == "别发群公告"
        assert rows[set_rules]["memory"] is False
        assert json.loads(rows[talked]["ask"]) == [
            "remove_member",
            "lower_role",
            "delete",
            "to_everyone",
        ]
        assert rows[talked]["memory"] is True
