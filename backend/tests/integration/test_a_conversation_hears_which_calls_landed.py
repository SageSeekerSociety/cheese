"""A conversation hears which tool calls have come back, as their records land.

The rule, stated without the code: when the record of a call's result is kept,
everyone watching the conversation is told that call's id and whether it
failed — the moment an edit the teammate was writing is on disk, or did not
make it. A record that answers no call says nothing.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from app.api.deps import get_broker
from app.domain.agent import landed_frames
from app.domain.agent.harness import CLAUDE_CODE, SessionRef
from tests.integration.test_same_handle_note_and_timed_delivery import _project, _room


def _edit(call: str) -> dict:
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": call,
                    "name": "Edit",
                    "input": {
                        "file_path": "/work/kernel/proc.c",
                        "old_string": "return -1;",
                        "new_string": "return pid;",
                    },
                }
            ],
        },
    }


def _result(call: str, text: str, *, failed: bool = False) -> dict:
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": call,
                    "content": text,
                    "is_error": failed,
                }
            ],
        },
    }


def _heard(client, topic: uuid.UUID, records: list[dict]) -> list[dict]:
    """Keep `records` as one session's journal; the frames the conversation heard."""
    ref = SessionRef(uuid.uuid4(), topic, "cheese", harness=CLAUDE_CODE)
    start = datetime.now(UTC)
    rows = [
        {
            "sequence": n + 1,
            "at": (start + timedelta(seconds=n)).isoformat(),
            "record": record,
        }
        for n, record in enumerate(records)
    ]

    async def run():
        heard = []
        async with get_broker().subscribe(str(topic)) as queue:
            await landed_frames.keep_and_tell(client.test_request_factory, ref, rows)
            while True:
                try:
                    heard.append(await asyncio.wait_for(queue.get(), 0.2))
                except TimeoutError:
                    return heard

    return client.portal.call(run)


def test_a_kept_result_says_which_call_came_back_and_whether_it_failed(client):
    topic = uuid.UUID(_room(client, _project(client, "OS lab"), "fork"))

    heard = _heard(
        client,
        topic,
        [
            _edit("e1"),
            _result("e1", "The file has been updated."),
            _edit("e2"),
            _result("e2", "old_string not found", failed=True),
        ],
    )

    landed = [frame for frame in heard if frame.get("type") == "landed"]
    assert [call for frame in landed for call in frame["calls"]] == [
        {
            "call_id": "e1",
            "failed": False,
            "path": "/work/kernel/proc.c",
            "text": "return pid;",
        },
        {"call_id": "e2", "failed": True},
    ]


def test_records_that_answer_no_call_say_nothing(client):
    topic = uuid.UUID(_room(client, _project(client, "DB lab"), "join"))

    heard = _heard(client, topic, [_edit("e1")])

    assert [frame for frame in heard if frame.get("type") == "landed"] == []


def test_landed_frames_are_not_replayed_to_a_late_subscriber(client):
    topic = uuid.UUID(_room(client, _project(client, "OS lab"), "replay"))
    ref = SessionRef(uuid.uuid4(), topic, "cheese", harness=CLAUDE_CODE)
    start = datetime.now(UTC)
    rows = [
        {"sequence": 1, "at": start.isoformat(), "record": _edit("e1")},
        {
            "sequence": 2,
            "at": (start + timedelta(seconds=1)).isoformat(),
            "record": _result("e1", "The file has been updated."),
        },
    ]

    async def run():
        broker = get_broker()
        await broker.publish(
            str(topic), {"type": "turn_started", "turn_id": "t1", "agent": "cheese"}
        )
        await landed_frames.keep_and_tell(client.test_request_factory, ref, rows)
        replayed = []
        async with broker.subscribe(str(topic), replay=True) as queue:
            while not queue.empty():
                replayed.append(queue.get_nowait())
        return replayed

    replayed = client.portal.call(run)
    assert [frame for frame in replayed if frame.get("type") == "landed"] == []


def test_reappending_already_kept_records_does_not_repeat_landed(client):
    topic = uuid.UUID(_room(client, _project(client, "OS lab"), "dedup"))
    ref = SessionRef(uuid.uuid4(), topic, "cheese", harness=CLAUDE_CODE)
    start = datetime.now(UTC)
    rows = [
        {"sequence": 1, "at": start.isoformat(), "record": _edit("e1")},
        {
            "sequence": 2,
            "at": (start + timedelta(seconds=1)).isoformat(),
            "record": _result("e1", "The file has been updated."),
        },
    ]

    async def run():
        broker = get_broker()
        first = await landed_frames.keep_and_tell(
            client.test_request_factory, ref, rows
        )
        heard = []
        async with broker.subscribe(str(topic)) as queue:
            second = await landed_frames.keep_and_tell(
                client.test_request_factory, ref, rows
            )
            while True:
                try:
                    heard.append(await asyncio.wait_for(queue.get(), 0.2))
                except TimeoutError:
                    return first, second, heard

    first, second, heard = client.portal.call(run)
    assert first == 2
    assert second == 0
    assert [frame for frame in heard if frame.get("type") == "landed"] == []


def test_pending_edits_do_not_leak_across_conversations_with_same_call_id(client):
    project = _project(client, "OS lab")
    topic_a = uuid.UUID(_room(client, project, "session-a"))
    topic_b = uuid.UUID(_room(client, project, "session-b"))
    ref_a = SessionRef(uuid.uuid4(), topic_a, "cheese", harness=CLAUDE_CODE)
    ref_b = SessionRef(uuid.uuid4(), topic_b, "cheese", harness=CLAUDE_CODE)
    start = datetime.now(UTC)

    edit_b = {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "shared-call-1",
                    "name": "Edit",
                    "input": {
                        "file_path": "/work/secret_b.c",
                        "old_string": "old",
                        "new_string": "secret from B",
                    },
                }
            ],
        },
    }

    async def run():
        broker = get_broker()
        await landed_frames.keep_and_tell(
            client.test_request_factory,
            ref_a,
            [
                {
                    "sequence": 1,
                    "at": start.isoformat(),
                    "record": _edit("shared-call-1"),
                }
            ],
        )
        await landed_frames.keep_and_tell(
            client.test_request_factory,
            ref_b,
            [{"sequence": 1, "at": start.isoformat(), "record": edit_b}],
        )
        heard_a = []
        async with broker.subscribe(str(topic_a)) as queue:
            await landed_frames.keep_and_tell(
                client.test_request_factory,
                ref_a,
                [
                    {
                        "sequence": 2,
                        "at": (start + timedelta(seconds=1)).isoformat(),
                        "record": _result("shared-call-1", "updated"),
                    }
                ],
            )
            while True:
                try:
                    heard_a.append(await asyncio.wait_for(queue.get(), 0.2))
                except TimeoutError:
                    return heard_a

    heard_a = client.portal.call(run)
    calls = [
        call
        for frame in heard_a
        if frame.get("type") == "landed"
        for call in frame["calls"]
    ]
    assert calls == [
        {
            "call_id": "shared-call-1",
            "failed": False,
            "path": "/work/kernel/proc.c",
            "text": "return pid;",
        }
    ]
