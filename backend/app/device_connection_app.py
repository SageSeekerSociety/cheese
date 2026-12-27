"""Stable process that owns device and terminal WebSockets across backend releases."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from app.api import machine_relay
from app.api.routes.connector import router as connector_router
from app.api.routes.execution import router as execution_router
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.core.obs import configure_logging
from app.domain.agent.device_hub import (
    DeviceCallError,
    DeviceOffline,
    device_hub,
    offline_headers,
)
from app.domain.agent.device_hub import machine as machine_streams
from app.domain.agent.device_hub_rpc import STREAMED_EXEC, screen_to_json

# The same logging as the business backend: plain tracebacks rendered off the
# hot path, secrets scrubbed, application INFO lines visible. Left to structlog's
# defaults, an unhandled error here renders every frame's locals through rich on
# the event loop — the same freeze obs.py describes, in the process every
# executor call of every device goes through.
configure_logging()

logger = logging.getLogger(__name__)

_executor_calls: dict[str, asyncio.Task[dict]] = {}
_release_draining = False
#: Marks a refusal that only says "this owner is being released": nothing was
#: dispatched, so the caller may send the same call again once the replacement
#: answers (``device_hub_rpc``, ``executor_transport``).
DRAINING_HEADER = "X-Device-Connection-Draining"
_DRAINING = {DRAINING_HEADER: "1"}
_active_rpc_calls = 0
# Reads a runner holds until it has news (``harness/driven/runner.py``), by
# trace. A backend keeps one in flight on every seat it reads, so they never
# all end, and one cut short costs nothing: the backend reads again from its
# cursor. So a release does not wait for them.
_held_reads: set[str] = set()
_RPC_METHODS = {
    "adopt_screen",
    "call_executor",
    "close_screen",
    "disconnect_device",
    "exec",
    "list_screens",
    "open_screen",
    "push_local_fs_grants",
    "reassert_screen",
    "run",
    "update_screen",
}


def _held_read(name: str, body: dict[str, Any]) -> bool:
    params = body.get("params")
    return name == "call_executor" and isinstance(params, dict) and "wait" in params


def _authorize(secret: str | None) -> None:
    expected = settings.device_connection_auth_secret
    if not expected or secret != expected:
        raise HTTPException(status_code=403, detail="invalid device connection secret")


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    # Executor calls belong to this process, not to an HTTP waiter. Do not cancel
    # them during a business-backend disconnect; this process is released alone.


app = FastAPI(title="Cheese device connection owner", lifespan=lifespan)
app.include_router(connector_router)
register_exception_handlers(app)


async def admit_execution_request() -> AsyncIterator[None]:
    global _active_rpc_calls
    if _release_draining:
        raise HTTPException(
            status_code=503,
            detail="device connection owner is draining",
            headers=_DRAINING,
        )
    _active_rpc_calls += 1
    try:
        yield
    finally:
        _active_rpc_calls -= 1


app.include_router(execution_router, dependencies=[Depends(admit_execution_request)])

# What a sandbox asks on its platform socket is answered by the business
# backend; this process only knows which device and state it came in on.
if settings.connector_origin_url:
    machine_streams.serve(machine_relay.over_http(settings.connector_origin_url))


@app.get("/healthz")
async def healthz() -> JSONResponse:
    """503 while draining: an owner left draining refuses every call, and a
    release must replace it rather than take it for a healthy one."""
    if _release_draining:
        return JSONResponse({"ok": False, "draining": True}, status_code=503)
    return JSONResponse({"ok": True})


@app.post("/internal/device-connection/release-drain")
async def release_drain(
    x_device_connection_secret: str | None = Header(default=None),
) -> dict[str, bool]:
    """Stop taking new calls, then say whether the ones in flight are done.

    The owner starts draining on the first request and stays draining until
    ``release-resume``: a new call meanwhile is refused with the draining
    header and sent again by its caller, so the calls in flight can finish.
    Waiting for a moment when nothing was in flight — the earlier rule, which
    kept admitting new calls — never came on a platform in use: on 2026-10-06
    seven releases in a row gave up on it.

    200 once nothing that does work is in flight; 409 while something still is.
    """
    _authorize(x_device_connection_secret)
    global _release_draining
    _release_draining = True
    pending = any(
        device.exec_pending
        or device.session_pending
        or any(call not in _held_reads for call in device.executor_pending)
        for device in device_hub._devices.values()
    )
    if (
        _active_rpc_calls
        or pending
        or any(
            not task.done() and trace not in _held_reads
            for trace, task in _executor_calls.items()
        )
    ):
        raise HTTPException(
            status_code=409, detail="draining; device calls are still active"
        )
    return {"draining": True}


@app.post("/internal/device-connection/release-resume")
async def release_resume(
    x_device_connection_secret: str | None = Header(default=None),
) -> dict[str, bool]:
    _authorize(x_device_connection_secret)
    global _release_draining
    _release_draining = False
    return {"draining": False}


@app.get("/internal/device-connection/snapshot")
async def snapshot(
    x_device_connection_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    _authorize(x_device_connection_secret)
    devices = [
        {
            "device_id": device_id,
            "online": device_hub.is_online(device_id),
            "reconnecting": device_hub.reconnecting(device_id),
            "name": device_hub.device_name(device_id),
            "target": device_hub.target(device_id),
            "last_seen_age": device_hub.last_seen_age(device_id),
            "connection_generation": device_hub._devices[
                device_id
            ].connection_generation,
        }
        for device_id in device_hub._devices
    ]
    return {
        "devices": devices,
        "screens": [screen_to_json(screen) for screen in device_hub._screens.values()],
        "active_rpc_calls": _active_rpc_calls,
        "pending_executor_traces": sum(
            not task.done() for task in _executor_calls.values()
        ),
        "device_pending": {
            device_id: {
                "exec": len(device.exec_pending),
                "executor": len(device.executor_pending),
                "session": len(device.session_pending),
            }
            for device_id, device in device_hub._devices.items()
        },
    }


@app.post("/internal/device-connection/call/{name}", response_model=None)
async def call(
    name: str,
    body: dict[str, Any],
    x_device_connection_secret: str | None = Header(default=None),
    accept: str | None = Header(default=None),
) -> dict[str, Any] | StreamingResponse:
    _authorize(x_device_connection_secret)
    if name not in _RPC_METHODS:
        raise HTTPException(status_code=404, detail="unknown device connection call")
    global _active_rpc_calls
    if _release_draining and not _is_completed_executor_trace(name, body):
        raise HTTPException(
            status_code=503,
            detail="device connection owner is draining",
            headers=_DRAINING,
        )
    if name == "exec" and accept == STREAMED_EXEC:
        return _streamed_exec(body)
    held = _held_read(name, body)
    if not held:
        _active_rpc_calls += 1
    try:
        result = await _dispatch(name, body)
    except (DeviceOffline, TimeoutError) as exc:
        raise _unanswered(name, body, exc) from exc
    finally:
        if not held:
            _active_rpc_calls -= 1
    return {"result": result}


def _streamed_exec(body: dict[str, Any]) -> StreamingResponse:
    """An exec answered while it runs: ``{"stderr": line}`` for each line the
    command writes to stderr, then ``{"result": ...}``. A streamed answer's
    status goes out before anything is known, so a device that did not answer
    ends it with ``{"error": ...}``: the status, detail and headers
    `_unanswered` would otherwise have answered with."""
    global _active_rpc_calls
    lines: asyncio.Queue[str | None] = asyncio.Queue()
    run = asyncio.create_task(device_hub.exec(**body, on_stderr=lines.put_nowait))
    # Counted until the exec ends, not until the handler returns: the answer
    # outlives the handler, and a release has to wait for the exec, which is in
    # `exec_pending` only once it has been sent. Counted only once the task
    # exists: a body the hub cannot take raises above, and nothing then ends it.
    _active_rpc_calls += 1
    run.add_done_callback(_ended)
    run.add_done_callback(lambda _: lines.put_nowait(None))
    # A caller that goes away does not stop the command, as with an exec
    # answered at once; how it ended is then nobody's to read.
    run.add_done_callback(_read_the_failure)

    async def frames() -> AsyncIterator[str]:
        while (line := await lines.get()) is not None:
            yield json.dumps({"stderr": line}) + "\n"
        try:
            result = run.result()
        except (DeviceOffline, TimeoutError) as exc:
            failure = _unanswered("exec", body, exc)
            yield json.dumps({"error": _failure_frame(failure)}) + "\n"
        except DeviceCallError as exc:
            # The machine's own failure, or a connector not ready to be asked:
            # what the call answered at once says (`errors`), as a 502 whose
            # body names it, so the caller raises the same exception.
            body_error = {"name": "DeviceCallError", "message": str(exc)}
            if exc.failure_code is not None:
                body_error["failure_code"] = exc.failure_code
            yield (
                json.dumps(
                    {
                        "error": {
                            "status": 502,
                            "detail": str(exc),
                            "body": {"error": body_error},
                        }
                    }
                )
                + "\n"
            )
        except Exception:
            logger.exception("streamed exec failed")
            yield json.dumps({"error": {"status": 500, "detail": "exec failed"}}) + "\n"
        else:
            yield json.dumps({"result": result}) + "\n"

    return StreamingResponse(frames(), media_type=STREAMED_EXEC)


def _ended(_: asyncio.Task) -> None:
    global _active_rpc_calls
    _active_rpc_calls -= 1


def _failure_frame(failure: HTTPException) -> dict[str, Any]:
    return {
        "status": failure.status_code,
        "detail": failure.detail,
        "headers": dict(failure.headers or {}),
    }


def _unanswered(
    name: str, body: dict[str, Any], exc: DeviceOffline | TimeoutError
) -> HTTPException:
    """What a call the device did not answer is answered with: offline, or
    connected and silent past its deadline."""
    if isinstance(exc, DeviceOffline):
        return HTTPException(
            status_code=409,
            detail="device offline",
            headers=offline_headers(exc),
        )
    # A device that holds a link but never answers. ``device_hub.exec``
    # waits ``timeout + EXEC_REPLY_SLACK_S`` on the reply future and then
    # raises; unclaimed, that reached the catch-all handler, which answers
    # 500「服务器内部错误」 — a fault in THIS process, which is the one
    # thing it was not.
    # The caller then reported the device's silence under its own name
    # instead: `cleanup device inventory failed device=a3dc2940aee2` with a
    # bare `Server error '500'`, three times in 90 minutes on 2026-09-16.
    #
    # No ``X-Device-Id`` here, deliberately: that header is how the client
    # tells an offline device apart from everything else, and a device that
    # is connected but silent is not offline. Sending it would turn every
    # timeout into a `DeviceOffline`, which is the opposite of describing it.
    device_id = body.get("device_id")
    named = f" {device_id}" if isinstance(device_id, str) and device_id else ""
    return HTTPException(
        status_code=504,
        detail=f"device{named} did not answer {name} in time",
    )


def _read_the_failure(task: asyncio.Task) -> None:
    """Take the exception off a call that nobody came back for.

    The point of the shield above is that this process finishes the call even
    when the backend that asked for it has rolled over. When such a call ends by
    raising and nobody ever awaits it again, asyncio reports 「Future exception
    was never retrieved」 as it is collected — an ERROR with no route, no trace
    id and a traceback pointing into garbage collection, which the alert channel
    then carries as though a new thing had broken. Seven of those went out on
    2026-09-17 and every one of them was a device already reported as offline.

    Reading it here is what makes that report untrue. It costs a waiter nothing:
    awaiting a task that has already finished re-raises the same exception.
    """
    if task.cancelled():
        return
    failure = task.exception()
    if failure is not None:
        logger.debug("executor call ended with no waiter: %r", failure)


def _is_completed_executor_trace(name: str, body: dict[str, Any]) -> bool:
    if name != "call_executor":
        return False
    trace_id = body.get("trace_id")
    if not isinstance(trace_id, str):
        return False
    task = _executor_calls.get(trace_id)
    return task is not None and task.done()


async def _dispatch(name: str, body: dict[str, Any]) -> Any:
    if name == "call_executor":
        trace_id = body["trace_id"]
        task = _executor_calls.get(trace_id)
        if task is None:
            if len(_executor_calls) >= 2048:
                for old_trace, old_task in list(_executor_calls.items()):
                    if old_task.done():
                        _executor_calls.pop(old_trace)
                    if len(_executor_calls) < 2048:
                        break
            task = asyncio.create_task(device_hub.call_executor(**body))
            task.add_done_callback(_read_the_failure)
            _executor_calls[trace_id] = task
            if _held_read(name, body):
                _held_reads.add(trace_id)
                task.add_done_callback(lambda _: _held_reads.discard(trace_id))
            if (
                body["method"] == "control"
                and body["params"].get("subtype") == "background_tasks"
                and not body["params"].get("tool_use_id")
            ):
                # Polls return a full inventory; retaining each copy multiplies
                # its memory by the replay-cache length. A tool_use_id instead
                # backgrounds that tool, so its result must remain replayable.
                def forget_inventory(completed: asyncio.Task) -> None:
                    if _executor_calls.get(trace_id) is completed:
                        _executor_calls.pop(trace_id)

                task.add_done_callback(forget_inventory)
        # Shield makes an HTTP client disappearing during backend rollout unable
        # to cancel the call that the stable owner has already sent to the device.
        return await asyncio.shield(task)
    if name == "open_screen":
        result = await device_hub.open_screen(**_uuids(body, "project_id", "topic_id"))
        return screen_to_json(result)
    if name == "adopt_screen":
        result = device_hub.adopt_screen(
            **_uuids(body, "project_id", "topic_id", "resource_id")
        )
        return screen_to_json(result)
    if name == "reassert_screen":
        screen = device_hub.screen(body.pop("sid"))
        if screen is None:
            raise KeyError("screen not found")
        await device_hub.reassert_screen(screen, **body)
        return None
    if name == "update_screen":
        result = device_hub.update_screen(**_uuids(body, "resource_id"))
        return screen_to_json(result)
    method = getattr(device_hub, name)
    return await method(**body)


def _uuids(body: dict[str, Any], *names: str) -> dict[str, Any]:
    value = dict(body)
    for name in names:
        if value.get(name):
            value[name] = uuid.UUID(value[name])
    return value
