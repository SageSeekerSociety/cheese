"""Whose part of a session's record is, and what anyone else reads in its place.

A session in a shared room works for one person a turn and reads and writes
that person's private memory with the platform's memory tool
(`cheese_memory`). Everyone in the room reads the session's records — the 现场,
the raw records, their transcript rows, each record on its own — and a private
memory is only its owner's (`routes/memory_files._readable`). `service.read` is
what every one of those reads goes through, and it hands each reader the
records `for_reader` leaves.

What is private is decided only from what the platform itself recorded, never
from the text of a record: anyone can write text (a shared memory, a message,
a file in the project), so text that claims to be somebody's proves nothing.
The runner that saw a memory-tool call whose arguments do not say
``"scope": "team"`` stamps that call, and the result that answers it, with the
owner the arguments name, or `NO_OWNER` when they name none (``cheese.private``:
call id → owner; `claude_code.runner`). The same runner shows the room a
memory-tool call while it is being written, before any record of it exists,
and puts `hidden_input` in place of its arguments there until they say
``"scope": "team"``. Records written before the memory tool carry the same
stamp on file-tool calls under a private memory path, and read the same way.

The platform puts some of a person's private memory into an input itself: in
a multi-person place their `communication` notes (`prompts.talk_notes`), in
their private chat their private index. It hands them to the runner apart from
the rest of the input
(`session_host.contract.PrivateText`), the runner writes each as a text block
of its own and stamps every record that carries it with the block's index and
owner (``cheese.private_text``), and anyone else reads `HIDDEN` in that
block's place; the rest of the turn's input reads as it was.

This package is the bottom layer: the runner that stamps the calls imports it,
never the other way round. The runner's archive carries this module
(`claude_code.bundle`), so it is stdlib only.
"""

# copy: needs product sign-off — what a reader sees in place of another
# person's private memory.
HIDDEN = "（{owner} 的 private 记忆，只有本人看得到）"

#: The owner stamped on a private memory-tool call whose arguments name none.
#: It is no handle, so no reader is it, and every reader reads `HIDDEN`.
# copy: needs product sign-off — read inside `HIDDEN`.
NO_OWNER = "某位成员"

#: The platform's memory tool (`claude_code.runner.MEMORY_TOOL`); a session
#: names it with its MCP prefix (`mcp__native__cheese_memory`).
_MEMORY_TOOL = "cheese_memory"


def hidden_input(owner: str, *, tool: str = "", action: object = None) -> dict:
    """What anyone but ``owner`` reads as the input of a call on ``owner``'s
    private memory: the stored call (`for_reader`) and the one the room
    watches being written (`claude_code.runner`) alike. A memory-tool call
    keeps its verb, so its line still says what it did, and reads `HIDDEN`
    where the memory's name goes; a file tool's call, in records written
    before the memory tool, reads it where the path goes."""
    if tool.rsplit("__", 1)[-1] == _MEMORY_TOOL:
        shown: dict = {"name": HIDDEN.format(owner=owner)}
        if isinstance(action, str) and action:
            shown["action"] = action
        return shown
    return {"file_path": HIDDEN.format(owner=owner)}


def for_reader(record: dict, reader: str | None) -> dict:
    """``record`` as ``reader`` (a handle) may read it: the calls and results
    stamped as someone else's (``cheese.private``) emptied — a call keeps its
    tool's name, a result its call's id, and both say whose they were — and
    so are the input blocks stamped as someone else's (``cheese.private_text``).
    ``None`` is the platform reading for itself, never for a person, and gets
    the record as stored. The record handed in is the stored one, so what
    changes is copied."""
    if reader is None:
        return record
    stamps = record.get("cheese") or {}
    stamp = stamps.get("private")
    texts = stamps.get("private_text")
    others = {
        str(call): str(owner)
        for call, owner in (stamp.items() if isinstance(stamp, dict) else ())
        if owner != reader
    }
    blocks = {
        str(index): str(owner)
        for index, owner in (texts.items() if isinstance(texts, dict) else ())
        if owner != reader
    }
    if not others and not blocks:
        return record
    nested = record.get("type") == "cheese_file" and isinstance(
        record.get("entry"), dict
    )
    message = record["entry"] if nested else record
    body = message.get("message")
    if not isinstance(body, dict) or not isinstance(body.get("content"), list):
        return record
    shown: list = []
    answered = False
    for index, block in enumerate(body["content"]):
        if (owner := blocks.get(str(index))) is not None and isinstance(block, dict):
            block = {**block, "text": HIDDEN.format(owner=owner)}
        elif isinstance(block, dict) and block.get("type") == "tool_use":
            owner = others.get(str(block.get("id")))
            if owner is not None:
                given = block.get("input")
                block = {
                    **block,
                    "input": hidden_input(
                        owner,
                        tool=str(block.get("name") or ""),
                        action=given.get("action") if isinstance(given, dict) else None,
                    ),
                }
        elif isinstance(block, dict) and block.get("type") == "tool_result":
            owner = others.get(str(block.get("tool_use_id")))
            if owner is not None:
                block = {**block, "content": HIDDEN.format(owner=owner)}
                answered = True
        shown.append(block)
    message = {**message, "message": {**body, "content": shown}}
    if answered:
        # Claude Code repeats a tool's result beside the message, whole.
        message.pop("tool_use_result", None)
    shown_record = {**record, "entry": message} if nested else message
    calls = stamps.get("calls")
    if isinstance(calls, dict) and any(str(call) in others for call in calls):
        # The runner notes each returned call's `description` argument beside
        # the result (`cheese.calls`); for a call on someone's private memory
        # that argument is the memory's one-line description.
        shown_record["cheese"] = {
            **stamps,
            "calls": {
                call: (
                    {k: v for k, v in told.items() if k != "description"}
                    if str(call) in others and isinstance(told, dict)
                    else told
                )
                for call, told in calls.items()
            },
        }
    return shown_record
