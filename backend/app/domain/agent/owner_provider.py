"""A member's own Claude Code, run on their own machine (#2991).

Only the process that talks to the model runs there, with the login its owner
gave the platform (`cheesehost claude login`) that the agent was added with: a
subscription's login stays on the machine it was given on. Its tools go to its execution environment like
any session's (#2320) — the remote-execution client, the executor in that
environment, its sandbox, the work lease and the platform tools are a central
session's. Nothing runs on the platform's session host and nothing goes
through the metering proxy.

The owner's machine has no forwarded project view (that is Linux's, and the
session host here may be a Mac or a Windows PC). So when the environment is
on that same machine the session sees the project where the executor holds
it; when it is elsewhere, the session works in a directory of its own holding
a copy of the project's instructions, skills, rules and agents, and its paths
are rewritten to the executor's on their way there (`client.prepare`).

That machine — an enrolled team device or a bare credential host — may hold
other members' seats and other logins, as a team's one server logged in to
one subscription holds every member's teammate. So on Linux and macOS the
session is kept to its own room, seat, runner state and login there, as a
central session is on the session host (`namespace._keep_own`), unless the
session itself holds that machine whole: its execution environment is that
machine, self-hosted, which only an administrator of the device's team can
choose and which gives the session everything on the machine
(`agent.environment`). Then nothing on the machine is kept from it, and it
runs as the machine's own. Which teammate owns the connection does not enter
into it; where its credential is does. A connection sealed on the platform
runs on the session host instead, isolated as every central session is.

Which machine runs the session: the one holding the model connection the
agent was added with, and no other — a subscription's login never leaves the
machine it was given on. A machine may hold several logins; the session signs
in with that one (`place.OWN_LOGIN_ID`). While that machine is away the session waits for it.
When the connection is gone or no longer allows the selected model, the session
does not start, and the room is told why (`own.unusable`).

A connection the team stores encrypted on the platform instead — an API key or a model
service, kept sealed by the platform — is not tied to any machine, so its
session runs on the deployment's session host like the project's own agents
(`AccountChannel`), calling the model with that key.
"""

import asyncio
import hashlib
import logging
import uuid
from contextlib import asynccontextmanager

from app.core.config import settings
from app.core.db import async_session_factory
from app.core.device_failures import DeviceCallError
from app.core.errors import BaseError
from app.core.sentences import say
from app.domain.agent import private_chat
from app.domain.agent.central_provider import CentralChannel
from app.domain.agent.device_hub import DeviceOffline
from app.domain.agent.device_provider import unconfined
from app.domain.agent.environment import SelfHosted, environment_now, self_hosts
from app.domain.agent.harness import SessionRef
from app.domain.agent.harness.channel import Placement, ScreenSetupError
from app.domain.agent.machine_address import device_api_base
from app.domain.agent.place import (
    OWN_KEY,
    OWN_LOGIN_ID,
    OWN_MODEL,
    OWN_MODEL_AUTH,
    OWN_MODEL_BASE_URL,
    OWN_MODEL_KEY,
)
from app.domain.agent.platform_failure_session_start import classify_session_start
from app.domain.agent_instance import account_connections
from app.domain.agent_instance.models import AgentInstance
from app.domain.agent_instance.own import (
    owned_by_session,
    owned_instance,
    unusable,
)
from app.domain.agent_session.models import AgentSession
from app.domain.agent_session.services import AgentSessionService
from app.domain.conversation.services import room_of
from app.domain.device.login_kind import ConnectionKind
from app.domain.device.models import DeviceClaudeLoginRow
from app.domain.project.reads import load_project
from app.domain.room_task.models import Task
from app.domain.topic.services import TopicService
from app.domain.topic_membership.services import TopicMemberService
from app.domain.user.services import user_by_handle

logger = logging.getLogger(__name__)

#: What a compute choice and a session's placement name this channel by.
OWNER_CHANNEL = "owner"
#: And the channel of one on a connection the team stores encrypted on the platform.
ACCOUNT_CHANNEL = "own_account"


