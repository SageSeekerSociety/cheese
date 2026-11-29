"""A machine whose token stopped working is hung up on, from either side of
the connection owner.

Hung up on means: offline at once, what waited on it fails rather than waiting
out its timeout, a call to it fails at once rather than waiting for it to come
back (it will be turned away when it dials), and the connector is told it was
refused. A business backend asks the owner to do it; an owner still on a release
that cannot does not fail what the backend was doing.
"""

import asyncio
import logging

import httpx
import pytest

from app import device_connection_app
from app.core.config import settings
from app.domain.agent import device_hub as hub_module
from app.domain.agent.device_hub import DeviceHub, DeviceOffline, device_hub
from app.domain.agent.device_hub_rpc import RemoteDeviceHub
from tests.support import wire
from tests.support.hang import HANG_S

SECRET = "test-owner-secret"
MACHINE = "revoked-machine"


async def _connected(hub: DeviceHub) -> wire.RecordingDevice:
    connector = wire.RecordingDevice()
    await hub.attach_device(MACHINE, connector)
    assert (await connector.sent.get())["t"] == "welcome"
    return connector


async def test_a_hung_up_machine_is_offline_and_what_waited_on_it_fails(
    monkeypatch,
):
    # Long enough that a call waiting for the machine to come back would hang.
    monkeypatch.setattr(hub_module, "RECONNECT_GRACE_S", HANG_S * 2)
    hub = DeviceHub()
    connector = await _connected(hub)
    command = asyncio.create_task(hub.exec(MACHINE, ["true"], timeout=HANG_S * 2))
    while (await asyncio.wait_for(connector.sent.get(), HANG_S))["t"] != "exec":
        pass

    await hub.disconnect_device(MACHINE)

    assert not hub.is_online(MACHINE)
    assert not hub.reconnecting(MACHINE)
    assert connector.closed is not None and connector.closed[0] == 1008
    with pytest.raises(DeviceOffline):
        await asyncio.wait_for(command, HANG_S)
    with pytest.raises(DeviceOffline):
        await asyncio.wait_for(hub.exec(MACHINE, ["true"]), HANG_S)


async def test_a_machine_already_away_is_not_waited_for_once_revoked(monkeypatch):
    monkeypatch.setattr(hub_module, "RECONNECT_GRACE_S", HANG_S * 2)
    hub = DeviceHub()
    connector = await _connected(hub)
    await hub.detach_device(MACHINE, connector)
    assert hub.reconnecting(MACHINE)

    await hub.disconnect_device(MACHINE)

    assert not hub.reconnecting(MACHINE)
    with pytest.raises(DeviceOffline):
        await asyncio.wait_for(hub.exec(MACHINE, ["true"]), HANG_S)


@pytest.fixture
async def backend(monkeypatch):
    monkeypatch.setattr(settings, "device_connection_owner", True)
    monkeypatch.setattr(settings, "device_connection_secret", SECRET)
    monkeypatch.setattr(device_hub, "_devices", {})
    monkeypatch.setattr(device_hub, "_screens", {})
    monkeypatch.setattr(device_hub, "_by_screen_token", {})
    monkeypatch.setattr(device_connection_app, "_executor_calls", {})
    monkeypatch.setattr(device_connection_app, "_release_draining", False)
    remote = RemoteDeviceHub(
        "http://owner",
        SECRET,
        transport=httpx.ASGITransport(app=device_connection_app.app),
    )
    await remote.start()
    yield remote
    await remote.close()


async def test_a_business_backend_hangs_up_through_the_owner(backend):
    connector = await _connected(device_hub)
    await backend.refresh()
    assert backend.is_online(MACHINE)

    await backend.disconnect_device(MACHINE)

    assert not device_hub.is_online(MACHINE)
    assert not backend.is_online(MACHINE)
    assert connector.closed is not None and connector.closed[0] == 1008


async def test_an_owner_that_cannot_hang_up_yet_does_not_fail_the_caller(
    backend, monkeypatch, caplog
):
    # The owner as a release from before it knew the call.
    monkeypatch.setattr(
        device_connection_app,
        "_RPC_METHODS",
        device_connection_app._RPC_METHODS - {"disconnect_device"},
    )
    connector = await _connected(device_hub)

    with caplog.at_level(logging.WARNING, logger="app.domain.agent.device_hub_rpc"):
        await backend.disconnect_device(MACHINE)

    assert device_hub.is_online(MACHINE)
    assert connector.closed is None
    assert any(MACHINE in record.getMessage() for record in caplog.records)
