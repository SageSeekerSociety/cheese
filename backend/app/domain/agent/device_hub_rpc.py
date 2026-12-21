"""HTTP boundary between rolling backends and the stable device connection owner."""

import asyncio
import contextlib
import dataclasses
import json
import logging
import time
import traceback
import uuid
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception_type

from app.domain.agent import device_link
from app.domain.agent.device_contract import (
    EXEC_REPLY_SLACK_S,
    RECONNECT_GRACE_S,
    DeviceCallError,
    DeviceOffline,
    HubScreen,
    LinkInterrupted,
    still_updating,
)
from app.domain.agent.place import NO_PLATFORM_PYTHON

logger = logging.getLogger(__name__)

# Set by the owner on a call it refused because it is being released
# (``device_connection_app.DRAINING_HEADER``); the owner process is not
# imported here.
OWNER_DRAINING_HEADER = "X-Device-Connection-Draining"
# Asked for in `Accept` by an exec that hears its stderr while it runs, and the
# type the owner answers it with: one JSON object per line, ``{"stderr": ...}``
# for each line the command writes, ending in ``{"result": ...}`` or in the
# ``{"error": ...}`` the owner would otherwise have answered with a status of
# its own (``device_connection_app._streamed_exec``). An owner released before
# it streamed ignores the header and answers at once, as it always did.
STREAMED_EXEC = "application/x-ndjson"


#: One gone runner's caller is named once in this long. A runner that let its
#: session go answers 「no such file」, and something kept asking such runners in
#: bursts (16 an hour for one socket on 2026-10-06) with nothing on this side
#: saying what: the name of the asker is what a fix needs, and once per burst
#: is enough to find it.
GONE_RUNNER_LOG_INTERVAL_S = 600.0
_gone_runner_named: dict[str, float] = {}


def _asked_by() -> str:
    """The three innermost frames of our own code that led to this call."""
    ours = [
        frame
        for frame in traceback.extract_stack()[:-2]
        if frame.filename != __file__
        and "site-packages" not in frame.filename
        and "/lib/python" not in frame.filename
    ]
    return (
        " <- ".join(
            f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
            for frame in reversed(ours[-3:])
        )
        or "unknown"
    )


def _name_gone_runner_asker(
    device_id: str, state: str, method: str, error: DeviceCallError
) -> None:
    if "no such file" not in str(error):
        return
    now = time.monotonic()
    if now - _gone_runner_named.get(state, -GONE_RUNNER_LOG_INTERVAL_S) < (
        GONE_RUNNER_LOG_INTERVAL_S
    ):
        return
    if len(_gone_runner_named) > 1000:
        _gone_runner_named.clear()
    _gone_runner_named[state] = now
    logger.info(
        "gone runner asked: device=%s state=%s method=%s asked by %s",
        device_id,
        state,
        method,
        _asked_by(),
    )


class OwnerDraining(Exception):
    """The owner refused a call before dispatching it: it is being released."""


# How long a call into the owner waits out an owner that is not listening.
# Releasing the owner force-recreates its container
# (deploy/release-device-connection.sh), and for those seconds every call into it
# is refused: on 2026-09-17 a room's control poll turned that window into six
# 500s on the page (20:01:24 to 20:01:38Z, the owner back at 20:01:34Z). Waiting
# is the honest answer — a refused connect means the request never left this
# process, so nothing can have happened twice, and the window closes by itself:
# the release gives the old owner up to 45 seconds to finish the calls in flight
# and the new container 60 seconds to become healthy, and fails if either runs
# out. A refusal that carries the owner's draining header is the same case:
# the old owner turned the call away before dispatching it.
#
# ONLY calls wait. The snapshot read does not, because `start()` awaits one in
# the lifespan: a backend booting while the owner is down would hold its own
# startup here, fail the deploy's health check, and be rolled back over a
# condition that resolves on the next poll a second later.
OWNER_CONNECT_RETRY_WINDOW_S = 120
OWNER_CONNECT_RETRY_MAX_DELAY_S = 5

