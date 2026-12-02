"""What 8ae3b3eb6a46 does to the memory that was written as files.

The rules, as the design states them (docs/plans/2026-12-01-memory-tools-and-dream.md
§1.4) before the migration was written:

- every memory file becomes one row with its name, type, one-line description
  and body; nothing a person wrote is lost: a description too long for its
  column is kept whole beside it, and lines of an index that point at no memory
  become a memory of their own, under a name that does not overwrite one
  already taken;
- a long name already in use stays usable as it is;
- a note becomes `communication` — the one type carried into rooms with other
  people in — only if it was already a complete, readable communication note
  in a private scope; a broken note, or one in a scope that does not hold that
  type, never does;
- a skill proposal waiting to be saved still folds in the same team
  memories, now named as the memories are;
- a row the rules cannot convert changes nothing at all.
"""

import json
import os
import subprocess
import sys
import uuid

import asyncpg

from tests.integration.migration_replay import ReplayDatabase, database_at, seed_room

BEFORE = "e5a7c3d91b20"
AFTER = "8ae3b3eb6a46"


def _file(name: str, kind: str, description: str, body: str) -> str:
    return (
        f"---\nname: {name}\ndescription: {description}\ntype: {kind}\n---\n\n{body}\n"
    )


def _seed(db: ReplayDatabase, project: uuid.UUID, files: list[tuple]) -> None:
    async def work(conn: asyncpg.Connection) -> None:
        for scope, owner, path, content in files:
            await conn.execute(
                "INSERT INTO memory_files (id, project_id, scope, owner_handle, path,"
                " content, version, updated_by, created_at, updated_at)"
                " VALUES (gen_random_uuid(), $1, $2, $3, $4, $5, 1, 'alice', now(),"
                " now())",
                None if scope == "personal" else project,
                scope,
                owner,
                path,
                content,
            )

    db.run(work)


def _rows(db: ReplayDatabase) -> dict[tuple[str, str, str], dict]:
    return {
        (r["scope"], r["owner_handle"], r["name"]): {
            "type": r["memory_type"],
            "description": r["description"],
            "body": r["body"],
            "provenance": json.loads(r["provenance"]),
        }
        for r in db.fetch(
            "SELECT scope, owner_handle, name, memory_type, description, body,"
            " provenance::text AS provenance FROM memory_files"
        )
    }


LONG_NAME = "a" + "-b" * 98  # 197 characters, a valid kebab-case name
LONG_DESCRIPTION = "很长的一句" * 50  # 250 characters


def test_files_become_rows_and_nothing_written_is_lost():
    with database_at(BEFORE) as db:
        project, _ = seed_room(db)
        _seed(
            db,
            project,
            [
                (
                    "team",
                    "",
                    "ci-hits-real-db.md",
                    _file(
                        "ci-hits-real-db",
                        "feedback",
                        "集成测试连真库",
                        "不要 mock 数据库。",
                    ),
                ),
                (
                    "team",
                    "",
                    "long-hook.md",
                    _file("long-hook", "project", LONG_DESCRIPTION, "正文"),
                ),
                (
                    "team",
                    "",
                    f"{LONG_NAME}.md",
                    _file(LONG_NAME, "reference", "长名字", "入口在这里"),
                ),
                (
                    "team",
                    "",
                    "who-is-alice.md",
                    _file("who-is-alice", "user", "alice 是后端", "她管后端"),
                ),
                (
                    "team",
                    "",
                    "legacy-memory-index-notes.md",
                    _file(
                        "legacy-memory-index-notes", "project", "已有的同名", "早就在"
                    ),
                ),
                (
                    "team",
                    "",
                    "MEMORY.md",
                    "# 记忆索引\n"
                    "- [ci](ci-hits-real-db.md) — 集成测试连真库\n"
                    "发版前先问一下 bob\n"
                    "- [gone](deleted-note.md) — 一条已经不在的记忆\n",
                ),
                (
                    "private",
                    "alice",
                    "reply-short.md",
                    _file("reply-short", "communication", "回复简短", "先说结论。"),
                ),
                (
                    "private",
                    "alice",
                    "half-written.md",
                    "---\nname: half-written\ntype: communication\n---\n\n要我少说话\n",
                ),
                ("private", "alice", "MEMORY.md", "- [r](reply-short.md) — 回复简短\n"),
                (
                    "personal",
                    "carol",
                    "talk-to-me.md",
                    _file("talk-to-me", "communication", "怎么跟我说话", "直接说"),
                ),
            ],
        )
        db.upgrade(AFTER)
        rows = _rows(db)
        indexes = db.fetchval("SELECT count(*) FROM memory_files WHERE name = 'MEMORY'")

    assert rows[("team", "", "ci-hits-real-db")]["type"] == "feedback"
    assert rows[("team", "", "ci-hits-real-db")]["body"] == "不要 mock 数据库。"

    long_hook = rows[("team", "", "long-hook")]
    assert len(long_hook["description"]) <= 200
    assert long_hook["provenance"]["legacy_raw_description"] == LONG_DESCRIPTION

    assert rows[("team", "", LONG_NAME)]["description"] == "长名字"

    assert rows[("team", "", "who-is-alice")]["type"] != "user"
    assert rows[("team", "", "who-is-alice")]["provenance"]["legacy_flag"]

    rescued = rows[("team", "", "legacy-memory-index-notes-2")]
    assert "发版前先问一下 bob" in rescued["body"]
    assert "一条已经不在的记忆" in rescued["body"]
    assert "记忆索引" not in rescued["body"]
    assert rows[("team", "", "legacy-memory-index-notes")]["body"] == "早就在"

    assert rows[("private", "alice", "reply-short")]["type"] == "communication"
    half = rows[("private", "alice", "half-written")]
    assert half["type"] != "communication"
    assert half["provenance"]["legacy_flag"]

    assert rows[("personal", "carol", "talk-to-me")]["type"] != "communication"

    assert indexes == 0
    assert not any(name == "MEMORY" or name.endswith(".md") for _, _, name in rows)


