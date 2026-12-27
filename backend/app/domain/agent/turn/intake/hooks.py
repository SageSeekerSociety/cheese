"""Resolve a native event and land its durable effects before turn execution.

Dirty room/seat/message preparation stays here. The execution owner receives
only the landed frame, exact work context and named completion/scheduling effects.
Neither layer receives ChatService or a many-method private Host protocol.
"""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core import alerting
from app.core.sentences import say
from app.domain.agent import turn_resume
from app.domain.agent.credits_notice import spent_reason
from app.domain.agent.gateway_usage import OWN_ROUTE
from app.domain.agent.models import TurnResume
from app.domain.agent.platform_failures import (
    RUNNER_REPLACED_CODE,
    TURN_TIMEOUT_MESSAGE,
    is_member_quota_exhausted,
    is_provider_out_of_credit,
)
from app.domain.agent.prompt import _compaction_notice
from app.domain.agent.resumable_failures import EGRESS_OFFLINE, SUBSCRIPTION_COOLING
from app.domain.agent.room_events import post_system_event
from app.domain.agent.run_records import record_now
from app.domain.agent.service import (
    AgentCompacting,
    AgentEvent,
    AgentResult,
    AgentRetrying,
    AgentSessionInfo,
    AgentToolUse,
    AgentUserEntry,
    proves_output,
)
from app.domain.agent.session_turn_events import SessionTurnEvents
from app.domain.agent.turn.intake.assistant import AssistantMessages
from app.domain.agent.turn.intake.completion import TurnCompletion
from app.domain.agent.turn.intake.events import (
    announce_action,
)
from app.domain.agent.turn.intake.native_entries import _bind_user_entry
from app.domain.agent.turn.intake.notes import (
    _keep_note,
    _note_compaction,
    _note_given_up,
    _note_retry,
    _running_compactions,
)
from app.domain.agent.turn.state.live import HookWorkState, LiveWork
from app.domain.agent.turn.state.notices import (
    _TOOL_ACTION,
    CONTEXT_FULL,
    CONTEXT_FULL_CODE,
    PROVIDER_OUT_OF_CREDIT,
    _turn_failure_notice,
    model_error_notice,
    platform_side_cause,
)
from app.domain.agent.turn.steps.hooks import HookActivity, LandedEvent, execute_event
from app.domain.agent.turn.store.intervals import turn_credits_refused
from app.domain.agent.turn.store.session_inputs import abandon_opening
from app.domain.agent.turn_inputs import mark_session_for_turn
from app.domain.agent_instance.own.naming import connection_name
from app.domain.block.models import Block
from app.domain.delivery.agent import instance_for_seat
from app.domain.delivery.models import Delivery
from app.domain.delivery.receipts import inputs_answered_inside
from app.domain.notice_meta import (
    EVENT_TURN_TIMEOUT,
    SEVERITY_WARN,
    WHO_HUMAN,
    notice,
)
from app.domain.session_record.preview import _short_tool_name
from app.domain.usage.credits import (
    CREDITS_EXHAUSTED_META,
    credits_event,
    refused_for_credits,
)

logger = logging.getLogger(__name__)


async def _delivery_attempted(
    sessions: async_sessionmaker, turn_id: uuid.UUID
) -> tuple[uuid.UUID, bool] | None:
    """The instruction this turn was an attempt to deliver, if it was one, and
    whether a person asked for this attempt.

    Each attempt at a delivery runs as a turn of its own, whose id is the
    attempt's (`delivery.agent.dispatch_pending`)."""
    async with sessions() as session:
        row = (
            await session.execute(
                select(Delivery.id, Delivery.asked_attempt_id).where(
                    Delivery.attempt_id == turn_id, Delivery.sent_at.is_(None)
                )
            )
        ).first()
    return None if row is None else (row.id, row.asked_attempt_id == turn_id)


