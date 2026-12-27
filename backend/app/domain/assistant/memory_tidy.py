"""Tidying what a person's own 芝士 remembers of them, now and then.

Like a project's dream (``memory.dream``), a tidy reads what was said: the
person's own words in their own 芝士's conversations since it last read, and
their memories as they stand. It is one model call; what comes back is what
to change — new memories taken from what they said, memories merged,
rewritten or deleted — or nothing. The platform checks the whole answer the
way it checks a dream's (``dream.check_answer``: every new memory quotes one
of the messages fed to it, at most ``MAX_DREAM_CREATES_PER_SCOPE`` new ones,
no removing more than ``BULK_DELETE_*``, no making again a name the person
deleted lately) and writes it in one transaction, or nothing of it.

**Only the person's own words are read**: their messages (``role ==
"user"``) in their own conversations, never 芝士's answers, the platform's
openings of a routine's run, or what a tool read (``parts``). What they paste
— a page, a channel message, someone else's words — is theirs to have pasted,
not their own fact, and the prompt says so. Reading starts where the last
tidy stopped (``TidyCursor``), in the order the messages were written; it
starts afresh from the moment memory was turned back on or cleared, so what
was said while it was off, or before it was cleared, is never taken in.

**What the person undid stays undone.** A message whose answer changed their
memory, a change they then undid on its card, is not read
(``undone_on_card``): the undo is the later word, and the message read again
would only redo what they took back. One undone while the model thinks keeps
the whole tidy out, as a memory moved meanwhile does.

**A tidy is written whole or not at all.** It reads the memories with their
row and version; when it writes, under a lock on the person's rules, it
checks memory is still on, that nobody turned it off and on or cleared it
meanwhile (the read position is the one it read), that no message it read
has had its answer's change undone since, and that every memory it changes
is still the row and version it read. Any of those moved: nothing is
written, and the next tidy starts from what is there.

**A tidy can be undone whole.** Every change it writes is kept under one
``event_id`` with ``writer=assistant_tidy`` (``memory_file_changes``); the
settings page lists the person's recent tidies and puts one back
(``undo``), if nothing has changed those memories since.

A person who turned memory off is not tidied. A tidy is charged to the
person, as a project's is to the project; one out of credits waits.
"""

from __future__ import annotations

import copy
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    DateTime,
    and_,
    exists,
    func,
    literal,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.core import model_roles
from app.core.errors import BadRequestError, ConflictError, NotFoundError
from app.core.obs import scrub_secrets
from app.core.sentences import say
from app.domain.assistant import gate
from app.domain.assistant import memory as assistant_memory
from app.domain.assistant.models import (
    AssistantChange,
    AssistantConversation,
    AssistantMessage,
    AssistantRules,
)
from app.domain.gateway_chat import GatewayCallError, GatewayChat
from app.domain.memory import dream, provenance
from app.domain.memory.dream_prompt import (
    PERSONAL_TIDY_SYSTEM,
    Conversation,
    Line,
    line_text,
    personal_tidy_prompt,
)
from app.domain.memory.files import Memory, MemoryFileError, parse_snapshot
from app.domain.memory.files_store import (
    MemoryFileConflict,
    MemoryFileLimit,
    MemoryFileMissing,
    MemoryFileStore,
)
from app.domain.memory.history import RETENTION
from app.domain.memory.models import MemoryFileChange, MemoryFileRecord
from app.domain.memory.writers import MemoryWriter
from app.domain.usage.credits import CREDIT_USD
from app.domain.usage.ledger import Ledger, payer_for_person
from app.domain.user.models import User

logger = logging.getLogger(__name__)

#: The usage rows a tidy is written under.
KIND = "assistant_memory_tidy"
#: Fewer memories than this, and nothing new said, are read at a glance:
#: nothing to tidy.
AT_LEAST = 8
#: Between two tidies of one person's memory: it changes in conversations,
#: not by the hour.
EVERY = timedelta(hours=24)
#: People tidied in one sweep: the sweep runs hourly, and the rest wait.
PER_SWEEP = 20
#: How long the call may take, and how much it may say.
TIDY_S = 120.0
TIDY_TOKENS = 6000
#: A message younger than this is not read yet: its row may still be in a
#: transaction that commits after a later one, and the read position, once
#: past it, would never come back for it.
SETTLE = timedelta(minutes=10)
#: Messages fetched at a time while filling one tidy's budget.
_ROWS = 400


