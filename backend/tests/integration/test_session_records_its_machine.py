"""Where a session's hands are: the room's machine, and continuation identity.

一个话题一个容器（2026-09-28 决定，推翻结论 60）：一个房间里的会话都工作在房间那一
项算出来的那台机器上，所以这里问的是「房间的机器落在哪」，不是「这位队友自己挑了哪
台」。Moving the room and a recorded session-host change both preserve the resume
token passed to the next launch. The latter is metadata coverage; transcript
hydration and actual model recall are outside this fixture.
"""

import json
import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.sandbox_auth import scoped_token_claims
from app.domain.agent import execution
from app.domain.agent.central_provider import CentralChannel
from app.domain.agent.device_provider import DeviceChannel
from app.domain.agent.harness import SessionRef, harness_for
from app.domain.agent.harness.claude_code import ClaudeLaunch
from app.domain.agent_session.models import LAUNCH_ISSUED_AT, AgentSession
from app.domain.agent_session.services import AgentSessionService
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.machine import session_work
from app.domain.topic.models import Topic
from app.domain.user.models import User
from tests.integration.conftest import post_project, session_auth_headers
from tests.integration.test_central_room_sessions import screen_for, sessions
from tests.support.devices import enrollment_team, place_in_project_team
from tests.support.environments import environment_of, remember_place

INSTALLED = {
    "workspace": "/project",
    "mcp_servers": [],
    "state": "/room/.cheese/executor",
}


