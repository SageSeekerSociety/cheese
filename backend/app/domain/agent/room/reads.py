"""What a room does with what its sessions say and do.

A room's sessions (`room/sessions/`) hand the room one stream of items
(``RoomReader``) once their own books have taken each: what the session
said and did, when it started and stopped working, which inputs it took in,
how its work ended, whether the machine under it is reachable, and what it is
in the middle of writing. Each is routed here to the room's books for it, in
the order it was read: the event log and the room's timeline
(``turn.intake.hooks``), the realtime 「谁在干活」 frames, the input ledger
(``turn_inputs``), what a compacted session has to be told again
(``agent_sessions.told``), the waiting-for-the-machine notes, and the live
frames.

What reaches people from here — the live frames, and every line, notice and
frame the room's books make of an event — is shown with credentials taken out
(``shown``), by the rule a session's stored record is read with
(`session_record.service.scrubbed`): a teammate reading ``.env`` shows the
room ``***`` while it works, as its record does afterwards. The record itself
is kept as written (`session_record`), and nothing here reaches the session.
"""

import asyncio
import dataclasses
import uuid
from collections.abc import Awaitable, Callable
from typing import Protocol

from app.domain.agent.harness import SessionRef
from app.domain.agent.live_frames import publish_live
from app.domain.agent.reads import (
    Abandoned,
    Compacted,
    Ended,
    Followed,
    Reachable,
    Read,
    Received,
    Replaced,
    Report,
    ResultLanded,
    Working,
    Writing,
)
from app.domain.agent.service import (
    AgentCompacting,
    AgentEvent,
    AgentMessage,
    AgentResult,
    AgentRetrying,
    AgentStepFailed,
    AgentToolResult,
    AgentToolUse,
)
from app.domain.delivery.input_identity import InputReceipt
from app.domain.session_record.service import scrubbed

#: What of each event people are shown: its words, a call's arguments, what a
#: failed step or a subagent said, why the work, a retry or a compaction
#: failed. The rest of an event is how the room keeps its books (ids, the
#: conversation it names) and passes as it came; so does a native user entry,
#: a person's own input, whose text carries the marker it is bound by
#: (`agent.nonce`).
_SHOWN: dict[type, tuple[str, ...]] = {
    AgentMessage: ("text",),
    AgentToolUse: ("input",),
    AgentStepFailed: ("text",),
    AgentToolResult: ("text", "description"),
    AgentResult: ("text", "errors", "log"),
    AgentRetrying: ("error",),
    AgentCompacting: ("error",),
}


def shown(event: AgentEvent) -> AgentEvent:
    """``event`` as the room shows it: a copy whose shown fields (``_SHOWN``)
    are `scrubbed`. Only what is shown is scrubbed, never the record it came
    from: a tool's return stays in the raw record, so a large one costs the
    room nothing here (the scrub runs at about 50 ms a megabyte)."""
    names = _SHOWN.get(type(event))
    if not names:
        return event
    return dataclasses.replace(
        event, **{name: scrubbed(getattr(event, name)) for name in names}
    )


# Where the room hears its sessions: one item at a time, each for the session
# that produced it, in the order its sessions were read. What the session said
# and did, when it started and stopped working, which inputs it took in, what
# its runner reported (``Report``), work abandoned with nobody left to report
# on it, whether the machine under it is reachable, and what it is in
# the middle of writing all arrive here (``reads.Read``); the
# room decides what each one means for it.
#
# A ``Report`` is applied once (``agent.runner_reports``): the reader answers
# False for one it had applied and followed through before, and what follows
# from it is not done a second time; ``Followed`` says it was followed through.
# Every other item answers nothing.
RoomReader = Callable[[SessionRef, Read], Awaitable[object]]


