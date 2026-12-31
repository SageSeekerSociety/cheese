"""Central agent sessions with independently selected room execution."""

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.config import settings
from app.core.db import async_session_factory
from app.core.device_failures import DeviceCallError
from app.core.sandbox_auth import (
    bind_resource_token,
    scoped_token_claims,
    token_agent_handle,
)
from app.core.sentences import say
from app.domain.agent import execution, private_chat, session_restore
from app.domain.agent.admission import SESSION_MEMORY_ENV, session_memory_max
from app.domain.agent.device_provider import (
    DeviceChannel,
)
from app.domain.agent.executor_transport import DEFERRED_WORKSPACE
from app.domain.agent.harness import CLAUDE_CODE, SessionRef
from app.domain.agent.harness.channel import Placement, ScreenSetupError
from app.domain.agent.harness.claude_code import Restore
from app.domain.agent.session_move import (
    HostMove,
    end_moved,
    host_move,
    restored,
)
from app.domain.agent_instance.services import agent_stdio_servers, type_of_seat
from app.domain.agent_session import attachment as attachments
from app.domain.agent_session.models import (
    CONVERSATION_ON,
    CONVERSATION_ON_SESSION_HOST,
    LAUNCH_ISSUED_AT,
    ON_SESSION_HOST,
    STARTED_CONVERSATION,
)
from app.domain.agent_session.services import AgentSessionService
from app.domain.remote_mcp import local as mcp_local
from app.domain.remote_mcp import service as remote_mcp
from app.domain.session_record.service import bucket as record_bucket
from app.domain.topic.services import TopicService
from app.domain.user.services import user_by_handle

logger = logging.getLogger(__name__)

# How long a turn asks a session's leased machine whether it answers before
# starting the session on it: a turn waits this long at most, and only when a
# relaunch onto the machine is due or no session is running.
MACHINE_PROBE_TIMEOUT_S = 15


@dataclass(slots=True)
class Restoring:
    """A start that resumes its conversation as the platform rebuilt it
    (`session_restore`)."""

    #: The conversation, and where its runner fetches the rebuild.
    token: str
    restore: Restore
    #: The session came up on another conversation: its runner could not lay
    #: the rebuild down and began a new one. Said by the start once the
    #: session is up (`room.sessions.starting`).
    missed: bool = False


@dataclass(frozen=True, slots=True)
class PreparedSession:
    device_id: str
    agent_user_id: int
    agent_handle: str
    project_id: uuid.UUID
    topic_id: uuid.UUID
    token: str
    env: dict[str, str]
    #: The conversation this start must not take up: it stayed on the
    #: computer the session left (`session_move`).
    retired: str | None = None
    #: The conversation this start resumes as the platform rebuilt it, when
    #: it starts away from where it last ran (`session_move`).
    restoring: Restoring | None = None


@dataclass(frozen=True, slots=True)
class Placed:
    """A session this channel placed, as its row records where it runs."""

    #: The conversation's key in its room.
    session: SessionRef
    #: The session host it runs on, and its state directory there.
    machine: str
    state: str
    #: What the room's machine is kept under, and the agent acting there.
    resource_id: str
    agent_handle: str
    #: The conversation the row resumes: what a terminal answer has to name
    #: before it may close anything (FB-56).
    resume_token: str | None
    #: Its runner was found gone after an earlier restart: nothing on the
    #: machine to ask until the next message starts it again.
    let_go: bool = False


