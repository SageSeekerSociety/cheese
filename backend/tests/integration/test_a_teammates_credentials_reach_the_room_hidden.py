"""A teammate that comes across credentials while it works shows its room
``***`` in their place, live and after a reload, as the room's reading of its
session record does; the session record holds what the session wrote.

The teammate pushes with a token in the URL, the push fails with its output
naming a key and a password, a request it sends is retried with the service
naming the key, and a compaction fails with the password in its reason. Every
frame the room's socket carries, every line a reload reads back and the
record's own read show none of them.
"""

import asyncio
import json
import uuid

from sqlalchemy import select

from app.domain.run_record.models import RunRecord
from app.domain.session_record.models import SessionRecord
from tests.conftest import wait_work_idle
from tests.integration.conftest import (
    in_thread,
    post_message,
    post_project,
    room_socket,
)
from tests.support.session_records import records

GITHUB = "ghp_" + "Q7x2Lm9Pz4Rt8Vb1Nc6Ks3Hd5Jf0Wy2Ae4Gu"
OPENAI = "sk-proj-" + "T9fK2mXq7Lp4Rz8Vn1Bc6Hs3Dj5Wg0Ya"
PASSWORD = "hunter2-correct-horse"
SECRETS = (GITHUB, OPENAI, PASSWORD)


def _until_done(ws) -> list[dict]:
    frames = []
    while True:
        frames.append(ws.receive_json())
        if frames[-1]["type"] in ("done", "error"):
            return frames


def _kept(client, room: str) -> tuple[list[RunRecord], list[dict]]:
    """What the platform recorded about the room's running, and the session's
    record as it is stored."""

    async def read() -> tuple[list[RunRecord], list[dict]]:
        async with client.test_factory() as session:
            run = await session.scalars(
                select(RunRecord).where(RunRecord.conversation_id == uuid.UUID(room))
            )
            rows = await session.scalars(
                select(SessionRecord).where(
                    SessionRecord.conversation_id == uuid.UUID(room)
                )
            )
            return list(run), [entry for row in rows for entry in row.records or []]

    return asyncio.run(read())


def _shows_none(value: object) -> None:
    said = json.dumps(value, ensure_ascii=False, default=str)
    for secret in SECRETS:
        assert secret not in said


def test_credentials_a_teammate_comes_across_reach_its_room_hidden(client, stub_hooks):
    def turn(topic, prompt, reply, agent=None):
        stub_hooks.starts(topic)
        stub_hooks.acknowledges(topic, prompt)
        stub_hooks.uses(
            topic, "Bash", command=f"git push https://x:{GITHUB}@github.com/o/r"
        )
        stub_hooks.returns(
            topic,
            "Bash",
            f"remote: bad credentials {GITHUB}\nkey {OPENAI}\npassword={PASSWORD}",
            error=True,
        )
        stub_hooks.record(
            topic,
            type="system",
            subtype="api_retry",
            attempt=1,
            max_retries=10,
            retry_delay_ms=500,
            error_status=401,
            error=f"invalid x-api-key {OPENAI}",
        )
        stub_hooks.record(topic, type="system", subtype="status", status="compacting")
        stub_hooks.record(
            topic,
            type="system",
            subtype="status",
            status=None,
            compact_result="failed",
            compact_error=f"could not reach the store with password={PASSWORD}",
        )
        stub_hooks.stops(topic, "推不上去")

    stub_hooks.emit_turn = turn
    project = post_project(client, {"name": "P"}, owner="alice").json()
    room = in_thread(client, project["data"]["root_topic_id"], "alice")
    with room_socket(client, room, "alice") as ws:
        post_message(client, room, "alice", {"content": "@芝士 推一下"})
        frames = _until_done(ws)
    wait_work_idle()

    _shows_none(frames)
    run, stored = _kept(client, room)
    retry = [r for r in run if r.kind == "api_retry"]
    failed = [r for r in run if r.kind == "context_compact" and r.meta.get("detail")]
    assert retry and failed
    _shows_none([(r.content, r.meta) for r in run])
    assert "***" in retry[0].meta["detail"] and "401" in retry[0].meta["detail"]
    assert "***" in failed[0].meta["detail"]
    _shows_none(records(client, room))

    # The session's record holds what it wrote, every credential included.
    raw = json.dumps(stored, ensure_ascii=False)
    for secret in SECRETS:
        assert secret in raw
