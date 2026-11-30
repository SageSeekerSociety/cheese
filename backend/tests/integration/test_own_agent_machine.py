"""A member's own Claude Code: its session on its owner's machine, its tools in
its execution environment (#2991, #2320).

Its session runs on the computer holding the model connection its owner added
it with, with the login the owner gave the platform there: not on another of
its owner's computers, and never on another member's. What
it runs — the files, the commands — goes to the execution environment its
conversation has, like any agent's, which is its owner's computer only when
that is the environment.
"""

import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.errors import UpstreamUnavailableError
from app.core.sandbox_auth import bind_resource_token, mint_scoped_token
from app.domain.agent import execution
from app.domain.agent.central_provider import CentralChannel
from app.domain.agent.chat_places import ConversationPlaces
from app.domain.agent.device_hub import DeviceOffline
from app.domain.agent.device_provider import DeviceChannel
from app.domain.agent.environment import parse as parse_environment
from app.domain.agent.harness import SessionRef
from app.domain.agent.harness.channel import ScreenSetupError, mint_session_token
from app.domain.agent.owner_provider import OWNER_CHANNEL, OwnerChannel
from app.domain.agent.place import OWN_LOGIN_ID
from app.domain.agent.room.sessions import Live, RoomSessions
from app.domain.agent.session_host.contract import SessionRef as CoreRef
from app.domain.agent.turn_speakers import private_memory_for
from app.domain.agent_instance.models import AgentInstance, OwnAgent
from app.domain.agent_session.services import AgentSessionService
from app.domain.block.adapters import platform_line
from app.domain.delivery.ledger import settle_card
from app.domain.device.login_kind import FIRST_LOGIN
from app.domain.device.models import (
    DeviceClaudeLoginRow,
    DeviceRow,
    ModelCredentialHost,
)
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.identity.actor import Actor
from app.domain.identity.services import IdentityService
from app.domain.machine import session_work as work_lease
from app.domain.project.models import Project
from app.domain.review.archive import close_cards_for_archived_topic
from app.domain.room_task.archive import close_room_tasks
from app.domain.team.services import team_service
from app.domain.topic.models import RoomCleanup, Topic
from app.domain.topic.services import TopicService
from app.domain.user.models import User
from app.domain.user.tokens import digest_token
from tests.integration.conftest import post_project, session_auth_headers
from tests.support.devices import enrollment_team, place_in_project_team
from tests.support.environments import attach_anew
from tests.unit.test_input_reaches_only_a_granted_process import _Host, _Inputs

pytestmark = pytest.mark.anyio


async def _user(db, handle):
    user = await db.scalar(select(User).where(User.username == handle))
    if user is None:
        user = User(
            username=handle,
            email=f"{handle}@example.test",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        db.add(user)
        await db.flush()
    return user


async def _machine(devices, name, owner, project_id=None):
    code = await devices.start(name)
    device = await devices.approve(
        code,
        owner_user_id=owner.id,
        supply=Supply.self_hosted,
        team_id=await enrollment_team(devices, owner.id),
    )
    if project_id is not None:
        await place_in_project_team(
            devices, device.device_id, project_id, actor_user_id=owner.id
        )
    return device.device_id


def _hub(online=lambda device: True):
    async def install(device, argv, **kwargs):
        return {
            "exit": 0,
            "stdout": json.dumps(
                {
                    "state": f"/{device}/state",
                    "workspace": f"/{device}/work",
                    "mcp_servers": [],
                }
            ),
        }

    return SimpleNamespace(
        target=lambda _device: "linux-amd64",
        is_online=online,
        reconnecting=lambda device: False,
        exec=AsyncMock(side_effect=install),
        all_online_screens=lambda: [],
    )


def _executor(target, method, *args, **_kwargs):
    if method == "ping":
        import hashlib

        from app.domain.agent.harness.claude_code.remote_execution import (
            launch,
            runtime,
        )

        return {
            "capabilities": ["prepare"],
            "sandbox": True,
            "protocol_version": runtime.PROTOCOL_VERSION,
            "files": {
                name: hashlib.sha256(value.encode()).hexdigest()
                for name, value in launch.file_sources().items()
            },
        }
    if method == "prepare":
        return target
    if method == "control":
        return {"tasks": []}
    return {"device": target["device_id"]}


async def _own_session(client, *, environment_on):
    """A project whose room works on Alice's computer, and Bob's own Claude
    Code in it, its session on Bob's laptop. ``environment_on`` names whose
    computer the conversation's execution environment is: the room's (Alice's)
    or Bob's laptop, attached to the project. Alice gave the platform a Claude
    Code login on her computer too."""
    project = post_project(client, json={"name": "Own hands"}, owner="alice").json()[
        "data"
    ]
    room = client.post(
        "/topics",
        json={"project_id": project["id"], "title": "Room"},
        headers=session_auth_headers("alice"),
    ).json()["data"]
    project_id, topic_id = uuid.UUID(project["id"]), uuid.UUID(room["id"])
    async with client.test_factory() as db:
        devices = sql_device_service(db)
        alice, bob = await _user(db, "alice"), await _user(db, "bob")
        alices_desk = await _machine(devices, "alices-desk", alice, project_id)
        bobs_laptop = await _machine(devices, "bobs-laptop", bob, project_id)
        instance = AgentInstance(
            project_id=project_id,
            handle=f"own-{uuid.uuid4().hex[:8]}",
            configuration={},
            display_name="bob的 Claude Code",
        )
        db.add(instance)
        await db.flush()
        for machine in (bobs_laptop, alices_desk):
            db.add(
                DeviceClaudeLoginRow(
                    team_id=(await db.get(Project, project_id)).team_id,
                    device_id=machine,
                    installed=True,
                    logged_in=True,
                    auth_method="claude.ai",
                    checked_at=datetime.now(UTC),
                    allowed_models=["sonnet", "opus"],
                )
            )
        await db.flush()
        db.add(
            OwnAgent(
                instance_id=instance.id,
                owner_user_id=bob.id,
                harness="claude-code",
                login_id=bobs_laptop,
            )
        )
        actor = (await IdentityService(db).ensure_room_agent_user(topic_id)).username
        topic = await db.get(Topic, topic_id)
        topic.default_environment = {
            "kind": "self_hosted",
            "device_id": {"alice": alices_desk, "bob": bobs_laptop}[environment_on],
        }
        resource = str(topic.resource_id or topic_id)
        # A session names its agent by the instance's handle, as a turn does.
        session = await AgentSessionService(db).ensure(
            topic_id, instance.handle, harness="claude-code"
        )
        session.runtime_location = {
            "device_id": bobs_laptop,
            "resource_id": resource,
            "channel": OWNER_CHANNEL,
        }
        token = bind_resource_token(
            mint_scoped_token(
                project_id=str(project_id),
                topic_id=str(topic_id),
                agent_handle=actor,
            ),
            resource,
            session_id=str(session.id),
        )
        await db.commit()
    return SimpleNamespace(
        project_id=project_id,
        topic_id=topic_id,
        session_id=session.id,
        token=token,
        bobs_laptop=bobs_laptop,
        alices_desk=alices_desk,
        handle=instance.handle,
    )


def _lease(client, own):
    return client.post(
        f"/topics/{own.topic_id}/sessions/{own.session_id}/work-lease",
        headers={"Authorization": f"Bearer {own.token}"},
        json={"env": {}},
    )


async def test_an_own_agents_tools_run_in_its_environment_not_its_owners_machine(
    client, monkeypatch
):
    own = await _own_session(client, environment_on="alice")
    monkeypatch.setattr(work_lease, "device_hub", _hub())
    monkeypatch.setattr(execution, "call", AsyncMock(side_effect=_executor))

    response = _lease(client, own)

    assert response.status_code == 200, response.text
    assert response.json()["data"]["target"]["device_id"] == own.alices_desk


async def test_an_own_agent_whose_environment_is_its_owners_machine_works_there(
    client, monkeypatch
):
    own = await _own_session(client, environment_on="bob")
    monkeypatch.setattr(work_lease, "device_hub", _hub())
    monkeypatch.setattr(execution, "call", AsyncMock(side_effect=_executor))

    response = _lease(client, own)

    assert response.status_code == 200, response.text
    assert response.json()["data"]["target"]["device_id"] == own.bobs_laptop


async def test_private_memory_is_carried_only_in_its_owners_chat_and_on_their_machine(
    client,
):
    """A turn carries a person's private memory only in that person's private
    chat with the agent. Bob's own Claude Code runs its session on Bob's
    laptop, which Bob reads: in Bob's chat with it, Bob's; in Alice's chat
    with it, nobody's. The room's own agent, on the platform's session host,
    carries the person in whichever private chat it is in. No shared room
    carries anybody's."""
    own = await _own_session(client, environment_on="bob")

    async def given(chat_of: str | None) -> tuple[str | None, str | None]:
        async with client.test_request_factory() as db:
            instances = (
                await db.execute(
                    select(AgentInstance).where(
                        AgentInstance.project_id == own.project_id
                    )
                )
            ).scalars()
            mine = room = None
            for instance in instances:
                carried = await private_memory_for(
                    db, instance.id, private_owner=chat_of
                )
                if instance.handle == own.handle:
                    mine = carried
                else:
                    room = carried
            return mine, room

    assert client.portal.call(given, "bob") == ("bob", "bob")
    assert client.portal.call(given, "alice") == (None, "alice")
    assert client.portal.call(given, None) == (None, None)


async def test_an_own_agents_conversation_starts_on_its_owners_machine(client):
    own = await _own_session(client, environment_on="alice")
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )

    placement = client.portal.call(
        lambda: channel.precheck(
            SessionRef(own.project_id, own.topic_id, own.handle, harness="claude-code"),
            needs_place=False,
        )
    )

    assert placement.machine == own.bobs_laptop


