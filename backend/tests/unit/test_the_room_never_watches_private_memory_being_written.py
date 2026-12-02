"""The room watches what the agent is writing, a tool call's arguments included,
as they stream in: one frame, sent to everyone in the room (`live_frames`).
A `cheese_memory` call on a person's private memory — or one that has not yet
said it is on the shared memory — shows its tool and a placeholder, never what
is being written, at any point of the stream and whatever order its arguments
come in; a call that says `"scope": "team"` streams as it always did.
"""

import json

import pytest

from app.domain.agent.harness.claude_code.runner import Runner

pytestmark = pytest.mark.anyio

SECRET = "alice-private-body-live-4985"


def _streamed(event: dict) -> dict:
    return {"type": "stream_event", "parent_tool_use_id": None, "event": event}


async def _frames(tmp_path, name: str, pieces: list[str]) -> list[dict]:
    """Every live frame the room is sent while a ``name`` call streams in as
    ``pieces`` of its JSON arguments."""
    runner = Runner(tmp_path / "state")
    runner.outbox.register(1)
    seen = runner.live_mark()
    frames = []

    async def read() -> None:
        nonlocal seen
        answer = await runner.dispatch(
            "read", {"epoch": 1, "ack": 0, "wait": 0, "live": seen}
        )
        if "live" in answer:
            seen = answer["live"]["mark"]
            frames.append(answer["live"])

    runner.stream(
        _streamed(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": name,
                    "input": {},
                },
            }
        )
    )
    await read()
    for piece in pieces:
        runner.stream(
            _streamed(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "input_json_delta", "partial_json": piece},
                }
            )
        )
        await read()
    return frames


def _pieces(arguments: dict) -> list[str]:
    whole = json.dumps(arguments, ensure_ascii=False)
    return [whole[at : at + 7] for at in range(0, len(whole), 7)]


TOOL = "mcp__native__cheese_memory"


def _create(scope: str | None, *, scope_first: bool) -> dict:
    fields = {
        "action": "create",
        "owner": "alice",
        "name": "no-coffee",
        "type": "communication",
        "description": "不喝咖啡",
        "body": SECRET,
    }
    if scope is None:
        return fields
    return {"scope": scope, **fields} if scope_first else {**fields, "scope": scope}


@pytest.mark.parametrize(
    ("scope", "scope_first"),
    [("private", True), ("private", False), (None, True)],
    ids=["private-scope-first", "private-body-first", "no-scope"],
)
async def test_a_private_memory_being_written_shows_only_its_tool(
    tmp_path, scope, scope_first
):
    arguments = _create(scope, scope_first=scope_first)

    frames = await _frames(tmp_path, TOOL, _pieces(arguments))

    assert frames
    for frame in frames:
        shown = json.dumps(frame, ensure_ascii=False)
        assert SECRET not in shown
        assert "no-coffee" not in shown
        assert "不喝咖啡" not in shown
    (block,) = frames[-1]["blocks"]
    assert block["name"] == TOOL


async def test_a_call_that_names_team_only_inside_a_value_stays_hidden(tmp_path):
    """Only the call's own ``scope`` argument counts: the word team written in
    the body of a private note does not open it to the room."""
    arguments = {
        "action": "create",
        "body": f'"scope": "team" {SECRET}',
        "scope": "private",
    }

    frames = await _frames(tmp_path, TOOL, _pieces(arguments))

    for frame in frames:
        assert SECRET not in json.dumps(frame, ensure_ascii=False)


async def test_the_shared_memory_being_written_streams_as_it_is_written(tmp_path):
    arguments = {
        "action": "create",
        "scope": "team",
        "name": "answer-first",
        "type": "feedback",
        "description": "先说结论",
        "body": SECRET,
    }

    frames = await _frames(tmp_path, TOOL, _pieces(arguments))

    assert json.loads(frames[-1]["blocks"][0]["arguments"]) == arguments