class NativeEvents(Protocol):
    """The event receiver supplied by composition, not a turn implementation import."""

    async def accept(
        self,
        project_id: uuid.UUID,
        topic_id: uuid.UUID,
        turn_id: uuid.UUID,
        event: AgentEvent,
        eid: str | None,
        result_text_seen: bool,
        platform_unsolicited: bool,
    ) -> None: ...


class RoomBooks(Protocol):
    """What a room keeps of its sessions (``chat.ChatService``)."""

    async def confirm_prompt_receipt(self, receipt: InputReceipt) -> None: ...

    async def apply_report(self, report: Report) -> object: ...

    async def report_followed(self, report: Report) -> None: ...

    async def result_landed(self, report: Report) -> None: ...

    async def inputs_replaced(
        self,
        conversation_id: uuid.UUID,
        agent_handle: str,
        harness: str,
        native: str,
        *,
        read: tuple[tuple[str, tuple[str, ...]], ...] = (),
    ) -> None: ...

    async def process_gone(self, session: SessionRef, epoch: int) -> None: ...

    async def confirm_work_abandoned(self, work_id: uuid.UUID) -> None: ...

    async def context_compacted(self, session: SessionRef) -> None: ...

    def writing_shown(self, topic_id: uuid.UUID, work_id: uuid.UUID) -> None: ...

    async def _set_hook_activity(
        self,
        project_id: uuid.UUID,
        topic_id: uuid.UUID,
        work_id: uuid.UUID,
        active: bool,
        *,
        agent_handle: str | None = None,
    ) -> None: ...

    async def _note_reachability(
        self,
        project_id: uuid.UUID,
        topic_id: uuid.UUID,
        work_id: uuid.UUID,
        reachable: bool,
        reason: str,
    ) -> None: ...

    @property
    def hook_events(self) -> NativeEvents: ...


def reader(chat: RoomBooks) -> RoomReader:
    """The room's ear, for ``chat``'s rooms."""

    async def hear(session: SessionRef, read: Read) -> object:
        event = read.event
        work = uuid.UUID(read.work_id) if read.work_id else None
        if isinstance(event, Received):
            await chat.confirm_prompt_receipt(event.receipt)
        elif isinstance(event, Report):
            return await chat.apply_report(event)
        elif isinstance(event, Followed):
            await chat.report_followed(event.report)
        elif isinstance(event, ResultLanded):
            await chat.result_landed(event.report)
        elif isinstance(event, Replaced):
            await chat.inputs_replaced(
                session.conversation_id,
                session.agent_handle,
                session.harness,
                event.conversation,
                read=event.read,
            )
        elif isinstance(event, Compacted):
            await chat.context_compacted(session)
        elif isinstance(event, Ended):
            if event.epoch is not None:
                await chat.process_gone(session, event.epoch)
        elif isinstance(event, Writing):
            await publish_live(
                session.conversation_id,
                work,
                event.author or session.agent_handle,
                # In a thread, so the loop keeps its turns: a block is resent
                # whole on every change, and a long file being written makes
                # it as large as the file.
                await asyncio.to_thread(scrubbed, list(event.blocks)),
            )
            if work is not None and event.blocks:
                chat.writing_shown(session.conversation_id, work)
        else:
            assert work is not None, "a room's session says nothing outside work"
            if isinstance(event, Working):
                await chat._set_hook_activity(
                    session.project_id,
                    session.conversation_id,
                    work,
                    event.active,
                    agent_handle=session.agent_handle,
                )
            elif isinstance(event, Reachable):
                await chat._note_reachability(
                    session.project_id,
                    session.conversation_id,
                    work,
                    event.yes,
                    event.reason,
                )
            elif isinstance(event, Abandoned):
                await chat.confirm_work_abandoned(work)
            elif isinstance(event, AgentEvent):
                await chat.hook_events.accept(
                    session.project_id,
                    session.conversation_id,
                    work,
                    shown(event),
                    read.eid,
                    read.text_seen,
                    read.unsolicited,
                )

    return hear
