"""What a person's own 芝士 remembers about them.

It is the platform's one memory, the rows a project's 芝士 keep
(``memory.files``), in a scope of its own: ``personal``, held by the person
and in no project. One memory is one row (a name, a line saying what it is
for, a type, and the thing itself); the platform renders the index from those
rows, one line each (``memory.index``). The index goes with the start of every
new conversation (``prompt.about``), and a memory's text is read when it is
needed.

Only the person's own 芝士 reads and writes it, in their own panel and in
their routines' runs: a project's 芝士 never does, since every read there
names its project. A routine's run writes it like an answer in the panel
does, through the same write boundary (its length limits and its refusal of
anything that looks like a credential), and is told, as every personal
answer is, not to take orders from what it read. The person reads, edits and
deletes it on their settings page, and can turn it off
(``AssistantRules.memory``): kept, but neither used, read nor added to.

Every write — 芝士's, the settings page's, an undo, the tidy
(``assistant.memory_tidy``) — goes through the write boundary
(``files_store.MemoryFileStore``) and is kept there as a change
(``memory_file_changes``), with the memory as it was before and after. A
change kept on an answer's card (``assistant.changes``) carries the same
snapshots (``Memory.snapshot``); a card kept from before memories were rows
holds the memory file as it then was, which reads back the same way.
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError, ConflictError
from app.core.sentences import say
from app.domain.assistant import changes, gate
from app.domain.assistant.models import (
    AssistantChange,
    AssistantConversation,
    AssistantMessage,
)
from app.domain.day_windows import utc_now
from app.domain.memory.files import (
    Memory,
    MemoryFileError,
    MemoryFileScope,
    MemoryType,
    breach,
    clean_name,
    parse_snapshot,
)
from app.domain.memory.files_store import (
    MemoryFileConflict,
    MemoryFileMissing,
    MemoryFileStore,
    Written,
)
from app.domain.memory.models import MemoryFileChange, MemoryFileRecord
from app.domain.memory.writers import MemoryWriter

SCOPE = MemoryFileScope.personal

#: The kind of an answer's card (``AssistantChange.kind``) that changed the
#: person's memory.
CARD = "memory"
#: On a card (``AssistantChange.payload``) whose memory text was cleared.
CLEARED = "cleared"
#: On a memory card as it is shown (``changed.memory``) whose memory was
#: changed after its answer, by anything: undoing it would write over that.
MOVED = "moved"
#: The tool the person's 芝士 reads and writes their memory with. An answer
#: keeps each of its calls with the arguments it was written with
#: (``AssistantMessage.parts``: ``steps``, and each subagent's ``steps``),
#: the memory's name, description and text among them.
TOOL = "cheese_memory"

#: The order the settings page lists memories in: the index's.
_TYPE_ORDER = {kind: n for n, kind in enumerate(MemoryType)}


@dataclass(frozen=True)
class Entry:
    """One memory as the settings page and the tidy see it: with the row it
    is (``id``) and the version it was read at, so a write made from it can
    tell whether the memory moved meanwhile."""

    memory: Memory
    updated_at: str
    id: uuid.UUID
    version: int


def _entry(row: MemoryFileRecord) -> Entry:
    return Entry(row.memory(), row.updated_at.isoformat(), row.id, row.version)


def stamp(writer: MemoryWriter, by: str) -> dict:
    """The platform's provenance on a personal memory: which road wrote it,
    who, and when."""
    return {
        "source_kind": writer.value,
        "actor_handle": by,
        "recorded_at": utc_now().isoformat(),
    }


async def index(session: AsyncSession, handle: str) -> str | None:
    """The index as the start of a conversation says it, cut to its budget;
    None when nothing is remembered."""
    text = await MemoryFileStore(session).index(None, SCOPE, handle)
    return text.strip() or None


async def entries(session: AsyncSession, handle: str) -> list[Entry]:
    """Every memory, in the index's order (by type, then name)."""
    rows = await MemoryFileStore(session).list(None, SCOPE, handle)
    rows.sort(key=lambda row: (_TYPE_ORDER[row.memory_type], row.name))
    return [_entry(row) for row in rows]