async def _turn_ended_noticed(
    sessions: async_sessionmaker,
    turn_id: uuid.UUID,
    meta: dict,
    *,
    conversation_id: uuid.UUID,
    asked: bool = False,
) -> bool:
    """Whether this ending already has its line of this kind: this turn's, or,
    for an attempt at a delivery the platform made on its own, the line an
    earlier attempt at the same delivery left. The platform tries an
    instruction that could not start again on its own backoff, each try a new
    turn; what failed, for the people reading, is still the one instruction.
    An attempt a person asked for (``asked``) gets its own line: they pressed
    「重试」 and are waiting to see how it went."""
    said_by = Block.turn_id == turn_id
    if (delivery := meta.get("delivery_id")) and not asked:
        said_by = or_(
            said_by,
            and_(
                Block.conversation_id == conversation_id,
                Block.meta["delivery_id"].as_string() == delivery,
            ),
        )
    # The same event type is not the same line: every failed turn carries
    # `turn_failed`, `context_full` among them, so an earlier plain failure of
    # the same delivery must not count as this one having been said — that would
    # skip the abandonment of an un-compactable conversation for good.
    said = Block.meta["event_type"].as_string() == meta.get("event_type")
    if meta.get("code"):
        said = and_(said, Block.meta["code"].as_string() == meta["code"])
    async with sessions() as session:
        return (
            await session.scalar(select(Block.id).where(said_by, said).limit(1))
            is not None
        )


#: Waits the platform gives up on that are its own to fix: the subscription's
#: way out, and its accounts' limits. The room hears a failed model call; the
#: operators hear which (`_tell_operators`).
_PLATFORM_SIDE_WAITS = frozenset({EGRESS_OFFLINE, SUBSCRIPTION_COOLING})


def _tell_operators(cause: str, project_id: uuid.UUID, turn_id: uuid.UUID, said: str):
    """A failed model call whose cause is the platform's own reaches its
    operators; the room only hears that calling the model went wrong
    (`model_error_notice`). `alerting` keeps one report per cause in its
    repeat window."""
    if cause == PROVIDER_OUT_OF_CREDIT:
        # The key the gateway's own balance alert was always sent under, so a
        # change of wording does not report an ongoing outage again.
        title, key = "AI 中继余额已用完", "ai-relay-out-of-credit"
    elif cause == CONTEXT_FULL:
        # Not a model call failing: the summary that conversation needed could
        # not be made, so that conversation cannot go on until the model it
        # needs is available again. Keyed by cause, so one room failing every
        # few minutes reports once per alerting window, not once per turn.
        title, key = "有一场对话已满、整理失败，暂时接不上话", "context-full"
    else:
        title, key = f"AI 调用失败：平台侧（{cause}）", f"model-error-{cause}"
    room_line = (
        "「这次没做完：对话已经超出模型的容量，整理也失败了」"
        if cause == CONTEXT_FULL
        else "「这次没做完：调用的模型出错了」"
    )
    alerting.send(
        title,
        [
            f"项目 {project_id}",
            f"轮次 {turn_id}",
            "上游原文：" + (said or "").strip()[:400],
            f"房间里看到的是{room_line}。",
        ],
        key=key,
        when=time.time(),
    )


async def _own_connection_name(
    sessions: async_sessionmaker, project_id: uuid.UUID, seat: str | None
) -> str | None:
    """What the project calls the model connection this seat runs on."""
    if seat is None:
        return None
    try:
        async with sessions() as session:
            instance = await instance_for_seat(session, project_id, seat)
            if instance is None:
                return None
            return await connection_name(session, instance.id)
    except Exception:  # the line still says its connection ran dry
        logger.exception("could not name the model connection of %s", seat)
        return None


class BeginTurn(Protocol):
    async def __call__(
        self,
        project_id: uuid.UUID,
        topic_id: uuid.UUID,
        turn_id: uuid.UUID,
        *,
        opened: bool = False,
        agent_handle: str | None = None,
        session_id: str | None = None,
    ) -> HookWorkState | None: ...


