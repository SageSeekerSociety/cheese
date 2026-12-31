"""DeviceHub: the server end of the link.Msg protocol (I/O-free, fake transports)."""

import asyncio
import base64
import hashlib
import json
import uuid

import pytest

from app.core.device_failures import DeviceNotReady
from app.domain.agent import connector_build
from app.domain.agent.device_hub import DeviceCallError, DeviceHub, DeviceOffline
from tests.support import wire


@pytest.fixture(autouse=True)
def _machines_here_do_not_come_back(monkeypatch):
    """Every machine in this file that loses its link is gone for good, so a
    call to it is answered at once. Waiting for one that is on its way back is
    `test_device_reconnect_grace.py`."""
    from app.domain.agent import device_hub

    monkeypatch.setattr(device_hub, "RECONNECT_GRACE_S", 0.0)


class FakeDeviceTransport:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, msg: dict) -> None:
        self.sent.append(msg)


@pytest.mark.parametrize("code", [None, "prompt_socket_unavailable"])
async def test_call_failure_classification_survives_owner_http_boundary(code):
    import httpx
    from fastapi import FastAPI

    from app.core.errors import register_exception_handlers
    from app.domain.agent.device_hub import DeviceCallError
    from app.domain.agent.device_hub_rpc import _device_call_failure

    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/failure")
    async def owner_failure():
        raise DeviceCallError("socket unavailable", failure_code=code)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://owner"
    ) as client:
        response = await client.get("/failure")
    restored = _device_call_failure(response)
    assert isinstance(restored, DeviceCallError)
    assert restored.failure_code == code
    assert str(restored) == "socket unavailable"


async def test_a_launch_on_a_connection_that_has_not_said_hello_waits_for_it():
    """A machine reconnects, and the open of a new screen arrives before the
    new connection's `hello`: the connector there may be an older build than
    the last one. The open waits for that hello, and is refused when it does
    not say the connector runs the platform's Python."""
    hub = DeviceHub()
    first = FakeDeviceTransport()
    await hub.attach_device("dev", first)
    await hub.on_device_message("dev", CONNECTOR_HELLO)
    await hub.detach_device("dev", first)
    again = FakeDeviceTransport()
    await hub.attach_device("dev", again)

    opening = asyncio.create_task(
        hub.open_screen(
            "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
        )
    )
    await asyncio.sleep(0.05)
    assert not opening.done()
    await hub.on_device_message("dev", {"t": "hello", "v": 1, "executor": True})

    with pytest.raises(DeviceNotReady):
        await opening
    assert not [frame for frame in again.sent if frame["t"] == "session.create"]


class _BlockedTransport(FakeDeviceTransport):
    """A link whose peer stops reading in the middle of one frame (``"busy"``)
    until it is let go: every later frame to the machine queues behind it."""

    def __init__(self) -> None:
        super().__init__()
        self.writing = asyncio.Event()
        self.let_go = asyncio.Event()

    async def send_json(self, msg: dict) -> None:
        if msg["t"] == "busy":
            self.writing.set()
            await self.let_go.wait()
        await super().send_json(msg)


@pytest.mark.parametrize("request_kind", ["open", "reassert", "exec"])
async def test_a_request_held_behind_another_frame_goes_to_no_connector_it_did_not_ask(
    request_kind,
):
    """A request only a connector that runs the platform's Python can serve is
    let through on the connection that said so, then waits behind a frame the
    machine is slow to take. The machine dials in again meanwhile, on a
    connector from before the platform's Python: the request is refused, and
    nothing of it reaches that connector."""
    from app.domain.agent import device_link

    hub = DeviceHub()
    first = _BlockedTransport()
    await hub.attach_device("dev", first)
    await hub.on_device_message("dev", CONNECTOR_HELLO)
    screen = await hub.open_screen(
        "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
    )
    busy = asyncio.create_task(hub._device("dev").send({"t": "busy"}))
    await first.writing.wait()
    request = asyncio.create_task(
        {
            "open": lambda: hub.open_screen(
                "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
            ),
            "reassert": lambda: hub.reassert_screen(
                screen, command=["bash", "-lc", "launch"]
            ),
            "exec": lambda: hub.exec("dev", [device_link.PYTHON, "-"], stdin=""),
        }[request_kind]()
    )
    await asyncio.sleep(0)
    older = FakeDeviceTransport()
    reconnect = asyncio.create_task(hub.attach_device("dev", older))
    await asyncio.sleep(0)
    first.let_go.set()
    await asyncio.gather(busy, reconnect, return_exceptions=True)
    await asyncio.sleep(0.05)
    await hub.on_device_message("dev", {"t": "hello", "v": 1, "executor": True})

    with pytest.raises(DeviceNotReady):
        await asyncio.wait_for(request, timeout=5)
    assert [frame["t"] for frame in older.sent] == ["welcome"]


async def test_a_screen_is_not_started_again_by_a_connector_without_the_platforms_python():
    """A screen the hub knows of is asserted again after its machine
    reconnected, and the connector on the new connection is a build from
    before the platform's Python: the launch it would run again stops at once
    there, so it is not sent. The assertion waits for that connection's
    `hello`, and is refused when it does not say the connector has one."""
    hub = DeviceHub()
    first = FakeDeviceTransport()
    await hub.attach_device("dev", first)
    await hub.on_device_message("dev", CONNECTOR_HELLO)
    screen = await hub.open_screen(
        "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
    )
    await hub.detach_device("dev", first)
    again = FakeDeviceTransport()
    await hub.attach_device("dev", again)

    asserting = asyncio.create_task(
        hub.reassert_screen(screen, command=["bash", "-lc", "launch"])
    )
    await asyncio.sleep(0.05)
    assert not asserting.done()
    await hub.on_device_message("dev", {"t": "hello", "v": 1, "executor": True})

    with pytest.raises(DeviceNotReady) as refused:
        await asserting
    assert refused.value.failure_code == "connector_updating"
    assert not [frame for frame in again.sent if frame["t"] == "session.create"]