async def test_another_members_machine_is_never_an_own_agents_session_host(client):
    # Alice's computer is online, logged in to Claude Code, and the very one
    # the conversation's tools run on; Bob's laptop is away.
    own = await _own_session(client, environment_on="alice")
    channel = OwnerChannel(
        DeviceChannel(
            hub=_hub(online=lambda device: device == own.alices_desk),
            session_factory=client.test_request_factory,
        )
    )

    with pytest.raises(ScreenSetupError):
        client.portal.call(
            lambda: channel.precheck(
                SessionRef(
                    own.project_id, own.topic_id, own.handle, harness="claude-code"
                ),
                needs_place=False,
            )
        )


async def _bobs_desk(client, own) -> str:
    """Bob's second computer, online with another connection of his: a custom
    model service, which the project allows like any other."""
    async with client.test_factory() as db:
        desk = await _machine(
            sql_device_service(db), "bobs-desk", await _user(db, "bob"), own.project_id
        )
        db.add(
            DeviceClaudeLoginRow(
                device_id=desk,
                team_id=(await db.get(Project, own.project_id)).team_id,
                installed=True,
                logged_in=True,
                auth_method="claude.ai",
                subscription_type="pro",
                checked_at=datetime.now(UTC),
                allowed_models=["sonnet", "opus"],
            )
        )
        await db.commit()
    return desk


def _precheck(client, own, online):
    channel = OwnerChannel(
        DeviceChannel(
            hub=_hub(online=online), session_factory=client.test_request_factory
        )
    )
    return client.portal.call(
        lambda: channel.precheck(
            SessionRef(own.project_id, own.topic_id, own.handle, harness="claude-code"),
            needs_place=False,
        )
    )


async def test_an_own_agents_session_runs_only_where_its_connection_is(client):
    # Bob added his agent with his laptop's login. The laptop is away; his desk
    # is online with another of his connections.
    own = await _own_session(client, environment_on="alice")
    desk = await _bobs_desk(client, own)

    with pytest.raises(ScreenSetupError):
        _precheck(client, own, online=lambda device: device == desk)

    placement = _precheck(client, own, online=lambda device: True)
    assert placement.machine == own.bobs_laptop


async def test_an_own_agent_whose_connection_was_removed_starts_nothing(client):
    own = await _own_session(client, environment_on="alice")
    desk = await _bobs_desk(client, own)
    async with client.test_factory() as db:
        login = await db.get(DeviceClaudeLoginRow, own.bobs_laptop)
        login.revoked_at, login.logged_in = datetime.now(UTC), False
        await db.commit()

    with pytest.raises(ScreenSetupError) as refused:
        _precheck(client, own, online=lambda device: device in (own.bobs_laptop, desk))
    assert str(refused.value), "the room receives a reason for refusing to start"


async def _launch_env(client, own, *, leased_on):
    """The environment Bob's laptop is handed to start his own Claude Code
    with, once its lease is ready on ``leased_on`` and that machine answers."""
    async with client.test_factory() as db:
        row = await AgentSessionService(db).ensure(
            own.topic_id, own.handle, harness="claude-code"
        )
        await attach_anew(
            db,
            row,
            {
                "kind": "device",
                "device_id": leased_on,
                "generation": str(uuid.uuid4()),
                "status": "ready",
                "workspace": "/where/the/executor/holds/it",
                "url": "http://platform/execution",
                "state": "/where/the/executor/keeps/state",
            },
        )
        await db.commit()
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def prepare():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            return precheck.machine, dict(prepared.env)

    return client.portal.call(prepare)


async def _launch_target(client, own, *, leased_on):
    """The execution target Bob's laptop is handed with that environment."""
    _machine, env = await _launch_env(client, own, leased_on=leased_on)
    return json.loads(env["CHEESE_EXECUTION_TARGET"])