class CentralChannel(DeviceChannel):
    def __init__(self, executor):
        super().__init__(
            hub=executor._hub,
            session_factory=executor._session_factory,
            reconnect_grace_s=executor._reconnect_grace_s,
        )
        self.executor = executor
        self.name = executor.name
        self.deferred_work = True

    def available(self):
        return bool(
            settings.agent_session_device_id
            and self._hub.is_online(settings.agent_session_device_id)
        )

    async def precheck(self, session: SessionRef, *, needs_place: bool) -> Placement:
        own = await self._session_host_agent(session)
        return own._replace(deferred=needs_place)

    async def _starts_on_machine(self, lease, center, topic_id, resource) -> bool:
        """Whether this turn's launch puts the session on its leased machine.

        A session is only ever started on the machine it can take right now:
        one started on a machine it cannot reach would see the project without
        the instructions, hooks and MCP servers it reads when it starts. So a
        placeholder session stays one — its conversation and its mapped
        commands still work — until a turn finds the machine answering, and a
        relaunch put off that way waits as one put off by a running task does.
        A session already on the machine stays there however the machine
        answers: a machine that is out of reach is not a reason to move it.
        """
        existing = self._existing_screen(center, topic_id, resource)
        if (
            existing is not None
            and (existing.execution_target or {}).get("workspace") == lease["workspace"]
        ):
            return True
        if not self._hub.is_online(lease["device_id"]):
            return False
        try:
            await execution.call(
                lease, "ping", {}, hub=self._hub, timeout=MACHINE_PROBE_TIMEOUT_S
            )
        except DeviceCallError:
            # The machine answered, and its executor is not up: one that sat
            # idle stops itself (`runtime_core.EXECUTOR_IDLE_EXIT_S`). The
            # session's own take of its hands at launch starts it again, and a
            # take that cannot be had now starts the session at the placeholder
            # (`client._take_leased_machine`).
            return True
        except Exception:  # any failure means not now, and is logged
            logger.info(
                "central_session_stays_deferred topic=%s device=%s",
                topic_id,
                lease["device_id"],
                exc_info=True,
            )
            return False
        return True

    def _center(self, place, precheck: Placement) -> str | None:
        """The machine this session's process runs on: where this channel
        already runs it, else the deployment's session host. A place another
        channel recorded is not this one's: a member's own login ran it on
        their computer, and the project's model does not run there."""
        return (
            place.machine
            if place and place.channel == self.name
            else settings.agent_session_device_id
        )

    async def _restore(self, session: SessionRef, move: HostMove) -> bytes | str:
        """The conversation ``move`` names, rebuilt from the platform's
        record, or why not (`session_restore`). Put in the bucket only as the
        session starts (`_stage`)."""
        if session.harness != CLAUDE_CODE:
            # Only Claude Code's transcript is rebuilt from the record.
            return session_restore.FAILED
        storage = record_bucket()
        try:
            async with (self._session_factory or async_session_factory)() as db:
                if not await session_restore.may_land(
                    db,
                    session,
                    move.origin[0],
                    move.target[0],
                    from_session_host=move.from_session_host,
                ):
                    return session_restore.NOT_ALLOWED
                # The record is the seat's, by its name in the conversation.
                body = await session_restore.rebuild(
                    db,
                    storage,
                    session.conversation_id,
                    session.agent_handle,
                    move.token,
                )
            if body is None:
                return session_restore.NO_RECORDS
            if storage is None:
                return session_restore.FAILED
            return body
        except session_restore.TooLarge:
            return session_restore.TOO_LARGE
        except Exception:  # every failure is the same new conversation, and logged
            logger.exception(
                "session_restore_failed topic=%s seat=%s",
                session.conversation_id,
                session.agent_handle,
            )
            return session_restore.FAILED

    async def _stage(self, key: str, body: bytes) -> session_restore.Staged | None:
        """``body`` in the bucket under ``key``, where the session's runner
        fetches it; None when it could not be put there."""
        storage = record_bucket()
        if storage is None:
            return None
        try:
            return await session_restore.stage(storage, key, body)
        except Exception:  # the same new conversation as any failed restore, and logged
            logger.exception("session_restore_not_staged key=%s", key)
            return None

    async def _forget(self, key: str) -> None:
        """The start is over: its runner has laid the rebuild down, or will
        not. The record keeps the conversation."""
        storage = record_bucket()
        if storage is None:
            return
        try:
            await session_restore.forget(storage, key)
        except Exception:  # a kept object holds the turn up for nothing
            logger.exception("session_restore_not_forgotten key=%s", key)

    async def record_started(
        self,
        session: SessionRef,
        conversation: str,
        *,
        offered: str | None,
        retired: str | None,
    ) -> None:
        """Record the conversation the platform started this session on where
        it is placed (``STARTED_CONVERSATION``): only that runner's reports
        are the room's from now on (`chat_places`). Unless the room was given
        another conversation on purpose while it started, as by copying one
        into it: that one stays the room's, and its runner is the one started
        next (`ClaudeCodeDriver._offered_another`)."""
        async with (self._session_factory or async_session_factory)() as db:
            row = await AgentSessionService(db).ensure(
                session.conversation_id, session.agent_handle, harness=session.harness
            )
            row = await AgentSessionService(db).by_id(row.id, lock=True)
            if row is None or not row.runtime_location:
                return
            given = row.runtime_location.get(STARTED_CONVERSATION)
            if (
                row.resume_token is not None
                and given == row.resume_token
                and row.resume_token not in (offered, retired, conversation)
            ):
                return
            row.runtime_location = {
                **row.runtime_location,
                STARTED_CONVERSATION: conversation,
            }
            await db.commit()

    async def _deferred_target(
        self, target: dict, *, session: SessionRef, center: str, apart: bool
    ) -> dict:
        """The execution target a session starts with, as this channel hands
        it on. ``center``: the machine its process runs on. ``apart``: it
        starts on a machine other than that one."""
        return target

    async def _scratch(
        self,
        project_id: uuid.UUID,
        resource: uuid.UUID,
        *,
        session: SessionRef,
        session_id: uuid.UUID,
        center: str,
    ) -> tuple[dict, dict]:
        """A session that takes no machine works in its own scratch (结论 19):
        (the target it starts with, the scratch's record kept where it runs).
        Here the two are one: the bounded container on the machine its process
        runs on, which its own launch starts (`private.ensure`)."""
        target = private_chat.scratch_target(project_id, resource, device_id=center)
        return target, target

    async def _ready_scratch(
        self,
        scratch: dict,
        *,
        session: SessionRef,
        project_id: uuid.UUID,
        agent_handle: str,
        token: str,
    ) -> None:
        """Have ``scratch`` ready before the session starts; a scratch its own
        launch starts needs nothing here."""

    async def placed(self, harness: str, device_id: str | None = None) -> list[Placed]:
        """This channel's placed sessions of ``harness`` — on ``device_id``,
        when it is named: what a restarted backend reads again."""
        factory = self._session_factory or async_session_factory
        async with factory() as db:
            sessions = await AgentSessionService(db).placed_sessions(
                harness=harness, device_id=device_id
            )
        return [
            Placed(
                SessionRef(
                    project_id, room_id, handle, harness=row_harness, inner_id=inner_id
                ),
                place.machine,
                place.runtime["state"],
                place.resource_id,
                # A row written before it recorded who acts there acts as its
                # own seat.
                place.runtime.get("agent_handle") or handle,
                resume_token,
                let_go,
            )
            for (
                project_id,
                room_id,
                inner_id,
                handle,
                row_harness,
                resume_token,
                place,
                let_go,
            ) in sessions
            if row_harness == harness
            and place.channel == self.name
            and "state" in (place.runtime or {})
            and (device_id is None or place.machine == device_id)
        ]

    async def let_go(
        self, sessions: list[SessionRef], *, placed_before: datetime
    ) -> None:
        """Record that these sessions' runners are gone, so the next restart
        does not ask their machine again (``RoomSessions.recover``)."""
        factory = self._session_factory or async_session_factory
        async with factory() as db:
            service = AgentSessionService(db)
            for session in sessions:
                await service.let_go(
                    conversation_id=session.conversation_id,
                    agent_handle=session.agent_handle,
                    harness=session.harness,
                    placed_before=placed_before,
                )
            await db.commit()

    async def drain_started(self, session: SessionRef, launch: str) -> datetime:
        """When the drain of this session's runner ``launch`` began, starting
        it now if none of that runner is under way: kept with the seat, so
        every backend that reads the seat counts the drain's cap from the same
        moment."""
        factory = self._session_factory or async_session_factory
        async with factory() as db:
            started = await AgentSessionService(db).drain(
                conversation_id=session.conversation_id,
                agent_handle=session.agent_handle,
                harness=session.harness,
                launch=launch,
            )
            await db.commit()
        return started

    async def drain_ended(self, session: SessionRef) -> None:
        """This session's runner was replaced: no drain is under way."""
        factory = self._session_factory or async_session_factory
        async with factory() as db:
            await AgentSessionService(db).drained(
                conversation_id=session.conversation_id,
                agent_handle=session.agent_handle,
                harness=session.harness,
            )
            await db.commit()

    @asynccontextmanager
    async def prepare_session(
        self,
        *,
        session: SessionRef,
        token,
        env,
        precheck=None,
        runtime_factory=None,
        scratch: bool = False,
    ) -> AsyncIterator[PreparedSession]:
        assert isinstance(precheck, Placement)
        project_id, topic_id = session.project_id, session.topic_id
        started_at = time.monotonic()

        def mark(phase):
            logger.info(
                "central_setup_timing topic=%s phase=%s elapsed_ms=%.3f",
                topic_id,
                phase,
                (time.monotonic() - started_at) * 1000,
            )

        executor_id = precheck.machine
        agent_user_id, agent_handle = precheck.agent_user_id, precheck.agent_handle
        factory = self._session_factory or async_session_factory
        # Commit placement before opening the session process. Remote startup
        # must not hold a pool connection or block other room writers.
        async with factory() as db:
            room = await TopicService(db).lock_for_execution(topic_id)
            # The machine resolver supplies the room's agent; the signed launch
            # credential names the teammate actually taking this turn. A token
            # that names nobody (a platform capability) leaves the precheck
            # identity intact.
            actor = token_agent_handle(token)
            if actor and actor != agent_handle:
                user = await user_by_handle(db, actor)
                if user is None:
                    raise ScreenSetupError(say("screenAgentIdentityMissing"))
                agent_user_id, agent_handle = user.id, user.username
            mark("room_lock")
            resource = room.resource_id or room.id
            # Where THIS conversation was, resolved from its own row. A stale
            # one — an older generation of the room, or hands that have since
            # been handed to another executor — is no place at all: this turn
            # rents again rather than being refused for not matching what some
            # other session in the same room happens to be holding.
            session_row = await AgentSessionService(db).ensure(
                session.conversation_id, session.agent_handle, harness=session.harness
            )
            session_id = session_row.id
            place = await attachments.place_of(db, session_row)
            await db.commit()
        if place is not None and (
            place.resource_id != str(resource)
            # 这一轮该落在哪台：租到手的是那双手，没租手的是这条会话自己的机器
            # ——``precheck`` 已经解析过，两种情况给的都是这一位。
            or (
                not precheck.deferred
                and (place.lease or {}).get("device_id") != executor_id
            )
        ):
            place = None
        center = self._center(place, precheck)
        if not center:
            raise ScreenSetupError(say("screenCentralMachineOffline"))
        prior = host_move(session_row, center=center, resource=str(resource))
        # Rebuilt before the new place is recorded, and outside the room's
        # lock: reading a long record takes a while.
        rebuilt = await self._restore(session, prior) if prior is not None else None
        body = rebuilt if isinstance(rebuilt, bytes) else None
        await self._wait_for_session_host(center, session)
        values = {**(env or {}), "CHEESE_RESOURCE_ID": str(resource)}
        # Every room's session shares this machine's kernel: each runs under a
        # cap, so one cannot take the others down with it (#1544).
        if memory_max := session_memory_max(center):
            values[SESSION_MEMORY_ENV] = memory_max
        # The machine this session already holds, once its lease is ready.
        lease = (place.lease if place else None) if precheck.deferred else None
        leased = (
            lease
            if lease
            and lease.get("status", "ready") == "ready"
            and lease.get("workspace")
            else None
        )
        # Its credential names that lease, as the one the lease hands out does:
        # the executor route admits nothing else, and this is the one the
        # session's calls carry again after each turn rewrites it.
        # ``scratch``: a 支线, whose work stays on the machine and never
        # reaches the project (`routes/execution.py`).
        # When the credential this launch starts with was issued: binding it
        # below issues a new one, later still (`LAUNCH_ISSUED_AT`).
        launch_issued_at = (scoped_token_claims(token) or {}).get("iat")
        token = bind_resource_token(
            token,
            str(resource),
            session_id=str(session_id),
            lease_generation=(leased or {}).get("generation"),
            scratch=scratch,
        )
        # 这一轮没有租手 (``precheck`` 说的)，所以它跑在这条会话自己的草稿区里：
        # 一个有界的一次性容器，开在会话机上，不是一个地点 (结论 19)。
        # The scratch's record, for a session that takes no machine.
        scratch_record: dict = {}
        if precheck.deferred:
            target = {
                "kind": "deferred",
                "resource_id": str(resource),
                "session_id": str(session_id),
                # Named by the conversation, as the credential is: a task's
                # credential is refused on its room's path.
                "lease_path": (
                    f"/topics/{session.conversation_id}/sessions/{session_id}"
                    "/work-lease"
                ),
                "setup_env": {
                    key: value
                    for key, value in values.items()
                    if key.startswith(("CHEESE_", "GIT_"))
                },
                # A session started before its lease was ready sees the project
                # at a placeholder. One started on the machine sees it where the
                # machine holds it, and that path is part of what it was
                # started with (`screen_identity.launch_identity`), so the
                # first turn that finds a placeholder session idle, with its
                # machine there, relaunches it onto the machine.
                "workspace": leased["workspace"]
                if leased
                and await self._starts_on_machine(
                    leased, center, session.conversation_id, resource
                )
                else DEFERRED_WORKSPACE,
                "mcp_servers": [],
            }
            target = await self._deferred_target(
                target,
                session=session,
                center=center,
                apart=target["workspace"] != DEFERRED_WORKSPACE
                and leased is not None
                and leased["device_id"] != center,
            )
        else:
            target, scratch_record = await self._scratch(
                project_id,
                resource,
                session=session,
                session_id=session_id,
                center=center,
            )
        # The project's remote MCP servers need no machine: the platform holds
        # their credentials and calls them (`remote_mcp`), so they are the
        # session's from its start, in a room or a private chat alike. Only the
        # usable ones: a server someone still has to connect is a capability
        # line in the prompt instead. Part of the target, so connecting one
        # relaunches an idle session with it (`screen_identity.launch_identity`).
        async with factory() as db:
            remote = await remote_mcp.session_target(
                db,
                project_id,
                topic_id,
                agent_handle,
                type_of_seat=type_of_seat,
            )
            # A name the project uses in its settings is the project's, as
            # the settings page lists it (`declared.with_types`).
            commands = {
                **await agent_stdio_servers(db, project_id, agent_handle),
                **await remote_mcp.session_commands(db, project_id),
            }
            decided = await mcp_local.decided(db, project_id)
        if remote is not None:
            target["remote_mcp"] = remote
        # Where the session's gateway asks about the project's local servers
        # before it starts one, and says how it fared (`RemoteClient.local`).
        target["mcp_path"] = f"/topics/{topic_id}/mcp"
        # What the owners of members' computers have answered about running the
        # project's commands there: an answer changes it, so an idle session
        # starts again with a command it may now run.
        if decided is not None:
            target["mcp_decided"] = decided
        # The commands added in the project's settings and the teammate's
        # type's own, as definitions: they run where the session's commands
        # run — the room's machine, beside the checkout's `.mcp.json` ones, or a
        # private chat's scratch container — and `RemoteClient` hands the
        # executor the definition with each call. Part of the target, so a
        # changed command or type relaunches an idle session.
        if commands:
            target["mcp_commands"] = commands
        location: dict[str, Any] = {
            "device_id": center,
            "resource_id": str(resource),
            "channel": self.name,
            "session_id": str(session_id),
            # What this computer is now, kept with what runs there.
            ON_SESSION_HOST: center == settings.agent_session_device_id,
            LAUNCH_ISSUED_AT: launch_issued_at,
        }
        if runtime_factory is not None:
            location["runtime"] = runtime_factory(resource)
        if not precheck.deferred:
            # Its own scratch area on this machine: no environment, so it
            # is kept with where its process runs (`attachment.place`).
            location["scratch"] = scratch_record
        # The room is still on the generation this was prepared for, and the
        # lease naming it is published, in one transaction. Checked after the
        # publish instead, it left a published lease for a generation that had
        # just been rotated away; checked with it, either the un-archive lands
        # first and this raises before a harness starts, or this lands first and
        # the un-archive's own `reopen_room` deletes the lease again — after
        # which the executor route admits nothing for it (`execution.py` reads
        # that same row) and the screen is retired like any other orphan.
        #
        # The central bootstrap calls the scoped executor endpoint before it can
        # start Claude, so ownership is published before the screen is opened.
        async with factory() as db:
            room = await TopicService(db).lock_for_execution(topic_id)
            if (room.resource_id or room.id) != resource:
                raise ScreenSetupError(say("screenRoomReopenedOldEnvSkipped"))
            if place is None or not precheck.deferred:
                # What it held belongs to another generation of the room, or
                # it works in a scratch area of its own: it holds nothing.
                await attachments.unattach(db, session_id)
            # Decided on the row as it stands now, held until the place is
            # recorded: a turn still on the old computer may have recorded
            # another conversation while this one waited for its host or
            # rebuilt the one it read. A rebuild counts only for the
            # conversation it was read for.
            row = await AgentSessionService(db).by_id(session_id, lock=True)
            move = (
                host_move(row, center=center, resource=str(resource))
                if row is not None
                else None
            )
            restoring = None
            restore_from = None
            not_restored = None
            # Every turn prepares the session again, and a session process
            # already running on this host keeps the credential it started
            # with: the launch recorded on this host stands until the session
            # is placed on another one (`LAUNCH_ISSUED_AT`).
            recorded = (row.runtime_location or {}) if row is not None else {}
            if recorded.get("device_id") == center and isinstance(
                recorded.get(LAUNCH_ISSUED_AT), int
            ):
                location[LAUNCH_ISSUED_AT] = recorded[LAUNCH_ISSUED_AT]
            if move is not None:
                # Where the conversation was until the session has started
                # here (`session_move`).
                location[CONVERSATION_ON] = list(move.origin)
                location[CONVERSATION_ON_SESSION_HOST] = move.from_session_host
                if move == prior and body is not None:
                    # Put in the bucket below, as the session starts.
                    restore_from = move.token
                else:
                    not_restored = (
                        rebuilt
                        if move == prior and isinstance(rebuilt, str)
                        else session_restore.FAILED
                    )
            elif (
                row is not None
                and (row.runtime_location or {}).get("device_id") == center
                and (row.runtime_location or {}).get("resource_id") == str(resource)
            ):
                # The same place as before: the conversation the platform
                # started there is still the one its runner speaks for.
                started = (row.runtime_location or {}).get(STARTED_CONVERSATION)
                if started is not None:
                    location[STARTED_CONVERSATION] = started
            await AgentSessionService(db).remember_place(
                conversation_id=session.conversation_id,
                agent_handle=session.agent_handle,
                harness=session.harness,
                runtime_location=location,
            )
            await db.commit()
        mark("placement_committed")
        if not precheck.deferred:
            await self._ready_scratch(
                scratch_record,
                session=session,
                project_id=project_id,
                agent_handle=agent_handle,
                token=token,
            )
        values.pop("CHEESE_ENVIRONMENT", None)
        values["CHEESE_EXECUTION_TARGET"] = json.dumps(target)
        # Put in the bucket only now, and taken out again however the start
        # ends: nothing before this leaves an object behind, and a retried
        # start finds none of an earlier one's.
        key = None
        try:
            if restore_from is not None and body is not None:
                key = session_restore.key_for(session)
                staged = await self._stage(key, body)
                if staged is None:
                    not_restored = session_restore.FAILED
                else:
                    restoring = Restoring(
                        restore_from, Restore(staged.url, staged.sha256, staged.size)
                    )
            yield PreparedSession(
                device_id=center,
                agent_user_id=agent_user_id,
                agent_handle=agent_handle,
                project_id=project_id,
                topic_id=topic_id,
                token=token,
                env=values,
                retired=move.token if move is not None and not_restored else None,
                restoring=restoring,
            )
        finally:
            if key is not None:
                await self._forget(key)
        mark("screen_ready")
        if move is None:
            return
        async with factory() as db:
            if restoring is not None and not restoring.missed:
                # Started here on the conversation it had: it goes on.
                await restored(db, session, move)
            else:
                # Started here on a new one: the conversation it left is
                # given up, and the room is told. A start that failed raised
                # out of the yield above.
                await end_moved(
                    db, session, move, not_restored or session_restore.FAILED
                )
            await db.commit()