class OwnerChannel(CentralChannel):
    def __init__(self, executor):
        super().__init__(executor)
        self.name = OWNER_CHANNEL

    def available(self):
        # Whether a session can run is a question about one owner's machines,
        # answered per session in `precheck`.
        return True

    async def _resolve_session_host(self, db, session: SessionRef) -> str:
        topic = await TopicService(db).get_or_404(session.topic_id)
        owned = await owned_by_session(db, topic.project_id, session.agent_handle)
        if owned is None:
            raise ScreenSetupError(say("screenAgentIdentityMissing"))
        project = await load_project(db, topic.project_id)
        if project is None:
            raise ScreenSetupError(say("screenAgentIdentityMissing"))
        reason = await unusable(
            db, owned, project.settings if project is not None else None
        )
        if reason is not None:
            raise ScreenSetupError(reason)
        if owned.device_id is not None and self._hub.is_online(owned.device_id):
            return owned.device_id
        raise ScreenSetupError(say("ownerMachineOffline"))

    def _center(self, place, precheck: Placement) -> str | None:
        # The machine holding its connection, as this turn resolved it.
        return precheck.machine

    async def _deferred_target(
        self, target: dict, *, session: SessionRef, center: str, apart: bool
    ) -> dict:
        # No forwarded view on the owner's machine: the
        # session sees the project at the executor's own path when the
        # executor is on this machine, and in a directory of its own when it
        # is on another (`apart`) or not yet leased. Part of the target, so a
        # session idle when its environment moves onto or off its machine
        # starts again kept or not (`screen_identity.launch_identity`).
        whole = await self._holds_machine(session, target["session_id"], center)
        return {
            **target,
            "local": True,
            **({"apart": True} if apart else {}),
            # Said either way: a target that does not say was launched before
            # a member's own could be kept, unconfined (`device_provider`).
            "whole_machine": whole,
            # The machine it is started on: what a process started holding it
            # asks about before each of its turns (`claude_code.grant`).
            "machine": center,
        }

    async def _scratch(
        self,
        project_id: uuid.UUID,
        resource: uuid.UUID,
        *,
        session: SessionRef,
        session_id: uuid.UUID,
        center: str,
    ) -> tuple[dict, dict]:
        """A private chat's scratch is the bounded container a chat with a
        project's agent has, on the platform's session host, and this session
        runs on its owner's computer: it reaches the container through the
        platform (`private_chat.relay_targets`). Nothing of the computer is
        the scratch, so a computer with no container runtime, or one with no
        sandbox at all, has the same scratch as any other."""
        host = settings.agent_session_device_id
        if not host or not self._hub.is_online(host):
            raise ScreenSetupError(say("screenCentralMachineOffline"))
        async with (self._session_factory or async_session_factory)() as db:
            api = await device_api_base(db, center, settings.connector_public_base)
            host_api = await device_api_base(db, host, settings.connector_public_base)
            # Whose chat this is: the person in it, who need not be the agent's
            # owner (any member of the project may talk with it). The bound on
            # containers is that person's, so one member opening chats never
            # takes another's scratch (`private.make_room`).
            # A chat whose roster is not its two seats any more (one was
            # revoked) has nobody else in it to count against: its agent's
            # owner, whose subscription runs it, is the one.
            seats = await TopicMemberService(db).private_seats(session.conversation_id)
            person = await user_by_handle(db, seats[0]) if seats else None
            owned = await owned_by_session(db, project_id, session.agent_handle)
        if person is not None:
            member = person.id
        elif owned is not None:
            member = owned.owner_user_id
        else:
            raise ScreenSetupError(say("screenAgentIdentityMissing"))
        return private_chat.relay_targets(
            project_id,
            resource,
            session_id=session_id,
            conversation_id=session.conversation_id,
            member=member,
            machine=center,
            api=api,
            host_api=host_api,
        )

    async def _ready_scratch(
        self,
        scratch: dict,
        *,
        session: SessionRef,
        project_id: uuid.UUID,
        agent_handle: str,
        token: str,
    ) -> None:
        """The container started on the session host before the session is,
        with what a session there would give it: the platform's address as
        that host reaches it, and this session's credential for the `cheese`
        commands run in it. Nothing else of the session's environment goes."""
        env = {
            "CHEESE_API": scratch["api"],
            "CHEESE_TOKEN": token,
            "CHEESE_PROJECT": str(project_id),
            "CHEESE_TOPIC": str(session.conversation_id),
            "CHEESE_AUTHOR": agent_handle,
        }
        try:
            taken = await private_chat.ensure_relay(scratch, env, hub=self._hub)
        except (RuntimeError, DeviceCallError, DeviceOffline) as error:
            failure = classify_session_start(str(error))
            raise ScreenSetupError(
                failure.content, failure_code=failure.code, log=str(error)
            ) from error
        if taken:
            logger.info(
                "private_scratch_made_room member=%s taken=%s",
                scratch.get("member"),
                ",".join(taken),
            )

    async def _holds_machine(
        self, session: SessionRef, session_id: str, machine: str
    ) -> bool:
        """Whether the session holds ``machine`` whole (`holds_machine`)."""
        async with (self._session_factory or async_session_factory)() as db:
            row = await AgentSessionService(db).by_id(uuid.UUID(session_id))
            whole = row is not None and await holds_machine(db, row, machine)
            await db.commit()
        return whole

    async def grant_holds(self, session: SessionRef) -> bool:
        """Whether every process of this session that nothing on its machine
        is kept from still holds that machine whole; one that does not is
        stopped here, and False says the input must go to a process started
        again, kept.

        Asked where every input reaches a process (`room.sessions._submit`),
        about the processes of the session the input is for and no other: a
        process of another seat in the same conversation is asked about at
        that seat's own inputs, and its runner asks before each of its turns
        (`claude_code.grant`), so a seat neither waits on nor answers for a
        machine it does not run on. A screen whose session row is gone is
        that row's seat's (``agent_handle``). The processes are found under
        the conversation they run for, a task's own and not its room's.

        A process the platform holds no record of — none of this seat's
        screens is known, its machine reconnecting, or its unconfined
        screen's target names no session — may be one started before its
        runner asked before each turn, and nothing here can tell whether it
        holds its machine: it is given no input (False) until it is started
        again. A kept screen that names no session, a private chat's scratch
        container, holds nothing it could lose and takes its input."""
        revoked = []
        known = False
        async with (self._session_factory or async_session_factory)() as db:
            for screen in self._hub.screens_for_topic(session.conversation_id):
                target = screen.execution_target or {}
                if not target.get("session_id"):
                    # A target that names no session: a private chat's
                    # scratch container, kept from the machine and so known
                    # to hold nothing it could lose, or a member's own from a
                    # release before targets named their session.
                    if screen.agent_handle == session.agent_handle:
                        known = True
                        if unconfined(target):
                            revoked.append(screen)
                    continue
                row = await AgentSessionService(db).by_id(
                    uuid.UUID(str(target["session_id"]))
                )
                handle = row.agent_handle if row is not None else screen.agent_handle
                if handle != session.agent_handle:
                    continue
                known = True
                if not unconfined(target):
                    continue
                if row is None or not await holds_machine(db, row, screen.device_id):
                    revoked.append(screen)
            await db.commit()
        for screen in revoked:
            logger.info(
                "unconfined_process_stopped conversation=%s device=%s sid=%s",
                session.conversation_id,
                screen.device_id,
                screen.sid,
            )
            try:
                await self._retire_screen(
                    screen, topic_id=session.conversation_id, reason="grant_revoked"
                )
            except DeviceOffline:
                # It cannot be reached, so nothing reaches it either; the
                # next input after it is back is asked again.
                pass
        return known and not revoked

    @asynccontextmanager
    async def prepare_session(self, **kwargs):
        async with super().prepare_session(**kwargs) as prepared:
            # Read by the screen (`DeviceChannel._ensure_screen`) and the
            # launch: this session signs in with its owner's login on the
            # machine, and none of the metering proxy's environment is set.
            prepared.env["CHEESE_OWN_LOGIN"] = "1"
            # The session uses its registered subscription directory and the
            # model selected for the teammate, independently of its computer.
            login = await self._login(kwargs["session"])
            prepared.env[OWN_LOGIN_ID] = login.local_id
            async with (self._session_factory or async_session_factory)() as db:
                owned = await owned_by_session(
                    db, kwargs["session"].project_id, kwargs["session"].agent_handle
                )
                instance = (
                    await db.get(AgentInstance, owned.instance_id) if owned else None
                )
                if instance is None:
                    raise ScreenSetupError(say("screenAgentIdentityMissing"))
                prepared.env[OWN_MODEL] = (instance.configuration or {}).get(
                    "model"
                ) or "sonnet"
            yield prepared

    async def _login(self, session: SessionRef) -> DeviceClaudeLoginRow:
        """The login the agent was added with, as its machine last said; one
        removed or logged out since the turn placed it starts nothing."""
        async with (self._session_factory or async_session_factory)() as db:
            owned = await owned_by_session(db, session.project_id, session.agent_handle)
            row = (
                await db.get(DeviceClaudeLoginRow, owned.login_id)
                if owned is not None and owned.login_id is not None
                else None
            )
        if row is None or not row.logged_in or row.revoked_at is not None:
            raise ScreenSetupError(say("ownAgentConnectionNotFound"))
        return row


