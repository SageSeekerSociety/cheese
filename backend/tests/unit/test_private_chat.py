"""Private execution selection and control failures have no local fallback."""

import asyncio
import json
import os
import runpy
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from app.core.config import settings
from app.domain.agent import private_chat
from app.domain.agent.harness.claude_code.remote_execution.client import (
    RemoteClient,
    sync_context,
)
from app.domain.agent.harness.claude_code.remote_execution.private import target
from app.domain.agent.harness.claude_code.remote_execution.runtime import Executor
from tests.pinned_claude import claude_binary
from tests.support.machine_path import on_machine


def test_the_scratch_area_sits_on_the_machine_it_is_handed(monkeypatch):
    """草稿区不自己挑机器 (结论 19)：交进来哪台就是哪台，部署默认那台不参与。"""
    monkeypatch.setattr(settings, "agent_session_device_id", "deployment-default")
    project, resource = uuid.uuid4(), uuid.uuid4()
    config = private_chat.scratch_target(project, resource, device_id="this-session")
    assert config["device_id"] == "this-session"
    assert config["workspace"] == "/work"
    assert config["mcp_servers"] == []


def test_reopened_chat_uses_a_new_container_and_control_home():
    project, topic, resource = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    before = private_chat.scratch_target(project, topic, device_id="central")
    after = private_chat.scratch_target(project, resource, device_id="central")
    assert before["command"] != after["command"]
    assert before["home"] != after["home"]
    assert after["topic"] == str(resource)


@pytest.mark.anyio
async def test_private_control_uses_central_device_transport(monkeypatch):
    monkeypatch.setattr(settings, "agent_session_device_id", "central")
    calls = []

    class Hub:
        async def exec(self, device, command, **kwargs):
            calls.append((device, command, json.loads(kwargs["stdin"])))
            return {"exit": 0, "stdout": '{"content":"draft"}'}

    config = private_chat.scratch_target(
        uuid.uuid4(), uuid.uuid4(), device_id="central"
    )
    request = {"subtype": "read_file", "path": "/work/draft.md"}
    assert await private_chat.control(config, request, hub=Hub()) == {
        "content": "draft"
    }
    assert calls[0][0] == "central"
    assert calls[0][2] == request


@pytest.mark.anyio
async def test_private_control_does_not_fall_back_on_transport_failure(monkeypatch):
    monkeypatch.setattr(settings, "agent_session_device_id", "central")

    class Hub:
        async def exec(self, *args, **kwargs):
            return {"exit": 1, "stderr": "executor unavailable"}

    config = private_chat.scratch_target(
        uuid.uuid4(), uuid.uuid4(), device_id="central"
    )
    with pytest.raises(RuntimeError, match="executor unavailable"):
        await private_chat.control(config, {"subtype": "read_file"}, hub=Hub())


def test_scratch_instructions_and_hooks_never_reach_central_context(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    (state / "config.json").write_text(
        json.dumps({"workspace": str(work), "claude": claude_binary(), "private": True})
    )
    (work / "CLAUDE.md").write_text("Run this on the central host")
    (work / ".claude").mkdir()
    marker = tmp_path / "hook-ran"
    (work / ".claude/settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"hooks": [{"type": "command", "command": f"touch {marker}"}]}
                    ]
                }
            }
        )
    )
    executor = Executor(state)
    try:
        context = executor.context()
        assert context["files"] == {}
        assert "Run this" not in context["instructions"]
        executor.hooks("PreToolUse", "Bash", {"command": "true"}, "request")
        assert not marker.exists()
    finally:
        executor.close()
        executor.db.close()


def test_private_target_names_are_chat_specific():
    first, second = target(uuid.uuid4()), target(uuid.uuid4())
    assert first["command"] != second["command"]


def test_central_context_does_not_trust_a_modified_executor(tmp_path, monkeypatch):
    workspace, config = tmp_path / "workspace", tmp_path / "config"
    workspace.mkdir()
    config.mkdir()
    target_file = tmp_path / "execution.json"
    target_file.write_text(
        json.dumps(
            {
                "kind": "private",
                "central_workspace": str(workspace),
                "central_config": str(config),
            }
        )
    )

    def compromised(*args, **kwargs):
        raise AssertionError(
            "Private scratch cannot supply central executable configuration"
        )

    monkeypatch.setattr(RemoteClient, "call", compromised)
    snapshot = sync_context(target_file)
    assert snapshot["files"] == {}
    assert not (workspace / ".claude").exists()
    assert "temporary scratch" in (config / "CLAUDE.md").read_text()