# How long this side waits for the owner to answer a call that declares no
# deadline of its own, and how much longer than a declared one it waits.
#
# The owner is handed the deadline in the call's payload and enforces it against
# the device; this is the caller's own bound on the same wait. Without one, an
# owner that accepted the request and then stopped speaking — a wedged container,
# a connection the network dropped without a FIN — held the caller forever, and
# a caller holding a database session (a room's setup) held its pooled
# connection with it until the process restarted.
#
# The far end's own timer has to be the one that fires, so its answer ("the
# device did not respond", a 504 that reaches the caller as `TimeoutError`)
# arrives instead of a blank local `httpx.ReadTimeout`, which none of the
# callers that handle a silent device catch. The owner's hub itself waits
# `timeout + EXEC_REPLY_SLACK_S` before it answers, and that answer still has to
# cross the network, so this side waits longer than the hub by a margin of its
# own. Waiting the same amount, the caller gave up first: on dev from
# 2026-09-23 to 09-30, 12 agents' requests for their machine became 500s that
# way while the owner's 504 was on its way. Before any of that, a call to a
# machine whose link just dropped waits up to `RECONNECT_GRACE_S` for it to
# come back, and that wait is the owner's too.
OWNER_CALL_TIMEOUT_SLACK_S = RECONNECT_GRACE_S + EXEC_REPLY_SLACK_S + 5
OWNER_CALL_DEFAULT_TIMEOUT_S = 30
# Reaching the owner is a connect on the box's own network; a SYN that goes
# unanswered this long is a host that is not there, not a slow one.
OWNER_CONNECT_TIMEOUT_S = 10


def screen_to_json(screen: HubScreen) -> dict[str, Any]:
    return {
        "sid": screen.sid,
        "device_id": screen.device_id,
        "command": screen.command,
        "token": screen.token,
        "agent_user_id": screen.agent_user_id,
        "agent_handle": screen.agent_handle,
        "project_id": str(screen.project_id) if screen.project_id else None,
        "topic_id": str(screen.topic_id) if screen.topic_id else None,
        "resource_id": str(screen.resource_id) if screen.resource_id else None,
        "credential_expires": screen.credential_expires,
        "agent_configuration": screen.agent_configuration,
        "execution_target": screen.execution_target,
        "closing": screen.closing,
    }


def screen_from_json(value: dict[str, Any]) -> HubScreen:
    fields = {
        field.name for field in dataclasses.fields(HubScreen) if field.name != "viewers"
    }
    data = {key: value[key] for key in fields if key in value}
    for key in ("project_id", "topic_id", "resource_id"):
        if data.get(key):
            data[key] = uuid.UUID(data[key])
    return HubScreen(**data)


def _platform_python_unknown(argv: list[str], result: dict[str, Any]) -> bool:
    """Whether a connector that does not know the platform's Python was asked
    to run something on it. An owner released before it asked the
    connector's `hello` (`calls.exec`) forwards such a call, and a routine
    release keeps the running owner, so this side tells the answer for what
    it is: the connector is still updating. Either it looked the program's
    name up and found nothing (no machine has one of that name, so nothing
    ran), or a shell command stopped at the variable that names that Python
    (`place.PLATFORM_PYTHON`) before it ran anything."""
    stderr = str(result.get("stderr") or "")
    if not argv or result.get("exit") == 0:
        return False
    if argv[0] == device_link.PYTHON:
        return (
            result.get("exit") == -1
            and f'"{device_link.PYTHON}"' in stderr
            and "not found" in stderr
        )
    return any("CHEESE_PYTHON" in part for part in argv) and (
        f"CHEESE_PYTHON: {NO_PLATFORM_PYTHON}" in stderr
    )


def _device_call_failure(response: httpx.Response) -> DeviceCallError | None:
    try:
        error = response.json().get("error") or {}
    except ValueError:
        return None
    if error.get("name") != "DeviceCallError":
        return None
    message = error.get("message")
    if isinstance(message, str) and message:
        return DeviceCallError(message, failure_code=error.get("failure_code"))
    return None