class AccountChannel(CentralChannel):
    """A member's own Claude Code on a connection the team stores encrypted on the platform:
    an Anthropic API key or a model service (`AccountConnection`).

    It runs where the project's own agents run — the deployment's session host,
    its tools in the execution environment its conversation has — and calls
    the model with that connection, directly: none of the metering proxy
    reaches it (no placeholder login, no CA, no tunnel), so neither the
    platform's credential nor its gateway is used, and its owner's key pays.
    The key is opened here, as the session starts, and handed to that one
    process's environment; the execution environment is never given it.

    When the connection is gone or its team does not allow the selected model,
    the session does not start and the room is told why (`own.unusable`).
    """

    def __init__(self, executor):
        super().__init__(executor)
        self.name = ACCOUNT_CHANNEL

    async def _resolve_session_host(self, db, session: SessionRef) -> str:
        await self._connection(db, session)
        return await super()._resolve_session_host(db, session)

    async def _connection(self, db, session: SessionRef):
        topic = await TopicService(db).get_or_404(session.topic_id)
        owned = await owned_by_session(db, topic.project_id, session.agent_handle)
        if owned is None:
            raise ScreenSetupError(say("screenAgentIdentityMissing"))
        project = await load_project(db, topic.project_id)
        if project is None:
            raise ScreenSetupError(say("screenAgentIdentityMissing"))
        # Removed by the team, its row names no connection any more.
        reason = await unusable(
            db, owned, project.settings if project is not None else None
        )
        if reason is not None:
            raise ScreenSetupError(reason)
        row = (
            await account_connections.owned(
                db, project.team_id, owned.account_connection_id
            )
            if owned.account_connection_id is not None
            else None
        )
        if row is None:
            raise ScreenSetupError(say("screenAgentIdentityMissing"))
        return row

    @asynccontextmanager
    async def prepare_session(self, **kwargs):
        async with (self._session_factory or async_session_factory)() as db:
            row = await self._connection(db, kwargs["session"])
            base_url = account_connections.base_url_of(row)
            key = account_connections.key_of(row)
            kind = ConnectionKind(row.kind)
            owned = await owned_by_session(
                db, kwargs["session"].project_id, kwargs["session"].agent_handle
            )
            instance = await db.get(AgentInstance, owned.instance_id) if owned else None
            if instance is None:
                raise ScreenSetupError(say("screenAgentIdentityMissing"))
            model = (instance.configuration or {}).get("model") or row.model or "sonnet"
            identity = f"{row.id}:{base_url}:{model or ''}"
        # Its address was checked as its owner saved it; a name can be
        # pointed elsewhere since, and this host calls it next.
        try:
            await asyncio.to_thread(account_connections.refuse_unsafe_address, base_url)
        except BaseError as refused:
            raise ScreenSetupError(refused.message) from refused
        model_env = {
            OWN_KEY: "1",
            OWN_MODEL_BASE_URL: base_url,
            OWN_MODEL_KEY: key,
            OWN_MODEL_AUTH: "api_key" if kind is ConnectionKind.api_key else "bearer",
            **({OWN_MODEL: model} if model else {}),
        }
        async with super().prepare_session(**kwargs) as prepared:
            # Added only now, after the execution target was built and
            # recorded: what the execution environment is handed (its
            # `setup_env` copies the session's own variables) never holds it.
            prepared.env.update(model_env)
            # Which connection the session calls is read once, as it starts:
            # folded into what it was started with, so the next turn after its
            # owner removes and re-adds a service starts a new one.
            prepared.env["CHEESE_AGENT_CONFIG"] = hashlib.sha256(
                f"{prepared.env.get('CHEESE_AGENT_CONFIG', '')}:{identity}".encode()
            ).hexdigest()
            yield prepared


