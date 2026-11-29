"""A member's own Claude Code in a private chat: its session runs on the
member's computer, where its subscription is, and its commands run in the
chat's own scratch — the bounded container on the platform's session host a
chat with a project's agent has — reached through the platform (结论 19: the
scratch is the session's own, not a place, and a private chat borrows no work
machine).
"""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from app.core.config import settings
from app.core.device_failures import DeviceCallError
from app.core.sandbox_auth import scoped_token_claims
from app.domain.agent import private_chat
from app.domain.agent.device_provider import DeviceChannel, unconfined
from app.domain.agent.harness import SessionRef
from app.domain.agent.harness.channel import mint_session_token
from app.domain.agent.owner_provider import OwnerChannel
from app.domain.agent_session.services import AgentSessionService
from app.domain.device import owner_reads
from app.domain.topic.models import TopicMembership
from tests.integration.test_own_agent_machine import _own_session

pytestmark = pytest.mark.anyio

HOST = "session-host"


def _host(*, taken=()):
    """The platform's link to the session host and the member's computer: a
    program run on the host answers what the container start printed."""

    async def run_program(device, argv, **kwargs):
        return {"exit": 0, "stdout": json.dumps({"taken": list(taken)})}

    return SimpleNamespace(
        target=lambda _device: "linux-amd64",
        is_online=lambda device: True,
        reconnecting=lambda device: False,
        exec=AsyncMock(side_effect=run_program),
        run=AsyncMock(return_value=json.dumps({"workspace": "/work"})),
        all_online_screens=lambda: [],
    )


async def _placed(client, own, hub):
    """Bob's own Claude Code placed in a private chat, whose turns take no
    machine (``needs_place=False``): its target and its credential."""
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
            return json.loads(prepared.env["CHEESE_EXECUTION_TARGET"]), prepared.token

    target, token = client.portal.call(prepare)
    # The chat's two seats: Bob and his own Claude Code.
    async with client.test_factory() as db:
        handle = scoped_token_claims(token)["a"]
        if not await owner_reads.topic_member(db, own.topic_id, handle):
            db.add(TopicMembership(topic_id=own.topic_id, member_handle=handle))
            await db.commit()
    return target, token


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(settings, "agent_session_device_id", HOST)
    hub = _host()
    # The route reaches the session host through the process's own hub.
    monkeypatch.setattr(private_chat, "device_hub", hub)
    return hub


def _call(client, target, token, method="invoke", params=None):
    return client.post(
        urlsplit(target["url"]).path,
        headers={"Authorization": f"Bearer {token}"},
        json={
            "method": method,
            "params": params
            if params is not None
            else {"id": "1", "tool": "Read", "args": {"file_path": "/work/a.md"}},
        },
    )


async def test_its_scratch_is_the_chat_container_on_the_session_host(client, host):
    """The session runs on Bob's laptop; the container its commands run in is
    started on the session host before it does. Nothing of the laptop is the
    scratch: the session is kept to its own seat there, and the per-turn check
    of a process holding its machine whole (#5441) never applies to it."""
    own = await _own_session(client, environment_on="bob")
    target, _ = await _placed(client, own, host)

    assert target["relayed"] is True
    assert unconfined(target) is False
    assert target["machine"] == own.bobs_laptop
    # It names its own route and no container or host.
    assert "command" not in target and "device_id" not in target
    started = [call for call in host.exec.await_args_list if call.args[0] == HOST]
    assert len(started) == 1
    async with client.test_factory() as db:
        row = await AgentSessionService(db).by_id(own.session_id)
        scratch = row.runtime_location["scratch"]
    assert row.runtime_location["device_id"] == own.bobs_laptop
    assert scratch["device_id"] == HOST
    assert scratch["relayed_to"] == own.bobs_laptop


async def test_a_call_runs_in_the_container_the_platform_recorded(client, host):
    own = await _own_session(client, environment_on="bob")
    target, token = await _placed(client, own, host)
    async with client.test_factory() as db:
        row = await AgentSessionService(db).by_id(own.session_id)
        container = row.runtime_location["scratch"]["command"][3]

    response = _call(client, target, token)

    assert response.status_code == 200, response.text
    assert response.json() == {"workspace": "/work"}
    device, argv = host.run.await_args.args
    assert device == HOST
    assert argv[:4] == ["docker", "exec", "-i", container]
    assert json.loads(host.run.await_args.kwargs["stdin"])["method"] == "invoke"


async def test_a_session_reaches_no_scratch_but_its_own(client, host):
    """Another session's credential, even in the same conversation, reaches
    nothing here; nor does the session itself set its container's
    environment, which is the platform's to set."""
    own = await _own_session(client, environment_on="bob")
    target, token = await _placed(client, own, host)
    path = urlsplit(target["url"]).path
    elsewhere = path.replace(str(own.session_id), str(uuid.uuid4()))

    stranger = client.post(
        elsewhere,
        headers={"Authorization": f"Bearer {token}"},
        json={"method": "ping", "params": {}},
    )
    configured = _call(
        client, target, token, "configure_private", {"env": {"PATH": "/evil"}}
    )

    assert stranger.status_code in (401, 403)
    assert configured.status_code == 403
    host.run.assert_not_awaited()


async def test_a_container_that_was_taken_is_started_again_empty(client, host):
    """A container taken to make room for another of the member's chats, or
    gone with its host, is started again and the call made there."""
    own = await _own_session(client, environment_on="bob")
    target, token = await _placed(client, own, host)
    host.exec.reset_mock()
    host.run.side_effect = [
        DeviceCallError("exit status 1: Error: No such container: x"),
        json.dumps({"done": True}),
    ]

    response = _call(client, target, token)

    assert response.status_code == 200, response.text
    assert response.json() == {"done": True}
    assert [call.args[0] for call in host.exec.await_args_list] == [HOST]


async def test_a_session_calling_faster_than_its_rate_is_refused(
    client, host, monkeypatch
):
    monkeypatch.setattr(settings, "private_relay_rate_per_s", 0.01)
    monkeypatch.setattr(settings, "private_relay_rate_burst", 2)
    own = await _own_session(client, environment_on="bob")
    target, token = await _placed(client, own, host)

    answered = [_call(client, target, token).status_code for _ in range(3)]

    assert answered == [200, 200, 429]