@dataclass
class TidyCursor:
    """Where a tidy has read a person's words up to
    (``AssistantRules.memory_tidy_cursor``): the last message read, as
    ``(created_at, id)``; whether the last tidy stopped at its budget with
    more left (``pending_backlog``); how many answers in a row were not taken
    for the batch it is on (``unusable``); and the moment before which
    nothing is read (``cutoff_at``: when memory was turned back on, or
    cleared, or the tidy began reading conversations)."""

    after: tuple[datetime, uuid.UUID] | None = None
    pending_backlog: bool = False
    unusable: int = 0
    cutoff_at: datetime | None = None

    @classmethod
    def of(cls, raw: dict | None) -> TidyCursor:
        raw = raw or {}
        after = raw.get("cursor")
        cutoff = raw.get("cutoff_at")
        return cls(
            after=(datetime.fromisoformat(after[0]), uuid.UUID(after[1]))
            if isinstance(after, list) and len(after) == 2
            else None,
            pending_backlog=bool(raw.get("pending_backlog")),
            unusable=int(raw.get("unusable") or 0),
            cutoff_at=datetime.fromisoformat(cutoff) if cutoff else None,
        )

    def to_json(self) -> dict:
        return {
            "cursor": [self.after[0].isoformat(), str(self.after[1])]
            if self.after
            else None,
            "pending_backlog": self.pending_backlog,
            "unusable": self.unusable,
            "cutoff_at": self.cutoff_at.isoformat() if self.cutoff_at else None,
        }


@dataclass
class Batch:
    """The person's words one tidy reads: as the prompt shows them, as the
    answer may cite them, and where reading them leaves the cursor."""

    conversations: list[Conversation] = field(default_factory=list)
    fed: list[dream.FedMessage] = field(default_factory=list)
    read_to: tuple[datetime, uuid.UUID] | None = None
    backlog: bool = False


#: A message is the person's own words: what they typed, not 芝士's answer,
#: nor the platform's opening of a routine's run (``AssistantMessage.role``).
_OWN_WORDS = AssistantMessage.role == "user"
_IN_CONVERSATION = AssistantConversation.id == AssistantMessage.conversation_id


async def undone_on_card(session: AsyncSession, user_id: int) -> set[uuid.UUID]:
    """The person's messages whose answer changed their memory, a change they
    then undid on its card (``AssistantChange.undone``; redone, it counts no
    longer). An answer carries its cards in its ``parts``; the message it
    answers is the one just before it, when that is the person's own."""
    cards = (
        await session.scalars(
            select(AssistantChange.id).where(
                AssistantChange.user_id == user_id,
                AssistantChange.kind == assistant_memory.CARD,
                func.jsonb_array_length(AssistantChange.undone) > 0,
            )
        )
    ).all()
    if not cards:
        return set()
    answer = aliased(AssistantMessage)
    asked = aliased(AssistantMessage)
    rows = await session.execute(
        select(asked.id, asked.role)
        .select_from(answer)
        .join(AssistantConversation, AssistantConversation.id == answer.conversation_id)
        .join(
            asked,
            and_(
                asked.conversation_id == answer.conversation_id,
                asked.seq < answer.seq,
            ),
        )
        .where(
            AssistantConversation.user_id == user_id,
            answer.role == "assistant",
            or_(*(answer.parts["edits"].contains([{"id": card}]) for card in cards)),
        )
        .distinct(answer.id)
        .order_by(answer.id, asked.seq.desc())
    )
    return {message_id for message_id, role in rows.all() if role == "user"}


