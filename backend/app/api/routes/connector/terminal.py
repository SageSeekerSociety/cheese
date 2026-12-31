"""A person's terminal in a task: one browser tab on one of their shells.

``WS /connector/tasks/{task}/terminals/{id}?token=&cols=&rows=`` attaches the
caller to their shell ``id`` in the task's environment, opening it first when
they have none by that id (`machine.terminals`, `runtime_terminal`). Served
by the device connection's owner, like the 现场 viewer: that process holds
the machine's link and outlives the business backend's releases, so a
release does not cut a person's terminal.

Down, BINARY frames are what the shell wrote and TEXT frames say what
happened, as JSON: ``attached`` (what follows starts with what it last
wrote; ``ended`` when it has exited already; the shell's ``number`` and the
``program`` in its foreground), ``program`` (another program holds the
foreground now, or none: ``name``), ``exit`` (the shell ended),
``refused`` (no shell: ``not_owner``, ``unsupported``, ``outdated``,
``limit``, ``unavailable``). Up, BINARY frames are keystrokes and TEXT frames
are ``resize`` (``cols``, ``rows``) and ``ack`` (``bytes`` of one BINARY
frame written to the screen: output is passed on as the browser takes it, so
a flood waits on the machine).

The door is the one the task's files have — someone who may edit the task,
signed in — plus the computer's: on someone's own computer only its owner.
It is asked at the handshake and again every ``VIEW_RECHECK_EVERY_S``. A
person typing, or watching a program run in the shell's foreground, is
using the task's sandbox, which then is not taken away for sitting idle.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import time
import uuid
from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import ActorResolver
from app.api.request_deps import DbSession
from app.api.routes.connector.screen import (
    VIEW_RECHECK_EVERY_S,
    _as_int,
    _sign_in_lasts,
)
from app.api.write_access import Can, InChannel, InProject
from app.common.auth import AccessClaims, verify_access_token
from app.core.config import settings
from app.core.errors import BaseError
from app.domain.agent.device_hub import DeviceOffline, device_hub
from app.domain.agent.device_hub.streams import HubStream, StreamsUnsupported
from app.domain.identity.actor import Actor
from app.domain.machine import preview_wake, project_machine, task_machine, terminals
from app.domain.project_permissions import Permission
from app.domain.room_task.place import TaskStatus
from app.domain.user.services import user_by_handle

router = APIRouter(prefix="/connector", tags=["connector"])
logger = logging.getLogger(__name__)

_EDITS = Can(Permission.edit_content, at="topic_id").dependency
_PROJECT_EDITS = Can(Permission.edit_content, at="project_id").dependency
#: The frames the executor writes on a shell's stream (`runtime_terminal`):
#: a type byte and a four-byte length.
_HEAD = 5
_OUTPUT, _STATUS, _EXIT = ord("o"), ord("s"), ord("x")
#: How often a keystroke moves the sandbox's idle clock, at most.
WAKE_EVERY_S = 60.0


class _Person:
    """Who is at the terminal, as the door last found them."""

    def __init__(self, task_id: uuid.UUID, user_id: int, actor: Actor, workspace: bool):
        self.task_id, self.user_id, self.actor = task_id, user_id, actor
        self.handle, self.in_workspace = actor.handle, workspace


async def _door(
    db: AsyncSession, task_id: uuid.UUID, token: str, claims: AccessClaims | None
) -> _Person | None:
    """The person, when they may open a terminal in the task now: signed
    in, a person rather than an AI teammate, allowed to edit the task, and
    the task still open. None otherwise."""
    if claims is None or not await _sign_in_lasts(db, claims):
        return None
    resolver = ActorResolver(session=db, bearer=token, cheese_token="")
    try:
        at: InChannel = await _EDITS(topic_id=task_id, db=db, resolver=resolver)
    except Exception:  # refused, or nothing there: the same closed door
        return None
    task = at.place.task
    if (
        task is None
        or task.status != TaskStatus.open
        or not at.actor.authenticated
        or at.actor.via == "cheese"
    ):
        return None
    user_id = at.actor.user_id
    if user_id is None:
        user = await user_by_handle(db, at.actor.handle)
        if user is None:
            return None
        user_id = user.id
    return _Person(task.id, user_id, at.actor, not task.branch_name)


class _Relay:
    """One browser tab on one shell's stream."""

    def __init__(self, websocket: WebSocket, stream: HubStream) -> None:
        self.websocket, self.stream = websocket, stream
        self.buffer = bytearray()
        #: Frame sizes of the output sent to the browser and not yet acked.
        self.unacked: collections.deque[int] = collections.deque()
        self.busy = False
        self.refused: str | None = None

    async def from_machine(self) -> None:
        """Pass on what the shell wrote until the stream ends."""
        while (chunk := await self.stream.output.get()) is not None:
            self.buffer.extend(chunk)
            if self.buffer[:1] == b"{":
                # An executor older than shells answered the request as a call.
                answer = bytes(self.buffer).split(b"\n", 1)[0]
                self.refused = (
                    terminals.Refusal.outdated
                    if terminals.UNKNOWN_METHOD.encode() in answer
                    else "unavailable"
                )
                return
            while len(self.buffer) >= _HEAD:
                kind = self.buffer[0]
                length = int.from_bytes(self.buffer[1:_HEAD], "big")
                if len(self.buffer) < _HEAD + length:
                    break
                payload = bytes(self.buffer[_HEAD : _HEAD + length])
                del self.buffer[: _HEAD + length]
                await self._frame(kind, payload)

    async def _frame(self, kind: int, payload: bytes) -> None:
        if kind == _OUTPUT:
            self.unacked.append(_HEAD + len(payload))
            await self.websocket.send_bytes(payload)
            return
        await self.stream.ack(_HEAD + len(payload))
        if kind == _EXIT:
            code = _as_int(payload.decode(errors="replace"), 0)
            await self.websocket.send_text(json.dumps({"type": "exit", "code": code}))
            return
        if kind != _STATUS:
            return
        try:
            status = json.loads(payload)
        except ValueError:
            return
        if not isinstance(status, dict):
            return
        if "busy" in status:
            self.busy = bool(status["busy"])
        if "attached" in status:
            await self.websocket.send_text(
                json.dumps(
                    {
                        "type": "attached",
                        "ended": bool(status.get("ended")),
                        "number": status.get("number"),
                        "program": status.get("program"),
                    }
                )
            )
        elif "program" in status:
            await self.websocket.send_text(
                json.dumps({"type": "program", "name": status["program"]})
            )
        elif "refused" in status:
            reason = status["refused"]
            self.refused = (
                reason
                if reason in (terminals.Refusal.limit, terminals.Refusal.unsupported)
                else "unavailable"
            )

    async def acked(self) -> None:
        """The browser wrote one output frame to its screen."""
        if self.unacked:
            await self.stream.ack(self.unacked.popleft())


