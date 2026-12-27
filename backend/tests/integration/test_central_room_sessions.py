"""Session placement survives storage while execution stays on the room machine."""

import asyncio
import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import text

from app import device_connection_app
from app.api.deps import get_chat_service
from app.core.config import settings
from app.core.db import get_db
from app.core.device_failures import DeviceCallError
from app.core.sandbox_auth import (
    bind_resource_token,
    mint_scoped_token,
    scoped_token_claims,
)
from app.domain.agent import device_link, execution, machine_launcher
from app.domain.agent.central_provider import CentralChannel
from app.domain.agent.device_hub import device_hub
from app.domain.agent.device_provider import DeviceChannel
from app.domain.agent.harness import (
    CLAUDE_CODE,
    CODEX,
    HARNESSES,
    PI,
    SessionRef,
    harness_for,
)
from app.domain.agent.harness.channel import (
    Placement,
    ScreenSetupError,
    mint_session_token,
)
from app.domain.agent.harness.claude_code import ClaudeLaunch
from app.domain.agent.harness.claude_code.bundle import build
from app.domain.agent.harness.claude_code.cli import LAUNCH_ARGS
from app.domain.agent.harness.driven import lifecycle
from app.domain.agent.harness.driven.runner import LONG_POLL, socket_path
from app.domain.agent.launch import MachinePlace
from app.domain.agent.room.sessions import RoomSessions
from app.domain.agent.session_host.host import SessionHost
from app.domain.agent_session import attachment as attachments
from app.domain.agent_session.services import AgentSessionService
from app.domain.topic.models import Topic
from app.domain.topic.services import TopicService
from app.domain.topic_membership.services import TopicMemberService
from app.main import app as fastapi_app
from tests.integration.conftest import open_task, post_project, session_auth_headers
from tests.integration.test_archive_retires_storage import _seed_device
from tests.pinned_claude import claude_binary
from tests.support import machine_path, wire
from tests.support.environments import attach_anew, remember_place
from tests.support.hang import HANG_S
from tests.unit.test_device_provider import FakeHub

AGENT = "agent"


def ref(project, topic, agent=AGENT):
    """A session key, which is what a place is recorded under."""
    return SessionRef(project, topic, agent, harness="claude-code")


async def place_session(db, topic, resource, target, *, agent=AGENT, machine="center"):
    """Put one session of this room on a machine, hands and process both."""
    await remember_place(
        db,
        conversation_id=topic,
        agent_handle=agent,
        environment=target,
        runtime_location={
            "device_id": machine,
            "resource_id": str(resource),
            "channel": "device",
        },
        harness=harness_for(None),
    )


async def session_credential(factory, project, topic, resource, *, agent=AGENT):
    """What a turn of the room's session ``agent`` presents to the executor
    route: a credential naming its session and the generation it is attached
    under (none while it is attached to nothing)."""
    async with factory() as db:
        row = await AgentSessionService(db).latest(topic, agent)
        assert row is not None
        held = await attachments.attachment_of(db, row.id)
    return bind_resource_token(
        mint_scoped_token(
            project_id=str(project), topic_id=str(topic), resource_id=str(resource)
        ),
        str(resource),
        session_id=str(row.id),
        lease_generation=held.generation if held is not None else None,
    )


async def session_place(factory, topic, agent=AGENT, harness="claude-code"):
    async with factory() as db:
        return await AgentSessionService(db).place(topic, agent, harness=harness)


@pytest.mark.anyio
async def test_execution_survives_an_unrelated_room_column_rename(
    client, room, monkeypatch
):
    project, topic = room
    async with client.test_factory() as db:
        stored = await db.get(Topic, topic)
        resource = stored.resource_id or topic
        await place_session(
            db, topic, resource, {"kind": "device", "device_id": "executor"}
        )
        await db.commit()
        await db.execute(
            text("ALTER TABLE topics RENAME COLUMN title TO retired_title")
        )
        await db.commit()
        try:
            call = AsyncMock(return_value={"content": "still running"})
            monkeypatch.setattr(execution, "call", call)
            token = await session_credential(
                client.test_factory, project, topic, resource
            )
            response = client.post(
                f"/topics/{topic}/execution/{resource}",
                headers={"Authorization": f"Bearer {token}"},
                json={"method": "ping"},
            )
            assert response.status_code == 200, response.text
            assert response.json() == {"content": "still running"}
        finally:
            await db.execute(
                text("ALTER TABLE topics RENAME COLUMN retired_title TO title")
            )
            await db.commit()


@pytest.fixture
async def room(client):
    project = post_project(client, json={"name": "Central"}, owner="alice").json()[
        "data"
    ]
    topic = client.post(
        "/topics",
        json={"project_id": project["id"], "title": "Work"},
        headers=session_auth_headers("alice"),
    ).json()["data"]
    made = client.post(f"/projects/{project['id']}/agents", json={"handle": AGENT})
    assert made.status_code == 200, made.text
    project_id = uuid.UUID(project["id"])
    async with client.test_factory() as db:
        await _seed_device(db, "executor", project_id=project_id)
        await db.commit()
    return project_id, uuid.UUID(topic["id"])


def channel(client, monkeypatch):
    monkeypatch.setattr(settings, "agent_session_device_id", "center")

    async def runner(device, state, method, params, **_):
        if method == "ping":
            # A runner of this release that is up: its session, that it holds
            # a read, and the protocol it reports in.
            return {
                "alive": True,
                "session_id": "s1",
                "capabilities": [LONG_POLL],
                "lifecycle": lifecycle.PROTOCOL,
            }
        return {"generation": "fixture", "entries": {}}

    hub: Any = SimpleNamespace(
        target=lambda _device: "linux-amd64",
        is_online=lambda device: device in {"center", "executor"},
        call_executor=AsyncMock(side_effect=runner),
        exec=AsyncMock(
            return_value={
                "exit": 0,
                "stdout": json.dumps(INSTALLED),
            }
        ),
    )
    # No test here reconnects a host it took offline, so the grace a real start
    # gives a reloading connector would only be waited out.
    executor = DeviceChannel(
        hub=hub, session_factory=client.test_request_factory, reconnect_grace_s=0.1
    )
    executor.precheck = AsyncMock(
        return_value=Placement("executor", 1, "agent", rented=True)
    )
    executor._device_api_base = AsyncMock(return_value="http://execution-api")
    central: Any = CentralChannel(executor)
    central._device_api_base = AsyncMock(return_value="http://central-api")
    central._ensure_screen = AsyncMock(
        return_value=SimpleNamespace(device_id="center", sid="s1")
    )
    return central