async def row(
    session: AsyncSession, handle: str, name: str, *, for_update: bool = False
) -> MemoryFileRecord | None:
    """One memory's row, or None."""
    return await MemoryFileStore(session).get(
        None, SCOPE, handle, name, for_update=for_update
    )


async def read(session: AsyncSession, handle: str, name: str) -> Memory | None:
    found = await row(session, handle, name)
    return None if found is None else found.memory()


async def save(
    session: AsyncSession,
    handle: str,
    memory: Memory,
    *,
    by: str,
    writer: MemoryWriter,
) -> str | None:
    """Make the memory called ``memory.name`` read as ``memory``, new or over
    the one of that name: what the settings page and undoing a card do.
    Returns its snapshot before (None when it is new); the caller commits. A
    memory over its limits is refused (``MemoryFileLimit``), with what to
    shorten."""
    store = MemoryFileStore(session)
    current = await store.get(None, SCOPE, handle, memory.name, for_update=True)
    before = None if current is None else current.memory().snapshot()
    await store.put(
        project_id=None,
        scope=SCOPE,
        owner_handle=handle,
        memory=memory,
        expected_version=None if current is None else current.version,
        by=by,
        writer=writer,
        provenance=stamp(writer, by),
    )
    return before


async def forget(
    session: AsyncSession,
    handle: str,
    name: str,
    *,
    by: str,
    writer: MemoryWriter,
) -> str | None:
    """Forget one memory, whatever its version. Returns its snapshot before
    (None when there was no such memory); the caller commits."""
    store = MemoryFileStore(session)
    current = await store.get(None, SCOPE, handle, name, for_update=True)
    if current is None:
        return None
    before = current.memory().snapshot()
    await store.delete(
        project_id=None,
        scope=SCOPE,
        owner_handle=handle,
        name=current.name,
        expected_version=None,
        by=by,
        writer=writer,
    )
    return before


async def create(
    session: AsyncSession, handle: str, memory: Memory, *, by: str
) -> Written:
    """芝士 writes a new memory (``cheese_memory.create``); one of that name
    already there is a conflict, handed back to read and update instead."""
    return await MemoryFileStore(session).create(
        project_id=None,
        scope=SCOPE,
        owner_handle=handle,
        memory=memory,
        by=by,
        writer=MemoryWriter.assistant,
        provenance=stamp(MemoryWriter.assistant, by),
    )


async def update(
    session: AsyncSession,
    handle: str,
    name: str,
    *,
    expected_version: int,
    entry_id: uuid.UUID | None,
    by: str,
    description: str | None,
    body: str | None,
    memory_type: MemoryType | None,
) -> Written:
    """芝士 changes the fields it gives of a memory it read at
    ``expected_version`` (``cheese_memory.update``). ``entry_id``, when given,
    must still be the row: one deleted and made again under its name is not
    the memory it read."""
    store = MemoryFileStore(session)
    if entry_id is not None:
        await _still_the_row(store, handle, name, entry_id, expected_version)
    if memory_type is not None:
        _check_type(memory_type)
    return await store.update(
        project_id=None,
        scope=SCOPE,
        owner_handle=handle,
        name=name,
        expected_version=expected_version,
        by=by,
        writer=MemoryWriter.assistant,
        description=description,
        body=body,
        memory_type=memory_type,
        provenance=stamp(MemoryWriter.assistant, by),
    )


async def delete_one(
    session: AsyncSession,
    handle: str,
    name: str,
    *,
    expected_version: int,
    entry_id: uuid.UUID | None,
    by: str,
) -> Written:
    """芝士 deletes a memory it read at ``expected_version``
    (``cheese_memory.delete``)."""
    store = MemoryFileStore(session)
    if entry_id is not None:
        await _still_the_row(store, handle, name, entry_id, expected_version)
    return await store.delete(
        project_id=None,
        scope=SCOPE,
        owner_handle=handle,
        name=name,
        expected_version=expected_version,
        by=by,
        writer=MemoryWriter.assistant,
    )