def _frame(kind: bytes, payload: bytes) -> bytes:
    return kind + len(payload).to_bytes(4, "big") + payload


async def _refuse(websocket: WebSocket, reason: str) -> None:
    with contextlib.suppress(Exception):
        await websocket.send_text(json.dumps({"type": "refused", "reason": reason}))
        await websocket.close(code=1000)


class _ProjectPerson:
    """Who is at a project-level terminal, as the door last found them."""

    def __init__(self, project_id: uuid.UUID, user_id: int, actor: Actor):
        self.project_id, self.user_id, self.actor = project_id, user_id, actor
        self.handle = actor.handle


async def _project_door(
    db: AsyncSession, project_id: uuid.UUID, token: str, claims: AccessClaims | None
) -> _ProjectPerson | None:
    """The person, when they may open a terminal in the project's shared
    environment now: signed in, a person rather than an AI teammate, allowed to
    edit project content, and the project not archived."""
    if claims is None or not await _sign_in_lasts(db, claims):
        return None
    resolver = ActorResolver(session=db, bearer=token, cheese_token="")
    try:
        at: InProject = await _PROJECT_EDITS(
            project_id=project_id, db=db, resolver=resolver
        )
    except Exception:
        return None
    if not at.actor.authenticated or at.actor.via == "cheese":
        return None
    user_id = at.actor.user_id
    if user_id is None:
        user = await user_by_handle(db, at.actor.handle)
        if user is None:
            return None
        user_id = user.id
    return _ProjectPerson(at.project.id, user_id, at.actor)