async def _on_a_second_login(client, own) -> str:
    """Bob's laptop holds a second login too, and his agent was added with
    that one; the first stays logged in. The second's record id."""
    async with client.test_factory() as db:
        second = DeviceClaudeLoginRow(
            team_id=(await db.get(Project, own.project_id)).team_id,
            device_id=own.bobs_laptop,
            local_id="B7QX",
            installed=True,
            logged_in=True,
            auth_method="claude.ai",
            subscription_type="pro",
            allowed_models=["sonnet", "opus"],
            checked_at=datetime.now(UTC),
        )
        db.add(second)
        await db.flush()
        agent = await db.scalar(
            select(OwnAgent)
            .join(AgentInstance, AgentInstance.id == OwnAgent.instance_id)
            .where(AgentInstance.handle == own.handle)
        )
        agent.login_id = second.id
        await db.commit()
        return second.id


async def test_an_own_session_signs_in_with_the_login_it_was_added_with(
    client, monkeypatch
):
    own = await _own_session(client, environment_on="bob")
    monkeypatch.setattr(execution, "call", AsyncMock(return_value={}))

    machine, env = await _launch_env(client, own, leased_on=own.bobs_laptop)
    assert (machine, env[OWN_LOGIN_ID]) == (own.bobs_laptop, FIRST_LOGIN)

    await _on_a_second_login(client, own)
    machine, env = await _launch_env(client, own, leased_on=own.bobs_laptop)
    assert (machine, env[OWN_LOGIN_ID]) == (own.bobs_laptop, "B7QX")


async def test_an_own_agent_on_a_removed_login_starts_nothing_beside_one_in_use(
    client,
):
    """Its machine's first login is still logged in, but it is not the one
    the agent was added with."""
    own = await _own_session(client, environment_on="alice")
    second = await _on_a_second_login(client, own)
    async with client.test_factory() as db:
        login = await db.get(DeviceClaudeLoginRow, second)
        login.revoked_at, login.logged_in = datetime.now(UTC), False
        await db.commit()

    with pytest.raises(ScreenSetupError) as refused:
        _precheck(client, own, online=lambda device: True)
    assert str(refused.value), "the room receives a reason for refusing to start"


async def test_an_own_session_is_told_when_its_executor_is_on_another_machine(
    client, monkeypatch
):
    # Bob's laptop has no view of a project held elsewhere: it must start the
    # session in a directory of its own, not at a path it does not have.
    own = await _own_session(client, environment_on="alice")
    monkeypatch.setattr(execution, "call", AsyncMock(return_value={}))

    target = await _launch_target(client, own, leased_on=own.alices_desk)

    assert target["workspace"] == "/where/the/executor/holds/it"
    assert target.get("local") and target.get("apart")


async def test_an_own_session_on_its_executors_machine_sees_the_project_there(
    client, monkeypatch
):
    own = await _own_session(client, environment_on="bob")
    monkeypatch.setattr(execution, "call", AsyncMock(return_value={}))

    target = await _launch_target(client, own, leased_on=own.bobs_laptop)

    assert target["workspace"] == "/where/the/executor/holds/it"
    assert target.get("local") and not target.get("apart")


@pytest.mark.parametrize(
    ("environment", "leased", "whole"),
    [
        # The machine holding its subscription, self-hosted: given it whole.
        ("bobs_laptop", True, True),
        # So too before its first tool call has taken the machine.
        ("bobs_laptop", False, True),
        # Another machine whole, not this one.
        ("alices_desk", True, False),
        # A sandbox on the team's devices, placed on this very machine.
        ("team_devices", True, False),
    ],
)
async def test_an_own_session_is_kept_on_its_machine_unless_it_holds_that_machine(
    client, monkeypatch, environment, leased, whole
):
    """Bob's own Claude Code runs on his laptop, which holds his subscription.
    It is kept from the rest of the laptop unless its own session was given
    the laptop whole: its execution environment is that laptop, self-hosted,
    which only an administrator of the laptop's team can choose."""
    own = await _own_session(client, environment_on="bob")
    chosen = (
        {"kind": "sandbox", "spec": "team_devices"}
        if environment == "team_devices"
        else {"kind": "self_hosted", "device_id": getattr(own, environment)}
    )
    async with client.test_factory() as db:
        await AgentSessionService(db).set_environment(
            own.topic_id, own.handle, chosen, chosen_by=None
        )
        await db.commit()
    monkeypatch.setattr(execution, "call", AsyncMock(return_value={}))

    if leased:
        on = own.alices_desk if environment == "alices_desk" else own.bobs_laptop
        target = await _launch_target(client, own, leased_on=on)
    else:
        target = await _unleased_target(client, own)

    assert target.get("local")
    assert bool(target.get("whole_machine")) is whole


@pytest.mark.parametrize("change", ["unbound", "given_to_another_team"])
async def test_an_own_session_whose_machine_left_the_project_holds_it_no_longer(
    client, monkeypatch, change
):
    """Bob's session was given his laptop whole, and his subscription is logged
    in there. Then the laptop is unbound from the team, its Claude Code login
    kept, or it goes to another team. The session's stored environment still
    names the laptop, but no tool of the session can run there any more, so
    its Claude Code is kept from the rest of the laptop like any other."""
    own = await _own_session(client, environment_on="bob")
    async with client.test_factory() as db:
        await AgentSessionService(db).set_environment(
            own.topic_id,
            own.handle,
            {"kind": "self_hosted", "device_id": own.bobs_laptop},
            chosen_by=None,
        )
        await _take_the_laptop_away(db, own, change)
        await db.commit()
    monkeypatch.setattr(execution, "call", AsyncMock(return_value={}))

    target = await _unleased_target(client, own)

    assert target.get("local")
    assert not target.get("whole_machine")


@pytest.mark.parametrize(
    ("moved_to", "ended"),
    [
        # To a sandbox: the process that was kept from nothing ends now.
        ({"kind": "sandbox", "spec": "standard"}, True),
        # To the same machine again: it still holds it, and keeps running.
        ("bobs_laptop", False),
    ],
)
async def test_a_session_moved_off_the_machine_it_held_is_ended_at_once(
    client, monkeypatch, moved_to, ended
):
    """Bob's own Claude Code holds his laptop whole and is mid-turn when an
    administrator moves his session to a sandbox. A message sent to it now
    would reach a process nothing is kept from, so the process ends when the
    move is made, not at the next turn's start; one that keeps the machine
    keeps running, and a kept process of another session is not touched."""
    own = await _own_session(client, environment_on="bob")
    whole = {"local": True, "whole_machine": True}
    screens = [
        SimpleNamespace(
            sid="whole",
            device_id=own.bobs_laptop,
            execution_target={**whole, "session_id": str(own.session_id)},
        ),
        SimpleNamespace(
            sid="other-session",
            device_id=own.bobs_laptop,
            execution_target={**whole, "session_id": str(uuid.uuid4())},
        ),
    ]
    closed = []

    async def close_screen(device_id, sid):
        closed.append(sid)
        return True

    monkeypatch.setattr(
        work_lease,
        "device_hub",
        SimpleNamespace(
            screens_for_topic=lambda key: screens if key == own.topic_id else [],
            close_screen=close_screen,
        ),
    )
    environment = (
        {"kind": "self_hosted", "device_id": getattr(own, moved_to)}
        if isinstance(moved_to, str)
        else moved_to
    )
    async with client.test_factory() as db:
        await work_lease.switch_environment(
            db,
            topic_id=own.topic_id,
            session_id=own.session_id,
            actor=Actor(handle="bob", user_id=None, via="token"),
            environment=parse_environment(environment),
        )

    assert closed == (["whole"] if ended else [])