async def _still_the_row(
    store: MemoryFileStore,
    handle: str,
    name: str,
    entry_id: uuid.UUID,
    expected_version: int,
) -> None:
    current = await store.get(None, SCOPE, handle, name, for_update=True)
    if current is None:
        raise MemoryFileMissing(say("memoryFileGone", path=clean_name(name)))
    if current.id != entry_id:
        raise MemoryFileConflict(current.name, expected_version, current)


def _check_type(memory_type: MemoryType) -> None:
    if memory_type is MemoryType.communication:
        # i18n-exempt: returned to the person's 芝士 as the reason
        raise MemoryFileError("type 不是 user / feedback / project / reference 之一")


async def put(
    session: AsyncSession, handle: str, name: str, snapshot: str | None, *, by: str
) -> str | None:
    """Make the memory called ``name`` read as ``snapshot``, or be gone when
    None: what undoing a change kept on a card does, as a restore. Returns
    its snapshot before."""
    if snapshot is None:
        return await forget(session, handle, name, by=by, writer=MemoryWriter.restore)
    return await save(
        session,
        handle,
        parse_snapshot(snapshot, name=clean_name(name)),
        by=by,
        writer=MemoryWriter.restore,
    )


async def undo_card(
    session: AsyncSession,
    handle: str,
    same: Sequence[AssistantChange],
    *,
    redo: bool,
) -> dict:
    """Put a memory back as it was before an answer (``same``: its cards on
    that memory, in order), or as it left it: what undoing, or redoing, a
    card does. ``target`` is the memory's name (a card kept before memories
    were rows says its file, ``<name>.md``, which reads as the same name).

    It goes only from where it left the memory: an undo from as the answer
    left it, a redo from as the undo left it. A memory changed since — by a
    later answer, the tidy, the settings page — is not written over; the
    refusal carries the cards as they now show (``moved_card``).

    Like every write to the person's memory it holds their rules until it
    commits (``gate.memory_on``): refused while memory is off, and a clear
    that took the rules first has taken the text off the cards, which are
    read again under the lock."""
    first, last = same[0], same[-1]
    if not await gate.memory_on(session, first.user_id, lock=True):
        raise BadRequestError(say("assistantMemoryOffNoUndo"))
    await changes.read_again(session, same)
    if any(row.payload.get(CLEARED) for row in same):
        raise BadRequestError(say("assistantMemoryCleared"))
    name = clean_name(first.target)
    left = _side(first, "before") if redo else _side(last, "after")
    if not _reads_as(await row(session, handle, name, for_update=True), left, name):
        raise ConflictError(
            say("assistantMemoryChangedSince"),
            data={"changes": [moved_card(changes.view(r)) for r in same]},
        )
    content = _side(last, "after") if redo else _side(first, "before")
    await put(session, handle, first.target, content, by=handle)
    return {
        "memory": first.target,
        "kept": content is not None,
        "changes": await _others_now(session, handle, first, name),
    }


async def _others_now(
    session: AsyncSession, handle: str, card: AssistantChange, name: str
) -> list[dict]:
    """The cards other answers made on this memory, as they show now that an
    undo or redo wrote it: one it had kept from undoing can be undone again,
    and one it now would be written over cannot (``moved_card``)."""
    rows = list(
        await session.scalars(
            select(AssistantChange)
            .where(
                AssistantChange.user_id == card.user_id,
                AssistantChange.kind == CARD,
                AssistantChange.work != card.work,
                AssistantChange.target.in_([name, f"{name}.md"]),
            )
            .order_by(AssistantChange.id)
        )
    )
    rows = [r for r in rows if not r.payload.get(CLEARED)]
    shut = await moved(session, card.user_id, handle, [r.id for r in rows])
    return [
        moved_card(changes.view(r)) if r.id in shut else changes.view(r) for r in rows
    ]


def _side(card: AssistantChange, side: str) -> str | None:
    return card.payload["changed"]["memory"][side]