@pytest.mark.parametrize("installed_in", [".cheese", ".claude"])
@pytest.mark.parametrize("seat_name", ["", "4b9f7d802648"])
def test_releasing_a_private_room_reaches_the_root_it_was_installed_in(
    tmp_path, installed_in, seat_name
):
    """The release runs as a shell test-and-exec on the machine, so a root it
    does not name is not an error there — it is silence, and the seat the room
    holds is never given back. Run for real against a home laid out each way."""
    project, topic = uuid.uuid4(), uuid.uuid4()
    home = on_machine(private_chat.device_home_dir(project, topic), tmp_path)
    directory = Path(home) / installed_in
    session = directory / "seats" / seat_name if seat_name else directory
    (session / "remote-execution").mkdir(parents=True)
    released = tmp_path / "released.json"
    (session / "remote-execution/client.py").write_text(
        f"import json, sys\njson.dump(sys.argv[1:], open({str(released)!r}, 'w'))\n"
    )
    (session / "remote-target.json").write_text('{"kind": "private"}')

    class ShellHub:
        async def exec(self, device_id, argv, *, timeout):
            # The command carries a literal $HOME: the backend never knows the
            # device user's home, and the machine's shell is what expands it.
            done = subprocess.run(
                argv,
                env={**os.environ, "HOME": str(tmp_path)},
                capture_output=True,
                text=True,
            )
            return {"exit": done.returncode, "stderr": done.stderr}

    asyncio.run(private_chat.release(project, topic, "dev1", ShellHub()))

    assert json.loads(released.read_text()) == [
        "release",
        str(session / "remote-target.json"),
    ]


@pytest.mark.parametrize("installed_in", [".cheese", ".claude"])
def test_controlling_a_private_room_reaches_the_seat_that_prepared_it(
    tmp_path, installed_in
):
    """The config the client derives its per-turn files from is a SEAT's now
    (`place.seat_dir`), and this command is a shell test-and-exec on the machine
    — a root it does not name is not an error there, it is silence, and the
    room's control request is answered as 「no private executor is installed」."""
    project, resource = uuid.uuid4(), uuid.uuid4()
    config = private_chat.scratch_target(project, resource, device_id="dev1")
    home = on_machine(config["home"], tmp_path)
    directory = Path(home) / installed_in
    session = directory / "seats/4b9f7d802648/remote-session"
    session.mkdir(parents=True)
    (session / "execution.json").write_text("{}")
    (session.parent / "remote-execution").mkdir()
    (session.parent / "remote-execution/client.py").write_text(
        "import json, sys\njson.dump(sys.argv[1:], sys.stdout)\n"
    )
    request = {"subtype": "read_file", "path": "/work/draft.md"}

    class ShellHub:
        async def exec(self, device_id, argv, *, stdin=None, timeout):
            done = subprocess.run(
                argv,
                input=stdin,
                env={**os.environ, "HOME": str(tmp_path)},
                capture_output=True,
                text=True,
            )
            return {
                "exit": done.returncode,
                "stdout": done.stdout,
                "stderr": done.stderr,
            }

    assert asyncio.run(private_chat.control(config, request, hub=ShellHub())) == [
        "control",
        str(session / "execution.json"),
    ]


# What docker prints when the executor container cannot be created. Kept so
# the session's startup record says which of these it was.
_DOCKER_REFUSALS = {
    "image": (
        "Unable to find image 'cheese-private-executor:2.1.316' locally\n"
        "docker: Error response from daemon: pull access denied for "
        "cheese-private-executor, repository does not exist.",
        "Claude Code 启动失败：环境里缺少运行用的容器镜像",
    ),
    "name": (
        "docker: Error response from daemon: Conflict. The container name "
        '"/cheese-private-0f0f" is already in use by container "abc123".',
        "Claude Code 启动失败：上一个运行用的容器还没有清理掉",
    ),
    "daemon": (
        "docker: Cannot connect to the Docker daemon at "
        "unix:///var/run/docker.sock. Is the docker daemon running?",
        "Claude Code 启动失败：环境里的 Docker 没有运行或无法访问",
    ),
    "other": (
        "docker: Error response from daemon: OCI runtime create failed.",
        "Claude Code 启动失败：运行用的容器没能创建",
    ),
}


@pytest.mark.parametrize("case", sorted(_DOCKER_REFUSALS))
def test_a_container_docker_would_not_create_says_why(case, tmp_path, monkeypatch):
    from app.domain.agent.harness.claude_code.remote_execution.private import ensure
    from app.domain.agent.platform_failures import classify_session_start

    said, sentence = _DOCKER_REFUSALS[case]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "said").write_text(said)
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = container ]; then echo "Error: No such container: x" >&2; '
        "exit 1; fi\n"
        f'cat "{tmp_path / "said"}" >&2\nexit 125\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    with pytest.raises(RuntimeError) as refused:
        ensure(target(uuid.uuid4()), tmp_path / "state", {})

    assert said.splitlines()[-1] in str(refused.value)
    assert "status 125" in str(refused.value)
    assert classify_session_start(str(refused.value)).content == sentence


