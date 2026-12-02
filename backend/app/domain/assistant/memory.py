"""What a person's own 芝士 remembers about them.

It is the platform's one memory, the rows a project's 芝士 keep
(``memory.files``), in a scope of its own: ``personal``, held by the person
and in no project. One memory is one row (a name, a line saying what it is
for, a type, and the thing itself); the platform renders the index from those
rows, one line each (``memory.index``). The index goes with the start of every
new conversation (``prompt.about``), and a memory's text is read when it is
needed.

Only the person's own 芝士, in their own panel, reads and writes it: a
project's 芝士 never does, since every read there names its project, and a
routine's run does not write it, since nobody is there and all it reads is
other people's words. The person reads, edits and deletes it on their settings
page, and can turn it off (``AssistantRules.memory``): kept, but neither used
nor added to.

A change the person can undo keeps the memory as it was before and after as a
snapshot (``Memory.snapshot``); the snapshot is the same text a memory file had
before memories became rows, so a change kept from back then undoes the same
way.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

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
from app.domain.memory.files_store import MemoryFileStore
from app.domain.memory.writers import MemoryWriter

SCOPE = MemoryFileScope.personal

#: The order the settings page lists memories in: the index's.
_TYPE_ORDER = {kind: n for n, kind in enumerate(MemoryType)}


@dataclass(frozen=True)
class Entry:
    """One memory as the settings page shows it."""

    memory: Memory
    updated_at: str


async def index(session: AsyncSession, handle: str) -> str | None:
    """The index as the start of a conversation says it, cut to its budget;
    None when nothing is remembered."""
    text = await MemoryFileStore(session).index(None, SCOPE, handle)
    return text.strip() or None


async def entries(session: AsyncSession, handle: str) -> list[Entry]:
    """Every memory, in the index's order (by type, then name)."""
    rows = await MemoryFileStore(session).list(None, SCOPE, handle)
    rows.sort(key=lambda row: (_TYPE_ORDER[row.memory_type], row.name))
    return [Entry(row.memory(), row.updated_at.isoformat()) for row in rows]


async def read(session: AsyncSession, handle: str, name: str) -> Memory | None:
    row = await MemoryFileStore(session).get(None, SCOPE, handle, name)
    return None if row is None else row.memory()


async def save(
    session: AsyncSession,
    handle: str,
    memory: Memory,
    *,
    by: str,
    writer: MemoryWriter = MemoryWriter.assistant,
) -> str | None:
    """Write one memory, new or over the one of that name. Returns its
    snapshot before (None when it is new), for undoing; the caller commits. A
    memory over its limits is refused (``MemoryFileLimit``), with what to
    shorten."""
    store = MemoryFileStore(session)
    row = await store.get(None, SCOPE, handle, memory.name, for_update=True)
    before = None if row is None else row.memory().snapshot()
    await store.put(
        project_id=None,
        scope=SCOPE,
        owner_handle=handle,
        memory=memory,
        expected_version=None if row is None else row.version,
        by=by,
        writer=writer,
        provenance={
            "source_kind": writer.value,
            "actor_handle": by,
            "recorded_at": utc_now().isoformat(),
        },
    )
    return before


async def forget(
    session: AsyncSession,
    handle: str,
    name: str,
    *,
    by: str,
    writer: MemoryWriter = MemoryWriter.assistant,
) -> str | None:
    """Forget one memory. Returns its snapshot before (None when there was no
    such memory), for undoing; the caller commits."""
    store = MemoryFileStore(session)
    row = await store.get(None, SCOPE, handle, name, for_update=True)
    if row is None:
        return None
    before = row.memory().snapshot()
    await store.delete(
        project_id=None,
        scope=SCOPE,
        owner_handle=handle,
        name=row.name,
        expected_version=None,
        by=by,
        writer=writer,
    )
    return before


async def put(
    session: AsyncSession, handle: str, name: str, snapshot: str | None, *, by: str
) -> str | None:
    """Make the memory called ``name`` read as ``snapshot``, or be gone when
    None: what undoing a change kept on a card does. Returns its snapshot
    before."""
    if snapshot is None:
        return await forget(session, handle, name, by=by)
    return await save(
        session, handle, parse_snapshot(snapshot, name=clean_name(name)), by=by
    )


async def clear(session: AsyncSession, handle: str) -> int:
    """Forget everything; how many memories there were. The caller commits."""
    store = MemoryFileStore(session)
    gone = await store.forget(
        project_id=None,
        scope=SCOPE,
        owner_handle=handle,
        names=[row.name for row in await store.list(None, SCOPE, handle)],
        by=handle,
        writer=MemoryWriter.assistant,
    )
    return len(gone)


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