def _answered(response: httpx.Response) -> httpx.Response:
    """``response`` if the owner answered the call, else what it answered
    raised as the exception the in-process hub raises for the same thing."""
    if response.status_code == 409:
        # Only the owner's 「device offline」 names the device, and reading
        # that name out of a 409 that did not carry it raised KeyError from
        # inside the transport — which then surfaced wherever the caller
        # happened to catch things, as `pi entry read failed` on a poller
        # and as a 500 on /topics/{id}/agent/control (2026-09-16, five
        # times). The KeyError described none of that, and hid whatever the
        # 409 actually said.
        #
        # So a 409 without the header falls through to raise_for_status,
        # whose HTTPStatusError carries the status and the body — the next
        # one of these says what sent it instead of being read as a device
        # going offline.
        offline = response.headers.get("X-Device-Id")
        if offline is not None:
            if response.headers.get("X-Device-Link") == "interrupted":
                raise LinkInterrupted(offline)
            raise DeviceOffline(offline)
    if response.status_code == 502:
        # The owner relaying the machine's own failure (errors.py,
        # `_handle_device_call_error`): the same exception the in-process
        # hub raises, so a caller reads one type on either side of the
        # owner, and the machine's words arrive instead of `Server error
        # '500' for url …/call/call_executor`. A 502 that is not that —
        # nothing between here and the owner sends one today — falls
        # through with its status and body intact.
        failure = _device_call_failure(response)
        if failure is not None:
            raise failure
    if response.status_code == 503 and response.headers.get(OWNER_DRAINING_HEADER):
        raise OwnerDraining(response.text)
    if response.status_code == 504:
        # Preserve the in-process hub's timeout type across the owner boundary.
        raise TimeoutError(f"Device connection owner timed out: {response.text}")
    response.raise_for_status()
    return response


