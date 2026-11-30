"""A machine whose token stops working is disconnected at once.

The connector's link checks the token only when the machine dials in. Removing
an execution machine deletes the device its token names, and the machine has to
go offline then, not when its network next drops: until then the platform can
still run commands on a machine its team took away. A machine that also keeps a
subscription login stays connected — the subscription uses the same connection,
and removing the execution machine does not remove the subscription.
"""

import threading
import time

from app.core import background
from app.domain.agent.device_hub import device_hub
from app.domain.agent.harness.claude_code import owner_login
from app.domain.device.disconnect import disconnect_once_committed
from app.domain.device.wiring import sql_device_service
from tests.conftest import seed_user

SETTLE_S = 5


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _enroll(client, owner: str) -> dict:
    code = client.post(
        "/connector/auth/device/start", json={"device_name": "lab-box"}
    ).json()["device_code"]
    connect = client.post(
        "/connector/connect", json={"device_code": code}, headers=_bearer(owner)
    )
    assert connect.status_code == 200, connect.text
    approved = client.post(
        "/connector/auth/device/poll", json={"device_code": code}
    ).json()
    return {**approved, "team_id": connect.json()["team_id"]}


def _no_recovery(monkeypatch) -> None:
    async def recovered(_device_id):
        pass

    monkeypatch.setattr(
        "app.api.routes.connector.devices.recover_business_state", recovered
    )


def answer_revoked(ws) -> None:
    """The connector, told its credential was revoked (`cheesehost link
    revoked`), says it has removed itself, as a real one does."""
    frame = ws.receive_json()
    assert frame["t"] == "exec", frame
    assert frame["command"][:3] == ["cheesehost", "link", "revoked"], frame
    ws.send_json(
        {"t": "exec.result", "id": frame["id"], "exit": 0, "stdout": "", "stderr": ""}
    )


def _until(condition) -> bool:
    deadline = time.monotonic() + SETTLE_S
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.02)
    return condition()


def test_removing_a_connected_machine_takes_it_offline(client, monkeypatch):
    _no_recovery(monkeypatch)
    owner = seed_user(client, "ines")
    machine = _enroll(client, owner)
    device_id = machine["device_id"]

    with client.websocket_connect(
        "/connector/agent", headers=_bearer(machine["token"])
    ) as ws:
        assert ws.receive_json()["t"] == "welcome"
        assert device_hub.is_online(device_id)

        responses = []
        removal = threading.Thread(
            target=lambda: responses.append(
                client.delete(
                    f"/connector/my/devices/{device_id}", headers=_bearer(owner)
                )
            )
        )
        removal.start()
        # Nothing else uses its connection: the connector is told to remove
        # itself, then hung up on.
        answer_revoked(ws)
        removal.join(SETTLE_S)
        assert responses and responses[0].status_code == 200

        assert _until(lambda: not device_hub.is_online(device_id))
        # Refused, as a dial with its token now is.
        frame = ws.receive()
        assert frame["type"] == "websocket.close"
        assert frame["code"] == 1008


def test_a_machine_removed_while_it_dials_in_does_not_stay_connected(
    client, monkeypatch
):
    """The dial's token was good when it was read, and the removal commits
    before the link is up: the hang-up the removal sends finds nothing to hang
    up on, and the link that comes up after it must not stay."""
    _no_recovery(monkeypatch)
    owner = seed_user(client, "kemal")
    machine = _enroll(client, owner)
    device_id = machine["device_id"]
    attach = device_hub.attach_device

    async def removed_first(attached_id, transport, **kwargs):
        async with client.test_factory() as db:
            service = sql_device_service(db)
            device = await service.get_device(device_id)
            # What 「移除」 does (`DELETE /connector/my/devices/{id}`).
            hosts = await service.remove(device_id, actor_user_id=device.owner_user_id)
            if not hosts:
                disconnect_once_committed(db, device_hub, device_id)
            await db.commit()
            for host in hosts:
                await owner_login.release_host(db, device_hub, host)
        monkeypatch.setattr(device_hub, "attach_device", attach)
        await attach(attached_id, transport, **kwargs)

    monkeypatch.setattr(device_hub, "attach_device", removed_first)

    with client.websocket_connect(
        "/connector/agent", headers=_bearer(machine["token"])
    ) as ws:
        # Refused before it is told it is in.
        frame = ws.receive()
        assert frame["type"] == "websocket.close", frame
        assert frame["code"] == 1008
        assert not device_hub.is_online(device_id)


def test_a_machine_that_keeps_a_subscription_stays_connected(client, monkeypatch):
    _no_recovery(monkeypatch)
    owner = seed_user(client, "joao")
    machine = _enroll(client, owner)
    device_id = machine["device_id"]
    start = client.post(
        f"/connector/teams/{machine['team_id']}/claude-login", headers=_bearer(owner)
    )
    assert start.status_code == 200, start.text
    registered = client.post(
        "/connector/model-login/register",
        json={
            "ticket": start.json()["ticket"],
            "computer_name": "lab-box",
            "transport_token": machine["token"],
        },
    )
    assert registered.status_code == 200, registered.text
    assert registered.json()["device_id"] == device_id

    with client.websocket_connect(
        "/connector/agent", headers=_bearer(machine["token"])
    ) as ws:
        assert ws.receive_json()["t"] == "welcome"
        running = background.inflight_count()

        removed = client.delete(
            f"/connector/my/devices/{device_id}", headers=_bearer(owner)
        )
        assert removed.status_code == 200, removed.text

        def listed() -> bool:
            devices = client.get("/connector/my/devices", headers=_bearer(owner))
            return any(d["device_id"] == device_id for d in devices.json()["devices"])

        # The removal is committed, and whatever it set going has finished.
        assert _until(lambda: not listed())
        assert _until(lambda: background.inflight_count() <= running)
        assert device_hub.is_online(device_id)
        ws.close()
