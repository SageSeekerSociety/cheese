"""Which tool calls just came back, told to the conversation as their records land.

A ``live`` frame (`live_frames`) shows a tool call while its arguments are
still being written; nothing then says when the call has run. A reader
following the AI teammate's edits in the editor needs that moment: before it,
an edit is only proposed and the file on disk is unchanged; after it, the file
holds the edit (or the call failed and holds nothing new). So when a session's
journal rows are kept, the calls those rows answer go out as one ``landed``
frame on the conversation's channel: each call's id — the same id its ``live``
block carried — and whether it failed.

Like ``live``, it is not stored and not replayed. A client that missed it reads
the file again on its next look, which is what it would have done on this
frame. A row journaled twice may say the same call twice; a reader treats the
second as the first.
"""

from collections import OrderedDict

from app.core.db import SessionFactory
from app.core.obs import scrub_secrets
from app.domain.agent.realtime.broker import get_broker
from app.domain.session_record import service as session_records
from app.domain.session_record.views import parts

_EDIT_TOOLS = {"edit", "write"}
_MAX_PENDING_EDITS = 512
_MAX_LANDED_TEXT = 65536
#: Pending Edit/Write calls remembered between journal pages (scoped per
#: conversation and agent handle so calls from different sessions never collide)
#: so a short edit whose `live` frame was coalesced away still carries its
#: target path and scrubbed text when its result lands.
_PENDING_EDITS: OrderedDict[tuple[str, str, str], tuple[str, str]] = OrderedDict()


def _edit_target(part: dict) -> tuple[str, str] | None:
    if part.get("kind") != "tool":
        return None
    name = str(part.get("name") or "").casefold()
    if name not in _EDIT_TOOLS:
        return None
    args = part.get("input")
    if not isinstance(args, dict):
        return None
    path = args.get("file_path") or args.get("path")
    if not isinstance(path, str) or not path:
        return None
    raw = args.get("content") if name == "write" else args.get("new_string")
    text = raw if isinstance(raw, str) else ""
    return path, text


def landed(rows: list[dict], *, scope: tuple[str, str] = ("", "")) -> list[dict]:
    """The calls these journal rows answer, in order: id and whether it failed.

    Succeeded Edit/Write calls also carry their scrubbed path (and scrubbed
    replacement text when within `_MAX_LANDED_TEXT`), so a reader whose `live`
    frame was coalesced out by a fast tool call can still reload and mark it.
    """
    calls = []
    for row in rows:
        for part in parts(row["record"]):
            call = part.get("call_id")
            if not call:
                continue
            key = (scope[0], scope[1], call)
            if target := _edit_target(part):
                _PENDING_EDITS[key] = target
                _PENDING_EDITS.move_to_end(key)
                if len(_PENDING_EDITS) > _MAX_PENDING_EDITS:
                    _PENDING_EDITS.popitem(last=False)
                continue
            if part["kind"] == "output":
                failed = bool(part["failed"])
                entry: dict = {"call_id": call, "failed": failed}
                target = _PENDING_EDITS.pop(key, None)
                if target and not failed:
                    path, text = target
                    entry["path"] = scrub_secrets(path)
                    if len(text) <= _MAX_LANDED_TEXT:
                        entry["text"] = scrub_secrets(text)
                calls.append(entry)
    return calls


async def keep_and_tell(
    sessions: SessionFactory,
    stream: session_records.Stream,
    rows: list[dict],
) -> int:
    """Keep the rows (`session_record.service.append`), then say which calls
    they answer; how many rows were new."""
    kept = await session_records.append(sessions, stream, rows)
    scope = (str(stream.conversation_id), stream.agent_handle)
    if kept and (calls := landed(rows, scope=scope)):
        await get_broker().publish(
            str(stream.conversation_id),
            {"type": "landed", "agent": stream.agent_handle, "calls": calls},
        )
    return kept