async def read_words(
    session: AsyncSession,
    user_id: int,
    handle: str,
    cursor: TidyCursor,
    *,
    now: datetime,
) -> Batch:
    """What the person said since ``cursor``, up to the dream's budget for one
    scope (``PROMPT_TRANSCRIPT_MAX``); ``backlog`` when more is left."""
    batch = Batch()
    undone = await undone_on_card(session, user_id)
    titles: dict[uuid.UUID, str] = {}
    lines: dict[uuid.UUID, list[Line]] = {}
    used = 0
    after = cursor.after
    while True:
        query = (
            select(AssistantMessage, AssistantConversation.title)
            .join(AssistantConversation, _IN_CONVERSATION)
            .where(
                AssistantConversation.user_id == user_id,
                _OWN_WORDS,
                AssistantMessage.created_at < now - SETTLE,
            )
            .order_by(AssistantMessage.created_at, AssistantMessage.id)
            .limit(_ROWS)
        )
        if cursor.cutoff_at is not None:
            query = query.where(AssistantMessage.created_at >= cursor.cutoff_at)
        if after is not None:
            query = query.where(
                tuple_(AssistantMessage.created_at, AssistantMessage.id)
                > tuple_(literal(after[0]), literal(after[1]))
            )
        rows = (await session.execute(query)).all()
        for message, title in rows:
            text = scrub_secrets(message.text or "").strip()[: dream.MSG_MAX_CHARS]
            key = (message.created_at, message.id)
            if text and message.id not in undone:
                line = Line(
                    str(message.id),
                    handle,
                    message.created_at,
                    text,
                    kind=dream.ASSISTANT_MESSAGE,
                )
                size = len(line_text(line)) + 1
                if batch.fed and used + size > dream.PROMPT_TRANSCRIPT_MAX:
                    batch.backlog = True
                    break
                used += size
                titles.setdefault(message.conversation_id, title or "")
                lines.setdefault(message.conversation_id, []).append(line)
                batch.fed.append(
                    dream.FedMessage(
                        message.id,
                        handle,
                        message.created_at,
                        text,
                        citable=True,
                        kind=dream.ASSISTANT_MESSAGE,
                    )
                )
            batch.read_to = key
        if batch.backlog or len(rows) < _ROWS:
            break
        after = batch.read_to
    for conversation_id, said in lines.items():
        title = titles[conversation_id].strip()
        batch.conversations.append(
            Conversation(f"对话「{title}」" if title else "一段对话", said)
        )
    return batch


async def due(session: AsyncSession, now: datetime) -> list[tuple[int, str]]:
    """The people whose memory is worth tidying now, as (user id, handle),
    memory on, and their last tidy long enough ago (or, with a backlog left,
    a little while ago): those who said something the tidy has not read yet
    (past where it read up to, which a tidy that failed or was refused left
    where it was), and those with enough memories changed since it."""
    rows = (
        select(
            MemoryFileRecord.owner_handle.label("handle"),
            func.count().label("n"),
            func.max(MemoryFileRecord.updated_at).label("changed"),
        )
        .where(
            MemoryFileRecord.project_id.is_(None),
            MemoryFileRecord.scope == assistant_memory.SCOPE,
        )
        .group_by(MemoryFileRecord.owner_handle)
        .subquery()
    )
    last = AssistantRules.memory_tidied_at
    cutoff = AssistantRules.memory_tidy_cursor["cutoff_at"].astext.cast(
        DateTime(timezone=True)
    )
    read_up_to = AssistantRules.memory_tidy_cursor["cursor"][0].astext.cast(
        DateTime(timezone=True)
    )
    said_since = exists(
        select(AssistantMessage.id)
        .join(AssistantConversation, _IN_CONVERSATION)
        .where(
            AssistantConversation.user_id == User.id,
            _OWN_WORDS,
            AssistantMessage.created_at < now - SETTLE,
            or_(read_up_to.is_(None), AssistantMessage.created_at > read_up_to),
            or_(cutoff.is_(None), AssistantMessage.created_at >= cutoff),
        )
    )
    found = await session.execute(
        select(User.id, User.username)
        .outerjoin(rows, rows.c.handle == User.username)
        .outerjoin(AssistantRules, AssistantRules.user_id == User.id)
        .where(
            func.coalesce(AssistantRules.memory, True).is_(True),
            _time_has_come(now),
            or_(
                _backlog(),
                said_since,
                and_(
                    rows.c.n >= AT_LEAST,
                    or_(last.is_(None), rows.c.changed > last),
                ),
            ),
        )
        .limit(PER_SWEEP)
    )
    return [(user_id, handle) for user_id, handle in found.all()]