async def _take_the_laptop_away(db, own, change):
    """Bob's laptop stops being his session's to hold: ``unbound`` from the
    team with its Claude Code login kept (a bare credential host under the
    same id), or ``given_to_another_team``."""
    if change == "unbound":
        # The login stays on the machine, now a bare credential host: its
        # connection record, which an enrolled machine has already.
        if await db.get(ModelCredentialHost, own.bobs_laptop) is None:
            db.add(
                ModelCredentialHost(
                    id=own.bobs_laptop,
                    token_digest=digest_token("bobs-laptop"),
                    name="bobs-laptop",
                )
            )
            await db.flush()
        login = await db.scalar(
            select(DeviceClaudeLoginRow).where(
                DeviceClaudeLoginRow.device_id == own.bobs_laptop
            )
        )
        login.host_id = own.bobs_laptop
        await db.flush()
        await sql_device_service(db)._repo.delete_device(own.bobs_laptop)
    else:
        elsewhere = await _user(db, "carol")
        device = await db.get(DeviceRow, own.bobs_laptop)
        device.team_id = (await team_service(db).ensure_personal_team(elsewhere.id)).id


@pytest.mark.parametrize("change", ["unbound", "given_to_another_team", "sandbox"])
@pytest.mark.parametrize("place", ["room", "task"])
@pytest.mark.parametrize("started", ["holding_it", "before_targets_said"])
async def test_a_process_that_held_its_machine_is_stopped_before_its_next_input(
    client, change, place, started
):
    """Bob's own Claude Code was started holding his laptop whole, and nothing
    there is kept from it. Whatever takes the laptop from its session — the
    laptop unbound with its login kept, given to another team, or the
    session moved to a sandbox — the next input to it, whether a turn or a
    message mid-turn, finds that process stopped and is not delivered to it.
    It is found under the conversation it runs for, a task's own when it
    works a task. A process started before targets said whether it held the
    machine (``local`` alone) ran with nothing kept from it, and is held to
    the same."""
    own = await _own_session(client, environment_on="bob")
    async with client.test_factory() as db:
        await AgentSessionService(db).set_environment(
            own.topic_id,
            own.handle,
            {"kind": "self_hosted", "device_id": own.bobs_laptop},
            chosen_by=None,
        )
        await db.commit()
    inner = uuid.uuid4() if place == "task" else None
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code", inner_id=inner
    )
    screen = SimpleNamespace(
        sid="whole",
        device_id=own.bobs_laptop,
        execution_target={
            "local": True,
            **({"whole_machine": True} if started == "holding_it" else {}),
            "session_id": str(own.session_id),
        },
    )
    closed = []

    async def close_screen(device_id, sid):
        closed.append(sid)
        return True

    hub = SimpleNamespace(
        screens_for_topic=lambda key: (
            [screen] if key == session.conversation_id else []
        ),
        close_screen=close_screen,
    )
    channel = OwnerChannel(
        DeviceChannel(hub=hub, session_factory=client.test_request_factory)
    )

    async def asked() -> bool:
        return await channel.grant_holds(session)

    assert client.portal.call(asked)
    assert closed == []

    async with client.test_factory() as db:
        if change == "sandbox":
            await AgentSessionService(db).set_environment(
                own.topic_id,
                own.handle,
                {"kind": "sandbox", "spec": "standard"},
                chosen_by=None,
            )
        else:
            await _take_the_laptop_away(db, own, change)
        await db.commit()

    assert not client.portal.call(asked)
    assert closed == ["whole"]


async def _unleased_target(client, own):
    """The execution target Bob's laptop is handed before any tool call of
    the session has taken a machine."""
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def prepare():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            return json.loads(prepared.env["CHEESE_EXECUTION_TARGET"])

    return client.portal.call(prepare)


async def test_a_process_its_machine_could_not_be_told_to_stop_gets_no_input_later(
    client,
):
    """The session moved to a sandbox while its laptop was out of reach, so the
    process that held the laptop could not be stopped then. Nothing is
    recorded as stopped: every input after is asked again, and none reaches
    that process while it runs."""
    own = await _own_session(client, environment_on="bob")
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )
    screen = SimpleNamespace(
        sid="whole",
        device_id=own.bobs_laptop,
        execution_target={
            "local": True,
            "whole_machine": True,
            "session_id": str(own.session_id),
        },
    )
    tried = []

    async def unreachable(device_id, sid):
        tried.append(sid)
        raise DeviceOffline(device_id)

    channel = OwnerChannel(
        DeviceChannel(
            hub=SimpleNamespace(
                screens_for_topic=lambda key: [screen] if key == own.topic_id else [],
                close_screen=unreachable,
            ),
            session_factory=client.test_request_factory,
        )
    )
    async with client.test_factory() as db:
        await AgentSessionService(db).set_environment(
            own.topic_id,
            own.handle,
            {"kind": "sandbox", "spec": "standard"},
            chosen_by=None,
        )
        await db.commit()

    async def asked() -> bool:
        return await channel.grant_holds(session)

    assert not client.portal.call(asked)
    assert not client.portal.call(asked)
    assert tried == ["whole", "whole"]


@pytest.mark.parametrize(
    ("change", "holds"),
    [
        (None, True),
        ("sandbox", False),
        ("unbound", False),
        ("given_to_another_team", False),
    ],
)
async def test_a_session_is_told_whether_it_still_holds_its_machine(
    client, change, holds
):
    """Bob's own Claude Code was started holding his laptop whole, and its
    runner asks before each turn whether it still does. The answer is the
    database's: no once the session moved to a sandbox, once the laptop was
    unbound from the team with its login kept, or once it went to another
    team; yes while none of that happened."""
    own = await _own_session(client, environment_on="bob")
    async with client.test_factory() as db:
        await AgentSessionService(db).set_environment(
            own.topic_id,
            own.handle,
            {"kind": "self_hosted", "device_id": own.bobs_laptop},
            chosen_by=None,
        )
        if change == "sandbox":
            await AgentSessionService(db).set_environment(
                own.topic_id,
                own.handle,
                {"kind": "sandbox", "spec": "standard"},
                chosen_by=None,
            )
        elif change is not None:
            await _take_the_laptop_away(db, own, change)
        await db.commit()

    answer = _asked_whether_it_holds(client, own, own.session_id)

    assert answer.status_code == 200, answer.text
    assert answer.json()["data"] == {"holds": holds}