async def test_a_connector_that_could_not_place_its_python_is_sent_no_launch():
    """A machine dials in to a connection service that has never looked at it
    (it restarted since the machine's Python was last checked), on a
    connector that knows of the platform's Python but could not place it this
    time and says why. A room's screen is not opened there, which would start
    a launch that stops at once: the room is told the connector's own reason
    and no screen is listed. On a connector that placed one the screen opens;
    when the machine comes back once more on one that could not, the screen
    is not asserted again there either, and goes to the next that placed one."""
    hub = DeviceHub()
    unplaced = FakeDeviceTransport()
    await hub.attach_device("dev", unplaced)
    await hub.on_device_message("dev", NO_PYTHON_HELLO)

    with pytest.raises(DeviceNotReady) as refused:
        await hub.open_screen(
            "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
        )
    assert "missing sqlite3" in str(refused.value)
    assert hub.all_online_screens() == []
    assert not [f for f in unplaced.sent if f["t"] == "session.create"]

    placed = FakeDeviceTransport()
    await hub.attach_device("dev", placed)
    await hub.on_device_message("dev", CONNECTOR_HELLO)
    screen = await hub.open_screen(
        "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
    )
    again = FakeDeviceTransport()
    await hub.attach_device("dev", again)
    await hub.on_device_message("dev", NO_PYTHON_HELLO)

    with pytest.raises(DeviceNotReady) as refused:
        await hub.reassert_screen(screen, command=["bash", "-lc", "launch"])
    assert "missing sqlite3" in str(refused.value)
    assert not [f for f in again.sent if f["t"] == "session.create"]

    healthy = FakeDeviceTransport()
    await hub.attach_device("dev", healthy)
    await hub.on_device_message("dev", CONNECTOR_HELLO)
    await hub.reassert_screen(screen, command=["bash", "-lc", "launch"])
    assert [f["sid"] for f in healthy.sent if f["t"] == "session.create"] == [
        screen.sid
    ]


class _LaunchWriteTimesOut(FakeDeviceTransport):
    """A link whose write of a screen's launch fails with a timeout, while the
    machine stays connected."""

    async def send_json(self, msg: dict) -> None:
        if msg["t"] == "session.create":
            raise TimeoutError
        await super().send_json(msg)


@pytest.mark.parametrize("failure", ["write_timed_out", "caller_stopped_waiting"])
async def test_a_screen_whose_launch_did_not_go_out_is_not_listed(failure):
    """A connected machine's screen list shows a screen only once its launch
    went out: a launch whose write failed, or whose caller stopped waiting
    while it was held behind another frame, leaves no screen listed."""
    hub = DeviceHub()
    link = (
        _LaunchWriteTimesOut() if failure == "write_timed_out" else _BlockedTransport()
    )
    await hub.attach_device("dev", link)
    await hub.on_device_message("dev", CONNECTOR_HELLO)
    if isinstance(link, _BlockedTransport):
        busy = asyncio.create_task(hub._device("dev").send({"t": "busy"}))
        await link.writing.wait()

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            hub.open_screen(
                "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
            ),
            timeout=0.2,
        )

    assert hub.is_online("dev")
    assert hub.all_online_screens() == []
    if isinstance(link, _BlockedTransport):
        link.let_go.set()
        await busy


@pytest.mark.parametrize("arrived", ["raised_here", "relayed_as_words"])
async def test_a_page_is_told_a_connector_is_updating_in_its_readers_language(arrived):
    """A page asking about a room whose machine's connector is still updating
    is answered with the sentence's catalog key beside its words, so an English
    reader reads English: raised in this process, or relayed through the
    connection owner as words and the code it carries."""
    import httpx
    from fastapi import FastAPI

    from app.core.errors import register_exception_handlers
    from app.domain.agent.device_contract import still_updating
    from app.domain.agent.device_hub import DeviceCallError

    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/status")
    async def status():
        refusal = still_updating()
        if arrived == "relayed_as_words":
            raise DeviceCallError(str(refusal), failure_code=refusal.failure_code)
        raise refusal

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://backend"
    ) as client:
        response = await client.get("/status", headers={"Accept-Language": "en"})
    error = response.json()["error"]
    assert response.status_code == 502
    assert error["failure_code"] == "connector_updating"
    assert error["i18n"]["key"].endswith("connectorStillUpdating")


class FakeViewer:
    def __init__(self) -> None:
        self.bytes_: list[bytes] = []

    async def send_bytes(self, data: bytes) -> None:
        self.bytes_.append(data)


async def test_close_waits_for_confirmation_and_retries_after_disconnect():
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev", transport)
    await hub.on_device_message("dev", CONNECTOR_HELLO)
    screen = await hub.open_screen("dev", ["sleep", "60"], **_screen_args())
    await hub.detach_device("dev", transport)
    with pytest.raises(DeviceOffline):
        await hub.close_screen("dev", screen.sid)
    assert hub.screen(screen.sid) is screen
    assert screen.closing
    await hub.attach_device("dev", transport)
    await hub.on_device_message("dev", CONNECTOR_HELLO)
    closing = asyncio.create_task(hub.close_screen("dev", screen.sid))
    await asyncio.sleep(0)
    assert not closing.done()
    assert hub.screen(screen.sid) is screen
    request = transport.sent[-1]
    await hub.on_device_message(
        "dev", {"t": "session.result", "id": request["id"], "error": "kill failed"}
    )
    with pytest.raises(RuntimeError, match="kill failed"):
        await closing
    assert hub.screen(screen.sid) is screen
    closing = asyncio.create_task(hub.close_screen("dev", screen.sid))
    await asyncio.sleep(0)
    await hub.on_device_message(
        "dev", {"t": "session.result", "id": transport.sent[-1]["id"]}
    )
    assert await closing is True
    assert hub.screen(screen.sid) is None


async def test_inventory_accepts_a_reply_during_send():
    hub = DeviceHub()

    class ImmediateTransport:
        async def send_json(self, msg):
            if msg["t"] == "session.list":
                await hub.on_device_message(
                    "dev",
                    {
                        "t": "session.result",
                        "id": msg["id"],
                        "value": [{"sid": "survivor"}],
                    },
                )

    await hub.attach_device("dev", ImmediateTransport())
    assert await hub.list_screens("dev") == [{"sid": "survivor"}]


