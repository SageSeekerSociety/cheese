"""发出一个请求，然后等设备回话：``exec`` 和 ``call_executor``。

两条路都是「登记一个 future、写一帧、按 id 等结果」，只是等的东西不同：``exec``
等命令的 stdout/stderr/exit，``call_executor`` 等屏幕里 runner 的一次调用，它的
正文分多帧回来（``execution.data`` 攒够再 ``execution.result``），等待也长得多。

失败分界只有一条，在发出之前：没有链路、或者在重连窗口之外，就直接
``DeviceOffline``/``DeviceUnreachable``；发出去之后的超时是「不知道结果」，
``device_contract`` 那边有说明。``logger`` 用门面那个名字，理由见下。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from app.domain.agent import device_link
from app.domain.agent.device_contract import (
    EXEC_REPLY_SLACK_S,
    DeviceNotReady,
    DeviceOffline,
    DeviceUnreachable,
    still_updating,
)
from app.domain.agent.device_hub.link import (
    Reconnected,
    _read_a_failure_nobody_awaited,
)
from app.domain.agent.place import PLATFORM_PYTHON_CHECK

if TYPE_CHECKING:
    from app.domain.agent import device_hub as pkg

# 整条 hub 的日志都记在门面那个名字下，拆出来的几片也一样：按这个名字调级别、
# 过滤或抓取的人，看到的是完整的一条链路，而不是只在门面那一层留一句转发。同
# ``app/domain/agent/turn/store/events.py`` 记 ``app.domain.agent.room_events``。
logger = logging.getLogger("app.domain.agent.device_hub")


async def exec(
    hub: pkg.DeviceHub,
    device_id: str,
    argv: list[str],
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 60,
    stdin: str | None = None,
    on_stderr: Callable[[str], None] | None = None,
    connection: int | None = None,
) -> dict[str, Any]:
    """One-shot command on the device → ``{stdout, stderr, exit, truncated}``.

    ``on_stderr`` hears each line the command writes to stderr while it runs.
    Only a connector that streams sends any; from one built before, it hears
    nothing and the result is the same. It is called on the link's read loop,
    which every other frame of the machine arrives on: it returns at once and
    never raises.

    Raises ``DeviceOffline`` when the device has no link and is not on its
    way back (``_linked``), rather than sending into the void and timing out
    ``timeout``+5s later.

    A command that runs the platform's own Python (``device_link.PYTHON``,
    directly or through the ``CHEESE_PYTHON`` a shell command names) goes only
    to a connector that said it has placed one. One built before is being told
    to update (``_update_if_stale``) and would run the owner's ``python3`` or
    nothing, so the call is ``DeviceNotReady`` until it has. It goes on the
    connection whose ``hello`` said so: one that replaced it while the command
    waited to be sent is asked in turn, unless ``connection`` names the one
    it is for: then it raises ``Reconnected`` rather than go to another.

    A shell that got past the check that the platform's Python was placed
    (`place.PLATFORM_PYTHON_CHECK`) is recorded for the connection it ran on
    (``HubDevice.python_checked``)."""
    device = hub._device(device_id)
    platform = _runs_platform_python(argv)
    while True:
        if not await hub._linked(device):
            raise DeviceOffline(device_id)
        if platform and not device.python:
            raise still_updating()
        if connection is not None and connection != device.connection_generation:
            raise Reconnected
        link = (
            connection
            if connection is not None
            else device.connection_generation
            if platform
            else None
        )
        device.exec_seq += 1
        eid = f"e{device.exec_seq}"
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        device.exec_pending[eid] = fut
        if on_stderr is not None:
            device.exec_listeners[eid] = on_stderr
        try:
            await device.send(
                device_link.exec_cmd(
                    exec_id=eid,
                    command=argv,
                    timeout=int(timeout),
                    cwd=device.spelled(cwd) if cwd else cwd,
                    env={k: device.spelled(v) for k, v in env.items()} if env else env,
                    stdin=stdin,
                    stream=on_stderr is not None,
                ),
                connection=link,
            )
            result = await asyncio.wait_for(fut, timeout=timeout + EXEC_REPLY_SLACK_S)
            if (
                link is not None
                and result.get("exit") == 0
                and argv[:2] == ["sh", "-c"]
                and argv[-1].startswith(PLATFORM_PYTHON_CHECK)
            ):
                device.python_checked = link
            return result
        except Reconnected:
            if connection is not None:
                raise
            continue
        except TimeoutError:
            await device.send(device_link.exec_cancel(eid))
            raise
        finally:
            device.exec_pending.pop(eid, None)
            device.exec_listeners.pop(eid, None)
            _read_a_failure_nobody_awaited(fut)


def _runs_platform_python(argv: list[str]) -> bool:
    return bool(argv) and (
        argv[0] == device_link.PYTHON or any("CHEESE_PYTHON" in part for part in argv)
    )


async def call_executor(
    hub: pkg.DeviceHub,
    device_id: str,
    state: str,
    method: str,
    params: dict,
    *,
    timeout: float = 660,
    trace_id: str | None = None,
) -> dict:
    device = hub._device(device_id)
    if not await hub._linked(device):
        # 发出之前。往下每一步都可能是「已经出去了」，所以这条分界只在这里。
        raise DeviceUnreachable(device_id)
    identifier = trace_id or "execution-" + uuid.uuid4().hex
    if not device.executor:
        raise DeviceNotReady(
            f"device {device_id} is still updating its connector; "
            "execution is available once it reports ready"
        )
    future = asyncio.get_running_loop().create_future()
    device.executor_pending[identifier] = (future, bytearray())
    # The stage lines are DEBUG, and `device_error` below is not. They carry
    # raw `mono_ns` for someone to subtract while chasing latency (#951) —
    # a debugging artifact, not an event an operator acts on. At INFO they
    # made this process's log unreadable: measured 2026-09-15, four of them
    # per call meant a 600-line tail of the owner held TWELVE SECONDS, and
    # the refused-socket RuntimeError behind a room that would not answer
    # had already scrolled out of reach of the only probe that can read it.
    try:
        logger.debug(
            "execution_timing stage=device_send_start trace=%s mono_ns=%d",
            identifier,
            time.monotonic_ns(),
        )
        await device.send(
            device_link.execution_call(
                call_id=identifier,
                state=device.spelled(state),
                method=method,
                params=params,
                timeout=int(timeout),
            )
        )
        logger.debug(
            "execution_timing stage=device_sent trace=%s mono_ns=%d",
            identifier,
            time.monotonic_ns(),
        )
        return await asyncio.wait_for(future, timeout)
    except (TimeoutError, asyncio.CancelledError):
        await device.send(device_link.exec_cancel(identifier))
        raise
    finally:
        device.executor_pending.pop(identifier, None)
        _read_a_failure_nobody_awaited(future)