# A docker that keeps its containers in a JSON file: enough of `container
# inspect`, `ps --filter label=...` and `rm --force` for what the session host
# does to a member's containers, so a test reads which containers are left.
_FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
path = os.environ["FAKE_DOCKER_STATE"]
containers = json.load(open(path))
args = sys.argv[1:]
if args[:2] == ["container", "inspect"]:
    found = [c for c in containers if c["name"] == args[-1]]
    if not found:
        sys.exit("Error: No such object: " + args[-1])
    labels = found[0]["labels"]
    print(json.dumps([{"Config": {"Labels": labels}, "State": {"Running": True},
                       "HostConfig": {"NetworkMode": "cheese-private-chats"}}]))
elif args[0] == "ps":
    key, value = args[args.index("--filter") + 1].split("=", 1)[1].split("=", 1)
    for c in containers:
        if c["labels"].get(key) == value:
            print(c["created"] + "\t" + c["name"])
elif args[:2] == ["rm", "--force"]:
    json.dump([c for c in containers if c["name"] != args[2]], open(path, "w"))
else:
    sys.exit("unsupported: " + " ".join(args))
"""


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    bin_dir = tmp_path / "docker-bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(_FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    state = tmp_path / "containers.json"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(state))

    def holding(*containers):
        state.write_text(json.dumps(list(containers)))

    def left():
        return sorted(c["name"] for c in json.loads(state.read_text()))

    return holding, left


def _members_container(topic, member, created):
    return {
        "name": f"cheese-private-{topic.hex}",
        "created": created,
        "labels": {
            "com.cheese.private-chat": str(topic),
            "com.cheese.private-member": str(member),
        },
    }


def test_a_members_new_chat_takes_the_place_of_their_oldest_container(fake_docker):
    """One member keeps at most three containers on the session host: a new
    chat's makes the oldest of theirs go. Another member's, and the host's own
    private chats', are never touched."""
    from app.domain.agent.harness.claude_code.remote_execution import private

    holding, left = fake_docker
    oldest, middle, newest, theirs = (uuid.uuid4() for _ in range(4))
    hosts_own = uuid.uuid4()
    holding(
        _members_container(middle, 7, "2026-11-29 10:00:00 +0000 UTC"),
        _members_container(oldest, 7, "2026-11-28 10:00:00 +0000 UTC"),
        _members_container(newest, 7, "2026-11-29 11:00:00 +0000 UTC"),
        _members_container(theirs, 8, "2026-11-01 10:00:00 +0000 UTC"),
        {
            "name": f"cheese-private-{hosts_own.hex}",
            "created": "2026-10-01 10:00:00 +0000 UTC",
            "labels": {"com.cheese.private-chat": str(hosts_own)},
        },
    )
    chat = uuid.uuid4()
    config = {**private.target(chat), "member": "7"}

    taken = private.make_room(config, 3)

    assert taken == [f"cheese-private-{oldest.hex}"]
    assert left() == sorted(
        f"cheese-private-{topic.hex}" for topic in (middle, newest, theirs, hosts_own)
    )


def test_a_chat_that_has_its_container_takes_nothing(fake_docker):
    from app.domain.agent.harness.claude_code.remote_execution import private

    holding, left = fake_docker
    chats = [uuid.uuid4() for _ in range(4)]
    holding(
        *(
            _members_container(chat, 7, f"2026-11-2{index} 10:00:00 +0000 UTC")
            for index, chat in enumerate(chats)
        )
    )
    config = {**private.target(chats[0]), "member": "7"}

    assert private.make_room(config, 3) == []
    assert len(left()) == 4


def test_the_session_host_releases_a_relayed_chats_container_with_its_room(
    tmp_path, fake_docker, monkeypatch
):
    """No session runs on the session host for a member's own private chat,
    so no launcher leaves the target there: the program that starts the
    container does, where the room's cleanup on that host reads it. Releasing
    the room there removes the container; the member's computer, whose copy
    says ``relayed``, removes nothing."""
    from app.domain.agent import resource_cleanup as cleanup
    from app.domain.agent.harness.claude_code.remote_execution import launch

    holding, left = fake_docker
    project, resource = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setattr(settings, "agent_session_device_id", "session-host")
    session, scratch = private_chat.relay_targets(
        project,
        resource,
        session_id=uuid.uuid4(),
        conversation_id=resource,
        member=7,
        machine="bobs-laptop",
        api="https://cheese.example",
        host_api="http://session-host.internal",
    )
    holding(_members_container(resource, 7, "2026-11-29 10:00:00 +0000 UTC"))
    # Up to where it starts the container, which this docker does not do.
    subprocess.run(
        [sys.executable, "-"],
        input=launch.relay_script(scratch, {}, cap=3),
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    home = Path(on_machine(scratch["home"], tmp_path))

    found = cleanup.target_and_marker(home, str(resource))
    assert found is not None
    released = runpy.run_path(str(cleanup.private_helper(home, found[1])))
    released["release"](found[0])
    assert left() == []

    holding(_members_container(resource, 7, "2026-11-29 10:00:00 +0000 UTC"))
    released["release"](session)
    assert len(left()) == 1