def _backlog():
    return AssistantRules.memory_tidy_cursor["pending_backlog"].as_boolean().is_(True)


def _time_has_come(now: datetime):
    last = AssistantRules.memory_tidied_at
    return or_(
        last.is_(None),
        last < now - EVERY,
        and_(_backlog(), last < now - dream.BACKLOG_GAP),
    )


async def claim(session: AsyncSession, user_id: int, now: datetime) -> bool:
    """Take this person's tidy for now; False when another has it or it is
    not yet time. Moved forward whether the tidy then works or not, so a
    tidy that fails is not tried again every sweep."""
    await session.execute(
        insert(AssistantRules)
        .values(
            user_id=user_id,
            ask=list(gate.DEFAULT_ASK),
            allow_text="",
            ask_text="",
        )
        .on_conflict_do_nothing(index_elements=[AssistantRules.user_id])
    )
    taken = await session.execute(
        update(AssistantRules)
        .where(AssistantRules.user_id == user_id, _time_has_come(now))
        .values(memory_tidied_at=now)
    )
    return bool(taken.rowcount)  # type: ignore[attr-defined]


def _snapshot(entries: list[assistant_memory.Entry]) -> list[dream.SnapshotEntry]:
    newest_first = sorted(entries, key=lambda e: (e.updated_at, e.memory.name))[::-1]
    return dream.fit_snapshot(
        [
            dream.SnapshotEntry(
                id=e.id,
                name=e.memory.name,
                type=e.memory.type,
                version=e.version,
                description=e.memory.description,
                body=e.memory.body,
            )
            for e in newest_first
        ]
    )


def _stamp(handle: str, sources: list[dict]) -> dict:
    return provenance.stamp(
        source_kind=MemoryWriter.assistant_tidy.value,
        actor_handle=handle,
        conversation_id=None,
        turn_id=None,
        sources=sources,
    )


class _Moved(Exception):
    """What the tidy read is no longer what is there."""


async def _held_rules(
    session: AsyncSession, user_id: int, read: dict | None
) -> AssistantRules | str:
    """The person's rules, locked; or why the tidy may not write: memory was
    turned off (``disabled``), or the read position moved — turned off and on,
    or cleared — since it read (``conflict``)."""
    rules = await session.get(
        AssistantRules, user_id, with_for_update=True, populate_existing=True
    )
    if rules is None or not rules.memory:
        return "disabled"
    if (rules.memory_tidy_cursor or None) != (read or None):
        return "conflict"
    return rules


async def _still(
    store: MemoryFileStore, handle: str, entry: dream.SnapshotEntry
) -> None:
    row = await store.get(
        None, assistant_memory.SCOPE, handle, entry.name, for_update=True
    )
    if row is None or row.id != entry.id or row.version != entry.version:
        raise MemoryFileConflict(entry.name, entry.version, row)


def _merged_from(
    plan: dream.DreamPlan | None, snapshot: list[dream.SnapshotEntry]
) -> list[dream.SnapshotEntry]:
    """The memories the plan cites as a source (``kind: entry``) and neither
    rewrites nor deletes."""
    if plan is None:
        return []
    by_id = {str(entry.id): entry for entry in snapshot}
    touched = {str(c.entry.id) for c in plan.updates} | {
        str(e.id) for e in plan.deletes
    }
    cited = {
        source["id"]
        for change in [*plan.updates, *plan.creates]
        for source in change.sources
        if source.get("kind") == "entry"
    }
    return [by_id[i] for i in sorted(cited - touched) if i in by_id]


