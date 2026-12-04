"""A member's own Claude Code in a private chat: its session runs on the
member's computer, where its subscription is, and its commands run in the
chat's own scratch — the bounded container on the platform's session host a
chat with a project's agent has — reached through the platform (结论 19: the
scratch is the session's own, not a place, and a private chat borrows no work
machine).
"""

import json
import os
import subprocess
import sys
import uuid
from urllib.parse import urlsplit

import pytest
from sqlalchemy import delete

from app.core.config import settings
from app.core.device_failures import DeviceCallError
from app.core.sandbox_auth import bind_resource_token, scoped_token_claims
from app.domain.agent import device_link, private_chat
from app.domain.agent.device_provider import DeviceChannel, unconfined
from app.domain.agent.harness import SessionRef
from app.domain.agent.harness.channel import mint_session_token
from app.domain.agent.owner_provider import OwnerChannel
from app.domain.agent_session.services import AgentSessionService
from app.domain.topic.models import Topic, TopicMembership, TopicRole, TopicStatus
from app.domain.user.services import user_by_handle
from tests.integration.test_own_agent_machine import _own_session

pytestmark = pytest.mark.anyio

HOST = "session-host"

# The session host's docker, enough of it for what the platform asks: the
# private chats' network and egress proxy, the chat's container started and
# found (`private.ensure`, `private.make_room`), and a call run in it (`exec`),
# which answers which container it ran in. A file named with docker's own
# words fails the way a missing file does, with the container still there.
_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
path = os.environ["FAKE_DOCKER_STATE"]
state = json.load(open(path)) if os.path.exists(path) else {"containers": []}
def save():
    json.dump(state, open(path, "w"))
def find(name):
    return next((c for c in state["containers"] if c["name"] == name), None)
args = sys.argv[1:]
if args[:2] == ["network", "inspect"]:
    print(json.dumps([{
        "Internal": True,
        "Options": {"com.docker.network.bridge.inhibit_ipv4": "true"},
        "IPAM": {"Config": [{"Subnet": "172.30.0.0/16", "Gateway": "172.17.0.1"}]},
    }]))
elif args[:2] == ["network", "connect"]:
    pass
elif args[:2] == ["image", "inspect"]:
    print("sha256:fake")
elif args[:2] == ["container", "inspect"]:
    found = find(args[-1])
    if found is None:
        sys.exit("Error: No such object: " + args[-1])
    if "--format" in args:
        print("true " + found["labels"].get("com.cheese.private-egress", ""))
    else:
        print(json.dumps([{"Config": {"Labels": found["labels"]},
                           "State": {"Running": True},
                           "HostConfig": {"NetworkMode": "cheese-private-chats"}}]))
elif args[0] == "run":
    name = args[args.index("--name") + 1]
    labels = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--label")
    state["containers"].append({"name": name, "labels": labels,
                                "created": "2026-11-29 %02d:00:00" % len(state["containers"])})
    state.setdefault("started", []).append(name)
    save()
elif args[:2] == ["rm", "--force"]:
    state["containers"] = [c for c in state["containers"] if c["name"] != args[2]]
    save()
elif args[0] == "ps":
    key, value = args[args.index("--filter") + 1].split("=", 1)[1].split("=", 1)
    for c in state["containers"]:
        if c["labels"].get(key) == value:
            print(c["created"] + "\t" + c["name"])
elif args[0] == "exec":
    name = args[2] if args[1] == "-i" else args[1]
    if find(name) is None:
        sys.exit("Error response from daemon: No such container: " + name)
    if "-c" in args:  # the egress proxy's readiness probe
        sys.exit(0)
    call = json.load(sys.stdin)
    if "start" in args:
        print(json.dumps({"workspace": "/work"}))
        sys.exit(0)
    path = (call["params"].get("args") or {}).get("file_path", "")
    if "No such container" in path:
        sys.exit("FileNotFoundError: " + path)
    print(json.dumps({"ran_in": name, "method": call["method"]}))
else:
    sys.exit("unsupported: " + " ".join(args))