def _credential(own, topic_id, session_id=None) -> str:
    """A session's credential as it is started with (`CentralChannel`): its
    conversation, and the session it was bound to."""
    token = mint_session_token(own.project_id, topic_id, own.handle)
    if session_id is None:
        return token
    return bind_resource_token(token, str(topic_id), session_id=str(session_id))


def _asked_whether_it_holds(client, own, session_id, credential=None):
    token = credential or _credential(own, own.topic_id, own.session_id)
    return client.get(
        f"/topics/{own.topic_id}/sessions/{session_id}/machine-grant",
        params={"machine": own.bobs_laptop},
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.mark.parametrize("credential", ["another_conversation", "no_session"])
async def test_whether_a_session_holds_its_machine_is_told_only_to_that_session(
    client, credential
):
    own = await _own_session(client, environment_on="bob")
    token = (
        _credential(own, uuid.uuid4(), own.session_id)
        if credential == "another_conversation"
        else _credential(own, own.topic_id)
    )

    answer = _asked_whether_it_holds(client, own, own.session_id, token)

    assert answer.status_code == 401


async def test_one_seat_is_not_told_whether_another_seat_holds_its_machine(client):
    """Two seats share the room. Bob's session asks, with its own credential,
    about the other seat's session: it is told nothing about it, and asking
    leaves that session's environment as it was, following the room's
    default."""
    own = await _own_session(client, environment_on="bob")
    async with client.test_factory() as db:
        other = await AgentSessionService(db).ensure(
            own.topic_id, "other-seat", harness="claude-code"
        )
        await db.commit()

    answer = _asked_whether_it_holds(client, own, other.id)

    assert answer.status_code == 401
    async with client.test_factory() as db:
        assert (
            await AgentSessionService(db).environment(own.topic_id, "other-seat")
        ) is None


async def test_asking_whether_a_session_holds_its_machine_changes_nothing(client):
    """Bob's session has no environment of its own yet: it follows the room's
    default, his laptop. Its runner asks whether it holds the laptop and is
    told yes, and the session still has no environment of its own: a change
    of the room's default before its first tool call still reaches it."""
    own = await _own_session(client, environment_on="bob")

    answer = _asked_whether_it_holds(client, own, own.session_id)

    assert answer.status_code == 200, answer.text
    assert answer.json()["data"] == {"holds": True}
    async with client.test_factory() as db:
        assert (
            await AgentSessionService(db).environment(own.topic_id, own.handle)
        ) is None


@pytest.mark.parametrize("unreachable", [DeviceOffline, TimeoutError])
async def test_a_seat_hears_its_message_whatever_another_seats_process_holds(
    client, unreachable
):
    """Two seats share the room. Another seat's process was started holding
    Alice's desk whole, its session has since moved to a sandbox, and the desk
    cannot be reached to stop it. A message for Bob's own Claude Code, whose
    process holds nothing it could lose, reaches it all the same, and his seat
    stays attached: the other seat's process is that seat's to settle."""
    own = await _own_session(client, environment_on="bob")
    async with client.test_factory() as db:
        other = await AgentSessionService(db).ensure(
            own.topic_id, "other-seat", harness="claude-code"
        )
        await AgentSessionService(db).set_environment(
            own.topic_id,
            "other-seat",
            {"kind": "sandbox", "spec": "standard"},
            chosen_by=None,
        )
        await db.commit()
    screens = [
        SimpleNamespace(
            sid="bobs",
            device_id=own.bobs_laptop,
            execution_target={
                "local": True,
                "whole_machine": False,
                "session_id": str(own.session_id),
            },
        ),
        SimpleNamespace(
            sid="other",
            device_id=own.alices_desk,
            execution_target={
                "local": True,
                "whole_machine": True,
                "session_id": str(other.id),
            },
        ),
    ]

    async def cannot_stop(device_id, sid):
        raise unreachable(device_id)

    channel = OwnerChannel(
        DeviceChannel(
            hub=SimpleNamespace(
                screens_for_topic=lambda key: screens if key == own.topic_id else [],
                close_screen=cannot_stop,
            ),
            session_factory=client.test_request_factory,
        )
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )
    host, inputs = _Host(), _Inputs()
    runtime = RoomSessions(channel, "claude-code", host)
    seat = (own.topic_id, own.handle)
    live = Live(session, CoreRef("claude-code", "bobs"), own.handle, "conversation")
    runtime.live[seat] = live
    runtime.work[seat] = uuid.uuid4()

    async def steer() -> bool:
        return await runtime.steer(
            own.topic_id,
            "one more thing",
            register_input=inputs,
            agent_handle=own.handle,
        )

    assert client.portal.call(steer)
    assert host.heard == [("bobs", "one more thing")]
    assert inputs.withdrawn == []
    assert runtime.live.get(seat) is live


async def test_a_seat_hears_its_message_beside_a_screen_whose_session_is_gone(client):
    """Another seat's process was started holding Alice's desk whole, and its
    session row has since gone (the conversation was archived and taken up
    again) while the desk, offline, still lists its screen. A message for
    Bob's own Claude Code, whose process holds nothing it could lose, reaches
    it, and nothing tries to stop the other seat's screen for it."""
    own = await _own_session(client, environment_on="bob")
    screens = [
        SimpleNamespace(
            sid="bobs",
            device_id=own.bobs_laptop,
            agent_handle=own.handle,
            execution_target={
                "local": True,
                "whole_machine": False,
                "session_id": str(own.session_id),
            },
        ),
        SimpleNamespace(
            sid="gone",
            device_id=own.alices_desk,
            agent_handle="other-seat",
            execution_target={
                "local": True,
                "whole_machine": True,
                "session_id": str(uuid.uuid4()),
            },
        ),
    ]
    tried = []

    async def offline(device_id, sid):
        tried.append(sid)
        raise DeviceOffline(device_id)

    channel = OwnerChannel(
        DeviceChannel(
            hub=SimpleNamespace(
                screens_for_topic=lambda key: screens if key == own.topic_id else [],
                close_screen=offline,
            ),
            session_factory=client.test_request_factory,
        )
    )
    host, inputs, runtime, seat, live = _bobs_room(own, channel)

    assert client.portal.call(_steered(runtime, own, inputs))
    assert host.heard == [("bobs", "one more thing")]
    assert tried == []
    assert runtime.live.get(seat) is live


@pytest.mark.parametrize("record", ["none", "names_no_session"])
async def test_a_process_the_platform_holds_no_record_of_takes_no_words(client, record):
    """Bob's own Claude Code is mid-turn on his laptop, but the platform holds
    no record of what its process was started with: its laptop is
    reconnecting and lists no screen for it, or its screen was started by a
    release whose target named no session, before its runner asked before
    each turn. Words said to it now are not given to it: they wait for the
    next turn, which starts a process the platform knows."""
    own = await _own_session(client, environment_on="bob")
    screens = (
        []
        if record == "none"
        else [
            SimpleNamespace(
                sid="bobs",
                device_id=own.bobs_laptop,
                agent_handle=own.handle,
                execution_target={"local": True},
            )
        ]
    )
    closed = []

    async def close_screen(device_id, sid):
        closed.append(sid)
        return True

    channel = OwnerChannel(
        DeviceChannel(
            hub=SimpleNamespace(
                screens_for_topic=lambda key: screens if key == own.topic_id else [],
                close_screen=close_screen,
            ),
            session_factory=client.test_request_factory,
        )
    )
    host, inputs, runtime, seat, _live = _bobs_room(own, channel)

    assert not client.portal.call(_steered(runtime, own, inputs))
    assert host.heard == []
    assert len(inputs.withdrawn) == 1
    assert seat not in runtime.live
    assert closed == ([] if record == "none" else ["bobs"])


async def _private_chat_target(client, own):
    """The execution target Bob's own Claude Code is started with in a
    private chat, whose turns take no machine (``needs_place=False``): its
    scratch is the chat's container on the session host, which the platform
    starts there first."""
    hub = _hub()
    hub.exec = AsyncMock(return_value={"exit": 0, "stdout": '{"taken": []}'})
    channel = OwnerChannel(
        DeviceChannel(hub=hub, session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def prepare():
        precheck = await channel.precheck(session, needs_place=False)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            return json.loads(prepared.env["CHEESE_EXECUTION_TARGET"])

    return client.portal.call(prepare)


async def test_an_own_agent_in_a_private_chat_hears_each_message(client, monkeypatch):
    """Bob talks with his own Claude Code in a private chat. Its process runs
    on his laptop kept to its own seat, and its commands in the chat's scratch
    container on the session host, so it has nothing a move could take from
    it: each message he sends reaches that process, and the process keeps
    running."""
    monkeypatch.setattr(settings, "agent_session_device_id", "session-host")
    own = await _own_session(client, environment_on="bob")
    target = await _private_chat_target(client, own)
    screen = SimpleNamespace(
        sid="private",
        device_id=own.bobs_laptop,
        agent_handle=own.handle,
        execution_target=target,
    )
    closed = []

    async def close_screen(device_id, sid):
        closed.append(sid)
        return True

    channel = OwnerChannel(
        DeviceChannel(
            hub=SimpleNamespace(
                screens_for_topic=lambda key: [screen] if key == own.topic_id else [],
                close_screen=close_screen,
            ),
            session_factory=client.test_request_factory,
        )
    )
    host, inputs, runtime, seat, live = _bobs_room(own, channel)

    assert client.portal.call(_steered(runtime, own, inputs))
    assert host.heard == [("bobs", "one more thing")]
    assert inputs.withdrawn == []
    assert closed == []
    assert runtime.live.get(seat) is live


def _bobs_room(own, channel):
    """Bob's seat in the room, its process mid-turn."""
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )
    host, inputs = _Host(), _Inputs()
    runtime = RoomSessions(channel, "claude-code", host)
    seat = (own.topic_id, own.handle)
    live = Live(session, CoreRef("claude-code", "bobs"), own.handle, "conversation")
    runtime.live[seat] = live
    runtime.work[seat] = uuid.uuid4()
    return host, inputs, runtime, seat, live


def _steered(runtime, own, inputs):
    async def steer() -> bool:
        return await runtime.steer(
            own.topic_id,
            "one more thing",
            register_input=inputs,
            agent_handle=own.handle,
        )

    return steer


async def test_a_move_its_old_process_was_not_confirmed_off_leaves_the_session_put(
    client, monkeypatch
):
    """Bob's own Claude Code holds his laptop whole when an administrator moves
    his session to a sandbox, and the laptop, reached, does not confirm that
    the process stopped. The administrator is told the move did not happen,
    and it did not: the session is still on the laptop, to be moved again."""
    own = await _own_session(client, environment_on="bob")
    laptop = {"kind": "self_hosted", "device_id": own.bobs_laptop}
    async with client.test_factory() as db:
        await AgentSessionService(db).set_environment(
            own.topic_id, own.handle, laptop, chosen_by=None
        )
        await db.commit()
    screen = SimpleNamespace(
        sid="whole",
        device_id=own.bobs_laptop,
        agent_handle=own.handle,
        execution_target={
            "local": True,
            "whole_machine": True,
            "session_id": str(own.session_id),
        },
    )

    async def unconfirmed(device_id, sid):
        raise TimeoutError

    monkeypatch.setattr(
        work_lease,
        "device_hub",
        SimpleNamespace(
            screens_for_topic=lambda key: [screen] if key == own.topic_id else [],
            close_screen=unconfirmed,
        ),
    )

    with pytest.raises(UpstreamUnavailableError):
        async with client.test_factory() as db:
            await work_lease.switch_environment(
                db,
                topic_id=own.topic_id,
                session_id=own.session_id,
                actor=Actor(handle="bob", user_id=None, via="token"),
                environment=parse_environment({"kind": "sandbox", "spec": "standard"}),
            )

    async with client.test_factory() as db:
        stored = await AgentSessionService(db).environment(own.topic_id, own.handle)
    assert stored is not None and stored.environment == laptop


async def test_a_move_off_a_machine_that_is_offline_happens_and_its_old_process_gets_no_turn(
    client, monkeypatch
):
    """Bob's laptop is offline, perhaps for good, when an administrator moves
    his session off it to a sandbox. The move happens: refusing it would keep
    the session on a dead laptop. The process left on the laptop, if it still
    runs, starts no turn: its runner asks before each one and is told the
    session no longer holds the laptop, and no message reaches it once the
    laptop is back."""
    own = await _own_session(client, environment_on="bob")
    laptop = {"kind": "self_hosted", "device_id": own.bobs_laptop}
    async with client.test_factory() as db:
        await AgentSessionService(db).set_environment(
            own.topic_id, own.handle, laptop, chosen_by=None
        )
        await db.commit()
    screen = SimpleNamespace(
        sid="whole",
        device_id=own.bobs_laptop,
        agent_handle=own.handle,
        execution_target={
            "local": True,
            "whole_machine": True,
            "session_id": str(own.session_id),
        },
    )

    async def offline(device_id, sid):
        raise DeviceOffline(device_id)

    hub = SimpleNamespace(
        screens_for_topic=lambda key: [screen] if key == own.topic_id else [],
        close_screen=offline,
    )
    monkeypatch.setattr(work_lease, "device_hub", hub)

    async with client.test_factory() as db:
        await work_lease.switch_environment(
            db,
            topic_id=own.topic_id,
            session_id=own.session_id,
            actor=Actor(handle="bob", user_id=None, via="token"),
            environment=parse_environment({"kind": "sandbox", "spec": "standard"}),
        )

    async with client.test_factory() as db:
        stored = await AgentSessionService(db).environment(own.topic_id, own.handle)
    assert stored is not None and stored.environment["kind"] == "sandbox"
    answer = _asked_whether_it_holds(client, own, own.session_id)
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"] == {"holds": False}
    channel = OwnerChannel(
        DeviceChannel(hub=hub, session_factory=client.test_request_factory)
    )
    host, inputs, runtime, seat, _live = _bobs_room(own, channel)
    assert not client.portal.call(_steered(runtime, own, inputs))
    assert host.heard == []


async def test_a_conversation_left_on_another_computer_is_not_resumed_and_the_room_is_told(
    client, monkeypatch
):
    """Bob's own Claude Code ran on the platform's computer (the project's
    model) and now runs on his laptop (his own login). Its conversation stayed
    on the platform's computer: the start on the laptop continues nothing of
    it, no later start takes it up, and the room is told that its teammate
    begins a new conversation, once."""
    own = await _own_session(client, environment_on="alice")
    monkeypatch.setattr(settings, "agent_session_device_id", "platform-host")
    async with client.test_factory() as db:
        sessions = AgentSessionService(db)
        await sessions.remember(
            conversation_id=own.topic_id,
            agent_handle=own.handle,
            resume_token="conversation-1",
            harness="claude-code",
            generation=0,
        )
        row = await sessions.ensure(own.topic_id, own.handle, harness="claude-code")
        row.runtime_location = {
            **row.runtime_location,
            "device_id": "platform-host",
            "channel": "central",
        }
        await db.commit()
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def start():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            return prepared

    async def continued():
        async with client.test_factory() as db:
            return await AgentSessionService(db).continuation(
                own.topic_id, own.handle, harness="claude-code", generation=0
            )

    first = client.portal.call(start)

    assert first.device_id == own.bobs_laptop
    assert client.portal.call(continued).resume is None
    blocks = client.get(
        f"/topics/{own.topic_id}/blocks", headers=session_auth_headers("alice")
    ).json()["data"]["data"]
    told = [
        b
        for b in blocks
        if (b.get("meta") or {}).get("event_type") == "conversation_not_carried"
    ]
    assert len(told) == 1, blocks
    assert told[0]["meta"]["seat"] == own.handle
    # The start itself takes up nothing of it.
    assert first.retired == "conversation-1"
    # Started again on the laptop, it is where its conversation is now.
    assert client.portal.call(start).retired is None


async def _ran_on(client, own, *, token: str, device: str, channel: str) -> None:
    """Bob's own Claude Code last ran conversation ``token`` on ``device``."""
    async with client.test_factory() as db:
        sessions = AgentSessionService(db)
        await sessions.remember(
            conversation_id=own.topic_id,
            agent_handle=own.handle,
            resume_token=token,
            harness="claude-code",
            generation=0,
        )
        row = await sessions.ensure(own.topic_id, own.handle, harness="claude-code")
        row.runtime_location = {
            **(row.runtime_location or {}),
            "device_id": device,
            "resource_id": str(own.topic_id),
            "channel": channel,
        }
        await db.commit()


def _not_carried(client, own) -> list[dict]:
    blocks = client.get(
        f"/topics/{own.topic_id}/blocks", headers=session_auth_headers("alice")
    ).json()["data"]["data"]
    return [
        b
        for b in blocks
        if (b.get("meta") or {}).get("event_type") == "conversation_not_carried"
    ]


async def _row(client, own):
    async with client.test_factory() as db:
        return await AgentSessionService(db).ensure(
            own.topic_id, own.handle, harness="claude-code"
        )


def _start_owned(client, own, channel):
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def start():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            return prepared

    return client.portal.call(start)


async def test_a_conversation_recorded_while_the_session_waited_for_its_host_is_the_one_left(
    client,
):
    """While a session is being placed on Bob's laptop, a turn still on the
    computer it left records the conversation it got to. That conversation is
    the one left behind: the start does not take it up, it is given up, and
    the room is told once."""
    own = await _own_session(client, environment_on="alice")
    await _ran_on(
        client, own, token="before-report", device="previous-host", channel="owner"
    )

    class Reported(OwnerChannel):
        reports = False

        async def _wait_for_session_host(self, host, session):
            await super()._wait_for_session_host(host, session)
            if self.reports:
                async with client.test_request_factory() as db:
                    await AgentSessionService(db).remember(
                        conversation_id=own.topic_id,
                        agent_handle=own.handle,
                        resume_token="reported-meanwhile",
                        harness="claude-code",
                        generation=0,
                    )
                    await db.commit()

    channel = Reported(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def start():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        channel.reports = True
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            return prepared

    prepared = client.portal.call(start)

    assert prepared.retired == "reported-meanwhile"
    row = await _row(client, own)
    assert row.resume_token == "reported-meanwhile"
    assert row.abandoned_at is not None
    assert len(_not_carried(client, own)) == 1


async def test_a_start_that_fails_on_the_new_computer_leaves_the_conversation_and_the_room_alone(
    client,
):
    """Bob's login logs out between the turn's check and its start: nothing
    started on his laptop, so the conversation on the computer it left is not
    given up and the room is not told it started a new one. The next start
    that does begin there is the move, and the room hears of it then."""
    own = await _own_session(client, environment_on="alice")
    await _ran_on(
        client, own, token="original", device="previous-host", channel="owner"
    )
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def logged_out_meanwhile():
        precheck = await channel.precheck(session, needs_place=True)
        async with client.test_request_factory() as db:
            login = await db.get(DeviceClaudeLoginRow, own.bobs_laptop)
            login.logged_in = False
            await db.commit()
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ):
            pytest.fail("a logged-out login starts nothing")

    with pytest.raises(ScreenSetupError):
        client.portal.call(logged_out_meanwhile)

    row = await _row(client, own)
    assert row.abandoned_at is None
    assert _not_carried(client, own) == []

    async with client.test_factory() as db:
        login = await db.get(DeviceClaudeLoginRow, own.bobs_laptop)
        login.logged_in = True
        await db.commit()
    assert _start_owned(client, own, channel).retired == "original"
    assert (await _row(client, own)).abandoned_at is not None
    assert len(_not_carried(client, own)) == 1


async def _reopened(client, own, monkeypatch) -> None:
    """The room was archived, its cleanup took its home away, and it was
    reopened: a new generation of the room."""
    monkeypatch.setattr(settings, "topic_archive_cleanup_delay_s", 0)
    async with client.test_factory() as db:
        topics = TopicService(db)
        await topics.archive(
            own.topic_id,
            by="alice",
            settle_card=settle_card,
            cards=close_cards_for_archived_topic,
            close_tasks=close_room_tasks,
            events=platform_line,
        )
        room = await db.get(Topic, own.topic_id)
        (await db.get(RoomCleanup, room.cleanup_id)).state = "claimed"
        await topics.unarchive(
            own.topic_id,
            by="alice",
            sessions=AgentSessionService(db),
            events=platform_line,
        )
        await db.commit()


async def test_a_reopened_room_tells_the_room_its_teammate_starts_a_new_conversation(
    client, monkeypatch
):
    """Reopened after its home was cleaned up, the room is a new generation,
    and the conversation Bob's own Claude Code had in the old one is not where
    it starts: it begins a new one, and the room is told it was reopened."""
    own = await _own_session(client, environment_on="alice")
    await _ran_on(
        client, own, token="before-archive", device=own.bobs_laptop, channel="owner"
    )
    await _reopened(client, own, monkeypatch)
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )

    assert _start_owned(client, own, channel).retired == "before-archive"
    told = _not_carried(client, own)
    assert len(told) == 1, told
    assert told[0]["meta"]["i18n"]["content"]["key"] == "conversationNotCarriedReopened"


async def test_a_reopened_rooms_session_does_not_wait_for_the_computer_it_ran_on(
    client, monkeypatch
):
    """The room's session ran on the deployment's old session host; the room
    was reopened, and the deployment's session host is another computer now.
    The old one is away: the session starts on the new one, as any new
    session would, rather than waiting for the old one and failing."""
    own = await _own_session(client, environment_on="alice")
    async with client.test_factory() as db:
        row = await AgentSessionService(db).ensure(
            own.topic_id, own.handle, harness="claude-code"
        )
        row.runtime_location = {
            "device_id": "old-session-host",
            "resource_id": str(own.topic_id),
            # The project's model's channel (`compute`), which this test starts.
            "channel": "device",
            "runtime": {"state": "/old/state", "agent_handle": own.handle},
        }
        await db.commit()
    await _reopened(client, own, monkeypatch)
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")
    channel = CentralChannel(
        DeviceChannel(
            hub=_hub(online=lambda device: device != "old-session-host"),
            session_factory=client.test_request_factory,
            reconnect_grace_s=0,
        )
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    placement = client.portal.call(lambda: channel.precheck(session, needs_place=False))

    assert placement.machine == "new-session-host"


async def _runner_reports(client, own, seat: str, token: str) -> None:
    """A runner of Bob's own Claude Code, authoring as ``seat``, reports the
    conversation it is on, the way every session's report is recorded
    (`chat_places`)."""

    class _Places(ConversationPlaces):
        _sessions = client.test_request_factory
        live = SimpleNamespace(dead_sessions=set())

    await _Places()._save_session_pointer(
        own.topic_id, token, agent_handle=seat, harness="claude-code"
    )


async def test_a_conversation_recorded_while_the_session_starts_is_the_one_left(client):
    """The new place is recorded, and while the session starts on Bob's laptop
    the computer it left records the conversation it got to. That one stays
    behind too: it is given up once the session has started, and the room is
    told once."""
    own = await _own_session(client, environment_on="alice")
    await _ran_on(client, own, token="before", device="previous-host", channel="owner")
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def start():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            # Its runner there reports the conversation it got to, as a
            # session reports its own (`chat_places`).
            await _runner_reports(
                client, own, prepared.agent_handle, "reported-while-starting"
            )
            return prepared

    prepared = client.portal.call(start)

    row = await _row(client, own)
    assert row.resume_token == "before"
    assert row.abandoned_at is not None
    assert len(_not_carried(client, own)) == 1
    async with client.test_factory() as db:
        assert (
            await AgentSessionService(db).continuation(
                own.topic_id, own.handle, harness="claude-code", generation=0
            )
        ).resume is None
    # Started on the laptop on a new conversation, as the start records it,
    # its runner's report is recorded.
    client.portal.call(
        lambda: channel.record_started(
            session, "new-on-the-laptop", offered=None, retired="before"
        )
    )
    client.portal.call(
        _runner_reports, client, own, prepared.agent_handle, "new-on-the-laptop"
    )
    assert (await _row(client, own)).resume_token == "new-on-the-laptop"


async def test_a_room_reopened_after_a_failed_move_still_knows_where_its_conversation_is(
    client, monkeypatch
):
    """A start on Bob's laptop failed while the conversation was on another
    computer; then the room was archived, cleaned up and reopened. The next
    start on the laptop is still a move from that other computer, and the room
    is told so, not that it was reopened on the same one."""
    own = await _own_session(client, environment_on="alice")
    await _ran_on(
        client, own, token="original", device="previous-host", channel="owner"
    )
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def fails():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ):
            raise ConnectionError("the laptop went away before the session started")

    with pytest.raises(ConnectionError):
        client.portal.call(fails)
    await _reopened(client, own, monkeypatch)

    assert _start_owned(client, own, channel).retired == "original"
    told = _not_carried(client, own)
    assert len(told) == 1, told
    assert told[0]["meta"]["i18n"]["content"]["key"] == "conversationNotCarried"


async def test_a_report_from_a_runner_the_platform_did_not_start_names_nothing(client):
    """While the session is placed on Bob's laptop, the computer it left
    reports a conversation of its own, and the start on the laptop fails. The
    room's conversation is still the one the platform named: a runner the
    platform did not start at the session's place does not change it, and the
    next start is the same move with that conversation."""
    own = await _own_session(client, environment_on="alice")
    await _ran_on(client, own, token="before", device="previous-host", channel="owner")
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    seats: list[str] = []

    async def fails():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            seats.append(prepared.agent_handle)
            await _runner_reports(client, own, prepared.agent_handle, "its-own")
            raise ConnectionError("the laptop went away before the session started")

    with pytest.raises(ConnectionError):
        client.portal.call(fails)
    seat = (await _row(client, own)).runtime_location
    # Later still, after the failure was handled, it reports again.
    client.portal.call(_runner_reports, client, own, seats[0], "its-own-later")

    row = await _row(client, own)
    assert row.resume_token == "before"
    assert row.runtime_location.get("conversation_on") == seat.get("conversation_on")
    assert _not_carried(client, own) == []
    assert _start_owned(client, own, channel).retired == "before"


async def test_a_runner_left_over_on_the_new_computer_does_not_name_the_conversation(
    client,
):
    """Bob's laptop still runs the seat's runner from an earlier stay, and it
    replays the conversation it was on while the session is being placed
    there again. That conversation is not the room's: the move ends the one the
    platform named, and the room is told."""
    own = await _own_session(client, environment_on="alice")
    await _ran_on(client, own, token="named", device="previous-host", channel="owner")
    channel = OwnerChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def start():
        precheck = await channel.precheck(session, needs_place=True)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            await _runner_reports(
                client, own, prepared.agent_handle, "from-an-earlier-stay"
            )
            return prepared

    assert client.portal.call(start).retired == "named"
    row = await _row(client, own)
    assert row.resume_token == "named"
    assert row.abandoned_at is not None
    assert len(_not_carried(client, own)) == 1