async def _serve_terminal(
    websocket: WebSocket,
    *,
    db: AsyncSession,
    shells: terminals.Shells,
    terminal_id: str,
    cols: int,
    rows: int,
    wake,
    recheck,
) -> None:
    await wake()
    header = json.dumps(
        {
            "method": "terminal",
            "params": {
                **shells.params,
                "id": terminal_id,
                "cols": _as_int(cols, 80),
                "rows": _as_int(rows, 24),
            },
        }
    )
    try:
        stream = await device_hub.open_executor_stream(
            shells.device_id, shells.state, header
        )
    except StreamsUnsupported:
        await _refuse(websocket, terminals.Refusal.outdated)
        return
    except DeviceOffline:
        await _refuse(websocket, "unavailable")
        return
    relay = _Relay(websocket, stream)
    machine = asyncio.create_task(relay.from_machine())
    incoming: asyncio.Task[Any] | None = None
    review = asyncio.create_task(asyncio.sleep(VIEW_RECHECK_EVERY_S))
    typed_at = woke_at = time.monotonic()
    cap = float(settings.cloud_sandbox_background_cap_s)
    try:
        while True:
            if incoming is None:
                incoming = asyncio.create_task(websocket.receive())
            done, _ = await asyncio.wait(
                {incoming, review, machine}, return_when=asyncio.FIRST_COMPLETED
            )
            if machine in done:
                if relay.refused is not None:
                    await _refuse(websocket, relay.refused)
                else:
                    with contextlib.suppress(Exception):
                        await websocket.close(code=1000)
                break
            if review in done:
                review = asyncio.create_task(asyncio.sleep(VIEW_RECHECK_EVERY_S))
                ok_still = await recheck()
                await db.commit()
                if not ok_still:
                    with contextlib.suppress(Exception):
                        await websocket.close(
                            code=4401, reason="this sign-in has ended"
                        )
                    break
                now = time.monotonic()
                if relay.busy and now - typed_at < cap:
                    woke_at = now
                    await wake()
                continue
            message = incoming.result()
            incoming = None
            if message["type"] == "websocket.disconnect":
                break
            data = message.get("bytes")
            if data is not None:
                if data:
                    await stream.send(_frame(b"i", data))
                    typed_at = time.monotonic()
                    if typed_at - woke_at >= WAKE_EVERY_S:
                        woke_at = typed_at
                        await wake()
                continue
            try:
                control = json.loads(message.get("text") or "")
            except ValueError:
                continue
            if not isinstance(control, dict):
                continue
            if control.get("type") == "ack":
                await relay.acked()
            elif control.get("type") == "resize":
                size = {
                    "cols": _as_int(control.get("cols"), 80),
                    "rows": _as_int(control.get("rows"), 24),
                }
                await stream.send(_frame(b"r", json.dumps(size).encode()))
    except (WebSocketDisconnect, DeviceOffline):
        pass
    finally:
        review.cancel()
        machine.cancel()
        if incoming is not None:
            incoming.cancel()
        await stream.close()