def test_reconnect_reads_inventory_replies_while_recovery_is_running(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.routes.connector import devices
    from app.core.db import get_db

    hub = DeviceHub()
    recovered = []

    class Chat:
        async def recover_sessions(self, device_id):
            inventory = await hub.session_request(
                device_id, {"t": "session.list"}, timeout=1
            )
            recovered.extend(inventory)

    async def last_step_of_recovery(sessions, *, device_id, **_kwargs):
        await hub._device(device_id).send({"t": "recovery.finished"})

    monkeypatch.setattr(devices, "device_hub", hub)
    monkeypatch.setattr("app.api.deps.get_chat_service", lambda: Chat())
    monkeypatch.setattr(
        "app.domain.room_cleanup.retire.sweep_retired_storage", AsyncMock()
    )
    monkeypatch.setattr(
        "app.domain.room_task.checkouts.remove_closed_checkouts",
        last_step_of_recovery,
    )
    app = FastAPI()
    app.include_router(devices.router)
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(
        devices.owner_reads,
        "device_for_token",
        AsyncMock(return_value=SimpleNamespace(device_id="dev", name="fixture")),
    )
    with (
        TestClient(app) as client,
        client.websocket_connect(
            "/connector/agent", headers={"Authorization": "Bearer fixture"}
        ) as ws,
    ):
        assert ws.receive_json()["t"] == "welcome"
        request = ws.receive_json()
        assert request["t"] == "session.list"
        ws.send_json(
            {"t": "session.result", "id": request["id"], "value": [{"sid": "survivor"}]}
        )
        assert ws.receive_json()["t"] == "recovery.finished"
    assert recovered == [{"sid": "survivor"}]


def test_connection_owner_attaches_without_running_business_recovery(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.routes.connector import devices
    from app.core.db import get_db

    hub = DeviceHub()
    monkeypatch.setattr(devices, "device_hub", hub)
    monkeypatch.setattr(devices.settings, "device_connection_owner", True)
    monkeypatch.setattr(
        "app.api.deps.get_chat_service",
        lambda: (_ for _ in ()).throw(AssertionError("owner ran ChatService")),
    )
    app = FastAPI()
    app.include_router(devices.router)
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(
        devices.owner_reads,
        "device_for_token",
        AsyncMock(return_value=SimpleNamespace(device_id="dev", name="fixture")),
    )

    with (
        TestClient(app) as client,
        client.websocket_connect(
            "/connector/agent", headers={"Authorization": "Bearer fixture"}
        ) as ws,
    ):
        assert ws.receive_json()["t"] == "welcome"
        assert hub.is_online("dev")


def _screen_args() -> dict:
    return {
        "agent_user_id": uuid.uuid4(),
        "agent_handle": "agent-x",
        "project_id": uuid.uuid4(),
        "topic_id": uuid.uuid4(),
    }


async def test_attach_sends_welcome():
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    assert t.sent == [{"t": "welcome", "v": 1}]
    assert hub.is_online("dev1")


async def _executor_call():
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev1", transport)
    await hub.on_device_message("dev1", {"t": "hello", "executor": True})
    task = asyncio.create_task(hub.call_executor("dev1", "/room/state", "ping", {}))
    await asyncio.sleep(0)
    return hub, transport, task, transport.sent[-1]["id"]


async def test_executor_does_not_wait_for_an_unsupported_connector():
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev1", transport)
    with pytest.raises(RuntimeError, match="updating"):
        await hub.call_executor("dev1", "/room/state", "ping", {})
    assert len(transport.sent) == 1


async def test_executor_result_waits_for_complete_response(caplog):
    caplog.set_level("DEBUG", logger="app.domain.agent.device_hub")
    hub, transport, task, identifier = await _executor_call()
    data = json.dumps({"result": {"text": "中文"}}, ensure_ascii=False).encode()
    for chunk in (data[:23], data[23:]):
        await hub.on_device_message("dev1", wire.execution_data(identifier, chunk))
    assert not task.done()
    await hub.on_device_message("dev1", wire.execution_result(identifier))
    assert await task == {"text": "中文"}
    messages = [r.message for r in caplog.records if "execution_timing" in r.message]
    assert [m.split("stage=", 1)[1].split()[0] for m in messages] == [
        "device_send_start",
        "device_sent",
        "device_first_data",
        "device_complete",
    ]
    assert all(f"trace={identifier}" in m for m in messages)
    assert all("中文" not in m for m in messages)


async def test_executor_disconnect_reports_unknown_outcome_without_replay():
    hub, transport, task, _ = await _executor_call()
    await hub.detach_device("dev1", transport)
    with pytest.raises(DeviceOffline):
        await task
    assert len([m for m in transport.sent if m["t"] == "execution.call"]) == 1


async def test_executor_cancellation_reaches_connector():
    _, transport, task, identifier = await _executor_call()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert transport.sent[-1] == {"t": "exec.cancel", "id": identifier}


async def test_executor_interrupted_response_is_not_returned_as_success():
    hub, _, task, identifier = await _executor_call()
    await hub.on_device_message(
        "dev1", wire.execution_result(identifier, "executor disconnected")
    )
    with pytest.raises(RuntimeError, match="disconnected"):
        await task


async def test_open_screen_sends_session_create_and_registers_token():
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", CONNECTOR_HELLO)
    screen = await hub.open_screen("dev1", ["claude"], env={"K": "V"}, **_screen_args())
    create = t.sent[-1]
    assert create["t"] == "session.create"
    assert create["command"] == ["claude"]
    assert create["env"] == {"K": "V"} and create["screen"] == screen.token
    assert hub.screen(screen.sid) is screen


async def test_open_screen_on_an_offline_device_is_not_reported_as_opened():
    """No link means nothing was written: the caller must not be told it was.

    A turn that trusted the return waited on a runner that was never started,
    until its own timeout (the caller had checked `is_online` a moment before
    the drop). The screen stays on the books so cleanup and a later reassert
    can still find it.
    """
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.detach_device("dev1", t)

    with pytest.raises(DeviceOffline):
        await hub.open_screen("dev1", ["claude"], **_screen_args())
    assert t.sent == [{"t": "welcome", "v": 1}], "nothing was sent into the void"
    assert len(hub._screens) == 1, "the registry keeps it for cleanup and reassert"


async def test_reassert_screen_on_an_offline_device_says_so():
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", CONNECTOR_HELLO)
    screen = await hub.open_screen("dev1", ["claude"], **_screen_args())
    await hub.detach_device("dev1", t)

    with pytest.raises(DeviceOffline):
        await hub.reassert_screen(screen, command=["claude", "--new"])
    assert len(t.sent) == 2, "only the welcome and the first create went out"


async def test_exec_on_an_offline_device_fails_at_once_instead_of_timing_out():
    hub = DeviceHub()
    with pytest.raises(DeviceOffline):
        await hub.exec("never-attached", ["true"], timeout=1)
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.detach_device("dev1", t)
    with pytest.raises(DeviceOffline):
        await hub.exec("dev1", ["true"], timeout=1)
    assert t.sent == [{"t": "welcome", "v": 1}], "nothing was sent into the void"


async def test_the_hub_can_name_a_machine_and_date_its_last_frame():
    hub = DeviceHub()
    assert hub.device_name("dev1") == "dev1", "unknown machines answer to their id"
    assert hub.last_seen_age("dev1") is None
    await hub.attach_device("dev1", FakeDeviceTransport(), name="andy 的笔记本")
    assert hub.device_name("dev1") == "andy 的笔记本"
    assert hub.last_seen_age("dev1") is None, "attached, but it has not spoken yet"
    await hub.on_device_message("dev1", {"t": "heartbeat"})
    age = hub.last_seen_age("dev1")
    assert age is not None and 0 <= age < 1


async def test_hello_version_skew_is_flagged_not_fatal():
    seen: list[int | None] = []

    class Hub(DeviceHub):
        def _on_version_skew(self, device_id: str, proto: int | None) -> None:
            seen.append(proto)

    hub = Hub()
    await hub.attach_device("dev1", FakeDeviceTransport())
    await hub.on_device_message("dev1", {"t": "hello", "v": 999})
    assert seen == [999]  # flagged, connection stays up


async def test_screen_data_fans_out_to_viewers_only():
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", CONNECTOR_HELLO)
    screen = await hub.open_screen("dev1", ["claude"], **_screen_args())
    viewer = FakeViewer()
    await hub.attach_viewer("dev1", screen.sid, viewer)
    assert t.sent[-1]["t"] == "screen.subscribe"  # first viewer subscribes

    await hub.on_device_message(
        "dev1",
        {
            "t": "screen.data",
            "sid": screen.sid,
            "data": base64.b64encode(b"px").decode(),
        },
    )
    assert viewer.bytes_ == [b"px"]


async def test_screens_in_project_only_counts_online():
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", CONNECTOR_HELLO)
    args = _screen_args()
    project = args["project_id"]
    screen = await hub.open_screen("dev1", ["claude"], **args)
    assert hub.screens_in_project(project) == [screen]
    await hub.detach_device("dev1", t)
    assert hub.screens_in_project(project) == []


async def test_adopt_screen_reregisters_running_screen_after_restart():
    # After a server restart the device re-announces the screens it kept
    # alive; adopting rebinds sid + screen token to the agent identity so viewers and
    # attribution work again without restarting the screen.
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    agent = uuid.uuid4()
    project, topic = uuid.uuid4(), uuid.uuid4()
    screen = hub.adopt_screen(
        "dev1",
        "s-kept",
        token="kept-tok",
        agent_user_id=agent,
        agent_handle="agent-x",
        project_id=project,
        topic_id=topic,
    )
    assert hub.screen("s-kept") is screen
    assert screen.agent_user_id == agent and screen.topic_id == topic
    # Idempotent: adopting the same sid returns the already-registered screen.
    again = hub.adopt_screen(
        "dev1",
        "s-kept",
        token="kept-tok",
        agent_user_id=agent,
        agent_handle="agent-x",
        project_id=project,
        topic_id=topic,
    )
    assert again is screen
    with pytest.raises(ValueError, match="identity"):
        hub.adopt_screen(
            "other-device",
            "s-kept",
            token="kept-tok",
            agent_user_id=agent,
            agent_handle="agent-x",
            project_id=project,
            topic_id=topic,
        )


async def test_inbound_frame_updates_last_seen():
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", {"t": "heartbeat"})
    assert hub._device("dev1").last_seen > 0


async def test_screens_for_topic_spans_devices_online_or_not():
    """The lifecycle reaper reverse-looks-up a topic's screen to free it. topic_id is
    globally unique, so the lookup returns every device's screen for it — including
    one whose device has gone offline since it was opened."""
    hub = DeviceHub()
    await hub.attach_device("dev1", FakeDeviceTransport())
    await hub.on_device_message("dev1", CONNECTOR_HELLO)
    topic = uuid.uuid4()
    a = await hub.open_screen(
        "dev1", ["claude"], **{**_screen_args(), "topic_id": topic}
    )
    # dev2 opened its screen and then went offline — it is still registered.
    dev2 = FakeDeviceTransport()
    await hub.attach_device("dev2", dev2)
    await hub.on_device_message("dev2", CONNECTOR_HELLO)
    b = await hub.open_screen(
        "dev2", ["claude"], **{**_screen_args(), "topic_id": topic}
    )
    await hub.detach_device("dev2", dev2)
    other = await hub.open_screen("dev1", ["claude"], **_screen_args())

    found = {s.sid for s in hub.screens_for_topic(topic)}
    assert found == {a.sid, b.sid}
    assert other.sid not in found  # a different topic is not swept in


async def test_reassert_screen_resends_adopt_create_under_same_identity():
    """Re-asserting an existing screen re-sends session.create with `adopt` and the
    SAME sid + screen token (the cli's re-provision path): a live device session
    keeps running; one lost to a connector restart — or to a create that was never
    delivered — is respawned without changing the screen's identity."""
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", CONNECTOR_HELLO)
    screen = await hub.open_screen("dev1", ["claude"], **_screen_args())

    await hub.reassert_screen(screen, command=["claude", "--new"], env={"K": "V"})
    create = t.sent[-1]
    assert create["t"] == "session.create" and create["adopt"] is True
    assert create["sid"] == screen.sid and create["screen"] == screen.token
    assert create["command"] == ["claude", "--new"]
    assert create["env"] == {"K": "V"}
    # The registry still resolves the screen by the same sid.
    assert hub.screen(screen.sid) is screen
    assert screen.command == ["claude", "--new"]


async def test_session_error_is_logged_with_its_reason(caplog):
    """The one frame that says WHY a screen failed to start must not vanish: it is
    kept in the log (there is no pending future to fail — the turn surfaces the loss
    as a prompt timeout)."""
    import logging

    hub = DeviceHub()
    await hub.attach_device("dev1", FakeDeviceTransport())
    await hub.on_device_message("dev1", CONNECTOR_HELLO)
    screen = await hub.open_screen("dev1", ["claude"], **_screen_args())
    with caplog.at_level(logging.WARNING, logger="app.domain.agent.device_hub"):
        await hub.on_device_message(
            "dev1",
            {"t": "session.error", "sid": screen.sid, "error": "terminal: spawn boom"},
        )
    assert any(
        screen.sid in r.getMessage() and "terminal: spawn boom" in r.getMessage()
        for r in caplog.records
    )


# --- connector staleness -------------------------------------------------------
# A connector drops a frame it does not recognise without answering it, so a
# machine left behind by a compatibly-added capability looks healthy right up
# until something times out somewhere unrelated. `hello` is the only moment the
# server can see which binary it is talking to, and `update` is the only frame
# old enough that every build understands it.


def _publish(tmp_path, target: str, payload: bytes) -> str:
    binary = tmp_path / target / "cheesehost"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


async def test_connector_that_names_no_build_is_told_to_update(tmp_path, monkeypatch):
    monkeypatch.setattr(connector_build, "dist_dir", lambda: tmp_path)
    _publish(tmp_path, "linux-amd64", b"current build")
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", {"t": "hello", "v": 1})
    assert t.sent[-1] == {"t": "update"}


async def test_connector_that_names_no_build_is_left_alone_with_nothing_to_serve(
    tmp_path, monkeypatch
):
    """Telling a machine to fetch a build we do not have costs it a failed
    download on every reconnect and fixes nothing."""
    monkeypatch.setattr(connector_build, "dist_dir", lambda: tmp_path)
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", {"t": "hello", "v": 1})
    assert t.sent == [{"t": "welcome", "v": 1}]


async def test_connector_running_our_bytes_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(connector_build, "dist_dir", lambda: tmp_path)
    digest = _publish(tmp_path, "linux-amd64", b"current build")
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message(
        "dev1", {"t": "hello", "v": 1, "build": digest, "target": "linux-amd64"}
    )
    assert t.sent == [{"t": "welcome", "v": 1}]


async def test_connector_running_other_bytes_is_told_to_update(tmp_path, monkeypatch):
    monkeypatch.setattr(connector_build, "dist_dir", lambda: tmp_path)
    _publish(tmp_path, "linux-amd64", b"current build")
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message(
        "dev1", {"t": "hello", "v": 1, "build": "d" * 64, "target": "linux-amd64"}
    )
    assert t.sent[-1] == {"t": "update"}


async def test_connector_that_cannot_hash_itself_is_left_alone(tmp_path, monkeypatch):
    """It named a platform, so it is new enough to be identified; without a
    digest there is nothing to compare. Updating on that half-answer would
    re-exec the machine on every reconnect and never converge."""
    monkeypatch.setattr(connector_build, "dist_dir", lambda: tmp_path)
    _publish(tmp_path, "linux-amd64", b"current build")
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", {"t": "hello", "v": 1, "target": "linux-amd64"})
    assert t.sent == [{"t": "welcome", "v": 1}]


async def test_update_is_pushed_once_per_connection_and_again_on_reconnect(
    tmp_path, monkeypatch
):
    """A self-update that fails leaves the machine on the build it has. Saying so
    once per connection retries at the machine's own reconnect cadence instead of
    on every frame of a connection where the answer cannot change."""
    monkeypatch.setattr(connector_build, "dist_dir", lambda: tmp_path)
    _publish(tmp_path, "linux-amd64", b"current build")
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message("dev1", {"t": "hello", "v": 1})
    await hub.on_device_message("dev1", {"t": "hello", "v": 1})
    assert [m for m in t.sent if m["t"] == "update"] == [{"t": "update"}]

    await hub.detach_device("dev1", t)
    t2 = FakeDeviceTransport()
    await hub.attach_device("dev1", t2)
    await hub.on_device_message("dev1", {"t": "hello", "v": 1})
    assert t2.sent[-1] == {"t": "update"}


@pytest.fixture
def origin(tmp_path, monkeypatch):
    """The backend that publishes the connector, apart from this process.

    This process keeps a copy of its own (``dist_dir``), as the connection owner
    does in its image, and it can lag the origin's: the owner is not restarted
    by a release."""
    import httpx

    from app.core.config import settings

    published: dict[str, bytes] = {}

    def answer(request: httpx.Request) -> httpx.Response:
        target = request.url.path.split("/")[3]
        if target not in published:
            return httpx.Response(404)
        digest = hashlib.sha256(published[target]).hexdigest()
        return httpx.Response(200, headers={"X-Checksum-SHA256": digest})

    monkeypatch.setattr(settings, "connector_origin_url", "http://origin")
    monkeypatch.setattr(
        connector_build, "origin_transport", httpx.MockTransport(answer)
    )
    monkeypatch.setattr(connector_build, "_published", {})
    monkeypatch.setattr(connector_build, "dist_dir", lambda: tmp_path)
    return published


async def _hello(build: bytes) -> FakeDeviceTransport:
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message(
        "dev1",
        {
            "t": "hello",
            "v": 1,
            "build": hashlib.sha256(build).hexdigest(),
            "target": "linux-amd64",
        },
    )
    return t


async def test_a_connector_on_the_published_build_is_left_alone_however_old_our_copy(
    origin, tmp_path
):
    _publish(tmp_path, "linux-amd64", b"owner's older build")
    origin["linux-amd64"] = b"published build"
    t = await _hello(b"published build")
    assert t.sent == [{"t": "welcome", "v": 1}]


async def test_a_connector_on_our_older_copy_is_still_told_to_update(origin, tmp_path):
    _publish(tmp_path, "linux-amd64", b"owner's older build")
    origin["linux-amd64"] = b"published build"
    t = await _hello(b"owner's older build")
    assert t.sent[-1] == {"t": "update"}


async def test_a_connector_is_left_alone_when_the_origin_cannot_say(origin, tmp_path):
    """Only ever on a definite answer: updating on a guess re-execs the machine
    on every reconnect and never converges."""
    _publish(tmp_path, "linux-amd64", b"owner's older build")
    t = await _hello(b"some build")
    assert t.sent == [{"t": "welcome", "v": 1}]


async def _updates_told(t: FakeDeviceTransport) -> int:
    """How many times the machine has been told to update, once the hub has
    finished asking."""
    for _ in range(50):
        await asyncio.sleep(0.01)
    return sum(1 for m in t.sent if m["t"] == "update")


async def test_a_connected_machine_is_told_about_a_build_published_after_it_dialled_in(
    origin, monkeypatch
):
    """A release publishes a new connector while machines stay connected. One
    that was current when it said hello is told to update once the newer build
    is out, without waiting to reconnect, and once per build rather than on
    every heartbeat."""
    from app.domain.agent import device_hub

    monkeypatch.setattr(device_hub, "BUILD_CHECK_S", 0.0)
    monkeypatch.setattr(connector_build, "PUBLISHED_TTL_S", 0.0)
    origin["linux-amd64"] = b"build one"
    hub = DeviceHub()
    t = FakeDeviceTransport()
    await hub.attach_device("dev1", t)
    await hub.on_device_message(
        "dev1",
        {
            "t": "hello",
            "v": 1,
            "build": hashlib.sha256(b"build one").hexdigest(),
            "target": "linux-amd64",
        },
    )
    await hub.on_device_message("dev1", {"t": "heartbeat"})
    assert await _updates_told(t) == 0

    origin["linux-amd64"] = b"build two"
    await hub.on_device_message("dev1", {"t": "heartbeat"})
    assert await _updates_told(t) == 1

    await hub.on_device_message("dev1", {"t": "heartbeat"})
    assert await _updates_told(t) == 1

    origin["linux-amd64"] = b"build three"
    await hub.on_device_message("dev1", {"t": "heartbeat"})
    assert await _updates_told(t) == 2


class DyingTransport(FakeDeviceTransport):
    """A socket whose peer vanishes mid-life: writes start failing, but the
    receive loop hears nothing, so nobody calls ``detach_device``."""

    def __init__(self) -> None:
        super().__init__()
        self.alive = True

    async def send_json(self, msg: dict) -> None:
        if not self.alive:
            raise ConnectionError(
                'Cannot call "send" once a close message has been sent.'
            )
        self.sent.append(msg)


async def test_a_failed_send_takes_the_device_offline_and_leaks_nothing():
    hub = DeviceHub()
    transport = DyingTransport()
    await hub.attach_device("dev", transport)
    await hub.on_device_message("dev", {"t": "hello", "executor": True})
    waiting = asyncio.create_task(hub.call_executor("dev", "/state", "ping", {}))
    await asyncio.sleep(0)
    assert not waiting.done()
    transport.alive = False
    # The first write into the dead link fails at once, not after the timeout.
    with pytest.raises(DeviceOffline):
        await asyncio.wait_for(hub.exec("dev", ["true"], timeout=30), 1)
    assert not hub.is_online("dev") and "dev" not in hub.online_device_ids()
    # Work that was waiting on the link learns it is gone, and nothing waits on.
    with pytest.raises(DeviceOffline):
        await waiting
    assert hub._device("dev").exec_pending == {}
    assert hub._device("dev").executor_pending == {}
    # A later caller does not even try the dead link.
    with pytest.raises(DeviceOffline):
        await hub.exec("dev", ["true"], timeout=1)
    # The machine dialing back in is fully usable again.
    fresh = FakeDeviceTransport()
    await hub.attach_device("dev", fresh)
    assert hub.is_online("dev")
    pending = asyncio.create_task(hub.exec("dev", ["true"], timeout=1))
    await asyncio.sleep(0)
    assert fresh.sent[-1]["t"] == "exec"
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending


async def test_a_call_whose_own_write_finds_the_link_dead_leaves_no_unread_failure():
    """The call registers its future, then writes; the write is what discovers
    the peer gone, and ``drop_transport`` fails the future the writer never
    gets to await. asyncio reports such a future at collection as 「Future
    exception was never retrieved」 — an ERROR with no route, for a device the
    caller has already been told is offline. Several a day on 2026-09-18."""
    import gc

    hub = DeviceHub()
    transport = DyingTransport()
    await hub.attach_device("dev", transport)
    await hub.on_device_message("dev", {"t": "hello", "executor": True})
    transport.alive = False
    unread: list[dict] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _loop, context: unread.append(context))
    try:
        with pytest.raises(DeviceOffline):
            await hub.call_executor("dev", "/state", "ping", {})
        with pytest.raises(DeviceOffline):
            await hub.list_screens("dev")
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)
    assert unread == []