def sessions(central, harness=CLAUDE_CODE) -> RoomSessions:
    """A room's sessions of ``harness`` over ``central``, on a session core
    whose screens are the channel's own."""
    host = SessionHost(
        central._hub, screens=central, session_factory=central._session_factory
    )
    return RoomSessions(central, harness, host)


# What the executor installation reports about itself. ``state`` is where it put
# the executor: the placement carries that answer rather than deriving it, so
# the process that reaches the executor later — released separately from the one
# that installs it — cannot disagree about it. See `agent.execution`.
INSTALLED = {
    "workspace": "/project",
    "mcp_servers": [],
    "state": "/room/.cheese/executor",
}


@pytest.mark.anyio
async def test_commits_use_the_authenticated_teammate_not_the_room_identity(
    client, room, monkeypatch, tmp_path
):
    from app.domain.identity.services import IdentityService

    project, topic = room
    async with client.test_factory() as db:
        actor = await IdentityService(db).ensure_agent_user(handle="other-teammate")
        actor_id = actor.id
        await db.commit()
    central = channel(client, monkeypatch)

    async def exercise():
        async with central.prepare_session(
            session=ref(project, topic),
            token=mint_scoped_token(
                project_id=str(project),
                topic_id=str(topic),
                agent_handle="other-teammate",
            ),
            env={},
            precheck=Placement("executor", 1, "room-stand-in", rented=True),
        ) as prepared:
            assert prepared.agent_handle == "other-teammate"
            assert prepared.agent_user_id == actor_id
            captured = machine_launcher.screen_env(
                MachinePlace(
                    home=str(tmp_path),
                    workdir=str(tmp_path),
                    store="",
                    state="",
                    api_base="http://fixture",
                    project_id=str(project),
                    topic_id=str(topic),
                    agent_handle=prepared.agent_handle,
                ),
                token=prepared.token,
            )
        assert captured["CHEESE_AUTHOR"] == "other-teammate"
        # The session's shell as the launch script leaves it for the agent, on
        # a machine with no git identity of its own.
        script = machine_launcher.launch_script(command="true")
        start = script.index('SEATD="$HOME/.cheese/seats/')
        end = script.index('cat > "$HOME/.cheese/cheese-environment.py"')
        home = tmp_path / "home"
        home.mkdir()
        (home / ".gitconfig").write_text("[user]\n\tuseConfigOnly = true\n")
        env = {
            **os.environ,
            **captured,
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_COMMITTER_NAME": "fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.test",
        }
        subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
        subprocess.run(
            [
                "sh",
                "-c",
                script[start:end]
                + 'git -C "$1" -c core.hooksPath=/dev/null -c commit.gpgsign=false '
                "commit --allow-empty -m Fixture",
                "sh",
                str(tmp_path),
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        result = subprocess.run(
            ["git", "-C", str(tmp_path), "show", "-s", "--format=%an <%ae>"],
            check=True,
            capture_output=True,
            text=True,
        )
        assert (
            result.stdout.strip()
            == "other-teammate <other-teammate@agent.cheese.local>"
        )

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_codex_placement_recovers_only_as_codex(client, room, monkeypatch):
    project, topic = room
    central = channel(client, monkeypatch)

    async def exercise():
        central._hub.exec.side_effect = [
            {
                "exit": 0,
                "stdout": json.dumps(
                    {
                        "thread_id": "codex-thread",
                        "alive": True,
                        "capabilities": [LONG_POLL],
                    }
                ),
            },
        ]
        codex = sessions(central, CODEX)
        session = SessionRef(project, topic, AGENT, harness=CODEX)
        actual_agent = (await central.precheck(session, needs_place=True)).agent_handle
        live = await codex.ensure(
            session, system_prompt="shared system", model="fixture", acting=actual_agent
        )
        assert live.conversation == "codex-thread"
        place = await session_place(client.test_request_factory, topic, AGENT, CODEX)
        assert place is not None
        assert place.runtime == {
            "harness": CODEX,
            "agent_handle": actual_agent,
            "state": live.ref.state,
        }
        assert place.lease is None
        central._hub.call_executor.side_effect = None
        central._hub.call_executor.return_value = {
            "thread_id": "codex-thread",
            "alive": True,
            "capabilities": [LONG_POLL],
        }
        # A backend that comes back finds the session as Codex's, and the
        # harness that reads it is told by its own row: Claude Code finds none.
        assert await sessions(central, CODEX).recover("center") == [session]
        assert await sessions(central, CLAUDE_CODE).recover("center") == []

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_pi_starts_on_the_session_host_and_recovers_only_as_pi(
    client, room, monkeypatch
):
    """pi's session runs on the central host with its hands to come (#1106):
    no machine is taken to start it, the host runs the launch, and a backend
    that comes back finds the session as pi's and nobody else's."""
    project, topic = room
    central = channel(client, monkeypatch)

    async def exercise():
        central._hub.exec.side_effect = [
            {
                "exit": 0,
                "stdout": json.dumps(
                    {
                        "session_id": "pi-session",
                        "alive": True,
                        "pid": 1,
                        "capabilities": [LONG_POLL],
                    }
                ),
            },
        ]
        pi = sessions(central, PI)
        session = SessionRef(project, topic, AGENT, harness=PI)
        actual_agent = (await central.precheck(session, needs_place=True)).agent_handle
        live = await pi.ensure(
            session, system_prompt="shared system", model="fixture", acting=actual_agent
        )
        assert live.conversation == "pi-session"
        # Launched on the session host, as one program over its stdin.
        ((device, argv), _), *_ = [
            (call.args, call.kwargs) for call in central._hub.exec.await_args_list
        ]
        assert (device, argv) == ("center", [device_link.PYTHON, "-"])
        place = await session_place(client.test_request_factory, topic, AGENT, PI)
        assert place is not None
        assert place.machine == "center"
        assert place.runtime == {
            "harness": PI,
            "agent_handle": actual_agent,
            "state": live.ref.state,
        }
        # Nothing was taken for it: the session's hands come with its work.
        assert place.lease is None
        central._hub.call_executor.side_effect = None
        central._hub.call_executor.return_value = {
            "session_id": "pi-session",
            "alive": True,
            "capabilities": [LONG_POLL],
        }
        assert await sessions(central, PI).recover("center") == [session]
        assert await sessions(central, CLAUDE_CODE).recover("center") == []

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_a_room_stays_writable_while_its_agent_is_starting(
    client, room, monkeypatch
):
    """Starting an agent holds nothing on the room's row.

    Installing the executor and opening the screen are remote work measured in
    minutes. While they run, people are renaming the room, archiving it, marking
    it read — and every one of those writers used to queue behind the setup's
    row lock, each holding a database connection of its own for as long as it
    waited. That is how one slow room start became every request in the process
    waiting for a connection that never came back.

    `FOR UPDATE NOWAIT` from a second connection is the whole question: it
    raises if anything holds the row, and returns if nothing does.
    """
    project, topic = room
    central = channel(client, monkeypatch)

    async def exercise():

        async def free_while(gate: asyncio.Event) -> None:
            await asyncio.wait_for(gate.wait(), 5)
            async with client.test_factory() as writer:
                held = await writer.execute(
                    text("SELECT id FROM topics WHERE id = :id FOR UPDATE NOWAIT"),
                    {"id": topic},
                )
                assert held.scalar_one() == topic
                await writer.rollback()

        opening = asyncio.Event()
        opened = asyncio.Event()

        async def slow_screen(*args, **kwargs):
            opening.set()
            await opened.wait()
            return SimpleNamespace(device_id="center", sid="s1")

        central._ensure_screen = AsyncMock(side_effect=slow_screen)

        setup = asyncio.create_task(
            sessions(central).ensure(ref(project, topic), system_prompt="System")
        )
        try:
            await free_while(opening)
            opened.set()
            await asyncio.wait_for(setup, 10)
        finally:
            opened.set()
            setup.cancel()

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_a_task_s_session_is_handed_a_machine_path_its_credential_opens(
    client, room, monkeypatch
):
    """A task's session takes its machine through the path its target names,
    with the credential it was started with. That credential works the task's
    conversation and no other, so a path naming the room was refused and the
    task's session never reached a machine (dev, 2026-10-05)."""
    project, topic = room
    task = uuid.UUID(open_task(client, str(topic))["id"])
    central = channel(client, monkeypatch)
    session = SessionRef(project, topic, AGENT, harness="claude-code", inner_id=task)

    async def opened():
        await sessions(central).ensure(session, system_prompt="System")
        opening = central._ensure_screen.await_args.kwargs
        async with client.test_factory() as db:
            await TopicMemberService(db).ensure_agent_seat(
                topic, opening["agent_handle"]
            )
            await db.commit()
        return opening

    opening = client.portal.call(opened)
    target = json.loads(opening["env"]["CHEESE_EXECUTION_TARGET"])
    answer = client.post(
        target["lease_path"],
        headers={"Authorization": f"Bearer {opening['token']}"},
        json={"env": {}, "timeout": 1},
    )

    assert answer.status_code == 200, answer.text


@pytest.mark.anyio
async def test_room_starts_centrally_and_keeps_recorded_placement(
    client, room, monkeypatch
):
    project, topic = room
    central = channel(client, monkeypatch)

    async def exercise():
        precheck = await central.precheck(ref(project, topic), needs_place=True)
        await sessions(central).ensure(
            ref(project, topic),
            system_prompt="System",
            env={"CHEESE_ENVIRONMENT": '{"revision":"one"}'},
        )
        assert central._ensure_screen.await_args.kwargs["device_id"] == "center"
        central._hub.exec.assert_not_awaited()
        opening = central._ensure_screen.await_args.kwargs
        assert "CHEESE_ENVIRONMENT" not in opening["env"]
        target = json.loads(opening["env"]["CHEESE_EXECUTION_TARGET"])
        assert target["kind"] == "deferred"
        assert target["lease_path"].endswith("/work-lease")
        place = await session_place(client.test_request_factory, topic)
        assert place is not None
        assert place.machine == "center"
        assert place.lease is None
        monkeypatch.setattr(settings, "agent_session_device_id", "another-host")
        assert await central.precheck(ref(project, topic), needs_place=True) == precheck
        central._hub.is_online = lambda device: device == "executor"
        with pytest.raises(ScreenSetupError, match="没有连上"):
            await central.precheck(ref(project, topic), needs_place=True)

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_scoped_execution_does_not_hold_admission_connection_during_remote_call(
    client, room, monkeypatch
):
    """A long tool call must not pin the request's database connection.

    Admission is enforced by the device connection owner while the remote call
    is in flight.  The business route only needs the database for the initial
    scope check; retaining a transaction-scoped advisory lock here consumes one
    pool slot for every active tool and makes ordinary page requests time out.
    """
    project, topic = room
    async with client.test_factory() as db:
        stored = await db.get(Topic, topic)
        resource = stored.resource_id or topic
        await place_session(
            db, topic, resource, {"kind": "device", "device_id": "executor"}
        )
        await db.commit()

    entered = asyncio.Event()
    finish = asyncio.Event()

    async def invoke(*args, **kwargs):
        entered.set()
        await finish.wait()
        return {"value": "kept"}

    monkeypatch.setattr(execution, "call", invoke)
    token = await session_credential(client.test_factory, project, topic, resource)
    request = asyncio.create_task(
        asyncio.to_thread(
            client.post,
            f"/topics/{topic}/execution/{resource}",
            headers={"Authorization": f"Bearer {token}"},
            json={"method": "invoke", "params": {}},
        )
    )
    await asyncio.wait_for(entered.wait(), 5)
    finish.set()
    response = await asyncio.wait_for(request, 5)

    assert response.status_code == 200, response.text
    assert response.json() == {"value": "kept"}


@pytest.mark.parametrize(
    ("recorded", "dialled"),
    [
        pytest.param({}, "/room/.cheese/executor", id="recorded-before-the-field"),
        pytest.param(
            {"state": "/room/.elsewhere/executor"},
            "/room/.elsewhere/executor",
            id="recorded-by-the-installation",
        ),
    ],
)
@pytest.mark.anyio
async def test_owner_execution_route_preserves_scope_and_reaches_device(
    db_factory, room, monkeypatch, recorded, dialled
):
    """The owner dials where the placement says, not where it would install.

    This route is served by the device connection owner, which an app deploy
    deliberately leaves alone, so it routinely runs an older build than the
    backend that placed the room. A directory this process derives is therefore
    a directory two builds can disagree about, and when they did — the install
    root moved in one of them — every room's tools and every bootstrap ping
    failed against a path that was correct in the other half.
    """
    project, topic = room
    async with db_factory() as db:
        stored = await db.get(Topic, topic)
        resource = stored.resource_id or topic
        await place_session(
            db,
            topic,
            resource,
            {
                "kind": "device",
                "device_id": "executor",
                "home": "/room",
                **recorded,
            },
        )
        await db.commit()

    async def owner_db():
        async with db_factory() as db:
            yield db

    monkeypatch.setattr(settings, "device_connection_owner", True)
    device_hub._devices.clear()
    device_connection_app._release_draining = False
    device_connection_app._active_rpc_calls = 0
    connector = wire.RecordingDevice()
    await device_hub.attach_device("executor", connector)
    await connector.sent.get()
    await device_hub.on_device_message(
        "executor", {"t": "hello", "v": 3, "executor": True}
    )
    device_connection_app.app.dependency_overrides[get_db] = owner_db
    transport = httpx.ASGITransport(app=device_connection_app.app)
    token = await session_credential(db_factory, project, topic, resource)
    endpoint = f"/topics/{topic}/execution/{resource}"
    payload = {"method": "invoke", "params": {"tool": "Read", "args": {}}}
    try:
        async with httpx.AsyncClient(
            base_url="http://owner", transport=transport
        ) as owner:
            waiter = asyncio.create_task(
                owner.post(
                    endpoint, headers={"Authorization": f"Bearer {token}"}, json=payload
                )
            )
            call = await connector.next_call()
            assert call.path == dialled
            encoded = json.dumps({"result": {"content": "executor file"}}).encode()
            await device_hub.on_device_message(
                "executor", wire.execution_data(call.id, encoded)
            )
            await device_hub.on_device_message(
                "executor", wire.execution_result(call.id)
            )
            response = await asyncio.wait_for(waiter, HANG_S)
            assert response.status_code == 200, response.text
            assert response.json() == {"content": "executor file"}
            assert (await owner.post(endpoint, json=payload)).status_code == 401
            assert (
                await owner.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}"},
                    json={"method": "configure"},
                )
            ).status_code == 403
            assert (
                await owner.post(
                    f"/topics/{topic}/execution/{uuid.uuid4()}",
                    headers={"Authorization": f"Bearer {token}"},
                    json=payload,
                )
            ).status_code == 409
            assert connector.sent.empty()
    finally:
        device_connection_app.app.dependency_overrides.pop(get_db, None)
        await device_hub.detach_device("executor", connector)


