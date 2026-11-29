"""Agent session data access."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    and_,
    case,
    cast,
    delete,
    exists,
    func,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.agent_session.attachment import environment_column, place
from app.domain.agent_session.models import (
    CONVERSATION_ON,
    CONVERSATION_ON_SESSION_HOST,
    ON_SESSION_HOST,
    STARTED_CONVERSATION,
    AgentEnvironment,
    AgentRead,
    AgentSession,
    AgentSessionMachine,
    SessionPlace,
)
from app.domain.conversation.services import of_room, room_column
from app.domain.environment.models import Environment
from app.domain.topic.models import Topic


@dataclass(frozen=True)
class PlacedRow:
    """The columns of one placed session that ``place()`` reads, without the
    full ORM object: a takeover reads every placed session on the platform."""

    conversation_id: uuid.UUID
    agent_handle: str
    harness: str
    resume_token: str | None
    runtime_location: dict | None
    environment: dict | None

    def place(self) -> SessionPlace | None:
        """The session's place, built by the same function the entity uses."""
        return place(self.runtime_location, self.environment)


@dataclass(frozen=True)
class Continuation:
    """What a start continues (``resume``) and the conversation it must not
    take up again (``retired``); at most one is set."""

    resume: str | None
    retired: str | None


class AgentSessionRepository:
    """Keyed by the conversation — a room or a task — a session is in.

    A room-wide question about sessions (every session of a room and its
    tasks) is asked of the conversation column through ``of_room``.
    """

    def __init__(self, session: AsyncSession):
        self._session = session

    async def ensure(
        self, conversation_id: uuid.UUID, agent_handle: str, harness: str
    ) -> AgentSession:
        await self._upsert(
            conversation_id=conversation_id,
            agent_handle=agent_handle,
            harness=harness,
            values={},
        )
        row = await self.get(conversation_id, agent_handle, harness)
        assert row is not None
        return row

    async def by_id(self, session_id: uuid.UUID, *, lock: bool = False):
        query = select(AgentSession).where(AgentSession.id == session_id)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(query)

    async def conversation(
        self, conversation_id: uuid.UUID, agent_handle: str, harness: str
    ) -> tuple[str, int] | None:
        """This agent's conversation in this place and the generation of rules
        it was started under; None when there is none to go on with — never
        started, or given up on (`abandoned_at`, ``forget_conversation``)."""
        token, abandoned, generation = await self._pointer(
            conversation_id, agent_handle, harness
        )
        if token is None or abandoned:
            return None
        return token, generation

    async def continuation(
        self,
        conversation_id: uuid.UUID,
        agent_handle: str,
        harness: str,
        *,
        generation: int,
    ) -> Continuation:
        """What this agent's next start here continues, and what it must not.

        A conversation is retired when it was given up on (`abandoned_at`) or
        started under another generation of its kind's rules
        (``Profile.generation``): its own earlier turns would teach the session
        the old role. Retired, it is named so the start does not take it up
        from the machine's own record of it either (`SessionStart.retired`);
        the first token a new conversation records clears it (``save``)."""
        token, abandoned, started_under = await self._pointer(
            conversation_id, agent_handle, harness
        )
        if token is None:
            return Continuation(None, None)
        if abandoned or started_under != generation:
            return Continuation(None, token)
        return Continuation(token, None)

    async def retire_older(
        self,
        conversation_id: uuid.UUID,
        agent_handle: str,
        harness: str,
        *,
        generation: int,
    ) -> bool:
        """Give up on this agent's conversation here if it was started under
        another generation of its kind's rules, as ``forget_conversation``
        gives one up: what it was told goes with it, so the new conversation
        is told the whole state. Once: the new conversation's first token
        records the current generation (``save``). True when it retired one."""
        result = await self._session.execute(
            update(AgentSession)
            .where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
                AgentSession.resume_token.is_not(None),
                AgentSession.abandoned_at.is_(None),
                AgentSession.generation != generation,
            )
            .values(
                abandoned_at=datetime.now(UTC), told=None, updated_at=datetime.now(UTC)
            )
        )
        # UPDATE returns a CursorResult, which has rowcount at runtime.
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def _pointer(
        self, conversation_id: uuid.UUID, agent_handle: str, harness: str
    ) -> tuple[str | None, bool, int]:
        result = await self._session.execute(
            select(
                AgentSession.resume_token,
                AgentSession.abandoned_at,
                AgentSession.generation,
            ).where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
            )
        )
        token, abandoned, generation = result.one_or_none() or (None, None, 0)
        return token, abandoned is not None, generation

    async def save(
        self,
        *,
        conversation_id: uuid.UUID,
        agent_handle: str,
        resume_token: str,
        harness: str,
        generation: int,
    ) -> None:
        """Record where this agent's conversation got to (upsert), and, for a
        conversation it has not recorded before, the generation of rules it
        was started under.

        ON CONFLICT rather than get-then-insert: two turns can reach here at once
        (a resumed turn and the sweep's own resume are the pair that actually
        does), and losing that race must overwrite, not raise.
        """
        # The marker is cleared only by a start that records a DIFFERENT
        # conversation. A resumed start reports the id it resumed under, and
        # one launched just before the give-up committed reports the old one
        # too; either would otherwise wipe the marker while `resume_token` still
        # names the conversation that cannot fit, and the loop comes back.
        await self._session.execute(
            update(AgentSession)
            .where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
                AgentSession.resume_token.is_distinct_from(resume_token),
            )
            # The generation is the new conversation's, written by the same
            # rule: a resumed one reports the token it already has and keeps
            # the generation it was started under.
            .values(abandoned_at=None, generation=generation)
        )
        # A conversation recorded on purpose — the started runner's own, or
        # one copied into the room — is the room's from here: nothing is left
        # behind to move away from, and only its runner speaks for it.
        key = (
            AgentSession.conversation_id == conversation_id,
            AgentSession.agent_handle == agent_handle,
            AgentSession.harness == harness,
        )
        found = (
            await self._session.execute(
                select(AgentSession.runtime_location, AgentSession.resume_token).where(
                    *key
                )
            )
        ).first()
        if (
            found is not None
            and found.resume_token != resume_token
            and found.runtime_location
        ):
            location = dict(found.runtime_location)
            location.pop(CONVERSATION_ON, None)
            location[STARTED_CONVERSATION] = resume_token
            await self._session.execute(
                update(AgentSession).where(*key).values(runtime_location=location)
            )
        await self._upsert(
            conversation_id=conversation_id,
            agent_handle=agent_handle,
            harness=harness,
            values={"resume_token": resume_token},
            inserted={"generation": generation},
        )

    async def save_told(
        self,
        *,
        conversation_id: uuid.UUID,
        agent_handle: str,
        harness: str,
        told: dict,
        was: dict | None,
    ) -> None:
        """Record what project state this agent's conversation has been told,
        unless the record moved off ``was`` (what the turn read before choosing
        what to tell) in the meantime.

        It moves when a compaction ends between that read and this write
        (``forget_told``): the turn told only what changed since ``was``, and
        writing its digests over the cleared record would say the unchanged
        sections are still in the window when the compaction just took them
        out. Left cleared, the next input tells the whole state.
        """
        now = datetime.now(UTC)
        stmt = insert(AgentSession).values(
            conversation_id=conversation_id,
            agent_handle=agent_handle,
            harness=harness,
            told=told,
            updated_at=now,
        )
        # `told` is a JSON column, which has no equality operator; JSONB does.
        unchanged = (
            AgentSession.told.is_(None)
            if was is None
            else cast(AgentSession.told, JSONB) == cast(literal(was, JSON), JSONB)
        )
        await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=[
                    AgentSession.conversation_id,
                    AgentSession.agent_handle,
                    AgentSession.harness,
                ],
                set_={"told": stmt.excluded.told, "updated_at": now},
                where=unchanged,
            )
        )
        await self._session.flush()

    async def forget_told(
        self, *, conversation_id: uuid.UUID, agent_handle: str, harness: str
    ) -> None:
        """Record that this conversation no longer holds what it was told."""
        await self._session.execute(
            update(AgentSession)
            .where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
            )
            .values(told=None, updated_at=datetime.now(UTC))
        )

    async def forget_conversation(
        self, *, conversation_id: uuid.UUID, agent_handle: str, harness: str
    ) -> bool:
        """Give up on the conversation's native session, and on what it was told.
        True when it had one here.

        The next turn opens a new one (`abandoned_at` set, which `resume_token`
        answers as no session) and, with ``told`` cleared, tells it the whole of
        the project state. Used when the conversation cannot go on: a
        compaction that could not be made means the next turn re-sends a
        history that will not fit, and every turn after that repeats it.

        ``resume_token`` is left where it is. Clearing it would say "this place
        has never run" (`has_any`), and a room that has been worked in for
        hours has not stopped having run because its conversation was given up
        on.

        The answer is what the give-up is worth saying out loud: no row is
        nothing resumed and nothing given up, and a line claiming otherwise
        would be the platform narrating a switch it did not make."""
        result = await self._session.execute(
            update(AgentSession)
            .where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
            )
            .values(
                abandoned_at=datetime.now(UTC), told=None, updated_at=datetime.now(UTC)
            )
        )
        # UPDATE returns a CursorResult, which has rowcount at runtime.
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def save_place(
        self,
        *,
        conversation_id: uuid.UUID,
        agent_handle: str,
        harness: str,
        runtime_location: dict,
    ) -> None:
        """Record where this session's process runs.

        The same upsert as ``save`` and for the same reason: setup can reach
        here while a sweep is writing the resume token, and each write must
        leave the other's column alone rather than raise or clobber it.

        ``placed_at`` is stamped from here and from nowhere else — it is the
        moment this session took a machine, which is what orders the sessions
        of one room (``placed_in_room``). Stamping it in ``_upsert`` would make
        it「最后写过任何一列」, and every turn's resume token writes a column.
        """
        await self._upsert(
            conversation_id=conversation_id,
            agent_handle=agent_handle,
            harness=harness,
            values={
                "runtime_location": runtime_location,
                "placed_at": datetime.now(UTC),
            },
        )

    async def record_machine(
        self, *, conversation_id: uuid.UUID, runtime_location: dict
    ) -> None:
        """Add the machine of this place to those the conversation's sessions
        were placed on in its room's generation (``AgentSessionMachine``)."""
        device_id = runtime_location.get("device_id")
        resource_id = runtime_location.get("resource_id")
        if not device_id or not resource_id:
            return
        await self._session.execute(
            insert(AgentSessionMachine)
            .values(
                conversation_id=conversation_id,
                resource_id=str(resource_id),
                device_id=str(device_id),
                placed_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing()
        )

    async def machines_in_room(self, room_id: uuid.UUID, resource_id: str) -> list[str]:
        """Every machine a session of this room or its tasks was placed on in
        the room's generation ``resource_id``."""
        return list(
            await self._session.scalars(
                select(AgentSessionMachine.device_id)
                .where(
                    of_room(AgentSessionMachine.conversation_id, room_id),
                    AgentSessionMachine.resource_id == resource_id,
                )
                .distinct()
                .order_by(AgentSessionMachine.device_id)
            )
        )

    async def let_go(
        self,
        *,
        conversation_id: uuid.UUID,
        agent_handle: str,
        harness: str,
        placed_before: datetime,
    ) -> None:
        """Mark this placement's runner as gone (``RoomSessions.recover``).

        The place itself stays: the next message starts the session again on
        it, and that start writes a fresh ``runtime_location`` without the
        mark. Only a placement made before ``placed_before`` is marked, so a
        session started while recovery was asking keeps its new place.
        """
        row = await self._session.scalar(
            select(AgentSession)
            .where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
            )
            .with_for_update()
        )
        if row is None or not row.runtime_location:
            return
        if row.placed_at is not None and row.placed_at > placed_before:
            return
        row.runtime_location = {**row.runtime_location, "let_go": True}
        await self._session.flush()

    async def drain(
        self,
        *,
        conversation_id: uuid.UUID,
        agent_handle: str,
        harness: str,
        launch: str,
    ) -> datetime:
        """When the drain of runner ``launch`` on this session began: now,
        unless a drain of that same runner is already under way
        (``AgentSession.drain_started_at``)."""
        same = and_(
            AgentSession.drain_launch == launch,
            AgentSession.drain_started_at.is_not(None),
        )
        started = await self._session.scalar(
            update(AgentSession)
            .where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
            )
            .values(
                drain_started_at=case(
                    (same, AgentSession.drain_started_at), else_=func.now()
                ),
                drain_launch=launch,
            )
            .returning(AgentSession.drain_started_at)
        )
        # A seat recovery found has its row; one deleted since starts now.
        return started or datetime.now(UTC)

    async def drained(
        self, *, conversation_id: uuid.UUID, agent_handle: str, harness: str
    ) -> None:
        """The drain of this session's runner is over: it was replaced."""
        await self._session.execute(
            update(AgentSession)
            .where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
            )
            .values(drain_started_at=None, drain_launch=None)
        )

    async def _upsert(
        self,
        *,
        conversation_id: uuid.UUID,
        agent_handle: str,
        harness: str,
        values: dict,
        inserted: dict | None = None,
    ) -> None:
        """``inserted``: columns written only when the row is new."""
        # `updated_at` is stamped here by hand: ON CONFLICT DO UPDATE writes
        # exactly the columns named in `set_`, so the mapper's `onupdate` never
        # fires and the row would go on saying it was last touched when it was
        # created. It says exactly that and nothing more — which session opened
        # the room's pane is `placed_at`, written only by `save_place`.
        values = {**values, "updated_at": datetime.now(UTC)}
        stmt = insert(AgentSession).values(
            conversation_id=conversation_id,
            agent_handle=agent_handle,
            harness=harness,
            **(inserted or {}),
            **values,
        )
        await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=[
                    AgentSession.conversation_id,
                    AgentSession.agent_handle,
                    AgentSession.harness,
                ],
                set_={key: getattr(stmt.excluded, key) for key in values},
            )
        )
        await self._session.flush()

    async def get(
        self, conversation_id: uuid.UUID, agent_handle: str, harness: str
    ) -> AgentSession | None:
        """This agent's session row in this place, if it has one."""
        result = await self._session.execute(
            select(AgentSession).where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
                AgentSession.harness == harness,
            )
        )
        return result.scalar_one_or_none()

    async def latest(
        self, conversation_id: uuid.UUID, agent_handle: str
    ) -> AgentSession | None:
        return await self._session.scalar(
            select(AgentSession)
            .where(
                AgentSession.conversation_id == conversation_id,
                AgentSession.agent_handle == agent_handle,
            )
            .order_by(AgentSession.updated_at.desc())
            .limit(1)
        )

    async def environment(
        self, conversation_id: uuid.UUID, agent_handle: str, *, lock: bool = False
    ) -> AgentEnvironment | None:
        query = select(AgentEnvironment).where(
            AgentEnvironment.conversation_id == conversation_id,
            AgentEnvironment.agent_handle == agent_handle,
        )
        if lock:
            query = query.with_for_update()
        return (await self._session.execute(query)).scalar_one_or_none()

    async def environments_in(
        self, conversation_id: uuid.UUID
    ) -> dict[str, AgentEnvironment]:
        rows = await self._session.scalars(
            select(AgentEnvironment).where(
                AgentEnvironment.conversation_id == conversation_id
            )
        )
        return {row.agent_handle: row for row in rows}

    async def set_environment(
        self,
        conversation_id: uuid.UUID,
        agent_handle: str,
        environment: dict,
        *,
        chosen_by: dict | None,
        only_if_unset: bool = False,
    ) -> AgentEnvironment:
        """Write this agent's environment here. With ``only_if_unset`` a
        concurrent first write wins and is what comes back."""
        values = {
            "conversation_id": conversation_id,
            "agent_handle": agent_handle,
            "environment": environment,
            "chosen_by": chosen_by,
            "updated_at": datetime.now(UTC),
        }
        insert_row = insert(AgentEnvironment).values(**values)
        keys = ["conversation_id", "agent_handle"]
        if only_if_unset:
            statement = insert_row.on_conflict_do_nothing(index_elements=keys)
        else:
            statement = insert_row.on_conflict_do_update(
                index_elements=keys,
                set_={
                    "environment": environment,
                    "chosen_by": chosen_by,
                    "updated_at": values["updated_at"],
                },
            )
        await self._session.execute(statement)
        row = await self.environment(conversation_id, agent_handle)
        assert row is not None
        await self._session.refresh(row)
        return row

    async def placed_in_room(
        self, room_id: uuid.UUID
    ) -> list[tuple[AgentSession, dict | None]]:
        """Every session in this room that is sitting on a machine, newest
        first, with the environment it is attached to.

        A room has as many as it seats agents. Callers that hold nothing but a
        room id — the transcript upload, the cleanup inventory, the executor
        admission check — ask this and then match on what they do know. The
        ordering is for the one caller that has nothing to match on: a room has
        a single pane, and it belongs to whichever session last opened one —
        `placed_at`, which only taking a machine writes.
        """
        result = await self._session.execute(
            select(AgentSession, environment_column())
            .where(
                of_room(AgentSession.conversation_id, room_id),
                AgentSession.runtime_location.is_not(None),
            )
            .order_by(AgentSession.placed_at.desc(), AgentSession.id)
        )
        return [(row, environment) for row, environment in result.all()]

    async def last_used_on(
        self, channel: str, machines: list[str]
    ) -> dict[str, datetime]:
        """When a session of ``channel`` last ran on each of ``machines``: the
        latest write to a session row placed there, which every turn makes
        when it stores what the harness resumes by. A machine nothing ran on
        is absent."""
        if not machines:
            return {}
        machine = AgentSession.runtime_location["device_id"].as_string()
        rows = await self._session.execute(
            select(machine, func.max(AgentSession.updated_at))
            .where(
                AgentSession.runtime_location["channel"].as_string() == channel,
                machine.in_(machines),
            )
            .group_by(machine)
        )
        return {device_id: at for device_id, at in rows.all()}

    async def placed_everywhere(
        self, *, harness: str | None = None, device_id: str | None = None
    ) -> list[tuple[PlacedRow, uuid.UUID, uuid.UUID]]:
        """Every placed session with its project and room, for a cold start.

        A channel re-adopts what outlived the backend, and to do that it needs
        the project each session belongs to; the room is the only thing that
        knows, so the join happens once here rather than one query per row.

        One row per (room, agent, harness) seat, not per room: a room seats as
        many agents as it has, and each one's session is re-adopted on its own
        seat. The「一间房一块屏」rule (which session owns the pane) is answered
        by ``placed_in_room``/``harness_in_room`` ordering, not by dropping the
        other seats here — a room that seats two teammates must get both back
        after a restart. A room that switched harness keeps both session rows —
        nothing clears the location of the one that stopped — and the harness
        each row names is handed on as it stands; recognising it is the
        runtime's, not the channel's, since one channel carries several of them.

        ``harness`` and ``device_id`` narrow it to one harness's sessions, and
        to those placed on one machine: a reconnecting device's recovery asks
        once per harness, and reading every placed session on the platform for
        each ask held the event loop a third of a second. No index serves the
        machine's key in ``runtime_location``: the narrowing scans the sessions
        in the database, and spares this process decoding the rest.

        The columns, not the entity: a takeover walks every placed session on
        the platform, and selecting ``AgentSession`` built a full ORM object per
        row — every column decoded and every one of them through the ORM — for
        six fields the caller reads. Production's worst stall (283 ms, 2026-11-04)
        was this query's rows being built. ``place()`` reads the same columns
        from the mapping it gets, so its answer is unchanged.
        """
        room = room_column(AgentSession.conversation_id).label("room_id")
        stmt = (
            select(
                AgentSession.conversation_id,
                AgentSession.agent_handle,
                AgentSession.harness,
                AgentSession.resume_token,
                AgentSession.runtime_location,
                environment_column(),
                Topic.project_id,
                room,
            )
            .join(Topic, Topic.id == room)
            .where(AgentSession.runtime_location.is_not(None))
            .order_by(room, AgentSession.placed_at.desc(), AgentSession.id)
        )
        if harness is not None:
            stmt = stmt.where(AgentSession.harness == harness)
        if device_id is not None:
            stmt = stmt.where(
                AgentSession.runtime_location["device_id"].as_string() == device_id
            )
        result = await self._session.execute(stmt)
        return [
            (
                PlacedRow(
                    conversation_id=row.conversation_id,
                    agent_handle=row.agent_handle,
                    harness=row.harness,
                    resume_token=row.resume_token,
                    runtime_location=row.runtime_location,
                    environment=row.environment,
                ),
                row.project_id,
                row.room_id,
            )
            for row in result.all()
        ]

    async def has_any(self, topic_id: uuid.UUID) -> bool:
        """Whether ANY agent has ever run in this room's own conversation — i.e.
        whether the room has run. Its tasks' sessions are their own.

        What froze on ``topics.session_id IS NOT NULL`` (the compute pin, the
        workspace's ``has_run``) freezes on this: the first turn is still the
        first turn, whoever took it.

        A resume token, not a bare row: taking a machine writes the row before
        the first turn has said anything, and a room that is still setting up
        has not run.
        """
        result = await self._session.execute(
            select(
                exists().where(
                    AgentSession.conversation_id == topic_id,
                    AgentSession.resume_token.is_not(None),
                )
            )
        )
        return bool(result.scalar())

    async def reopen_room(self, topic_id: uuid.UUID) -> None:
        """The room was reopened in a new generation. Its sessions keep their
        conversations, and where they ran stays recorded only as where those
        conversations are: the next start carries each one into the new
        generation's home (`agent.session_move`). Nothing of the old
        generation is a place any more: its processes' state is dropped, so no
        restart adopts them, and the environments its sessions held go."""
        rows = await self._session.scalars(
            select(AgentSession).where(
                of_room(AgentSession.conversation_id, topic_id),
                AgentSession.runtime_location.is_not(None),
            )
        )
        for row in rows:
            location = row.runtime_location or {}
            runtime = {
                key: value
                for key, value in (location.get("runtime") or {}).items()
                if key != "state"
            }
            row.runtime_location = {
                "device_id": location["device_id"],
                "resource_id": location["resource_id"],
                "channel": location["channel"],
                **({"runtime": runtime} if runtime else {}),
                # Placed away from its conversation by a start that failed:
                # the conversation is still where this names, not where it
                # was placed. And whether it ran on the session host.
                **{
                    key: location[key]
                    for key in (
                        CONVERSATION_ON,
                        CONVERSATION_ON_SESSION_HOST,
                        ON_SESSION_HOST,
                    )
                    if location.get(key) is not None
                },
            }
        await self._session.execute(
            delete(Environment).where(of_room(Environment.topic_id, topic_id))
        )


