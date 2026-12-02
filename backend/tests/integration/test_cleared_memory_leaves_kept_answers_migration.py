"""What c4f1a7e2d9b3 does to the answers of a person who cleared their memory
before it.

The rules, as stated before the migration was written:

- an answer kept before the person's clear keeps no memory words: each memory
  call only its verb, each memory card cleared;
- an answer kept after the clear that carries a card the clear took the words
  off (it was still being written) loses them too;
- what their 芝士 remembered after the clear is not what they cleared, and
  stays;
- a person who never cleared keeps their answers as they were.
"""

import json
import uuid

import asyncpg

from tests.integration.migration_replay import ReplayDatabase, database_at

BEFORE = "74772fa0e4c4"
AFTER = "c4f1a7e2d9b3"

BODY = "给老师写的消息和邮件用书面语。"
LATER = "周报按完成、问题、计划三段写。"


def _answer(body: str, card: int) -> dict:
    return {
        "steps": [
            {
                "call": "c1",
                "name": "cheese_memory",
                "args": json.dumps(
                    {"action": "create", "name": "formal", "body": body},
                    ensure_ascii=False,
                ),
            }
        ],
        "edits": [
            {
                "id": card,
                "kind": "memory",
                "title": "记忆",
                "changed": {"memory": {"label": body, "before": None, "after": body}},
                "undone": [],
            }
        ],
    }


def _seed(db: ReplayDatabase) -> dict[str, uuid.UUID]:
    async def work(conn: asyncpg.Connection) -> dict[str, uuid.UUID]:
        ids: dict[str, uuid.UUID] = {}
        for who, cleared in (("clearer", True), ("keeper", False)):
            user_id = await conn.fetchval(
                'INSERT INTO "user" (username, email, created_at, updated_at)'
                " VALUES ($1, $2, now(), now()) RETURNING id",
                f"{who}{uuid.uuid4().hex[:6]}",
                f"{uuid.uuid4().hex[:8]}@example.com",
            )
            conversation = await conn.fetchval(
                "INSERT INTO assistant_conversations (id, user_id, place_kind,"
                " place_id, title, last_active_at, created_at, updated_at)"
                " VALUES (gen_random_uuid(), $1, 'personal', '', '', now(), now(),"
                " now()) RETURNING id",
                user_id,
            )
            cards = {}
            for name, was_cleared in (("old", cleared), ("new", False)):
                payload: dict = {"title": "记忆", "changed": {"memory": {"label": ""}}}
                if was_cleared:
                    payload["cleared"] = True
                cards[name] = await conn.fetchval(
                    "INSERT INTO assistant_changes (user_id, work, kind, target,"
                    " payload, undone, created_at, updated_at) VALUES ($1, 'w',"
                    " 'memory', 'formal', $2::jsonb, '[]', now() - interval '2 days',"
                    " now() - interval '1 day') RETURNING id",
                    user_id,
                    json.dumps(payload),
                )
            answers = [
                ("before", BODY, "3 days", cards["old"]),
                ("spanned", BODY, "2 hours", cards["old"]),
                ("after", LATER, "1 hour", cards["new"]),
            ]
            for seq, (name, body, age, card) in enumerate(answers, start=1):
                ids[f"{who}-{name}"] = await conn.fetchval(
                    "INSERT INTO assistant_messages (id, conversation_id, seq, role,"
                    " text, stopped, parts, created_at, updated_at) VALUES"
                    " (gen_random_uuid(), $1, $2, 'assistant', '', false, $3::jsonb,"
                    f" now() - interval '{age}', now()) RETURNING id",
                    conversation,
                    seq,
                    json.dumps(_answer(body, card), ensure_ascii=False),
                )
        return ids

    return db.run(work)


def test_answers_kept_before_a_clear_lose_its_words_and_the_rest_stay():
    with database_at(BEFORE) as db:
        ids = _seed(db)
        db.upgrade(AFTER)
        parts = {
            name: json.loads(
                db.fetchval("SELECT parts FROM assistant_messages WHERE id = $1", i)
            )
            for name, i in ids.items()
        }

    for name in ("clearer-before", "clearer-spanned"):
        cleared = parts[name]
        assert BODY not in json.dumps(cleared, ensure_ascii=False)
        assert json.loads(cleared["steps"][0]["args"]) == {"action": "create"}
        assert cleared["edits"][0]["cleared"] is True
    assert LATER in json.dumps(parts["clearer-after"], ensure_ascii=False)
    assert BODY in json.dumps(parts["keeper-before"], ensure_ascii=False)