class SaveSession(Protocol):
    async def __call__(
        self,
        topic_id: uuid.UUID,
        session_id: str,
        *,
        agent_handle: str | None = None,
        harness: str | None = None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class HookEvents:
    sessions: async_sessionmaker
    live: LiveWork
    work_runner: SessionTurnEvents
    messages: AssistantMessages
    completion: TurnCompletion
    begin_turn: BeginTurn
    save_session: SaveSession
    resolve_room: Callable[[uuid.UUID], Awaitable[tuple[uuid.UUID, uuid.UUID | None]]]
    close_interval: Callable[[uuid.UUID, uuid.UUID], Awaitable[None]]
    activity: HookActivity
    thread_replied: Callable[[uuid.UUID], Awaitable[None]]
    policy: Callable[[uuid.UUID], Awaitable[dict | None]]

    async def credits_refused(self, turn_id: uuid.UUID) -> bool:
        try:
            return await turn_credits_refused(self.sessions, turn_id)
        except Exception:  # a failed read must not break the notice
            logger.exception("could not read credits-refused stamp for %s", turn_id)
            return False

    async def _resume_later(
        self,
        project_id: uuid.UUID,
        conversation_id: uuid.UUID,
        turn_id: uuid.UUID,
        result: AgentResult,
        *,
        seat: str | None,
        route: str | None,
    ) -> TurnResume | None:
        """What the platform decided for this failure: a resume owed, one it
        declined (``dropped_reason`` says why), or None when it never applied."""
        try:
            return await turn_resume.after_failure(
                self.sessions,
                project_id=project_id,
                conversation_id=conversation_id,
                seat=seat,
                failed_turn_id=turn_id,
                result=result,
                route=route,
            )
        except Exception:
            logger.exception(
                "could not schedule a resume after turn %s failed", turn_id
            )
            return None

    async def accept(
        self,
        project_id: uuid.UUID,
        topic_id: uuid.UUID,
        turn_id: uuid.UUID,
        event: AgentEvent,
        eid: str | None,
        result_text_seen: bool,
        platform_unsolicited: bool,
    ) -> None:
        sessions, live, work_runner = self.sessions, self.live, self.work_runner
        frame: dict | None = None
        error_line, error_code = "", None
        recovering = False
        state = live.hook_work.get((topic_id, turn_id))
        if state is None and platform_unsolicited and proves_output([event]):
            # Nobody fed this session anything and it is producing output anyway
            # — one of its workers finished and the completion notice woke it.
            # That is a whole turn, and it gets a turn's bookkeeping from here:
            # an interval a sweep can find, and the context its Stop needs to
            # close the books. Opened on OUTPUT rather than on the first hook of
            # any kind, because only output guarantees the Stop that closes it.
            state = await self.begin_turn(
                project_id,
                topic_id,
                turn_id,
                # The event's own seat first (stamped by the subscription that
                # read it): with several seats live in one room, the
                # room-keyed fallback below answers "who spoke LAST", not
                # "whose session this output came from".
                agent_handle=getattr(event, "agent_handle", None)
                or live.room_session_agents.get(topic_id),
                session_id=getattr(event, "session_id", None),
            )
        # `topic_id` names the session's conversation: a room's, or a task's own.
        # What it says lands in the room's table, beside its task, and goes out on
        # the conversation's channel — the one its view subscribes to.
        conversation_id = topic_id
        room_id, inner_id = await self.resolve_room(conversation_id)
        channel = str(conversation_id)
        if not isinstance(event, AgentRetrying):
            # Anything else the turn does ends a streak of retries: the request
            # went through. The next retry is news of its own.
            live.retry_notes.pop(turn_id, None)
        if isinstance(event, AgentResult):
            live.waiting_notes.pop(turn_id, None)
            # The turn ended with the compaction still open (it was stopped, or
            # the session died): the line must not go on saying it is compacting.
            # Asked of the room, not only of this process: the line may have been
            # landed by the backend this one replaced.
            await _note_compaction(
                sessions,
                live,
                turn_id,
                AgentCompacting(done=True, error=say("contextCompactSessionEnded")),
                channel=channel,
            )
        if isinstance(event, AgentSessionInfo):
            if event.agent_handle:
                live.room_session_agents[topic_id] = event.agent_handle
            await self.save_session(
                topic_id,
                event.session_id,
                agent_handle=event.agent_handle,
                harness=event.harness,
            )
            async with sessions() as session:
                await mark_session_for_turn(
                    session, turn_id=turn_id, session_id=event.session_id
                )
                await session.commit()
        elif isinstance(event, AgentUserEntry):
            seat = (
                event.agent_handle
                or (state.acting_agent if state is not None else None)
                or live.room_session_agents.get(topic_id)
            )
            await _bind_user_entry(
                sessions,
                live,
                work_runner,
                topic_id=topic_id,
                seat=seat,
                event=event,
            )
        elif isinstance(event, AgentToolUse):
            name = _short_tool_name(event.name)
            resource = _TOOL_ACTION.get(name)
            if state is not None and resource is not None:
                await announce_action(sessions, state, resource)
        elif isinstance(event, AgentCompacting):
            if event.done:
                await _note_compaction(sessions, live, turn_id, event, channel=channel)
            else:
                if turn_id not in live.compact_notes:
                    # The backend this one replaced may have landed the line while
                    # this compaction (or an earlier attempt nobody heard end) was
                    # under way. It is the same news: say it on that line.
                    running = await _running_compactions(sessions, turn_id)
                    if running:
                        live.compact_notes[turn_id] = running[-1]
                content, meta = _compaction_notice(event)
                await _keep_note(
                    sessions,
                    live.compact_notes,
                    room_id,
                    turn_id,
                    content,
                    meta,
                    author=state.acting_agent if state is not None else None,
                    inner_id=inner_id,
                    channel=channel,
                )
        elif isinstance(event, AgentRetrying):
            await _note_retry(
                sessions,
                live,
                room_id,
                turn_id,
                event,
                author=state.acting_agent if state is not None else None,
                inner_id=inner_id,
                channel=channel,
            )
        elif (
            isinstance(event, AgentResult)
            and event.taken_into is None
            and not event.late
        ):
            error_line, error_code = "", None
            if event.session_id:
                await self.save_session(
                    topic_id,
                    event.session_id,
                    agent_handle=event.agent_handle,
                    harness=event.harness,
                )
            if event.is_error:
                # Only a failure the service reported: the watchdog's timeout
                # and a spent balance are not waits (`turn_resume`).
                resumable = False
                # The platform's own cause of a failed model call, for its
                # operators (`_tell_operators`).
                cause: str | None = None
                seat = event.agent_handle or (
                    state.acting_agent if state is not None else None
                )
                if event.text.strip() == TURN_TIMEOUT_MESSAGE:
                    # The watchdog's own verdict, and the only failure whose
                    # session may still be alive — everything downstream of it
                    # is different, so it keeps its own card. Recognised by the
                    # message because that is what the watchdog emits; nothing
                    # overrides it today.
                    # The constant rather than `event.text`: the same words,
                    # and the constant is the one that carries its key.
                    line, meta = (
                        TURN_TIMEOUT_MESSAGE,
                        notice(
                            EVENT_TURN_TIMEOUT,
                            severity=SEVERITY_WARN,
                            who=WHO_HUMAN,
                            detail=say("turnTimeoutDetail"),
                            detail_label=say("labelDetails"),
                        ),
                    )
                elif (braked := refused_for_credits(event.text)) or (
                    await self.credits_refused(turn_id)
                ):
                    # Admission already told the room WHY this turn is ending
                    # (#715): it refused every `/v1/messages` call for spent
                    # credits, and Claude Code's own reading of that refusal
                    # — "Invalid API key" — is wrong advice for a spent
                    # balance. Repeat the platform's own line, with the reason
                    # the credits give now, rather than Claude Code's text.
                    # The gateway's budget brake stops a turn admission let
                    # through, with no stamp; its refusal in the turn's own
                    # failure is the same news, and a retry cannot succeed.

                    policy = await self.policy(topic_id)
                    reason = (policy or {}).get("credits_exhausted")
                    if reason is None and braked:
                        # The brake fires before the turn's spend is settled,
                        # so admission does not know yet; the ledger says
                        # what ran out and when it comes back.
                        reason = await spent_reason(sessions, project_id)
                    line = credits_event(reason)
                    meta = CREDITS_EXHAUSTED_META
                else:
                    own = state is not None and state.route == OWN_ROUTE
                    line, meta = _turn_failure_notice(
                        event.text,
                        event.failure_code,
                        log=event.log,
                        own=own,
                        service=(
                            await _own_connection_name(sessions, project_id, seat)
                            if own
                            and (
                                is_provider_out_of_credit(event.text)
                                or is_member_quota_exhausted(event.text)
                            )
                            else None
                        ),
                    )
                    resumable = True
                    cause = platform_side_cause(event.text, own=own)
                if resumable:
                    resume = await self._resume_later(
                        project_id,
                        topic_id,
                        turn_id,
                        event,
                        # Only the seat that failed: the room's last speaker
                        # is a guess, and with several seats a guess wakes the
                        # wrong agent. Not resuming is the safer miss.
                        seat=seat,
                        route=state.route if state is not None else None,
                    )
                    if resume is not None and resume.dropped_at is None:
                        # The platform tries again by itself: the room gets no
                        # line and no error frame, and the line above the
                        # composer says the teammate is waiting on it
                        # (`turn_resume.waiting`, the run records).
                        recovering = True
                    elif resume is not None and resume.reason != RUNNER_REPLACED_CODE:
                        # A failed model call the platform waited out as long
                        # as it would, or would not wait for at all (it comes
                        # back past the horizon, its quota names no reset).
                        line, meta = model_error_notice(event.text)
                        if resume.reason in _PLATFORM_SIDE_WAITS:
                            cause = cause or resume.reason
                if seat and meta.get("code") is not None:
                    # Whose turn it was: the top of the channel lists the teammates
                    # that stopped on a failure nobody has come back to, and which
                    # teammate it was is what the notice alone cannot say.
                    meta = {**meta, "agent_handle": seat}
                error_line, error_code = line, meta.get("code")
                if cause is not None and not recovering:
                    _tell_operators(cause, project_id, turn_id, event.text)
                # Every failed turn the platform does not try again says so in
                # its conversation, once: a report delivered again finds the
                # line it already left.
                attempted = (
                    None if recovering else await _delivery_attempted(sessions, turn_id)
                )
                if attempted is not None:
                    meta = {**meta, "delivery_id": str(attempted[0])}
                noticed = recovering or await _turn_ended_noticed(
                    sessions,
                    turn_id,
                    meta,
                    conversation_id=conversation_id,
                    asked=attempted is not None and attempted[1],
                )
                if (
                    not noticed
                    and not recovering
                    and meta.get("code") == CONTEXT_FULL_CODE
                    and seat
                ):
                    # The conversation is past its window and the summary that
                    # would shrink it could not be made. The next turn would
                    # send the same history and be refused the same way, so this
                    # one is over: a new session, told the whole project state,
                    # picks up from here.
                    #
                    # No harness in the condition: the failure report may name
                    # none (`AgentResult.harness` defaults to None) while the
                    # pointer it clears carries the project's own, and requiring
                    # one here leaves that pointer in place — the same refusal
                    # on every later turn, which is the state this ends.
                    # `abandon_opening` resolves it the way the writer does.
                    #
                    # Inside this branch on purpose — a report delivered again
                    # finds its line already there and must not clear a pointer
                    # a newer turn has since written. Best-effort for the same
                    # reason the pointer's own write is: this sits on a failure
                    # path, and a raise here would leave the turn open with no
                    # line at all.
                    given_up = None
                    try:
                        given_up = await abandon_opening(
                            sessions,
                            conversation_id=conversation_id,
                            seat=seat,
                            harness=event.harness,
                        )
                    except Exception:
                        logger.exception(
                            "could not abandon the un-compactable conversation of %s",
                            conversation_id,
                        )
                    if given_up is not None:
                        # The row it named, not the seat the event named: the
                        # record is filed under the agent whose conversation it
                        # was.
                        await _note_given_up(
                            sessions,
                            conversation_id,
                            turn_id,
                            given_up,
                            inner_id,
                            channel,
                        )
                if not noticed:
                    room_meta = dict(meta)
                    if "error" in room_meta:
                        # Startup diagnostics are platform records. The room
                        # gets its notice; full logs belong to the trace view.
                        await record_now(
                            sessions,
                            conversation_id=conversation_id,
                            content=line,
                            meta=meta,
                            turn_id=turn_id,
                            seat=seat,
                        )
                        room_meta.pop("error")
                        room_meta.pop("failed", None)
                    payload = await post_system_event(
                        sessions,
                        room_id,
                        line,
                        turn_id,
                        meta=room_meta,
                        inner_id=inner_id,
                    )
                    if payload is not None:
                        frame = {"type": "event_block", "block": payload}
                        if inner_id is not None:
                            await self.thread_replied(inner_id)
        await execute_event(
            sessions,
            live,
            work_runner,
            project_id=project_id,
            topic_id=topic_id,
            turn_id=turn_id,
            event=event,
            state=state,
            landed=LandedEvent(frame, error_line, error_code, recovering),
            close_interval=self.close_interval,
            finish_work=self.completion.close,
            forget_claims=self.completion.forget_claims,
            inside_inputs=inputs_answered_inside,
            replay_event=self.accept,
            activity=self.activity,
        )