async def _write(
    session: AsyncSession,
    user_id: int,
    handle: str,
    read: dict | None,
    plan: dream.DreamPlan | None,
    moved_to: TidyCursor,
    snapshot: list[dream.SnapshotEntry],
    fed: list[dream.FedMessage],
) -> str:
    """Write the plan (None: nothing) and move the read position, in one
    transaction; or nothing of either. What happened, in a word."""
    held = await _held_rules(session, user_id, read)
    if isinstance(held, str):
        await session.rollback()
        return held
    # A card undone while the model thought: what it took from that message
    # is what the person took back. The next tidy reads the rest again.
    if {m.block_id for m in fed} & await undone_on_card(session, user_id):
        await session.rollback()
        logger.info("memory tidy dropped user=%s: a card was undone", user_id)
        return "conflict"
    store = MemoryFileStore(session)
    writer = MemoryWriter.assistant_tidy
    scope = assistant_memory.SCOPE
    try:
        # A memory merged into another, and kept, was read at a version too:
        # edited meanwhile, the merged text no longer says what it says.
        for entry in _merged_from(plan, snapshot):
            await _still(store, handle, entry)
        for change in [] if plan is None else plan.updates:
            await _still(store, handle, change.entry)
            await store.update(
                project_id=None,
                scope=scope,
                owner_handle=handle,
                name=change.entry.name,
                expected_version=change.entry.version,
                by=handle,
                writer=writer,
                description=change.description,
                body=change.body,
                provenance=_stamp(handle, change.sources),
            )
        for entry in [] if plan is None else plan.deletes:
            await _still(store, handle, entry)
            await store.delete(
                project_id=None,
                scope=scope,
                owner_handle=handle,
                name=entry.name,
                expected_version=entry.version,
                by=handle,
                writer=writer,
            )
        for create in [] if plan is None else plan.creates:
            await store.create(
                project_id=None,
                scope=scope,
                owner_handle=handle,
                memory=Memory(
                    name=create.name,
                    type=create.type,
                    description=create.description,
                    body=create.body,
                ),
                by=handle,
                writer=writer,
                provenance=_stamp(handle, create.sources),
            )
    except (MemoryFileConflict, MemoryFileMissing) as exc:
        # 芝士 or the person wrote meanwhile: nothing of this tidy is kept;
        # the next one starts from what is there.
        await session.rollback()
        logger.info("memory tidy dropped user=%s: %s", user_id, exc)
        return "conflict"
    except MemoryFileLimit as exc:
        await session.rollback()
        logger.info("memory tidy not written user=%s: %s", user_id, exc)
        return "unusable"
    held.memory_tidy_cursor = moved_to.to_json()
    await session.commit()
    if plan is None or plan.is_empty():
        return "nothing"
    return "tidied"


async def _keep_cursor(
    session: AsyncSession, user_id: int, read: dict | None, cursor: TidyCursor
) -> None:
    """Move only the read position (an answer not taken), if nothing moved it
    meanwhile."""
    held = await _held_rules(session, user_id, read)
    if isinstance(held, str):
        await session.rollback()
        return
    held.memory_tidy_cursor = cursor.to_json()
    await session.commit()