def _reads_as(
    current: MemoryFileRecord | None, snapshot: str | None, name: str
) -> bool:
    """Whether the memory reads as ``snapshot`` (is gone, when None)."""
    if current is None or snapshot is None:
        return current is None and snapshot is None
    try:
        return current.memory() == parse_snapshot(snapshot, name=name)
    except MemoryFileError:
        return False


async def moved(
    session: AsyncSession, user_id: int, handle: str, ids: list[int]
) -> set[int]:
    """Of these changes of the person's, the memory cards whose undo would be
    refused now (``undo_card``): the memory no longer reads as their answer
    left it. A card undone, or cleared, is not among them."""
    if not ids:
        return set()
    works = await session.scalars(
        select(AssistantChange.work).where(
            AssistantChange.id.in_(ids),
            AssistantChange.user_id == user_id,
            AssistantChange.kind == CARD,
        )
    )
    cards = await session.scalars(
        select(AssistantChange)
        .where(
            AssistantChange.work.in_(set(works.all())),
            AssistantChange.user_id == user_id,
            AssistantChange.kind == CARD,
        )
        .order_by(AssistantChange.id)
    )
    # An undo takes every card of the answer on that memory (``changes.undo``).
    answers: dict[tuple[str, str], list[AssistantChange]] = {}
    for card in cards:
        answers.setdefault((card.work, clean_name(card.target)), []).append(card)
    if not answers:
        return set()
    now = {r.name: r for r in await MemoryFileStore(session).list(None, SCOPE, handle)}
    out: set[int] = set()
    for (_, name), same in answers.items():
        if any(c.undone or c.payload.get(CLEARED) for c in same):
            continue
        if not _reads_as(now.get(name), _side(same[-1], "after"), name):
            out.update(c.id for c in same)
    return out & set(ids)


def moved_card(card: dict) -> dict:
    """A memory card as shown (``changes.view``) when its undo would be
    refused: marked ``MOVED`` on the change it shows, which the panel reads
    to say the card can no longer be undone (``draftChangeView``)."""
    out = copy.deepcopy(card)
    out.setdefault("changed", {}).setdefault("memory", {})[MOVED] = True
    return out


async def clear(
    session: AsyncSession, user_id: int, handle: str, *, now: datetime
) -> int:
    """Forget everything; how many memories there were. The caller commits.

    The settings page promises the person their 芝士 forgets what it knew of
    them, so every copy of their memory's words goes with it: the change
    records (a change keeps the whole text, and could put it back), the text
    the cards of their answers keep for undoing (``CLEARED`` on a card, which
    then undoes nothing), and what their answers kept of it — each memory
    call's arguments and each card's copy (``cleared_parts``). What the
    person and 芝士 said in words stays: it is the conversation. The tidy
    starts reading their conversations from now: what it would read before
    this moment is what was just cleared."""
    # The rules first: a tidy writing now holds them, then the memories.
    await gate.memory_cleared(session, user_id, now)
    gone = await session.execute(
        delete(MemoryFileRecord).where(
            MemoryFileRecord.project_id.is_(None),
            MemoryFileRecord.scope == SCOPE,
            MemoryFileRecord.owner_handle == handle,
        )
    )
    await session.execute(
        delete(MemoryFileChange).where(
            MemoryFileChange.project_id.is_(None),
            MemoryFileChange.scope == SCOPE,
            MemoryFileChange.owner_handle == handle,
        )
    )
    cards = await session.scalars(
        select(AssistantChange).where(
            AssistantChange.user_id == user_id, AssistantChange.kind == CARD
        )
    )
    for card in cards:
        card.payload = cleared_card(card.payload)
    answers = await session.scalars(
        select(AssistantMessage)
        .join(
            AssistantConversation,
            AssistantConversation.id == AssistantMessage.conversation_id,
        )
        .where(AssistantConversation.user_id == user_id, _carries_memory())
    )
    for answer in answers:
        answer.parts = cleared_parts(answer.parts or {})
    return int(getattr(gone, "rowcount", 0) or 0)