@router.websocket("/tasks/{task_id}/terminals/{terminal_id}")
async def terminal_socket(
    websocket: WebSocket,
    task_id: uuid.UUID,
    terminal_id: str,
    db: DbSession,
    token: str | None = Query(default=None),
    cols: int = Query(default=80),
    rows: int = Query(default=24),
) -> None:
    """Relay one browser tab to one of the caller's shells in the task.

    Whoever passes the door can run anything in the task's environment as
    its agent can: one environment is one trust scope, and the person's
    shell gets nothing the agent there does not have — no credential of the
    person's own, so nothing only a person may do (`machine.terminals`).

    Not allowed and nothing there close identically (1008), so a task id
    cannot be probed."""
    claims = verify_access_token(token or "")
    person = await _door(db, task_id, token or "", claims)
    refused = shells = None
    if person is not None:
        refused = await terminals.refusal(
            db, person.task_id, person.user_id, hub=device_hub
        )
        if refused is None:
            # Opening a shell is what attaches the person where the task's
            # work is: a machine an AI teammate already brought up holds the
            # task's copy without the person ever having asked for it.
            try:
                await task_machine.attach(db, person.task_id, person.actor)
            except BaseError:  # the project starts no sandbox for them
                await db.rollback()
        shells = await terminals.shells_of(
            db,
            person.task_id,
            user_id=person.user_id,
            handle=person.handle,
            in_workspace=person.in_workspace,
        )
    # The door's work ends before the long relay: a session left in a
    # transaction for the life of the socket would hold its locks as long.
    await db.commit()
    if person is None:
        await websocket.close(code=1008, reason="cannot open this terminal")
        return
    await websocket.accept()
    if refused is not None:
        await _refuse(websocket, refused)
        return
    if shells is None:
        # No machine holds the task's copy for this person (yet): the page
        # brings one up (`machine/prepare`) and comes back.
        await _refuse(websocket, "unavailable")
        return
    bind = db.bind
    await _serve_terminal(
        websocket,
        db=db,
        shells=shells,
        terminal_id=terminal_id,
        cols=cols,
        rows=rows,
        wake=lambda: preview_wake.wake_for_files(
            bind, person.task_id, user_id=person.user_id
        ),
        recheck=lambda: _still_open(_door(db, task_id, token or "", claims)),
    )


async def _still_open(check) -> bool:
    return await check is not None


@router.websocket("/projects/{project_id}/terminals/{terminal_id}")
async def project_terminal_socket(
    websocket: WebSocket,
    project_id: uuid.UUID,
    terminal_id: str,
    db: DbSession,
    token: str | None = Query(default=None),
    cols: int = Query(default=80),
    rows: int = Query(default=24),
) -> None:
    """Relay one browser tab to one of the caller's own isolated PTY shells in
    the project's shared environment (`ProjectEnvironment`)."""
    claims = verify_access_token(token or "")
    person = await _project_door(db, project_id, token or "", claims)
    refused = shells = None
    if person is not None:
        refused = await terminals.project_refusal(
            db, person.project_id, person.user_id, hub=device_hub
        )
        if refused is None:
            try:
                await project_machine.attach(db, person.project_id, person.actor)
            except BaseError:
                await db.rollback()
        shells = await terminals.project_shells_of(
            db,
            person.project_id,
            user_id=person.user_id,
            handle=person.handle,
        )
    await db.commit()
    if person is None:
        await websocket.close(code=1008, reason="cannot open this terminal")
        return
    await websocket.accept()
    if refused is not None:
        await _refuse(websocket, refused)
        return
    if shells is None:
        await _refuse(websocket, "unavailable")
        return
    bind = db.bind
    await _serve_terminal(
        websocket,
        db=db,
        shells=shells,
        terminal_id=terminal_id,
        cols=cols,
        rows=rows,
        wake=lambda: preview_wake.wake_for_project_files(
            bind, person.project_id, user_id=person.user_id
        ),
        recheck=lambda: _still_open(_project_door(db, project_id, token or "", claims)),
    )