async def tidy(
    session: AsyncSession,
    user_id: int,
    handle: str,
    *,
    now: datetime,
    chat: GatewayChat | None = None,
) -> str:
    """Tidy one person's memory; what happened, in a word. Commits."""
    if not await claim(session, user_id, now):
        await session.commit()
        return "taken"
    await session.commit()
    payer = await payer_for_person(session, user_id)
    if await Ledger(session).admit(payer) is not None:
        await session.commit()
        return "no_credits"
    rules = await gate.rules_of(session, user_id)
    if not rules.memory:
        return "disabled"
    read = copy.deepcopy(rules.memory_tidy_cursor)
    cursor = TidyCursor.of(read)
    entries = await assistant_memory.entries(session, handle)
    batch = await read_words(session, user_id, handle, cursor, now=now)
    after = TidyCursor(
        after=batch.read_to or cursor.after,
        pending_backlog=batch.backlog,
        unusable=0,
        cutoff_at=cursor.cutoff_at,
    )
    if not batch.fed and len(entries) < AT_LEAST:
        result = await _write(session, user_id, handle, read, None, after, [], [])
        return "small" if result == "nothing" else result
    if chat is None:
        chat = await gate.gatekeeper(session)
        if chat is None:
            return "no_model"
    snapshot = _snapshot(entries)
    deleted = await dream.recently_deleted(
        session, None, assistant_memory.SCOPE, handle, now=now
    )
    await session.commit()
    try:
        said = await chat.complete(
            system=PERSONAL_TIDY_SYSTEM,
            prompt=personal_tidy_prompt(snapshot, batch.conversations, today=now),
            timeout=TIDY_S,
            max_tokens=TIDY_TOKENS,
            json_response=True,
            extra={"thinking": {"type": "disabled"}},
        )
    except GatewayCallError:
        return "failed"
    await Ledger(session).record(
        payer,
        credits=said.cost_usd / CREDIT_USD,
        model=model_roles.model("assistant_model"),
        input_tokens=said.usage.prompt_tokens,
        output_tokens=said.usage.completion_tokens,
        cache_read_tokens=said.usage.cache_read_tokens,
        cost_usd=said.cost_usd,
        route="gateway",
        kind=KIND,
        user_id=user_id,
    )
    await session.commit()
    try:
        plan = dream.check_answer(
            said.content,
            scope=assistant_memory.SCOPE,
            snapshot=snapshot,
            fed=batch.fed,
            recently_deleted=deleted,
        )
    except dream.DreamAnswerError as exc:
        logger.info("memory tidy answer not taken user=%s: %s", user_id, exc)
        await _unusable(session, user_id, read, cursor, after)
        return "refused"
    except dream.DreamRefused as exc:
        # The same words fed again would most likely get the same answer.
        logger.info("memory tidy refused user=%s: %s", user_id, exc)
        await _keep_cursor(session, user_id, read, after)
        return "refused"
    result = await _write(
        session, user_id, handle, read, plan, after, snapshot, batch.fed
    )
    if result == "unusable":
        await _unusable(session, user_id, read, cursor, after)
        return "refused"
    logger.info(
        "memory tidy user=%s %s created=%s updated=%s deleted=%s",
        user_id,
        result,
        len(plan.creates),
        len(plan.updates),
        len(plan.deletes),
    )
    return result


async def _unusable(
    session: AsyncSession,
    user_id: int,
    read: dict | None,
    cursor: TidyCursor,
    after: TidyCursor,
) -> None:
    """An answer not taken: the batch is tried again at the next tidy, and
    after ``SKIP_AFTER_UNUSABLE`` in a row it is passed over, so one batch the
    model cannot answer does not stop the tidy reading what came after."""
    streak = cursor.unusable + 1
    if streak >= dream.SKIP_AFTER_UNUSABLE:
        await _keep_cursor(session, user_id, read, after)
        return
    await _keep_cursor(
        session,
        user_id,
        read,
        TidyCursor(
            after=cursor.after,
            pending_backlog=cursor.pending_backlog,
            unusable=streak,
            cutoff_at=cursor.cutoff_at,
        ),
    )


async def sweep(sessions: async_sessionmaker[AsyncSession]) -> dict:
    """Tidy the memory of everyone due; how many ended each way."""
    now = datetime.now(UTC)
    async with sessions() as session:
        people = await due(session, now)
    counts: dict[str, int] = {}
    for user_id, handle in people:
        async with sessions() as session:
            result = await tidy(session, user_id, handle, now=now)
        counts[result] = counts.get(result, 0) + 1
    return counts


# --- the person's recent tidies, and undoing one ------------------------------

#: The ``event_id`` an undo of a tidy writes under: one per tidy, so a tidy
#: shows as undone, and its undo cannot be applied twice.
_UNDO = uuid.UUID("0f6c7f3e-8b1d-4a52-9d0e-6a4a1d2c9b71")


