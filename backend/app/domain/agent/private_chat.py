"""Private chat routing and controls over the central device connection."""

import asyncio
import json
import uuid

from app.core.config import settings
from app.domain.agent import device_link, execution
from app.domain.agent.device_hub import device_hub
from app.domain.agent.device_provider import device_home_dir
from app.domain.agent.executor_transport import RemoteClient
from app.domain.agent.harness.claude_code import (
    executor_launch as launch,
)
from app.domain.agent.harness.claude_code import (
    private_container_name as container_name,
)
from app.domain.agent.harness.claude_code import (
    private_execution_target as target,
)
from app.domain.agent.place import PLATFORM_PYTHON, session_platform_dirs

#: How a call to a relayed scratch exits when its container is not there:
#: taken for another of its member's chats (`private.make_room`), or gone with
#: its host's restart. Decided on the session host by asking docker for the
#: container after the call failed (`relay`), never read from what the call
#: printed, and seen here as the program's exit status (`scratch_gone`). The
#: chat gets an empty one again (`ensure_relay`).
SCRATCH_GONE_EXIT = 75

# Run the call; when it failed and docker no longer has the container, say so
# by the exit status alone. $1 is the container, the rest the call.
_CALL_IN_SCRATCH = (
    'name="$1"; shift; "$@"; status=$?; '
    'if [ "$status" -ne 0 ] && ! docker container inspect "$name" >/dev/null 2>&1; '
    f"then exit {SCRATCH_GONE_EXIT}; fi; "
    'exit "$status"'
)


def scratch_target(
    project_id: uuid.UUID,
    resource_id: uuid.UUID,
    *,
    device_id: str,
) -> dict:
    """这条会话自己的草稿区：一个有界的一次性容器 (结论 19)。

    它不是一个地点，所以它不去解析一台机器——机器是这条会话的机器，由调用者从
    会话行上读出来交进来。
    """
    return {
        **target(
            resource_id,
            settings.private_chat_executor_image,
            settings.fetch_dns_over_https,
        ),
        "device_id": device_id,
        "home": device_home_dir(project_id, resource_id),
    }


def relay_targets(
    project_id: uuid.UUID,
    resource_id: uuid.UUID,
    *,
    session_id: uuid.UUID,
    conversation_id: uuid.UUID,
    member: int,
    machine: str,
    api: str,
    host_api: str,
) -> tuple[dict, dict]:
    """A member's own Claude Code in a private chat runs on that member's
    computer, where its subscription is (`owner_provider`), and works in the
    chat's own scratch all the same (结论 19): the bounded, disposable
    container on the platform's session host a chat with a project's agent
    has, its network the egress proxy's only. Its commands reach it through
    the platform, at the route a session's machine is reached by
    (`routes/execution.py`), which runs each one there with `docker exec`
    (`relay`).

    Answers (the session's own target, the scratch's record). The record is
    the container's target as the session host holds it (``relayed_to`` the
    computer whose session uses it, ``member`` whose it is), kept where the
    session runs (`attachment.place`): the route reads which container a
    call goes to from there, never from the call. The session's target names
    no container and no host: it names the route, and says ``relayed``.

    The session is kept to its own seat on that computer (``whole_machine``
    false): the scratch is all it holds, nothing on the computer is its, and
    the check on a process that holds its machine whole never asks about it.
    It starts in a directory of its own there (``apart``), whose paths are
    spelled the container's way on their way to it (`RemoteClient.call`).
    ``api`` is the platform's address as ``machine`` reaches it, ``host_api``
    as the session host does."""
    host = settings.agent_session_device_id
    scratch = {
        **scratch_target(project_id, resource_id, device_id=str(host)),
        "member": str(member),
        "relayed_to": machine,
        # The platform's address as the session host reaches it, which the
        # container's `cheese` commands are given (`ensure_relay`): kept here
        # so the route, served by the device connection's owner, reads no
        # device row to start a container again.
        "api": host_api,
    }
    session = {
        "kind": "private",
        "relayed": True,
        "topic": scratch["topic"],
        # The route a session's machine is reached by, which answers a session
        # holding none from its scratch (`routes/execution.py`).
        "url": (
            f"{api.rstrip('/')}/topics/{conversation_id}/execution/"
            f"session-{scratch['topic']}"
        ),
        "state": scratch["state"],
        "workspace": scratch["workspace"],
        "mcp_servers": [],
        "session_id": str(session_id),
        "local": True,
        "whole_machine": False,
        "apart": True,
        "machine": machine,
    }
    return session, scratch