@pytest.mark.anyio
async def test_a_machine_that_does_not_answer_is_not_a_fault_of_this_server(
    client, room, monkeypatch
):
    """A device that holds its link and stays silent answered 500「服务器内部
    错误」, which blames the one process it cannot be — and, an unhandled error
    being logged three times on its way out, said so three times into the alert
    channel. The connection owner's own RPC path has answered 504 for this
    since it was written."""
    project, topic = room
    async with client.test_factory() as db:
        stored = await db.get(Topic, topic)
        resource = stored.resource_id or topic
        await place_session(
            db, topic, resource, {"kind": "device", "device_id": "executor"}
        )
        await db.commit()

    async def never_answers(*_args, **_kwargs):
        raise TimeoutError

    monkeypatch.setattr(execution, "call", never_answers)
    token = await session_credential(client.test_factory, project, topic, resource)
    response = await asyncio.to_thread(
        client.post,
        f"/topics/{topic}/execution/{resource}",
        headers={"Authorization": f"Bearer {token}"},
        json={"method": "invoke", "params": {"tool": "Read"}},
    )
    assert response.status_code == 504, response.text


@pytest.mark.anyio
async def test_a_teammate_that_rented_no_hands_is_not_an_executor(
    client, room, monkeypatch
):
    """手就在会话机上的那条会话没有执行环境：它的凭证在执行路由上被干净地拒绝，
    不是 500；旁边真有执行环境的队友，用它自己的凭证照常够到它那台机器。一个房间里
    同时坐着 pi 和 claude-code 两条会话时——换骨架，或者两个队友各跑各的骨架——
    就会遇到这种情形。
    """
    project, topic = room
    async with client.test_factory() as db:
        stored = await db.get(Topic, topic)
        resource = stored.resource_id or topic
        await remember_place(
            db,
            conversation_id=topic,
            agent_handle="pi-teammate",
            harness="pi",
            environment=None,
            runtime_location={
                "device_id": "center",
                "resource_id": str(resource),
                "channel": "device",
            },
        )
        await db.commit()
    pi_token = await session_credential(
        client.test_factory, project, topic, resource, agent="pi-teammate"
    )
    endpoint = f"/topics/{topic}/execution/{resource}"
    payload = {"method": "invoke", "params": {"tool": "Read"}}

    # 没有执行环境的那条会话：拒绝，不是服务器出错。
    refused = client.post(
        endpoint, headers={"Authorization": f"Bearer {pi_token}"}, json=payload
    )
    assert refused.status_code == 401, refused.text

    # 旁边坐下一个真有执行环境的队友，它自己的凭证够到它那一台。
    target = {"kind": "device", "device_id": "executor", "resource_id": str(resource)}
    async with client.test_factory() as db:
        await place_session(db, topic, resource, target)
        await db.commit()
    token = await session_credential(client.test_factory, project, topic, resource)
    call = AsyncMock(return_value={"content": "executor file"})
    monkeypatch.setattr("app.domain.agent.execution.call", call)

    response = client.post(
        endpoint, headers={"Authorization": f"Bearer {token}"}, json=payload
    )
    assert response.status_code == 200, response.text
    sent_to = call.await_args.args[0]
    assert {key: sent_to.get(key) for key in target} == target