class RemoteDeviceHub:
    """DeviceHub-compatible client with a startup-populated read cache."""

    def __init__(
        self,
        base_url: str,
        secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._headers = {"X-Device-Connection-Secret": secret}
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._devices: dict[str, dict[str, Any]] = {}
        self._screens: dict[str, HubScreen] = {}
        self._online_callback: Callable[[str], Coroutine[Any, Any, object]] | None = (
            None
        )

    async def start(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers=self._headers,
                timeout=httpx.Timeout(
                    OWNER_CALL_DEFAULT_TIMEOUT_S + OWNER_CALL_TIMEOUT_SLACK_S,
                    connect=OWNER_CONNECT_TIMEOUT_S,
                ),
                # Every seat this backend reads keeps a read waiting at its
                # runner (``harness/driven/runner.py``), each on a connection of
                # its own; httpx's default of 100 would queue every other call
                # behind them once a hundred seats are open.
                limits=httpx.Limits(max_connections=None),
                transport=self._transport,
            )
        await self.refresh()
        if self._refresh_task is None:
            self._refresh_task = asyncio.create_task(self._refresh_loop())

    async def close(self) -> None:
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            await asyncio.gather(self._refresh_task, return_exceptions=True)
            self._refresh_task = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                await self.refresh()
            except (httpx.HTTPError, OSError):
                # A release remains healthy enough to finish requests already in
                # flight; the next successful poll restores the read view.
                continue
            except Exception:  # the read view must not freeze
                # Anything else used to end this loop for the life of the
                # process, and nothing observes the task: it is created bare and
                # only ever awaited by `close()` under `return_exceptions=True`,
                # which discards what killed it. The read view then froze at its
                # last good snapshot — `is_online` kept answering yes about a
                # machine that had gone, and the screen and device teardown that
                # `refresh` drives stopped happening — with nothing said
                # anywhere. A malformed body is enough to do it: the owner
                # answering HTML instead of JSON raises inside `response.json()`,
                # which is neither an HTTPError nor an OSError.
                logger.exception("device snapshot refresh failed; retrying in 1s")
                continue

    async def refresh(self) -> None:
        previous_devices = self._devices
        response = await self._request("GET", "/internal/device-connection/snapshot")
        payload = response.json()
        self._devices = {item["device_id"]: item for item in payload["devices"]}
        self._screens = {
            item["sid"]: screen_from_json(item) for item in payload["screens"]
        }
        replaced = {
            device_id
            for device_id, current in self._devices.items()
            if current["online"]
            and (previous := previous_devices.get(device_id)) is not None
            and previous["online"]
            and previous.get("connection_generation")
            != current.get("connection_generation")
        }
        if self._online_callback is not None:
            for device_id in self.online_device_ids():
                previous = previous_devices.get(device_id)
                if previous is None or not previous["online"] or device_id in replaced:
                    task = asyncio.create_task(self._online_callback(device_id))
                    task.add_done_callback(_log_callback_failure)

    def set_online_callback(
        self, callback: Callable[[str], Coroutine[Any, Any, object]]
    ) -> None:
        self._online_callback = callback

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if self._client is None:
            await self.start()
        assert self._client is not None
        return _answered(await self._client.request(method, path, **kwargs))

    async def _streamed(
        self, path: str, *, on_stderr: Callable[[str], None], **kwargs: Any
    ) -> httpx.Response:
        """``path`` asked to answer while it runs (`STREAMED_EXEC`): each
        stderr line goes to ``on_stderr`` as it arrives, and what comes back is
        the response the owner would have answered with at once."""
        if self._client is None:
            await self.start()
        assert self._client is not None
        async with self._client.stream(
            "POST", path, headers={"Accept": STREAMED_EXEC}, **kwargs
        ) as response:
            if response.headers.get("content-type", "").split(";")[0] != STREAMED_EXEC:
                await response.aread()
                return _answered(response)
            async for line in response.aiter_lines():
                if not line:
                    continue
                frame = json.loads(line)
                if "stderr" in frame:
                    on_stderr(frame["stderr"])
                    continue
                if "error" in frame:
                    failure = frame["error"]
                    return _answered(
                        httpx.Response(
                            failure["status"],
                            headers=failure.get("headers") or {},
                            json=failure.get("body") or {"detail": failure["detail"]},
                            request=response.request,
                        )
                    )
                return httpx.Response(
                    200, json={"result": frame["result"]}, request=response.request
                )
        # i18n-exempt: a broken answer between two of the platform's processes
        raise httpx.RemoteProtocolError("the owner ended a streamed exec unanswered")

    async def _call_owner(
        self,
        name: str,
        payload: dict[str, Any],
        on_stderr: Callable[[str], None] | None = None,
    ) -> httpx.Response:
        """The owner call itself, waiting out an owner that is being recreated.

        Retries a refused connect and nothing else: a failure any later — a
        reset, a lost response — can follow work the owner already did, and
        repeating that is not ours to decide. A connect that times out is the
        same situation as a refused one and is retried for the same reason:
        nothing was sent, so nothing can have happened twice. So is a refusal
        the owner marks as draining: it turned the call away undispatched.

        The wait for the answer is the deadline the call declares to the owner
        plus `OWNER_CALL_TIMEOUT_SLACK_S`, so the owner's own timer fires first
        and its answer arrives instead of a blank local timeout.
        """
        deadline = time.monotonic() + OWNER_CONNECT_RETRY_WINDOW_S
        declared = payload.get("timeout")
        operation_deadline = (
            time.monotonic() + float(declared)
            if name == "call_executor" and isinstance(declared, int | float)
            else None
        )
        answer_timeout = httpx.Timeout(
            (
                float(declared)
                if isinstance(declared, int | float)
                else OWNER_CALL_DEFAULT_TIMEOUT_S
            )
            + OWNER_CALL_TIMEOUT_SLACK_S,
            connect=OWNER_CONNECT_TIMEOUT_S,
        )

        def wait(state: RetryCallState) -> float:
            backoff = 2 ** (state.attempt_number - 1) * 0.5
            remaining = deadline - time.monotonic()
            return min(backoff, OWNER_CONNECT_RETRY_MAX_DELAY_S, remaining)

        async def once() -> httpx.Response:
            nonlocal payload, answer_timeout
            if operation_deadline is not None:
                remaining_budget = operation_deadline - time.monotonic()
                if remaining_budget <= 0:
                    raise TimeoutError("Device call deadline expired before dispatch")
                payload = {**payload, "timeout": remaining_budget}
                answer_timeout = httpx.Timeout(
                    remaining_budget + OWNER_CALL_TIMEOUT_SLACK_S,
                    connect=min(OWNER_CONNECT_TIMEOUT_S, remaining_budget),
                )
            path = f"/internal/device-connection/call/{name}"
            # Encoded here, off the loop: `exec` carries a launcher script, and
            # a launch's payload is 472 KiB of script — 649 KiB of JSON once
            # encoded. httpx would do that encode inside the request it builds
            # on this loop; production's stall board has a 108 ms stall whose
            # whole stack is that encode.
            body = await asyncio.to_thread(_json_body, payload)
            # The header httpx would have set for `json=`: without it the
            # owner has no reason to read these bytes as JSON.
            body_headers = {"Content-Type": "application/json"}
            if on_stderr is not None:
                return await self._streamed(
                    path,
                    on_stderr=on_stderr,
                    content=body,
                    headers=body_headers,
                    timeout=answer_timeout,
                )
            return await self._request(
                "POST",
                path,
                content=body,
                headers=body_headers,
                timeout=answer_timeout,
            )

        return await AsyncRetrying(
            retry=retry_if_exception_type(
                (httpx.ConnectError, httpx.ConnectTimeout, OwnerDraining)
            ),
            stop=lambda _: time.monotonic() >= deadline,
            wait=wait,
            reraise=True,
        )(once)

    async def _call(
        self,
        name: str,
        payload: dict[str, Any],
        on_stderr: Callable[[str], None] | None = None,
    ) -> Any:
        response = await self._call_owner(name, payload, on_stderr)
        result = response.json().get("result")
        if name in {
            "open_screen",
            "reassert_screen",
            "adopt_screen",
            "close_screen",
            "disconnect_device",
        }:
            # The owner has already done it. Reading the new snapshot here is
            # for our own view of the world, and a hiccup in that read must not
            # turn a completed screen operation into a failure the caller sees
            # (it is not retried either — the call may have executed already).
            # The 1s refresh loop restores the view a moment later.
            with contextlib.suppress(httpx.HTTPError, OSError, ValueError):
                await self.refresh()
        return result

    def is_online(self, device_id: str) -> bool:
        return bool(self._devices.get(device_id, {}).get("online"))

    def reconnecting(self, device_id: str) -> bool:
        return bool(self._devices.get(device_id, {}).get("reconnecting"))

    def online_device_ids(self) -> list[str]:
        return [key for key, value in self._devices.items() if value["online"]]

    def device_name(self, device_id: str) -> str:
        return self._devices.get(device_id, {}).get("name") or device_id

    def target(self, device_id: str) -> str:
        # "" also while the owner runs a release older than its snapshot
        # carrying `target`: ordinary deploys leave the owner running, and ""
        # is what `DeviceHub.target` answers before a machine says hello.
        return self._devices.get(device_id, {}).get("target") or ""

    def last_seen_age(self, device_id: str) -> float | None:
        return self._devices.get(device_id, {}).get("last_seen_age")

    def screen(self, sid: str) -> HubScreen | None:
        return self._screens.get(sid)

    def all_online_screens(self) -> list[HubScreen]:
        return [
            screen
            for screen in self._screens.values()
            if self.is_online(screen.device_id)
        ]

    def screens_in_project(self, project_id: uuid.UUID) -> list[HubScreen]:
        return [s for s in self.all_online_screens() if s.project_id == project_id]

    def screens_for_topic(self, topic_id: uuid.UUID) -> list[HubScreen]:
        return [s for s in self._screens.values() if s.topic_id == topic_id]

    async def open_screen(
        self, device_id: str, command: list[str], **kwargs: Any
    ) -> HubScreen:
        result = await self._call(
            "open_screen",
            {"device_id": device_id, "command": command, **_jsonable(kwargs)},
        )
        return screen_from_json(result)

    async def reassert_screen(self, screen: HubScreen, **kwargs: Any) -> None:
        await self._call("reassert_screen", {"sid": screen.sid, **_jsonable(kwargs)})

    async def adopt_screen(self, device_id: str, sid: str, **kwargs: Any) -> HubScreen:
        result = await self._call(
            "adopt_screen",
            {"device_id": device_id, "sid": sid, **_jsonable(kwargs)},
        )
        return screen_from_json(result)

    async def update_screen(self, sid: str, **kwargs: Any) -> HubScreen:
        result = await self._call("update_screen", {"sid": sid, **_jsonable(kwargs)})
        return screen_from_json(result)

    async def close_screen(self, device_id: str, sid: str) -> bool:
        return bool(
            await self._call("close_screen", {"device_id": device_id, "sid": sid})
        )

    async def list_screens(self, device_id: str) -> list[dict[str, Any]]:
        return await self._call("list_screens", {"device_id": device_id})

    async def disconnect_device(self, device_id: str) -> None:
        try:
            await self._call("disconnect_device", {"device_id": device_id})
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
            # An owner still on a release from before it could hang up on a
            # machine (a routine release keeps the running owner) does not
            # know the call. Whatever revoked the machine has happened all the
            # same, and the machine is turned away the next time it dials.
            logger.warning(
                "device connection owner cannot disconnect device %s yet; "
                "it stays connected until its link drops",
                device_id,
            )

    async def push_local_fs_grants(
        self,
        device_id: str,
        grants: list[dict[str, Any]],
        *,
        timeout: float = 20,
    ) -> dict[str, Any]:
        return await self._call(
            "push_local_fs_grants",
            {"device_id": device_id, "grants": grants, "timeout": timeout},
        )

    async def exec(
        self,
        device_id: str,
        argv: list[str],
        *,
        timeout: float = 60,
        on_stderr: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # Spelled out rather than left to the owner's own default: this side now
        # bounds its wait by what the payload declares, so a deadline it cannot
        # see is one it would wait the wrong amount of time for.
        result = await self._call(
            "exec",
            {
                "device_id": device_id,
                "argv": argv,
                "timeout": timeout,
                **_jsonable(kwargs),
            },
            on_stderr,
        )
        if _platform_python_unknown(argv, result):
            raise still_updating()
        return result

    async def call_executor(
        self,
        device_id: str,
        state: str,
        method: str,
        params: dict,
        *,
        timeout: float = 660,
        trace_id: str | None = None,
    ) -> dict:
        trace_id = trace_id or "execution-" + uuid.uuid4().hex
        try:
            return await self._call(
                "call_executor",
                {
                    "device_id": device_id,
                    "state": state,
                    "method": method,
                    "params": params,
                    "timeout": timeout,
                    "trace_id": trace_id,
                },
            )
        except DeviceCallError as error:
            _name_gone_runner_asker(device_id, state, method, error)
            raise

    async def run(
        self,
        device_id: str,
        command: list[str],
        *,
        stdin: str,
        timeout: float = 660,
        trace_id: str | None = None,
    ) -> str:
        return await self._call(
            "run",
            {
                "device_id": device_id,
                "command": command,
                "stdin": stdin,
                "timeout": timeout,
                "trace_id": trace_id or "execution-" + uuid.uuid4().hex,
            },
        )


def _json_body(payload: dict[str, Any]) -> bytes:
    """`payload` as the JSON body httpx would have built from it.

    The same encoder httpx uses (`separators=(",", ":")`, no ASCII escaping),
    so the bytes on the wire do not change — only the thread they are made on.
    """
    return json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _jsonable(value: dict[str, Any]) -> dict[str, Any]:
    return {
        key: (str(item) if isinstance(item, uuid.UUID) else item)
        for key, item in value.items()
    }


def _log_callback_failure(task: asyncio.Task[object]) -> None:
    try:
        task.result()
    except asyncio.CancelledError:
        return
    except Exception:  # recovery retries on the next reconnect
        logger.exception("device connection recovery callback failed")
