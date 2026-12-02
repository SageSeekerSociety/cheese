"""`converse`: start the session this turn's context asks for, and stream it.

`prepare` hands this half a `TurnContext` and nothing is read again: the system
prompt, the session opening and this backend's real ceiling are all built from
what was read once, in the transaction that ended before any of this runs.

The body, with its reasoning, moved here verbatim from `preparation`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from app.domain.agent import gateway_catalog
from app.domain.agent.harness import SessionRef
from app.domain.agent.mcp_notice import unconnected_mcp
from app.domain.agent.personal.prompt import now_line
from app.domain.agent.prompt import _sandbox_limits, _session_opening_lines
from app.domain.agent.room.system_prompt import session_env, session_system_prompt
from app.domain.agent.session_host.contract import ColdCompaction, PrivateText
from app.domain.agent.session_host.host import keeps_memory
from app.domain.agent.turn.intake.context import TurnBail
from app.domain.agent.turn.steps.prepared import PreparedSend
from app.domain.agent.turn.steps.send import send_prepared
from app.domain.agent_session.services import AgentSessionService
from app.domain.prompts import (
    PRIVATE_INDEX_TOLD,
    PROFILES,
    TALK_TOLD,
    NoticeType,
    blocked_report_reminder,
    platform_prompt,
    private_index_note,
    render_notice,
    render_opening,
    resume_notice,
    talk_notes,
    untitled_task,
)
from app.domain.prompts.profile import Kind, holds
from app.domain.room_task.title_width import TITLE_CHARS
from app.domain.user.services import language_of

if TYPE_CHECKING:
    from app.domain.agent.turn.intake import preparation as pkg

# The whole turn's intake logs under the facade's name, split or not: whoever
# sets a level or greps for it sees one chain, not one forwarded line.
logger = logging.getLogger("app.domain.agent.turn.intake.preparation")


async def converse(
    prep: pkg.TurnPreparation,
    *,
    topic_id: uuid.UUID,
    content: str,
    turn_id: uuid.UUID,
    author: str,
    user_block_id: uuid.UUID | None,
    is_resume: bool = False,
    continuation_id: uuid.UUID | None = None,
    platform_turn: bool = False,
    delivery_id: uuid.UUID | None = None,
    recipient_instance_id: uuid.UUID | None = None,
) -> AsyncIterator[dict]:
    preparation_started = time.monotonic()
    prepared = await prep.prepare(
        topic_id=topic_id,
        content=content,
        turn_id=turn_id,
        user_block_id=user_block_id,
        platform_turn=platform_turn,
        # 周期任务那一轮从这一笔投递上认出来（`turn_speakers.is_routine_run`）。
        delivery_id=delivery_id,
        recipient_instance_id=recipient_instance_id,
    )
    logger.info(
        "chat_preparation_timing topic=%s turn=%s phase=assembled "
        "elapsed_ms=%.3f unix_ms=%.3f",
        topic_id,
        turn_id,
        (time.monotonic() - preparation_started) * 1000,
        time.time() * 1000,
    )
    if isinstance(prepared, TurnBail):
        for frame in prepared.frames:
            yield frame
        return
    # Unpacked into the names the rest of this function already used, rather
    # than read through `prepared.` throughout: what follows is unchanged,
    # and a move that also rewrote seven hundred lines of references would
    # not be reviewable as the inert one it is.
    acting_agent = prepared.acting_agent
    doc_text = prepared.doc_text
    overview_doc_text = prepared.overview_doc_text
    memory = prepared.memory
    needs_place = prepared.needs_place
    prior_progress = prepared.prior_progress
    project_id = prepared.project_id
    prompt_text = prepared.prompt_text
    provider = prepared.provider
    role = prepared.role
    roster = prepared.roster
    topic_refs_for_prompt = prepared.topic_refs_for_prompt
    artifact_refs = prepared.artifacts
    teaching = prepared.teaching
    untitled = prepared.untitled

    # Tells AgentWorkRunner's outer wall-clock wrap (runtime.py) to reschedule
    # to this backend's real ceiling instead of the generic
    # `agent_turn_timeout_s` (turn 活跃度检测). It is the HARNESS's number:
    # how long a silence may last before it means something is wrong depends
    # on what is producing the output, not on the machine underneath it.
    runtime = provider
    yield {"type": "turn_ceiling", "seconds": runtime.hard_ceiling_s}
    system_prompt = session_system_prompt(
        prep.base_prompt,
        kind=prepared.kind,
        has_doc=doc_text is not None,
        role=role,
        harness=runtime.harness,
        name=prepared.agent.display_name,
        # 队友自己带的技能正文接在平台那份指引后面（`context.carried_skills`）。
        carried=prepared.skill_bodies,
    )
    sections = dict(
        thread=prepared.thread_context,
        channel=prepared.channel_context,
        tasks=prepared.thread_tasks,
        task=prepared.task_rules,
        doc=doc_text,
        memory=memory,
        # 已停用的队友不进这份名单：这一段教的是「要让某人去做事，在他名字前
        # 加 @」，而一个停用了的实例没有人在驱动它——@ 它等于把活扔进一个没人
        # 接的地方。@ 解析和通知那几路照旧走全量的 `roster`：老房间里已经在的
        # 它仍要 @ 得到，停用挡的是新的活，不是已经接手的。
        roster=[m for m in roster if m["active"]],
        topics=topic_refs_for_prompt,
        artifacts=artifact_refs,
        overview_doc=overview_doc_text,
        overview_doc_id=prepared.overview_doc_id,
        teaching=teaching,
        stages=prepared.stages,
        package=prepared.task_package,
        keeps_memory=keeps_memory(runtime.harness),
    )
    lines = partial(
        _session_opening_lines,
        unconnected_mcp=(
            await unconnected_mcp(
                prep.sessions,
                project_id,
                prepared.room_id,
                acting_agent,
                inner_id=prepared.inner_id,
            )
            if needs_place
            else ()
        ),
        # Only a session that keeps a checklist is shown the last one.
        progress=prior_progress
        if holds(PROFILES[prepared.kind].tools, "todo_write")
        else None,
        sandbox=_sandbox_limits(provider),
    )
    # The whole opening is handed only to a new conversation, and whether this
    # one is new is known only once its session starts: a resume can find
    # nothing to take up, as when the conversation stayed on the computer its
    # session left (`session_move`). So it always says how much of the chat
    # the conversation has not read.
    opening = render_opening(
        prepared.kind,
        **sections,
        environment=lines(earlier_messages=prepared.earlier_messages),
    )
    # The same state as a conversation that goes on holds it: it has read the
    # chat it was in. What it is told again after a compaction, and what is
    # compared with what it was last told.
    going_on = render_opening(prepared.kind, **sections, environment=lines())
    async with prep.sessions() as session:
        sessions = AgentSessionService(session)
        # A conversation started under rules this kind has replaced is given
        # up on as an un-compactable one is, once: what it was told goes with
        # it, so the new conversation is told the whole state even if its
        # token is recorded before this opening reaches it.
        if await sessions.retire_older(
            topic_id,
            prepared.agent.handle,
            harness=prepared.harness,
            generation=PROFILES[prepared.kind].generation,
        ):
            await session.commit()
        told = await sessions.told(
            topic_id, prepared.agent.handle, harness=prepared.harness
        )
        # 平台自己说给模型的那几句按提问的人的语言走（`user.language`）：一次
        # 掉线重启的会话先在中文房间里读到英文的两句，接着就把每一步的说明都写成了
        # 英文。查不到这个人时是 None，那就说存下来的中文。
        language = await language_of(session, author)
    if untitled:
        # 每一轮都提醒，直到起了名：哪一轮才弄清要做什么，事先不知道。
        prompt_text = f"{platform_prompt(untitled_task(TITLE_CHARS), NoticeType.turn)}\n\n{prompt_text}"
    talk, talk_told = _talk_notes(prepared.talk_for, told, runtime.harness)
    owned, owned_told = _private_index(
        prepared.private_for, prepared.private_index, told, runtime.harness
    )
    private, talk_told = (*talk, *owned), (*talk_told, *owned_told)
    # 这一轮按那位成员的钟点说现在几号（`clock_zone`）：会话机的钟在别的时区，
    # 记忆里写下的日期跟着这一句走（`pieces/memory/types_*.md`）。
    prompt_text = f"{platform_prompt(now_line(prepared.clock_zone), NoticeType.turn)}\n\n{prompt_text}"
    if is_resume:
        prompt_text = (
            f"{platform_prompt(resume_notice(), NoticeType.turn)}\n\n{prompt_text}"
        )
    # 人说的话叫起来的那一轮（和 `send.py` 里 `summoned` 同一个判据）：重发、平台
    # 自己叫的都不算，那时没有人回过它，问它「还卡不卡」问的不是这回事。
    summoned = user_block_id is not None and not is_resume and not platform_turn
    if prepared.blocked_report and summoned:
        # 「卡住了」通常是它在轮次末尾报的；有人回话开的那一轮正是它该重新报一次
        # 的时候。只问，不替它改：人回话不等于解除了卡住。
        prompt_text = f"{platform_prompt(blocked_report_reminder(language), NoticeType.reminder)}\n\n{prompt_text}"
    prompt_text = render_notice(prepared.kind, prompt_text, language)
    logger.info(
        "chat_preparation_timing topic=%s turn=%s phase=prompt_built "
        "elapsed_ms=%.3f unix_ms=%.3f",
        topic_id,
        turn_id,
        (time.monotonic() - preparation_started) * 1000,
        time.time() * 1000,
    )

    # Compute: a provider owns the per-topic sandbox + execution (spec §9.1).
    # In a private chat the turn's memory is the owner's own, so the sandbox
    # comes up in the personal scope (spec §8.4). The provider runs a plain
    # model turn when no Docker (tests).
    model_kwargs, route = await prep.model_options(
        project_id,
        provider,
        prepared.room_id,
        agent=prepared.agent,
        acting_agent=prepared.acting_agent,
        task_id=prepared.task_id,
        default_effort=PROFILES[prepared.kind].effort,
    )
    # What the kind of session differs by in its launch (`session_env`): the
    # same for the prewarm (`launch.py`), so a prewarmed session is kept.
    model_kwargs["env"] = {**model_kwargs.get("env", {}), **session_env(prepared.kind)}
    cold = _when_cold(prepared.kind, model_kwargs.get("model"))
    if cold is not None:
        # Compacted before it reads this, a conversation that goes on is told
        # the state again, as one that has read its chat.
        cold = replace(cold, retold=going_on.text)
    logger.info(
        "chat_preparation_timing topic=%s turn=%s phase=model_ready "
        "elapsed_ms=%.3f unix_ms=%.3f",
        topic_id,
        turn_id,
        (time.monotonic() - preparation_started) * 1000,
        time.time() * 1000,
    )

    async def activate(ref: SessionRef) -> None:
        await prep.compute.activate(ref, runtime)

    async for frame in send_prepared(
        prep.sessions,
        prep.live,
        prep.send_effects,
        PreparedSend(
            project_id=prepared.project_id,
            room_id=prepared.room_id,
            inner_id=prepared.inner_id,
            acting_agent=prepared.acting_agent,
            agent_handle=prepared.agent.handle,
            agent_pool=prepared.agent_pool,
            roster=prepared.roster,
            topic_refs=prepared.topic_refs,
            consumed_ids=prepared.pending_ids + prepared.notice_ids,
            read_ids=prepared.read_ids,
            read_through=prepared.read_through,
            turn_images=prepared.turn_images,
            replay_notice=prepared.replay_notice,
            resume_session_id=prepared.resume_session_id,
            retired_session_id=prepared.retired_session_id,
            harness=prepared.harness,
            needs_place=prepared.needs_place,
            answers_the_platform=PROFILES[prepared.kind].answers_the_platform,
            keeps_nothing=prepared.keeps_nothing,
            sender=runtime,
            activate=activate,
            cold=cold,
            private=private,
            talk_told=talk_told,
            private_for=prepared.private_for,
            speakers=prepared.speakers,
        ),
        topic_id=topic_id,
        turn_id=turn_id,
        author=author,
        content=content,
        user_block_id=user_block_id,
        is_resume=is_resume,
        platform_turn=platform_turn,
        continuation_id=continuation_id,
        delivery_id=delivery_id,
        model_kwargs=model_kwargs,
        route=route,
        prompt_text=prompt_text,
        system_prompt=system_prompt,
        opening=opening,
        going_on=going_on,
        told=told,
    ):
        yield frame


def _talk_notes(
    people: list[dict], told: dict | None, harness: str
) -> tuple[tuple[PrivateText, ...], tuple[tuple[str, str], ...]]:
    """The `communication` notes this turn hands the conversation, and what it
    holds of them once they are given (``talk/<handle>`` -> digest).

    A note is given the first time this conversation answers its person, and
    again only when it changed since: given, it stays in the conversation's
    history, and a compaction or a new conversation clears what it was told
    (`AgentSession.told`), so it is given once more after either. One the
    conversation holds goes along marked ``held``, said only if the session
    turns out to be a new conversation (`room.sessions.speaking.send`). Only a
    harness whose records the platform stamps for privacy carries them: the
    same one that keeps memory (`Harness.keeps_memory`)."""
    if not people or not keeps_memory(harness):
        return (), ()
    private: list[PrivateText] = []
    digests: list[tuple[str, str]] = []
    for person in people:
        key = f"{TALK_TOLD}{person['handle']}"
        digest = hashlib.sha256(
            json.dumps(person["notes"], sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        given = (told or {}).get(key)
        held = given == digest
        text = talk_notes(person, replaces=given is not None and not held)
        private.append(
            PrivateText(
                person["handle"], platform_prompt(text, NoticeType.state), held=held
            )
        )
        digests.append((key, digest))
    return tuple(private), tuple(digests)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _private_index(
    owner: str | None, index: str, told: dict | None, harness: str
) -> tuple[tuple[PrivateText, ...], tuple[tuple[str, str], ...]]:
    """In a private chat, its person's private memory index this turn hands
    the conversation (1A), and what it holds of it once given
    (``private_index/<handle>`` -> digest).

    Given like a `communication` note (`_talk_notes`): the first time, and
    again only when it changed since; one the conversation holds goes along
    marked ``held``. An index that has become empty after one was given is
    not left standing in the conversation's history: what is given then says
    the memory was cleared, so the entries of the old one are not acted on.
    An empty index the conversation was never given, or was already told is
    cleared, says nothing. Only a harness
    whose records the platform stamps for privacy carries it."""
    if owner is None or not keeps_memory(harness):
        return (), ()
    key = f"{PRIVATE_INDEX_TOLD}{owner}"
    given = (told or {}).get(key)
    digest = _digest(index.strip())
    if not index.strip() and given in (None, digest):
        return (), ()
    held = given == digest
    text = private_index_note(owner, index, replaces=given is not None and not held)
    return (
        (PrivateText(owner, platform_prompt(text, NoticeType.state), held=held),),
        ((key, digest),),
    )


def _when_cold(kind: Kind, model: str | None) -> ColdCompaction | None:
    """Whether this kind of session is compacted when its conversation has gone
    cold (`Profile.compacts_when_cold`), and after how long: its model's cache
    lifetime in the gateway model table. A model with none set never is."""
    if not PROFILES[kind].compacts_when_cold or not model:
        return None
    known = next((m for m in gateway_catalog.snapshot() if m.id == model), None)
    if known is None or known.cache_lifetime_s is None:
        return None
    return ColdCompaction(idle_s=float(known.cache_lifetime_s))