@pytest.mark.anyio
async def test_scoped_execution_and_controls_use_platform_owned_target(
    client, room, monkeypatch
):
    project, topic = room
    async with client.test_factory() as db:
        stored = await db.get(Topic, topic)
        resource = stored.resource_id or topic
        target = {
            "kind": "device",
            "device_id": "executor",
            "resource_id": str(resource),
        }
        await place_session(db, topic, resource, target)
        await db.commit()
    call = AsyncMock(return_value={"content": "executor file"})
    monkeypatch.setattr("app.domain.agent.execution.call", call)
    endpoint = f"/topics/{topic}/execution/{resource}"
    token = await session_credential(client.test_factory, project, topic, resource)
    headers = {"Authorization": f"Bearer {token}"}
    payload = {
        "method": "invoke",
        "params": {"tool": "Read", "args": {"file_path": "draft.md"}},
    }
    response = client.post(endpoint, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    assert response.json() == {"content": "executor file"}
    assert call.await_args is not None
    sent_to, method, sent = call.await_args.args
    # To the environment the session holds, as it was recorded.
    assert ({key: sent_to.get(key) for key in target}, method) == (target, "invoke")
    # The tool call arrives as asked, and says which conversation it is from.
    assert {key: sent[key] for key in payload["params"]} == payload["params"]
    assert sent["caller"]["conversation"] == str(topic)
    assert call.await_args.kwargs["trace_id"].startswith("execution-")
    context_fs = {"method": "context_fs", "params": {"operation": "tree"}}
    response = client.post(endpoint, headers=headers, json=context_fs)
    assert response.status_code == 200, response.text
    sent_to, method, sent = call.await_args.args
    assert ({key: sent_to.get(key) for key in target}, method, sent) == (
        target,
        "context_fs",
        context_fs["params"],
    )
    assert call.await_args.kwargs["trace_id"].startswith("execution-")
    assert client.post(endpoint, json=payload).status_code == 401
    assert (
        client.post(endpoint, headers=headers, json={"method": "configure"}).status_code
        == 403
    )
    assert (
        client.post(
            f"/topics/{topic}/execution/{uuid.uuid4()}", headers=headers, json=payload
        ).status_code
        == 409
    )
    wrong = mint_scoped_token(project_id=str(project), topic_id=str(uuid.uuid4()))
    assert (
        client.post(
            endpoint, headers={"Authorization": f"Bearer {wrong}"}, json=payload
        ).status_code
        == 401
    )

    # A room's live session, as the controls see it (the seat it is of
    # included): reading a file is the executor's to answer, so it goes to the
    # machine that session works on, as the platform recorded it.
    async def control_state(_topic, agent=None):
        return {"id": "session-1", "agent": AGENT, "tasks": {}}

    session = SimpleNamespace(
        controls=("read_file",),
        executor_controls=frozenset({"read_file"}),
        control_state=control_state,
    )
    fastapi_app.dependency_overrides[get_chat_service] = lambda: SimpleNamespace(
        session_controls=lambda _topic: session
    )
    request = {
        "session_id": "session-1",
        "request": {"subtype": "read_file", "path": "draft.md"},
    }
    try:
        result = client.post(
            f"/topics/{topic}/agent/control",
            headers=session_auth_headers("alice"),
            json=request,
        )
        assert result.status_code == 200, result.text
        sent_to, method, sent = call.await_args.args
        assert ({key: sent_to.get(key) for key in target}, method, sent) == (
            target,
            "control",
            request["request"],
        )
        async with client.test_factory() as db:
            stored = await TopicService(db).get_or_404(topic)
            stored.resource_id = uuid.uuid4()
            await db.commit()
        assert client.post(endpoint, headers=headers, json=payload).status_code == 409
        # The lease belongs to the generation the room has left behind.
        stale = client.post(
            f"/topics/{topic}/agent/control",
            headers=session_auth_headers("alice"),
            json=request,
        )
        assert stale.status_code == 409, stale.text
    finally:
        fastapi_app.dependency_overrides.pop(get_chat_service, None)
    async with client.test_factory() as db:
        stored = await db.get(Topic, topic)
        new_resource = stored.resource_id
        await place_session(db, topic, new_resource, target)
        await db.commit()
    # Changing the URL must not let the old credential reach the replacement.
    new_endpoint = f"/topics/{topic}/execution/{new_resource}"
    assert client.post(new_endpoint, headers=headers, json=payload).status_code == 409


@pytest.mark.anyio
async def test_the_room_looks_at_its_session_and_never_steers_it(client, room):
    """What a person in the room may send its Claude Code session only reads.

    Stopping it, changing its model or permissions, moving or stopping its
    tasks, renaming it and driving its MCP servers are all turned away before
    anything reaches the session; asking how full its context is goes through.
    """
    _, topic = room
    sent: list[dict] = []

    async def control_state(_topic, agent=None):
        return {"id": "session-1", "connected": True, "tasks": {}}

    async def control(_topic, request, agent=None):
        sent.append(request)
        return {"subtype": "success", "response": {"totalTokens": 1}}

    session = SimpleNamespace(
        controls=HARNESSES[CLAUDE_CODE].controls,
        executor_controls=HARNESSES[CLAUDE_CODE].executor_controls,
        control_state=control_state,
        control=control,
    )
    fastapi_app.dependency_overrides[get_chat_service] = lambda: SimpleNamespace(
        session_controls=lambda _topic: session
    )
    steering = [
        {"subtype": "interrupt"},
        {"subtype": "background_tasks"},
        {"subtype": "stop_task", "task_id": "t1"},
        {"subtype": "set_model", "model": "opus"},
        {"subtype": "set_permission_mode", "mode": "plan"},
        {"subtype": "set_max_thinking_tokens", "max_thinking_tokens": 2048},
        {"subtype": "apply_flag_settings", "settings": {"effortLevel": "max"}},
        {"subtype": "rename_session", "title": "x"},
        {"subtype": "mcp_reconnect", "serverName": "native"},
        {"subtype": "mcp_authenticate", "serverName": "native"},
        {"subtype": "mcp_oauth_callback_url", "serverName": "native"},
    ]
    try:
        for request in steering:
            refused = client.post(
                f"/topics/{topic}/agent/control",
                headers=session_auth_headers("alice"),
                json={"session_id": "session-1", "request": request},
            )
            assert refused.status_code == 422, (request, refused.text)
        assert sent == []
        looked = client.post(
            f"/topics/{topic}/agent/control",
            headers=session_auth_headers("alice"),
            json={
                "session_id": "session-1",
                "request": {"subtype": "get_context_usage"},
            },
        )
        assert looked.status_code == 200, looked.text
        assert sent == [{"subtype": "get_context_usage"}]
    finally:
        fastapi_app.dependency_overrides.pop(get_chat_service, None)


@pytest.mark.anyio
async def test_a_room_with_two_live_teammates_lists_them_and_reads_the_one_named(
    client, room
):
    """Two teammates working in one room are two sessions, not none. The room
    is told both, and looks at the one it names; naming none picks nobody."""
    from app.domain.agent.harness import SessionRef as RoomRef
    from app.domain.agent.room.sessions import Live
    from app.domain.agent.session_host.contract import SessionRef as HostRef

    _, topic = room
    topic = uuid.UUID(str(topic))
    asked: list[tuple[str, dict]] = []

    class Host:
        async def control_state(self, ref):
            return {"tasks": {f"{ref.home}-task": {"task_id": f"{ref.home}-task"}}}

        async def control(self, ref, request):
            asked.append((ref.home, request))
            return {"subtype": "success", "response": {"from": ref.home}}

    sessions = RoomSessions(_platform_channel(), CLAUDE_CODE, Host())
    for handle, conversation in (("cheese-a", "conv-a"), ("cheese-b", "conv-b")):
        ref = RoomRef(uuid.uuid4(), topic, handle, harness=CLAUDE_CODE)
        sessions.live[(topic, handle)] = Live(
            ref, HostRef(CLAUDE_CODE, f"host-{handle}"), handle, conversation
        )
    fastapi_app.dependency_overrides[get_chat_service] = lambda: SimpleNamespace(
        session_controls=lambda _topic: sessions
    )
    path = f"/topics/{topic}/agent/control"
    headers = session_auth_headers("alice")
    try:
        unnamed = client.get(path, headers=headers)
        assert unnamed.status_code == 200, unnamed.text
        state = unnamed.json()["data"]
        assert state["id"] is None and state["connected"] is False
        assert state["seats"] == [
            {"agent": "cheese-a", "id": "conv-a"},
            {"agent": "cheese-b", "id": "conv-b"},
        ]

        named = client.get(path, params={"agent": "cheese-b"}, headers=headers)
        state = named.json()["data"]
        assert (state["id"], state["connected"], state["agent"]) == (
            "conv-b",
            True,
            "cheese-b",
        )
        assert list(state["tasks"]) == ["host-cheese-b-task"]

        looked = client.post(
            path,
            headers=headers,
            json={
                "session_id": "conv-b",
                "agent": "cheese-b",
                "request": {"subtype": "get_context_usage"},
            },
        )
        assert looked.status_code == 200, looked.text
        assert asked == [("host-cheese-b", {"subtype": "get_context_usage"})]
        # The other teammate's session is not the one named: refused, unasked.
        crossed = client.post(
            path,
            headers=headers,
            json={
                "session_id": "conv-a",
                "agent": "cheese-b",
                "request": {"subtype": "get_context_usage"},
            },
        )
        assert crossed.status_code == 409, crossed.text
        assert len(asked) == 1
    finally:
        fastapi_app.dependency_overrides.pop(get_chat_service, None)


class CenterHub(FakeHub):
    """The session host, a connector whose screens run a Claude Code runner,
    and the room's machine, connected while ``machine_up``, its executor
    answering while ``executor_up``."""

    def __init__(self) -> None:
        super().__init__()
        self.machine_up = True
        self.executor_up = True
        self.machine_asked = 0

    def is_online(self, device_id: str) -> bool:
        return device_id == "center" or (device_id == "executor" and self.machine_up)

    async def call_executor(self, device_id, state, method, params, **options):
        if device_id != "executor":
            return await super().call_executor(device_id, state, method, params)
        self.machine_asked += 1
        if not self.machine_up:
            raise TimeoutError("the machine does not answer")
        if not self.executor_up:
            raise DeviceCallError(
                "dial unix /tmp/cheese-execution-1000-0.sock: "
                "connect: no such file or directory"
            )
        return {"workspace": "/home/machine", "mcp_servers": []}


def center_room(client, monkeypatch):
    """A room's central sessions opened on ``CenterHub``, and a call that
    starts the room's next turn there, offering its conversation to resume."""
    monkeypatch.setattr(settings, "agent_session_device_id", "center")
    hub = CenterHub()
    # No test here reconnects a host it took offline, so the grace a real start
    # gives a reloading connector would only be waited out.
    executor = DeviceChannel(
        hub=hub, session_factory=client.test_request_factory, reconnect_grace_s=0.1
    )
    central: Any = CentralChannel(executor)
    central._device_api_base = AsyncMock(return_value="http://central-api")

    async def turn(project, topic):
        return await screen_for(
            central,
            ref(project, topic),
            ClaudeLaunch("System", resume_session_id="conversation"),
        )

    return hub, turn


async def screen_for(central, session, launch, precheck=None):
    """The screen a room's turn opens or keeps for its Claude Code session:
    the room's placement, and the screen the session is started in there."""
    precheck = precheck or await central.precheck(session, needs_place=True)
    token = mint_session_token(
        session.project_id, session.topic_id, precheck.agent_handle
    )
    async with central.prepare_session(
        session=session, token=token, env={}, precheck=precheck
    ) as prepared:
        return await central._ensure_screen(
            device_id=prepared.device_id,
            agent_user_id=prepared.agent_user_id,
            agent_handle=prepared.agent_handle,
            project_id=session.project_id,
            topic_id=session.topic_id,
            token=prepared.token,
            env=prepared.env,
            launch=launch,
            environment_before={},
        )


async def lease_machine(factory, topic, workspace):
    """The session's first project tool rented its machine; the lease is ready."""
    async with factory() as db:
        row = await AgentSessionService(db).ensure(
            topic, AGENT, harness=harness_for(None)
        )
        generation = str(uuid.uuid4())
        await attach_anew(
            db,
            row,
            {
                "kind": "device",
                "device_id": "executor",
                "generation": generation,
                "status": "ready",
                "workspace": workspace,
                "url": "http://central-api/execution",
                "state": "/home/machine/.cheese/executor",
            },
        )
        await db.commit()
    return generation


def launched(hub, screen):
    """The execution target and the credential a screen was started with."""
    # Every open gets the next sid (`FakeHub`), and its environment in order.
    env = hub.envs[int(screen.sid.removeprefix("s")) - 1] or {}
    target = json.loads(env["CHEESE_EXECUTION_TARGET"])
    return target, scoped_token_claims(env["CHEESE_TOKEN"]), env


@pytest.mark.anyio
async def test_a_session_started_before_its_machine_moves_there_once_idle(
    client, room, monkeypatch
):
    """A session started before its room's machine was rented sees the project
    at a placeholder. Once the machine is leased, the first turn that finds the
    session idle relaunches it where the machine holds the project, resuming the
    same conversation; a turn or a task still running holds the relaunch off,
    and it happens once."""
    project, topic = room
    hub, turn = center_room(client, monkeypatch)

    async def exercise():
        first = await turn(project, topic)
        target, claims, _ = launched(hub, first)
        assert target["workspace"] == "/unavailable-project"
        generation = await lease_machine(
            client.test_request_factory, topic, "/home/machine/the project"
        )

        for busy in (
            {"working": True, "tasks": {}},
            {"working": False, "tasks": {"b1": "local_bash"}},
        ):
            hub.ping = {"alive": True, **busy}
            assert await turn(project, topic) is first
        assert hub.closed == []

        hub.ping = {"alive": True, "working": False, "tasks": {}}
        moved = await turn(project, topic)
        assert moved.sid != first.sid and hub.closed == [first.sid]
        target, claims, env = launched(hub, moved)
        assert target["workspace"] == "/home/machine/the project"
        assert env["CHEESE_RESUME_SESSION"] == "conversation"
        assert claims["lease"] == generation
        assert await turn(project, topic) is moved
        assert hub.closed == [first.sid]

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_a_room_without_a_machine_keeps_its_session_from_turn_to_turn(
    client, room, monkeypatch
):
    """A room whose session runs at the placeholder, through the Claude Code
    channel as a room's turns reach it: every turn starts nothing new, since
    nothing the session was started with has changed."""
    project, topic = room
    monkeypatch.setattr(settings, "agent_session_device_id", "center")
    hub = CenterHub()
    hub.ping = {"alive": True, "working": False, "tasks": {}, "session_id": "s"}
    central: Any = CentralChannel(
        DeviceChannel(hub=hub, session_factory=client.test_request_factory)
    )
    central._device_api_base = AsyncMock(return_value="http://central-api")

    async def exercise():
        session = ref(project, topic)
        for _ in range(3):
            await screen_for(central, session, ClaudeLaunch("System", "s"))
        assert len(hub.envs) == 1 and hub.closed == []
        target = json.loads(hub.envs[0]["CHEESE_EXECUTION_TARGET"])
        assert target["workspace"] == "/unavailable-project"

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_a_session_started_on_its_leased_machine_stays(client, room, monkeypatch):
    project, topic = room
    hub, turn = center_room(client, monkeypatch)

    async def exercise():
        await turn(project, topic)
        await lease_machine(client.test_request_factory, topic, "/home/machine/p")
        hub.ping = {"alive": True, "working": False, "tasks": {}}
        started = await turn(project, topic)
        assert launched(hub, started)[0]["workspace"] == "/home/machine/p"
        closed = list(hub.closed)

        for _ in range(3):
            assert await turn(project, topic) is started
        assert hub.closed == closed

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_a_relaunch_waits_for_the_machine_to_answer(client, room, monkeypatch):
    """A session is never started at its machine's path without the machine. A
    turn that finds the placeholder session idle while its leased machine is
    out of reach runs on it as it is, and the relaunch waits, as it waits for a
    running task, for the first idle turn that finds the machine answering."""
    project, topic = room
    hub, turn = center_room(client, monkeypatch)

    async def exercise():
        first = await turn(project, topic)
        await lease_machine(client.test_request_factory, topic, "/home/machine/p")
        hub.ping = {"alive": True, "working": False, "tasks": {}}

        hub.machine_up = False
        for _ in range(2):
            assert await turn(project, topic) is first
        assert hub.closed == []

        hub.machine_up = True
        moved = await turn(project, topic)
        assert moved.sid != first.sid and hub.closed == [first.sid]
        assert launched(hub, moved)[0]["workspace"] == "/home/machine/p"

        # On the machine, it stays there while the machine is out of reach.
        hub.machine_up = False
        asked = hub.machine_asked
        assert await turn(project, topic) is moved
        assert hub.machine_asked == asked and hub.closed == [first.sid]

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_a_session_started_while_its_machine_is_away_starts_at_the_placeholder(
    client, room, monkeypatch
):
    """A session that has to start again — its process is gone — while its
    leased machine is out of reach starts where it was, at the placeholder,
    holding its lease for its first tool."""
    project, topic = room
    hub, turn = center_room(client, monkeypatch)

    async def exercise():
        first = await turn(project, topic)
        await lease_machine(client.test_request_factory, topic, "/home/machine/p")
        hub.machine_up = False
        hub.ping = {"alive": False}
        started = await turn(project, topic)
        assert started.sid != first.sid
        target, claims, _ = launched(hub, started)
        assert target["workspace"] == "/unavailable-project"
        assert claims["lease"]

    client.portal.call(exercise)


@pytest.mark.anyio
async def test_a_session_whose_executor_stopped_while_idle_starts_on_its_machine(
    client, room, monkeypatch
):
    """An executor that sat idle stops itself, and its machine says so when
    asked. A session started then starts on the machine, whose hands it takes
    at launch, which starts the executor again: not at the placeholder, where
    it would have none of the project's MCP servers, skills or hooks."""
    project, topic = room
    hub, turn = center_room(client, monkeypatch)

    async def exercise():
        first = await turn(project, topic)
        await lease_machine(client.test_request_factory, topic, "/home/machine/p")
        hub.executor_up = False
        hub.ping = {"alive": False}
        started = await turn(project, topic)
        assert started.sid != first.sid
        target, claims, _ = launched(hub, started)
        assert target["workspace"] == "/home/machine/p"
        assert claims["lease"]

    client.portal.call(exercise)


class SaysDone(BaseHTTPRequestHandler):
    """A Messages API that ends every turn by saying "done"."""

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "/count_tokens" in self.path:
            return self._send("application/json", {"input_tokens": 10})
        message = {
            "id": "msg_fixture",
            "type": "message",
            "role": "assistant",
            "model": body.get("model"),
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
        if not body.get("stream"):
            message.update(
                content=[{"type": "text", "text": "done"}], stop_reason="end_turn"
            )
            return self._send("application/json", message)
        text = {"type": "text_delta", "text": "done"}
        events = [
            ("message_start", {"type": "message_start", "message": message}),
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
            ),
            (
                "content_block_delta",
                {"type": "content_block_delta", "index": 0, "delta": text},
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 5},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
        stream = "".join(
            f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events
        )
        self._send("text/event-stream", stream)

    def _send(self, content_type, payload):
        encoded = (
            payload if isinstance(payload, str) else json.dumps(payload)
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


@pytest.mark.anyio
async def test_a_room_session_is_the_runner_its_screen_started(
    client, room, monkeypatch, tmp_path
):
    """The room reaches its session through the runner, and finds it again.

    The runner archive and the pinned build are the real ones; only the model
    and the machine's connector are stand-ins. The connector's part is small:
    expand the recorded state directory on the machine and relay one line to
    the socket the runner derives from it. So what the channel recorded is
    what a later process dials — at the start, and after a restart.
    """
    project, topic = room
    model = ThreadingHTTPServer(("127.0.0.1", 0), SaysDone)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    home = tmp_path / "host"
    (home / ".claude").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    archive = tmp_path / "runner.pyz"
    archive.write_bytes(build())
    runners: list[subprocess.Popen] = []

    def on_machine(state: str) -> Path:
        return Path(machine_path.on_machine(state, home))

    async def call_executor(device_id, state, method, params, timeout=None):
        assert device_id == "center"
        reader, writer = await asyncio.open_unix_connection(
            socket_path(on_machine(state))
        )
        try:
            writer.write(json.dumps({"method": method, "params": params}).encode())
            writer.write(b"\n")
            await writer.drain()
            answer = json.loads(await reader.readline())
        finally:
            writer.close()
        if "error" in answer:
            raise RuntimeError(answer["error"])
        return answer["result"]

    async def open_screen(**kwargs):
        place = await session_place(client.test_request_factory, topic)
        command = [claude_binary(), "--model", "claude-sonnet-4-5", *LAUNCH_ARGS]
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"),
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{model.server_address[1]}",
            "ANTHROPIC_API_KEY": "fixture-not-a-real-key",
            "NO_PROXY": "127.0.0.1,localhost",
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CHEESE_AUTHOR": kwargs["agent_handle"],
            "CHEESE_CLAUDE_COMMAND": shlex.join(command),
        }
        state = on_machine(place.runtime["state"])
        runners.append(
            subprocess.Popen(
                [sys.executable, str(archive), "--state", str(state)],
                cwd=work,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=(tmp_path / "runner.log").open("ab"),
                start_new_session=True,
            )
        )
        return SimpleNamespace(device_id="center", sid="s1")

    central = channel(client, monkeypatch)
    central._hub.call_executor = call_executor
    central._ensure_screen = open_screen
    central.restore_screens = AsyncMock()

    async def exercise():
        session = ref(project, topic)
        room_sessions = sessions(central)
        live = await room_sessions.ensure(session, system_prompt="System")
        place = await session_place(client.test_request_factory, topic)
        assert place.runtime["state"] == live.ref.state
        assert live.conversation
        state = place.runtime["state"]
        # What the room registered the runner under, which every later call
        # of the platform's carries.
        epoch = room_sessions.host._running[live.ref].launched.epoch
        assert epoch

        sent = {
            "input_id": "message-1",
            "text": "hello",
            "work_id": str(uuid.uuid4()),
            "epoch": epoch,
        }
        accepted = await call_executor("center", state, "send", sent)
        assert accepted["input_id"] == "message-1"
        async with asyncio.timeout(60):
            while True:
                records = [
                    entry["record"]
                    for entry in (
                        await call_executor(
                            "center",
                            state,
                            "read",
                            {"epoch": epoch, "records_after": 0},
                        )
                    )["records"]
                ]
                if any(record.get("type") == "result" for record in records):
                    break
                await asyncio.sleep(0.2)
        result = next(record for record in records if record.get("type") == "result")
        assert result["is_error"] is False, result
        assert result["session_id"] == live.conversation

        # A backend that restarted knows the session only by its row.
        assert await sessions(central).recover("center") == [session]

    try:
        client.portal.call(exercise)
    finally:
        for runner in runners:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(runner.pid, signal.SIGTERM)
            runner.wait(timeout=30)
        model.shutdown()
        model.server_close()


def _platform_channel() -> SimpleNamespace:
    """A channel whose sessions the platform runs, kept as every one is:
    nothing they were started with is taken back."""

    async def grant_holds(_session) -> bool:
        return True

    return SimpleNamespace(name="device", grant_holds=grant_holds)