class AgentReadRepository:
    """Where one seat's reading of one conversation got to.

    Keyed by the seat (the authorship handle), so each teammate in a room has
    its own cursor and one seat reading a message never takes it from another.
    """

    def __init__(self, session: AsyncSession):
        self._session = session

    async def cursor(
        self, conversation_id: uuid.UUID, agent_handle: str
    ) -> tuple[datetime, uuid.UUID] | None:
        """The newest block this seat has read, or None when it has read none."""
        result = await self._session.execute(
            select(AgentRead.read_through_at, AgentRead.read_through_block_id).where(
                AgentRead.conversation_id == conversation_id,
                AgentRead.agent_handle == agent_handle,
            )
        )
        found = result.first()
        return (found[0], found[1]) if found is not None else None

    async def advance(
        self,
        *,
        conversation_id: uuid.UUID,
        agent_handle: str,
        at: datetime,
        block_id: uuid.UUID,
    ) -> None:
        """Move the seat forward to ``(at, block_id)``; never backward.

        The guarded upsert is what makes a late completion harmless: a retried
        turn finishing after a newer one must not rewind the seat and hand the
        conversation back to itself.
        """
        stmt = insert(AgentRead).values(
            conversation_id=conversation_id,
            agent_handle=agent_handle,
            read_through_at=at,
            read_through_block_id=block_id,
            updated_at=datetime.now(UTC),
        )
        await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=[
                    AgentRead.conversation_id,
                    AgentRead.agent_handle,
                ],
                set_={
                    "read_through_at": at,
                    "read_through_block_id": block_id,
                    "updated_at": datetime.now(UTC),
                },
                where=(AgentRead.read_through_at < at)
                | (
                    (AgentRead.read_through_at == at)
                    & (AgentRead.read_through_block_id < block_id)
                ),
            )
        )