def test_a_row_that_cannot_be_converted_changes_nothing():
    with database_at(BEFORE) as db:
        project, _ = seed_room(db)
        _seed(
            db,
            project,
            [
                ("team", "", "fine.md", _file("fine", "project", "好的一条", "正文")),
                (
                    "shared",
                    "",
                    "odd.md",
                    _file("odd", "project", "作用域不认识", "正文"),
                ),
            ],
        )
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", AFTER],
            cwd=os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            env={**os.environ, "DATABASE_URL": db.url},
            capture_output=True,
            text=True,
        )
        version = db.fetchval("SELECT version_num FROM alembic_version")
        contents = sorted(
            r["content"] for r in db.fetch("SELECT content FROM memory_files")
        )

    assert result.returncode != 0
    assert version == BEFORE
    assert contents == sorted(
        [
            _file("fine", "project", "好的一条", "正文"),
            _file("odd", "project", "作用域不认识", "正文"),
        ]
    )


def test_a_waiting_skill_proposal_still_folds_in_the_same_memories():
    with database_at(BEFORE) as db:
        project, _ = seed_room(db)
        _seed(
            db,
            project,
            [
                (
                    "team",
                    "",
                    "deploy-steps.md",
                    _file("deploy-steps", "project", "发版步骤", "先跑迁移"),
                )
            ],
        )
        skill = uuid.uuid4()
        db.execute(
            "INSERT INTO project_skills (id, project_id, name, title, description,"
            " body, files, state, proposal, proposed_by, created_at, updated_at)"
            " VALUES ($1, $2, 'deploy', '发版', 'd', '', '{}', 'draft', $3::jsonb, 'alice',"
            " now(), now())",
            skill,
            project,
            json.dumps(
                {"absorbs": [{"path": "team/deploy-steps.md", "title": "发版步骤"}]}
            ),
        )
        db.upgrade(AFTER)
        proposal = json.loads(
            db.fetchval(
                "SELECT proposal::text FROM project_skills WHERE id = $1", skill
            )
        )

    assert proposal["absorbs"] == [{"name": "deploy-steps", "title": "发版步骤"}]


def test_a_waiting_plan_to_move_the_old_table_is_closed_to_be_drafted_again():
    """A plan drafted before the cutover describes files and an index that no
    longer exist, so applying it could only fail; it is closed instead, and a
    plan already applied keeps how it ended."""
    with database_at(BEFORE) as db:
        project, _ = seed_room(db)
        ids = {}
        for status in ("draft", "approved", "applied"):
            ids[status] = db.fetchval(
                "INSERT INTO memory_migration_plans (id, project_id, status,"
                " sources_digest, report, sources, source_ids, decisions, files,"
                " indexes, suggestions, created_by, approved_by, summary,"
                " created_at, updated_at) VALUES (gen_random_uuid(), $1, $2, '',"
                " '', '[]', '[]', '[]', '[]', '[]', '[]', 'alice', '', '', now(),"
                " now()) RETURNING id",
                project,
                status,
            )
        db.upgrade(AFTER)
        status = {
            name: db.fetchval(
                "SELECT status FROM memory_migration_plans WHERE id = $1", plan
            )
            for name, plan in ids.items()
        }

    assert status == {"draft": "failed", "approved": "failed", "applied": "applied"}