def undo_event_of(event_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(_UNDO, str(event_id))


@dataclass(frozen=True)
class TidyEvent:
    """One tidy of the person's memory, as the settings page lists it."""

    event_id: uuid.UUID
    at: datetime
    created: list[str]
    updated: list[str]
    deleted: list[str]
    undone: bool


def _mine(handle: str):
    return (
        MemoryFileChange.project_id.is_(None),
        MemoryFileChange.scope == assistant_memory.SCOPE,
        MemoryFileChange.owner_handle == handle,
    )


async def events(
    session: AsyncSession, handle: str, *, now: datetime
) -> list[TidyEvent]:
    """The person's tidies kept (``history.RETENTION``), newest first."""
    rows = (
        await session.scalars(
            select(MemoryFileChange)
            .where(
                *_mine(handle),
                MemoryFileChange.writer == MemoryWriter.assistant_tidy,
                MemoryFileChange.created_at > now - RETENTION,
            )
            .order_by(MemoryFileChange.created_at.desc(), MemoryFileChange.id)
        )
    ).all()
    grouped: dict[uuid.UUID, list[MemoryFileChange]] = {}
    for row in rows:
        grouped.setdefault(row.event_id, []).append(row)
    undone = set(
        (
            await session.scalars(
                select(MemoryFileChange.event_id).where(
                    *_mine(handle),
                    MemoryFileChange.event_id.in_([undo_event_of(e) for e in grouped]),
                )
            )
        ).all()
    )
    return [
        TidyEvent(
            event_id=event_id,
            at=changes[0].created_at,
            created=[c.name for c in changes if c.before is None],
            updated=[c.name for c in changes if c.before and c.after],
            deleted=[c.name for c in changes if c.after is None],
            undone=undo_event_of(event_id) in undone,
        )
        for event_id, changes in grouped.items()
    ]


async def undo(
    session: AsyncSession, user_id: int, handle: str, event_id: uuid.UUID
) -> int:
    """Put back everything one tidy of the person's changed, as it was before
    it; how many memories. The caller commits.

    Checked whole before anything is written: every memory the tidy wrote
    must still be the row and version it left (none edited since, none
    deleted and made again under its name), and every one it deleted must
    still be gone. Anything else is a conflict, and nothing is put back. A
    tidy that is not the person's is not found.

    Like every write to the person's memory it holds their rules until it
    commits, and reads the tidy after taking them: refused while memory is
    off, and a clear that came first has taken the tidy's history with it."""
    if not await gate.memory_on(session, user_id, lock=True):
        raise BadRequestError(say("assistantMemoryOffNoUndo"))
    changes = (
        await session.scalars(
            select(MemoryFileChange)
            .where(
                *_mine(handle),
                MemoryFileChange.writer == MemoryWriter.assistant_tidy,
                MemoryFileChange.event_id == event_id,
            )
            .order_by(MemoryFileChange.created_at, MemoryFileChange.id)
        )
    ).all()
    if not changes:
        raise NotFoundError(say("memoryTidyNotFound"))
    undone = await session.scalar(
        select(MemoryFileChange.id)
        .where(*_mine(handle), MemoryFileChange.event_id == undo_event_of(event_id))
        .limit(1)
    )
    if undone is not None:
        # Undone already: what it wrote back may have been changed since by
        # the person on purpose (a memory deleted again), and a second undo
        # would write it back over that.
        raise ConflictError(say("memoryTidyUndoneAlready"))
    store = MemoryFileStore(session)
    store.event_id = undo_event_of(event_id)
    scope = assistant_memory.SCOPE
    current = {}
    for change in changes:
        row = await store.get(None, scope, handle, change.name, for_update=True)
        if change.after is None:
            if row is not None:
                raise ConflictError(say("memoryTidyMovedSince", name=change.name))
        elif (
            row is None
            or row.id != change.entry_id
            or row.version != change.after_version
        ):
            raise ConflictError(say("memoryTidyMovedSince", name=change.name))
        current[change.id] = row
    for change in reversed(changes):
        row = current[change.id]
        if change.before is None:
            await store.delete(
                project_id=None,
                scope=scope,
                owner_handle=handle,
                name=change.name,
                expected_version=row.version,
                by=handle,
                writer=MemoryWriter.restore,
            )
            continue
        try:
            memory = parse_snapshot(change.before, name=change.name)
        except MemoryFileError as exc:
            raise MemoryFileLimit(change.name, str(exc)) from exc
        await store.put(
            project_id=None,
            scope=scope,
            owner_handle=handle,
            memory=memory,
            expected_version=None if row is None else row.version,
            by=handle,
            writer=MemoryWriter.restore,
            provenance={
                **assistant_memory.stamp(MemoryWriter.restore, handle),
                "restored_change": str(change.id),
            },
        )
    return len(changes)