async def test_the_machines_own_failure_arrives_as_a_device_call_error():
    """The words are the machine's, and the type says so — a caller can tell
    「the runner's socket is not there」 from a fault of this process."""
    from app.domain.agent.device_hub import DeviceCallError

    hub, _, task, identifier = await _executor_call()
    await hub.on_device_message(
        "dev1",
        wire.execution_result(
            identifier,
            "dial unix /tmp/cheese-execution-1000-0c5e.sock: connect: "
            "no such file or directory",
        ),
    )
    with pytest.raises(DeviceCallError, match="no such file"):
        await task
    # And the runner's own refusal, which comes back inside the JSON it wrote.
    hub, _, task, identifier = await _executor_call()
    data = json.dumps({"error": "Request ID already belongs to different input"})
    await hub.on_device_message("dev1", wire.execution_data(identifier, data.encode()))
    await hub.on_device_message("dev1", wire.execution_result(identifier))
    with pytest.raises(DeviceCallError, match="Request ID"):
        await task


class StalledTransport:
    """A link whose peer stopped reading: a write waits for a buffer that never
    drains, as the server's does for a machine asleep behind the proxy."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.stalled = False

    async def send_json(self, msg: dict) -> None:
        if self.stalled:
            await asyncio.Event().wait()
        self.sent.append(msg)


async def test_a_call_whose_frame_cannot_leave_fails_when_the_link_is_dropped():
    hub = DeviceHub()
    transport = StalledTransport()
    await hub.attach_device("dev", transport)
    transport.stalled = True
    stuck = asyncio.create_task(hub.exec("dev", ["true"], timeout=600))
    queued = asyncio.create_task(hub.exec("dev", ["false"], timeout=600))
    await asyncio.sleep(0.05)
    assert not stuck.done() and not queued.done()

    await hub.detach_device("dev", transport)

    for call in (stuck, queued):
        with pytest.raises(DeviceOffline):
            await asyncio.wait_for(call, 1)
    # The machine dialing back in is not held behind the frame that never left.
    fresh = FakeDeviceTransport()
    await asyncio.wait_for(hub.attach_device("dev", fresh), 1)
    assert fresh.sent == [{"t": "welcome", "v": 1}]


async def test_a_reconnect_frees_what_waited_on_the_stalled_link():
    hub = DeviceHub()
    transport = StalledTransport()
    await hub.attach_device("dev", transport)
    transport.stalled = True
    stuck = asyncio.create_task(hub.exec("dev", ["true"], timeout=600))
    await asyncio.sleep(0.05)

    fresh = FakeDeviceTransport()
    await asyncio.wait_for(hub.attach_device("dev", fresh), 1)

    with pytest.raises(DeviceOffline):
        await asyncio.wait_for(stuck, 1)
    assert fresh.sent == [{"t": "welcome", "v": 1}]


async def test_an_exec_waiting_for_its_answer_fails_when_the_link_drops():
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev", transport)
    waiting = asyncio.create_task(hub.exec("dev", ["python3", "-"], timeout=660))
    await asyncio.sleep(0)
    assert transport.sent[-1]["t"] == "exec"

    await hub.detach_device("dev", transport)

    with pytest.raises(DeviceOffline):
        await asyncio.wait_for(waiting, 1)


def _socket_app(monkeypatch, hub):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import FastAPI

    from app.api.routes.connector import devices
    from app.core.db import get_db

    monkeypatch.setattr(devices, "device_hub", hub)
    monkeypatch.setattr(devices.settings, "device_connection_owner", True)
    app = FastAPI()
    app.include_router(devices.router)
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(
        devices.owner_reads,
        "device_for_token",
        AsyncMock(return_value=SimpleNamespace(device_id="dev", name="fixture")),
    )
    return app


def _online_after(hub, seconds: float) -> bool:
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and hub.is_online("dev"):
        time.sleep(0.02)
    return hub.is_online("dev")


def test_a_connector_that_falls_silent_is_taken_offline(monkeypatch):
    """A machine that sleeps behind the proxy leaves its socket open for as
    long as it sleeps. It stops heartbeating, and that is what takes it
    offline, not the socket closing minutes later."""
    from fastapi.testclient import TestClient

    from app.domain.agent import device_hub as hub_module

    monkeypatch.setattr(hub_module, "LINK_SILENCE_S", 0.3)
    hub = DeviceHub()
    with (
        TestClient(_socket_app(monkeypatch, hub)) as client,
        client.websocket_connect(
            "/connector/agent", headers={"Authorization": "Bearer fixture"}
        ) as ws,
    ):
        assert ws.receive_json()["t"] == "welcome"
        ws.send_json({"t": "heartbeat"})
        assert _online_after(hub, 0.2), "a beat just now: still there"
        assert not _online_after(hub, 2), "three beats missed: gone"


def test_a_connector_that_keeps_beating_stays_online(monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from app.domain.agent import device_hub as hub_module

    monkeypatch.setattr(hub_module, "LINK_SILENCE_S", 0.3)
    hub = DeviceHub()
    with (
        TestClient(_socket_app(monkeypatch, hub)) as client,
        client.websocket_connect(
            "/connector/agent", headers={"Authorization": "Bearer fixture"}
        ) as ws,
    ):
        assert ws.receive_json()["t"] == "welcome"
        for _ in range(10):
            ws.send_json({"t": "heartbeat"})
            time.sleep(0.1)
        assert hub.is_online("dev")


def test_a_connector_that_never_heartbeats_is_not_judged_by_silence(monkeypatch):
    """One built before heartbeats says nothing between calls; its silence is
    not evidence, and it stays online until its socket closes."""
    from fastapi.testclient import TestClient

    from app.domain.agent import device_hub as hub_module

    monkeypatch.setattr(hub_module, "LINK_SILENCE_S", 0.3)
    hub = DeviceHub()
    with (
        TestClient(_socket_app(monkeypatch, hub)) as client,
        client.websocket_connect(
            "/connector/agent", headers={"Authorization": "Bearer fixture"}
        ) as ws,
    ):
        assert ws.receive_json()["t"] == "welcome"
        ws.send_json({"t": "hello", "v": 1})
        assert _online_after(hub, 1)


def test_a_late_hello_from_a_replaced_connection_says_nothing_about_the_current_one(
    monkeypatch,
):
    """A machine dials in twice with the dials overlapping. The second
    connection says hello first, on a connector that placed the platform's
    Python, and a room's screen opens on it. The first connection's hello
    arrives only then, from a connector that could not place one. The machine
    is still served by the second connection, so the next screen opens there
    too."""
    import functools
    import threading

    from fastapi.testclient import TestClient

    hub = DeviceHub()
    heard = {name: threading.Event() for name in ("current", "replaced")}
    receive = hub.on_device_message

    async def observed(device_id, message, *args):
        await receive(device_id, message, *args)
        if message.get("build") in heard:
            heard[message["build"]].set()

    monkeypatch.setattr(hub, "on_device_message", observed)
    uri, headers = "/connector/agent", {"Authorization": "Bearer fixture"}
    with (
        TestClient(_socket_app(monkeypatch, hub)) as client,
        client.websocket_connect(uri, headers=headers) as replaced,
    ):
        assert replaced.receive_json()["t"] == "welcome"
        with client.websocket_connect(uri, headers=headers) as current:
            assert current.receive_json()["t"] == "welcome"
            current.send_json({**CONNECTOR_HELLO, "build": "current"})
            assert heard["current"].wait(3)
            open_room = functools.partial(
                hub.open_screen, "dev", ["true"], agent_user_id=1, agent_handle="a"
            )
            first = client.portal.call(open_room)
            assert current.receive_json()["sid"] == first.sid

            replaced.send_json({**NO_PYTHON_HELLO, "build": "replaced"})
            assert heard["replaced"].wait(3)
            second = client.portal.call(open_room)
            assert current.receive_json()["sid"] == second.sid


@pytest.mark.parametrize(
    "argv",
    [
        ["cheese-python", "-"],
        ["sh", "-c", 'exec "${CHEESE_PYTHON:?}" "$0" control', "client.py"],
    ],
)
async def test_the_platforms_python_goes_only_to_a_connector_that_placed_one(argv):
    """A connector built before it placed a Python of the platform's runs an
    exec of it on whatever `python3` PATH finds (on a person's machine, theirs)
    or not at all, and is being told to update. So nothing that runs on the
    platform's Python is sent to it: the call is not ready, as for a machine
    still updating, until the connector says in `hello` that it has one."""
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev", transport)
    await hub.on_device_message("dev", {"t": "hello", "v": 1, "executor": True})

    with pytest.raises(DeviceNotReady):
        await hub.exec("dev", argv, timeout=5)
    assert not [frame for frame in transport.sent if frame["t"] == "exec"]

    await hub.on_device_message(
        "dev", {"t": "hello", "v": 1, "executor": True, "python": True}
    )
    answered = asyncio.create_task(hub.exec("dev", argv, timeout=5))
    await asyncio.sleep(0)
    (sent,) = [frame for frame in transport.sent if frame["t"] == "exec"]
    assert sent["command"] == argv
    await hub.on_device_message(
        "dev", {"t": "exec.result", "id": sent["id"], "stdout": "ok", "exit": 0}
    )
    assert (await answered)["stdout"] == "ok"


@pytest.mark.parametrize(
    ("hello", "refused"),
    [
        ({"t": "hello", "v": 1, "python": True}, False),
        ({"t": "hello", "v": 1, "executor": True}, True),
    ],
)
async def test_a_command_on_the_platforms_python_waits_for_a_fresh_owners_first_hello(
    hello, refused
):
    """A connection owner that has just started has never seen any machine:
    each one dials in again, and a command for it can arrive before that
    machine's first `hello` says what it can run. The command waits for that
    hello, as a launch does, instead of telling a current connector it is
    still updating; one whose hello says it has no platform Python is still
    refused, and is sent nothing."""
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev", transport)

    running = asyncio.create_task(hub.exec("dev", ["cheese-python", "-"], timeout=5))
    await asyncio.sleep(0.05)
    assert not running.done()
    await hub.on_device_message("dev", hello)

    if refused:
        with pytest.raises(DeviceNotReady):
            await running
        assert not [frame for frame in transport.sent if frame["t"] == "exec"]
        return
    await asyncio.sleep(0)
    (sent,) = [frame for frame in transport.sent if frame["t"] == "exec"]
    await hub.on_device_message(
        "dev", {"t": "exec.result", "id": sent["id"], "stdout": "ok", "exit": 0}
    )
    assert (await running)["stdout"] == "ok"


async def test_a_launch_waits_for_a_connector_that_has_placed_the_platforms_python():
    """Every launch runs the platform's programs on its Python, and the
    launch's own script travels where no command line shows it. A connector
    that has not said it has one is not asked to start one: the room is told
    it is still updating, at once, rather than waiting for a runner that
    would never come up."""
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev", transport)
    await hub.on_device_message("dev", {"t": "hello", "v": 1, "executor": True})

    with pytest.raises(DeviceNotReady) as refused:
        await hub.open_screen(
            "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
        )
    assert refused.value.failure_code == "connector_updating"
    assert not [frame for frame in transport.sent if frame["t"] == "session.create"]

    await hub.on_device_message(
        "dev", {"t": "hello", "v": 1, "executor": True, "python": True}
    )
    await hub.open_screen(
        "dev", ["bash", "-lc", "launch"], agent_user_id=1, agent_handle="a"
    )
    assert [frame["t"] for frame in transport.sent].count("session.create") == 1


#: What a connector of this release says first on every connection: among
#: what it can run, the platform's Python, without which no launch is opened
#: (`device_hub.sessions.open_screen`).
CONNECTOR_HELLO = {"t": "hello", "v": 1, "python": True}
#: What a connector of this release says first where it could not place the
#: platform's Python: why, in its words (`CHEESE_NO_PYTHON`).
NO_PYTHON_HELLO = {
    **CONNECTOR_HELLO,
    "no_python": "the connector could not place its Python (missing sqlite3)",
}


async def _program_run():
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev1", transport)
    await hub.on_device_message("dev1", {"t": "hello", "runs": True})
    task = asyncio.create_task(
        hub.run("dev1", ["docker", "exec", "-i", "c"], stdin='{"method":"ping"}')
    )
    await asyncio.sleep(0)
    return hub, transport, task, transport.sent[-1]["id"]


async def test_a_program_answers_with_everything_it_printed():
    """A program's output comes back whole, however many frames it took and
    however large: a file read in a private chat's scratch is not clipped."""
    hub, transport, task, identifier = await _program_run()
    assert transport.sent[-1]["t"] == "execution.run"
    assert transport.sent[-1]["stdin"] == '{"method":"ping"}'
    printed = json.dumps({"content": "中" * 800_000}, ensure_ascii=False).encode()
    for start in range(0, len(printed), 65536):
        await hub.on_device_message(
            "dev1", wire.execution_data(identifier, printed[start : start + 65536])
        )
    await hub.on_device_message("dev1", wire.execution_result(identifier))
    assert await task == printed.decode()


async def test_a_program_that_failed_says_why():
    hub, transport, task, identifier = await _program_run()
    await hub.on_device_message(
        "dev1", wire.execution_result(identifier, "exit status 1: No such container: c")
    )
    with pytest.raises(DeviceCallError, match="No such container"):
        await task


async def test_a_program_is_not_sent_to_a_connector_that_cannot_run_it():
    """A connector built before `execution.run` would drop the frame and leave
    the caller waiting out its timeout: it is not sent one."""
    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev1", transport)
    await hub.on_device_message("dev1", {"t": "hello", "executor": True})
    with pytest.raises(DeviceNotReady):
        await hub.run("dev1", ["true"], stdin="")
    assert [m["t"] for m in transport.sent] == ["welcome"]


async def test_an_exec_whose_program_is_a_shell_word_is_refused_before_it_is_sent():
    """An exec runs its argv with no shell on the machine, so the platform's
    Python spelled for a shell names no program there: refused here, at
    once, rather than failing on the machine as 「executable file not found」
    (#5460 on dev)."""
    from app.domain.agent.place import PLATFORM_PYTHON

    hub = DeviceHub()
    transport = FakeDeviceTransport()
    await hub.attach_device("dev1", transport)
    await hub.on_device_message("dev1", {"t": "hello", "python": True})
    with pytest.raises(ValueError, match="no shell"):
        await hub.exec("dev1", [PLATFORM_PYTHON, "-"], stdin="print(1)")
    assert [m["t"] for m in transport.sent] == ["welcome"]