async def ensure_relay(scratch: dict, env: dict, *, hub=None) -> list[str]:
    """Start the scratch's container on the session host, or give the one
    there ``env`` (`launch.relay_script`); the member's other containers it
    took to make room."""
    result = await (hub or device_hub).exec(
        scratch["device_id"],
        # The program name the connector runs its placed Python by: an exec
        # runs no shell, so the shell word `place.PLATFORM_PYTHON` is no
        # program there.
        [device_link.PYTHON, "-"],
        stdin=launch.relay_script(
            scratch, env, cap=settings.private_relay_containers_per_member
        ),
        timeout=120,
    )
    if result.get("exit") != 0 or result.get("truncated"):
        raise RuntimeError(  # i18n-exempt: a startup-log diagnostic, classified before a room sees it
            result.get("stderr") or "Private scratch did not start"
        )
    output = (result.get("stdout") or "").strip()
    return json.loads(output.splitlines()[-1])["taken"] if output else []


async def relay(
    scratch: dict,
    method: str,
    params: dict,
    *,
    hub=None,
    timeout: float = 660,
    trace_id: str | None = None,
) -> dict:
    """One executor call in the scratch's container, run on the session host
    by the platform: the container's executor answers what a session on that
    host would have read from it, whole (`DeviceHub.run`)."""
    printed = await (hub or device_hub).run(
        scratch["device_id"],
        [
            "sh",
            "-c",
            _CALL_IN_SCRATCH,
            "sh",
            container_name(scratch["topic"]),
            *scratch["command"],
            "request",
            "--state",
            scratch["state"],
        ],
        stdin=json.dumps({"method": method, "params": params}),
        timeout=timeout,
        trace_id=trace_id,
    )
    return json.loads(printed)


def scratch_gone(error: Exception) -> bool:
    """Whether a relayed call failed because its container is not there
    (``SCRATCH_GONE_EXIT``): the program's exit status, as the connector
    words a program that failed (`cli/internal/host/executor.go`,
    ``programExchange``: ``exit status N: <stderr>``)."""
    return str(error).startswith(f"exit status {SCRATCH_GONE_EXIT}:")


async def control(
    target: dict, payload: dict, *, hub=None, trace_id: str | None = None
) -> dict:
    if target.get("relayed_to"):
        # The scratch of a member's own Claude Code: on the session host, with
        # no session there to hold its execution config.
        return await relay(target, "control", payload, hub=hub, trace_id=trace_id)
    if target.get("kind") == "device":
        return await execution.call(
            target, "control", payload, hub=hub, trace_id=trace_id
        )
    if target.get("kind") != "private":
        return await asyncio.to_thread(RemoteClient(target).control, payload)
    # home contains only a literal $HOME followed by server-generated UUID paths.
    home = target["home"]
    # Every root the platform has installed into, the current one first: a room
    # prepared before the last move still has its client and its session marker
    # where that launcher put them, and a command that names one root only goes
    # quietly nowhere on it.
    # Within a root, the session that prepared the scratch is one seat among the
    # room's (`place.seat_dir`), and a room prepared before seats existed keeps
    # its one execution config at the room level. Any of them names the same
    # private executor: a private executor is one container per topic, not per
    # seat, so which config is found first does not matter.
    roots = " ".join(f'"{home}/{d}"' for d in session_platform_dirs())
    command = (
        f"for root in {roots}; do "
        'for config in "$root/remote-session/execution.json" '
        '"$root/seats"/*/remote-session/execution.json; do '
        'if test -f "$config"; then '
        'seat="$(dirname "$(dirname "$config")")"; '
        f'exec {PLATFORM_PYTHON} "$seat/remote-execution/client.py" control "$config"; fi; '
        "done; done; "
        'echo "no private executor is installed for this room" >&2; exit 1'
    )
    result = await (hub or device_hub).exec(
        target["device_id"],
        ["sh", "-c", command],
        stdin=json.dumps(payload),
        timeout=660,
    )
    if result.get("exit") != 0 or result.get("truncated"):
        raise RuntimeError(result.get("stderr") or "Private executor control failed")
    return json.loads(result["stdout"])


async def release(project_id, topic_id, device_id, hub):
    home = device_home_dir(project_id, topic_id)
    # The target is written by the launcher into the seat that owns the session
    # (`place.seat_dir`), at the room level only for a room prepared before
    # seats existed. Every seat of the room names the same container: a private
    # executor is one container per topic, so removing it once is removing it.
    roots = " ".join(f'"{home}/{d}"' for d in session_platform_dirs())
    result = await hub.exec(
        device_id,
        [
            "sh",
            "-c",
            f"for root in {roots}; do "
            'for config in "$root/remote-target.json" '
            '"$root/seats"/*/remote-target.json; do '
            'if test -f "$config"; then '
            'seat="$(dirname "$config")"; '
            f'exec {PLATFORM_PYTHON} "$seat/remote-execution/client.py" release "$config"; '
            "fi; done; done",
        ],
        timeout=45,
    )
    if result.get("exit") != 0:
        raise RuntimeError(result.get("stderr") or "Private scratch cleanup failed")