@pytest.fixture
async def room(client):
    project = post_project(
        client, json={"name": "Two teammates"}, owner="alice"
    ).json()["data"]
    topic = client.post(
        "/topics",
        json={"project_id": project["id"], "title": "Work"},
        headers=session_auth_headers("alice"),
    ).json()["data"]
    project_id = uuid.UUID(project["id"])
    for handle in ("ada", "linus"):
        made = client.post(f"/projects/{project_id}/agents", json={"handle": handle})
        assert made.status_code == 200, made.text
        # It sits in the room: a session runs only for a teammate seated there.
        seated = client.post(
            f"/topics/{topic['id']}/members",
            json={"handle": made.json()["data"]["seat_handle"], "role": "member"},
            headers=session_auth_headers("alice"),
        )
        assert seated.status_code == 200, seated.text
    async with client.test_factory() as db:
        owner = await db.scalar(select(User).where(User.username == "alice"))
        if owner is None:
            owner = User(
                username="alice",
                email="alice@example.test",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            db.add(owner)
            await db.flush()
        devices = sql_device_service(db)
        assigned = {}
        for name in ("hands-a", "hands-b"):
            code = await devices.start(name)
            device = await devices.approve(
                code,
                owner_user_id=owner.id,
                supply=Supply.self_hosted,
                team_id=await enrollment_team(devices, owner.id),
            )
            await place_in_project_team(
                devices, device.device_id, project_id, actor_user_id=owner.id
            )
            assigned[name] = device.device_id
        await db.commit()
    client.session_test_devices = assigned
    return project_id, uuid.UUID(topic["id"])


def channel(client, monkeypatch, executors=("executor",)):
    """A central channel whose executor resolution can differ per turn."""
    monkeypatch.setattr(settings, "agent_session_device_id", "center")
    online = {"center", "center-two", *client.session_test_devices.values()}
    hub: Any = SimpleNamespace(
        target=lambda _device: "linux-amd64",
        is_online=lambda device: device in online,
        reconnecting=lambda device: False,
        # No session is running on the session host: `_ensure_screen` is
        # stubbed, so every turn starts one.
        all_online_screens=lambda: [],
        call_executor=AsyncMock(return_value={"generation": "fixture", "entries": {}}),
        exec=AsyncMock(return_value={"exit": 0, "stdout": json.dumps(INSTALLED)}),
    )
    executor = DeviceChannel(hub=hub, session_factory=client.test_request_factory)
    executor._device_api_base = AsyncMock(return_value="http://execution-api")
    central: Any = CentralChannel(executor)
    central._device_api_base = AsyncMock(return_value="http://central-api")
    central._ensure_screen = AsyncMock(
        return_value=SimpleNamespace(device_id="center", sid="s1")
    )
    central.test_client = client
    monkeypatch.setattr(session_work, "device_hub", hub)
    # A switch first pushes the session's work on the machine it leaves
    # (`checkpoint`); every other control call reads background work.
    monkeypatch.setattr(
        execution,
        "call",
        AsyncMock(
            side_effect=lambda target, method, params, **_: (
                {"value": {"stdout": ""}}
                if params.get("subtype") == "checkpoint"
                else {"tasks": []}
            )
        ),
    )
    return central


def _self_hosted(client, executor) -> dict:
    return {
        "kind": "self_hosted",
        "device_id": client.session_test_devices[executor],
    }


async def _on_the_room(client, topic, executor) -> None:
    """New agents in this room run on ``executor``: the room's default."""
    async with client.test_factory() as db:
        room = await db.get(Topic, topic)
        room.default_environment = _self_hosted(client, executor)
        await db.commit()


def _open(central, project, topic, agent, *, resume=None):
    """Admit a real session, then acquire its hands through the tool endpoint."""
    client = central.test_client

    async def prepare():
        ref = SessionRef(project, topic, agent, harness="claude-code")
        await screen_for(central, ref, ClaudeLaunch("System", resume_session_id=resume))
        return central._ensure_screen.await_args.kwargs

    opening = client.portal.call(prepare)
    target = json.loads(opening["env"]["CHEESE_EXECUTION_TARGET"])
    assert target["kind"] == "deferred"
    response = client.post(
        target["lease_path"],
        headers={"Authorization": f"Bearer {opening['token']}"},
        json={"env": {}},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["target"]


@pytest.mark.anyio
async def test_two_sessions_started_under_a_rooms_default_both_take_it(
    client, room, monkeypatch
):
    """一个房间两条会话都按房间的默认开工；同一条会话的下一轮还是那一份。"""
    project, topic = room
    central = channel(client, monkeypatch, executors=("hands-a", "hands-b"))
    await _on_the_room(client, topic, "hands-a")

    _open(central, project, topic, "ada")
    _open(central, project, topic, "linus")

    async with client.test_factory() as db:
        sessions = AgentSessionService(db)
        ada = await sessions.place(topic, "ada", harness=harness_for(None))
        linus = await sessions.place(topic, "linus", harness=harness_for(None))
    assert ada is not None and linus is not None
    hands_a = client.session_test_devices["hands-a"]
    assert ada.lease["device_id"] == hands_a
    assert linus.lease["device_id"] == hands_a
    assert ada.machine == linus.machine

    # Every later turn of one session resolves the lease that session already
    # holds — it is not re-rented, and it is not the other session's.
    central._hub.call_executor.return_value = {
        **INSTALLED,
        "pid": 123,
        "capabilities": ["prepare"],
        "context_tree": {"generation": "fixture", "entries": {}},
    }
    _open(central, project, topic, "ada")
    async with client.test_factory() as db:
        again = await AgentSessionService(db).place(
            topic, "ada", harness=harness_for(None)
        )
    assert again is not None
    assert again.lease["device_id"] == hands_a
    assert again.resource_id == ada.resource_id


@pytest.mark.anyio
async def test_a_room_that_moves_keeps_what_it_said(client, room, monkeypatch):
    """Replacing the room's machine preserves the stored resume token.

    This tests continuation identity and recorded session placement, not transcript
    hydration or the contents of a real model conversation.
    """
    project, topic = room
    central = channel(client, monkeypatch, executors=("hands-a", "hands-b"))
    await _on_the_room(client, topic, "hands-a")

    _open(central, project, topic, "ada")
    # 骨架交回一个可续的 token——写侧和真正跑完一轮时走的是同一个入口。
    async with client.test_factory() as db:
        await AgentSessionService(db).remember(
            conversation_id=topic,
            agent_handle="ada",
            resume_token="conversation-1",
            harness=harness_for(None),
            generation=0,
        )
        await db.commit()

    # The session's environment changes through its own endpoint. The native
    # session host and its files stay in place; this is not host-loss recovery.
    async with client.test_factory() as db:
        row = await AgentSessionService(db).ensure(
            topic, "ada", harness=harness_for(None)
        )
        before_resource = (await environment_of(db, row.id) or {})["resource_id"]
    moved = client.put(
        f"/topics/{topic}/sessions/{row.id}/environment",
        headers=session_auth_headers("alice"),
        json={"environment": _self_hosted(client, "hands-b")},
    )
    assert moved.status_code == 200, moved.text
    central._hub.call_executor.return_value = {
        **INSTALLED,
        "pid": 123,
        "capabilities": ["prepare"],
        "context_tree": {"generation": "fixture", "entries": {}},
    }
    # 下一轮：续接指针是从这条会话行上读出来的，和 `chat.py` 读的是同一处。
    async with client.test_factory() as db:
        resumes_by = (
            await AgentSessionService(db).conversation(
                topic, "ada", harness=harness_for(None)
            )
            or (None,)
        )[0]
    target = _open(central, project, topic, "ada", resume=resumes_by)
    assert target["device_id"] == client.session_test_devices["hands-b"]
    assert target["resource_id"] != before_resource

    opened = central._ensure_screen.await_args.kwargs
    assert opened["device_id"] == "center", opened
    assert opened["launch"].resume_session_id == "conversation-1", opened

    # Separately verify the recorded host is respected. Updating placement is
    # only metadata here: no claim is made that transcripts reached that host.
    async with client.test_factory() as db:
        sessions = AgentSessionService(db)
        before = await sessions.place(topic, "ada", harness=harness_for(None))
        await remember_place(
            db,
            conversation_id=topic,
            agent_handle="ada",
            environment=before.lease,
            runtime_location={
                "device_id": "center-two",
                "resource_id": before.resource_id,
                "channel": before.channel,
            },
            harness=harness_for(None),
        )
        await db.commit()
        resumes_by = (
            await sessions.conversation(topic, "ada", harness=harness_for(None))
            or (None,)
        )[0]
    on_new_host = _open(central, project, topic, "ada", resume=resumes_by)

    opened = central._ensure_screen.await_args.kwargs
    assert opened["device_id"] == "center-two"
    assert opened["launch"].resume_session_id == "conversation-1"
    assert on_new_host["resource_id"] == target["resource_id"]


@pytest.mark.anyio
async def test_a_room_with_no_resume_token_yet_has_not_run(business_db_factory, room):
    """租到机器还不算跑过——算力设置要到这条会话说出第一句才冻住。"""
    project, topic = room
    del project
    async with business_db_factory() as db:
        sessions = AgentSessionService(db)
        await remember_place(
            db,
            conversation_id=topic,
            agent_handle="ada",
            environment=None,
            runtime_location={
                "device_id": "center",
                "resource_id": str(topic),
                "channel": "device",
            },
            harness=harness_for(None),
        )
        await db.commit()
        assert await sessions.has_run(topic) is False
        await sessions.remember(
            conversation_id=topic,
            agent_handle="ada",
            resume_token="conversation-1",
            harness=harness_for(None),
            generation=0,
        )
        await db.commit()
        assert await sessions.has_run(topic) is True


@pytest.mark.anyio
async def test_a_room_that_switched_harness_is_claimed_by_one_channel(
    client, room, monkeypatch
):
    """换过骨架的房间，冷启动时每个骨架只认领自己那行——别的骨架的一概不认。

    会话行按 (房间, agent, 骨架) 各占一行，而换骨架的时候没有任何地方去把旧那行
    的位置清空，所以这样的房间带着两行非空的 ``runtime_location``。收养清单把同
    一座位的两行都交出来（多 agent 的房间每个座位都要被接回来），防认错靠两层：
    屏只有一块，Claude Code 的驱动按 (房间, 机器) 去重后只认回一次；
    会话归谁由各骨架按自己 harness 的行认，旧骨架那行的 runner 早已随换骨架被
    关掉，ping 不应答（这里的桩不报 alive），认不回来。

    认领的判据在房间的会话那一侧，是它自己的骨架——一条 ``CentralChannel``
    同时为几个骨架放会话（``build_compute_pool``），通道只答「放在我这儿的有哪
    些」（``CentralChannel.placed``），哪条会话归谁由各骨架按会话行自己认。
    """
    project, topic = room
    for harness in ("claude-code", "pi"):
        async with client.test_factory() as db:
            await remember_place(
                db,
                conversation_id=topic,
                agent_handle="ada",
                harness=harness,
                environment=None,
                runtime_location={
                    "device_id": "center",
                    "resource_id": str(topic),
                    "channel": "device",
                    "runtime": {"harness": harness, "state": INSTALLED["state"]},
                },
            )
            await db.commit()

    async with client.test_factory() as db:
        placed = await AgentSessionService(db).placed_sessions()
    # 收养清单按座位出：同一座位换过骨架的两行都在，新落的在前。
    assert [(row[1], row[4]) for row in placed] == [
        (topic, "pi"),
        (topic, "claude-code"),
    ]

    central = channel(client, monkeypatch)
    central.restore_screens = AsyncMock()

    # 这块屏是 pi 开的，所以 Claude Code 那一侧一条都不认领。
    runtime = sessions(central)
    assert client.portal.call(runtime.recover) == []
    central.restore_screens.assert_awaited_once_with([(project, topic, "center")])


async def _launch_recorded(client, topic, agent):
    async with client.test_factory() as db:
        row = await db.scalar(
            select(AgentSession).where(
                AgentSession.conversation_id == topic,
                AgentSession.agent_handle == agent,
            )
        )
        return (row.runtime_location or {}).get(LAUNCH_ISSUED_AT)


@pytest.mark.anyio
async def test_a_later_turn_on_the_same_host_keeps_the_launch_its_process_started_with(
    client, room, monkeypatch
):
    """Every turn prepares the session again, but the process already running
    on the session host keeps the credential it was started with: the launch
    the platform holds its memory calls to is still that one, so they are not
    refused. Placed on another host, the session is a new launch there."""
    project, topic = room
    central = channel(client, monkeypatch, executors=("hands-a",))
    await _on_the_room(client, topic, "hands-a")

    _open(central, project, topic, "ada")
    first = central._ensure_screen.await_args.kwargs["token"]
    started = (scoped_token_claims(first) or {})["iat"]
    time.sleep(1.1)
    _open(central, project, topic, "ada")
    on_the_same_host = await _launch_recorded(client, topic, "ada")

    async with client.test_factory() as db:
        before = await AgentSessionService(db).place(
            topic, "ada", harness=harness_for(None)
        )
        assert before is not None
        await remember_place(
            db,
            conversation_id=topic,
            agent_handle="ada",
            environment=before.lease,
            runtime_location={
                "device_id": "center-two",
                "resource_id": before.resource_id,
                "channel": before.channel,
            },
            harness=harness_for(None),
        )
        await db.commit()
    time.sleep(1.1)
    _open(central, project, topic, "ada")
    on_another_host = await _launch_recorded(client, topic, "ada")

    assert on_the_same_host is not None and on_the_same_host <= started
    assert on_another_host is not None and on_another_host > started