async def holds_machine(db, row: AgentSession, machine: str) -> bool:
    """Whether the session ``row`` holds ``machine`` whole: its execution
    environment is that machine, self-hosted, and the machine is still one
    the project's tools may run on unconfined, as the executor asks before
    running them there (`session_work`). Then it is given everything there,
    and nothing there is kept from its own Claude Code either. A machine
    unbound since keeps its logins under the same id (a credential host), so
    the id alone grants nothing. Asking writes nothing: a session with no
    environment of its own yet is answered by the default its first tool call
    would take, and keeps following that default until then."""
    room_id = await room_of(db, row.conversation_id)
    topic = await TopicService(db).get_or_404(room_id)
    project = await load_project(db, topic.project_id)
    task = (
        await db.get(Task, row.conversation_id)
        if row.conversation_id != room_id
        else None
    )
    environment = await environment_now(db, row, topic, task, project)
    return (
        isinstance(environment, SelfHosted)
        and environment.device_id == machine
        and project is not None
        and await self_hosts(db, machine, project.id)
    )


async def owner_is_away(db, instance_id, hub) -> bool:
    """Whether the connection's credential device is offline.

    Missing connections and disallowed models proceed to report their refusal
    reason. Platform-held connections do not wait for a credential device.
    """
    owned = await owned_instance(db, instance_id)
    if owned is None or owned.on_account:
        return False
    instance = await db.get(AgentInstance, instance_id)
    project = await load_project(db, instance.project_id) if instance else None
    if await unusable(db, owned, project.settings if project is not None else None):
        return False
    return not hub.is_online(owned.device_id)