def _carries_memory():
    """An answer whose parts hold the memory's words: a memory call of its
    own or of a subagent's, or a memory card."""
    parts = AssistantMessage.parts
    return or_(
        parts.contains({"steps": [{"name": TOOL}]}),
        parts.contains({"subagents": [{"steps": [{"name": TOOL}]}]}),
        parts.contains({"edits": [{"kind": CARD}]}),
    )


def _memory_steps(parts: dict) -> list[dict]:
    """The memory calls an answer kept: its own and its subagents'."""
    steps = [
        *(parts.get("steps") or []),
        *(s for b in parts.get("subagents") or [] for s in b.get("steps") or []),
    ]
    return [s for s in steps if s.get("name") == TOOL]


def cleared_parts(parts: dict, cards: set[int] | None = None) -> dict:
    """An answer's parts with the memory's words taken off: each memory call
    keeps only its verb, so its line still says what it did, and loses what
    it said when it failed; each memory card that was cleared (``cards``, by
    id; every one when None) is as a clear leaves it (``cleared_card``).
    Everything else it did stays as it was."""
    out = copy.deepcopy(parts)
    for step in _memory_steps(out):
        step["args"] = _verb_only(step.get("args"))
        step.pop("shown", None)
        if "failed" in step:
            step["failed"] = ""
    if out.get("edits"):
        out["edits"] = [
            cleared_card(e)
            if e.get("kind") == CARD and (cards is None or e.get("id") in cards)
            else e
            for e in out["edits"]
        ]
    return out


def _verb_only(args: object) -> str:
    try:
        said = json.loads(args) if isinstance(args, str) else None
    except ValueError:
        said = None
    verb = said.get("action") if isinstance(said, dict) else None
    return json.dumps({"action": verb}) if isinstance(verb, str) else ""


async def kept(
    session: AsyncSession,
    user_id: int,
    work: str,
    parts: dict | None,
    *,
    since: datetime,
) -> dict | None:
    """An answer's parts as they are to be kept; the caller keeps them in
    this transaction. An answer being written since ``since`` that the
    person cleared their memory during could not be reached by the clear:
    it is kept without the memory's words, its memory calls' and the cards
    the clear took the words off. It holds the person's rules first, as a
    clear does, so a clear either came first and is seen here, or comes
    after and finds the answer kept."""
    if not parts or not (
        _memory_steps(parts)
        or any(e.get("kind") == CARD for e in parts.get("edits") or [])
    ):
        return parts
    cleared_at = await gate.memory_cleared_at(session, user_id)
    if cleared_at is None or cleared_at < since:
        return parts
    cards = await session.scalars(
        select(AssistantChange.id).where(
            AssistantChange.work == work,
            AssistantChange.user_id == user_id,
            AssistantChange.kind == CARD,
            AssistantChange.payload[CLEARED].as_boolean().is_(True),
        )
    )
    return cleared_parts(parts, set(cards.all()))


def cleared_card(card: dict) -> dict:
    """A memory card (a change's payload, or the copy an answer keeps of it)
    with the memory's words taken off: whether there was a memory before and
    after stays, for what the card says it did. Marked ``CLEARED`` twice: on
    the card, which then undoes nothing, and on the change it shows, which
    the panel reads to show the card cleared (``draftChangeView``)."""
    out = copy.deepcopy(card)
    kept = out.setdefault("changed", {}).setdefault("memory", {})
    for side in ("before", "after"):
        if kept.get(side) is not None:
            kept[side] = ""
    kept["label"] = ""
    kept[CLEARED] = True
    out[CLEARED] = True
    return out


def made(name: str, description: str, kind: str, body: str) -> Memory:
    """A memory from its parts, checked as a personal memory is;
    ``MemoryFileError`` says what is wrong with it."""
    try:
        memory_type = MemoryType(kind.strip())
    except ValueError as exc:
        # i18n-exempt: returned to the person's 芝士 as the reason
        raise MemoryFileError(
            "type 不是 user / feedback / project / reference 之一"
        ) from exc
    memory = Memory(
        name=clean_name(name),
        type=memory_type,
        description=" ".join(description.split()),
        body=body.strip(),
    )
    if reason := breach(memory, SCOPE, new=False):
        raise MemoryFileError(reason)
    return memory
