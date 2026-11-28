"""What 3a127954382d records of the places sessions had when it ran.

The rule, as stated before the backfill was written: the machine a session is
placed on when the deploy runs is one its room's cleanup keeps transcripts on,
though the session moves to another machine afterwards. A session placed
nowhere records no machine.
"""

import json
import uuid

from tests.integration.migration_replay import database_at, seed_room

BEFORE = "3918c99203cd"
AFTER = "3a127954382d"


def test_the_machine_a_session_is_on_at_the_deploy_is_one_it_ran_on():
    with database_at(BEFORE) as db:
        _project, room = seed_room(db)
        resource = str(uuid.uuid4())
        for seat, place in (
            ("placed", {"device_id": "earlier", "resource_id": resource}),
            ("nowhere", None),
        ):
            db.execute(
                "INSERT INTO agent_sessions (id, conversation_id, agent_handle,"
                " harness, runtime_location, placed_at, created_at, updated_at)"
                " VALUES ($1, $2, $3, 'claude-code', $4::json, now(), now(), now())",
                uuid.uuid4(),
                room,
                seat,
                json.dumps(place) if place else None,
            )

        db.upgrade(AFTER)

        machines = db.fetch(
            "SELECT resource_id, device_id FROM agent_session_machines"
            " WHERE conversation_id = $1",
            room,
        )

    assert [tuple(row) for row in machines] == [(resource, "earlier")]