"""


class _SessionHost:
    """The platform's link to the session host and to Bob's laptop, run here
    the way the connector runs it (`cli/internal/host`): an exec's argv is
    run as it is, with no shell, the platform's Python by its program name
    (`device_link.PYTHON`); a program the platform runs (`DeviceHub.run`)
    fails as the connector words a failed program. Both reach the docker
    above, and the host's home is a directory of the test's."""

    def __init__(self, tmp_path):
        bin_dir = tmp_path / "host-bin"
        bin_dir.mkdir()
        (bin_dir / "docker").write_text(_DOCKER)
        (bin_dir / "docker").chmod(0o755)
        self.state = tmp_path / "docker.json"
        home = tmp_path / "host-home"
        home.mkdir()
        self.env = {
            **os.environ,
            "HOME": str(home),
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_DOCKER_STATE": str(self.state),
        }
        self.ran = 0

    def _read(self):
        return json.loads(self.state.read_text()) if self.state.exists() else {}

    @property
    def chats(self):
        """The chats' containers there, the egress proxy aside."""
        return [
            c["name"]
            for c in self._read().get("containers", [])
            if "com.cheese.private-chat" in c["labels"]
        ]

    @property
    def started(self):
        """The chats' containers started since the last `since_now`."""
        return [
            name
            for name in self._read().get("started", [])
            if name != "cheese-private-egress"
        ]

    def since_now(self, *, restarted=False):
        """Count starts from here; ``restarted``: the host lost every chat's
        container."""
        state = self._read()
        if restarted:
            state["containers"] = [
                c
                for c in state.get("containers", [])
                if "com.cheese.private-chat" not in c["labels"]
            ]
        state["started"] = []
        self.state.write_text(json.dumps(state))

    def target(self, _device):
        return "linux-amd64"

    def is_online(self, _device):
        return True

    def reconnecting(self, _device):
        return False

    def all_online_screens(self):
        return []

    async def exec(self, device, argv, *, stdin=None, timeout=60, **_):
        assert device == HOST
        program = [sys.executable, *argv[1:]] if argv[0] == device_link.PYTHON else argv
        try:
            done = subprocess.run(
                program,
                input=stdin,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except FileNotFoundError:
            return {
                "exit": -1,
                "stderr": f'exec: "{argv[0]}": executable file not found in $PATH',
            }
        return {"exit": done.returncode, "stdout": done.stdout, "stderr": done.stderr}

    async def run(self, device, command, *, stdin, timeout=660, trace_id=None):
        assert device == HOST
        self.ran += 1
        done = subprocess.run(
            command, input=stdin, env=self.env, capture_output=True, text=True
        )
        if done.returncode:
            raise DeviceCallError(
                f"exit status {done.returncode}: {done.stderr.strip()[-4096:]}"
            )
        return done.stdout


async def _placed(client, own, hub):
    """Bob's own Claude Code placed in a private chat with the person the
    room's roster seats beside it (``needs_place=False``): its target, its
    credential, and the scratch's record."""
    channel = OwnerChannel(
        DeviceChannel(hub=hub, session_factory=client.test_request_factory)
    )
    session = SessionRef(
        own.project_id, own.topic_id, own.handle, harness="claude-code"
    )

    async def prepare():
        precheck = await channel.precheck(session, needs_place=False)
        token = mint_session_token(own.project_id, own.topic_id, precheck.agent_handle)
        # The chat's two seats: Alice, who opened it, and Bob's agent.
        async with client.test_factory() as db:
            await db.execute(
                delete(TopicMembership).where(TopicMembership.topic_id == own.topic_id)
            )
            db.add(
                TopicMembership(
                    topic_id=own.topic_id, member_handle="alice", role=TopicRole.owner
                )
            )
            db.add(
                TopicMembership(
                    topic_id=own.topic_id, member_handle=precheck.agent_handle
                )
            )
            await db.commit()
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            return json.loads(prepared.env["CHEESE_EXECUTION_TARGET"]), prepared.token

    target, token = client.portal.call(prepare)
    async with client.test_factory() as db:
        row = await AgentSessionService(db).by_id(own.session_id)
        scratch = row.runtime_location["scratch"]
    return target, token, scratch


@pytest.fixture
def host(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "agent_session_device_id", HOST)
    hub = _SessionHost(tmp_path)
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
    scratch: the session holds nothing of the laptop, and the per-turn check
    of a process holding its machine whole (#5441) never applies to it."""
    own = await _own_session(client, environment_on="bob")
    target, _, scratch = await _placed(client, own, host)

    assert target["relayed"] is True
    assert unconfined(target) is False
    assert target["machine"] == own.bobs_laptop
    # It names its own route and no container or host.
    assert "command" not in target and "device_id" not in target
    assert host.started == [f"cheese-private-{uuid.UUID(scratch['topic']).hex}"]
    assert scratch["device_id"] == HOST
    assert scratch["relayed_to"] == own.bobs_laptop


async def test_the_bound_on_containers_is_the_person_in_the_chat(client, host):
    """Any member may talk with Bob's own Claude Code. The containers a chat
    counts against are its person's, not Bob's: Alice opening chats with it
    never takes the scratch of Bob's own."""
    own = await _own_session(client, environment_on="bob")
    _, _, scratch = await _placed(client, own, host)
    async with client.test_factory() as db:
        alice = await user_by_handle(db, "alice")
        bob = await user_by_handle(db, "bob")
    assert scratch["member"] == str(alice.id) != str(bob.id)


async def test_a_call_runs_in_the_container_the_platform_recorded(client, host):
    own = await _own_session(client, environment_on="bob")
    target, token, scratch = await _placed(client, own, host)

    response = _call(client, target, token)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "ran_in": f"cheese-private-{uuid.UUID(scratch['topic']).hex}",
        "method": "invoke",
    }


async def test_a_session_reaches_no_scratch_but_its_own(client, host):
    """Another session's credential, even in the same conversation and room
    generation, reaches nothing of this scratch; nor does the session set its
    container's environment, which is the platform's to set."""
    own = await _own_session(client, environment_on="bob")
    target, token, scratch = await _placed(client, own, host)
    claims = scoped_token_claims(token)
    another = bind_resource_token(
        mint_session_token(own.project_id, own.topic_id, claims["a"]),
        scratch["topic"],
        session_id=str(uuid.uuid4()),
    )

    stranger = _call(client, target, another, "ping", {})
    configured = _call(
        client, target, token, "configure_private", {"env": {"PATH": "/evil"}}
    )

    assert stranger.status_code in (401, 403, 409)
    assert configured.status_code == 403
    assert host.ran == 0


async def test_an_archived_chats_credential_starts_no_container(client, host):
    """A credential outlives its room's archiving; a call after it does not
    start a container that nothing would release."""
    own = await _own_session(client, environment_on="bob")
    target, token, _ = await _placed(client, own, host)
    host.since_now(restarted=True)
    async with client.test_factory() as db:
        room = await db.get(Topic, own.topic_id)
        room.status = TopicStatus.archived
        await db.commit()

    response = _call(client, target, token)

    assert response.status_code == 409
    assert host.started == [] and host.ran == 0


async def test_a_container_that_was_taken_is_started_again_empty(client, host):
    """A container taken to make room for another of the person's chats, or
    gone with its host, is started again and the call made there."""
    own = await _own_session(client, environment_on="bob")
    target, token, _ = await _placed(client, own, host)
    host.since_now(restarted=True)

    response = _call(client, target, token)

    assert response.status_code == 200, response.text
    assert len(host.started) == 1
    assert response.json()["ran_in"] == host.started[0]


async def test_a_failure_that_names_docker_is_not_a_missing_container(client, host):
    """What a call prints never decides that its container is gone: a file
    whose name reads like docker's refusal fails as that file, and the
    scratch is left as it is."""
    own = await _own_session(client, environment_on="bob")
    target, token, _ = await _placed(client, own, host)
    host.since_now()

    response = _call(
        client,
        target,
        token,
        params={
            "id": "2",
            "tool": "Read",
            "args": {"file_path": "/work/No such container: x"},
        },
    )

    assert response.status_code == 502
    assert host.started == []


async def test_a_session_calling_faster_than_its_rate_is_refused(
    client, host, monkeypatch
):
    monkeypatch.setattr(settings, "private_relay_rate_per_s", 0.01)
    monkeypatch.setattr(settings, "private_relay_rate_burst", 2)
    own = await _own_session(client, environment_on="bob")
    target, token, _ = await _placed(client, own, host)

    answered = [_call(client, target, token).status_code for _ in range(3)]

    assert answered == [200, 200, 429]
