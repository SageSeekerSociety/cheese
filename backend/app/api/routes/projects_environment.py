"""A project's shared execution environment and per-person terminals.

Members editing a project's official files share one lightweight container
(`ProjectEnvironment`), while each person opens their own isolated PTY shells
(`runtime_terminal.py`, keyed by `owner`) so teammates share official files
without colliding cursors or screens:

- ``POST /projects/{project_id}/environment/prepare`` brings up the project's
  shared container and official checkout, answering at once.
- ``GET /projects/{project_id}/environment/status`` reports bring-up progress.
- ``POST /projects/{project_id}/environment/reset`` tears down the current
  shared container to a clean slate (keeping all saved project files on git)
  and optionally starts preparing a fresh one.
- ``GET /projects/{project_id}/terminals`` lists the caller's own shells in
  the shared environment, or says why they may not open one.
- ``DELETE /projects/{project_id}/terminals/{terminal_id}`` ends one of the
  caller's shells.

Interactive terminal I/O goes over the device-connection WebSocket at
``WS /connector/projects/{project_id}/terminals/{terminal_id}``
(`routes/connector/terminal.py`).
"""

import logging
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.request_deps import DbSession
from app.api.response import ok, typed_response
from app.api.write_access import Can, InProject
from app.core.errors import ForbiddenError
from app.core.sentences import say
from app.domain.agent.device_hub import DeviceCallError, DeviceOffline, device_hub
from app.domain.machine import preview_wake, project_machine, terminals
from app.domain.project_permissions import Permission
from app.domain.user.services import user_by_handle

router = APIRouter(prefix="/projects", tags=["projects"])
logger = logging.getLogger(__name__)

#: Whoever may edit the project's files may use and reset its shared terminal environment.
Edits = Annotated[InProject, Can(Permission.edit_content)]

LIST_TIMEOUT_S = 20


class ProjectEnvironmentPrepareOut(BaseModel):
    started: bool
    reason: Literal["preparing"] | None = None


class ProjectEnvironmentStatusOut(BaseModel):
    machine: Literal["ready", "preparing"] | None
    failed: Literal["unavailable"] | None


class ProjectEnvironmentResetIn(BaseModel):
    restart: bool = True


class ProjectEnvironmentResetOut(BaseModel):
    reset: bool
    preparing: bool


class ProjectTerminalOut(BaseModel):
    id: str
    ended: bool
    number: int
    program: str | None = None


class ProjectTerminalsOut(BaseModel):
    terminals: list[ProjectTerminalOut]
    refused: Literal["not_owner", "unsupported", "outdated"] | None


class ProjectTerminalClosedOut(BaseModel):
    closed: bool


async def _person(db: DbSession, at: InProject) -> tuple[uuid.UUID, int, str]:
    if at.actor.via == "cheese":
        raise ForbiddenError(say("projectPermissionDenied"))
    user_id = at.actor.user_id
    if user_id is None:
        user = await user_by_handle(db, at.actor.handle)
        if user is None:
            raise ForbiddenError(say("projectPermissionDenied"))
        user_id = user.id
    return at.project.id, user_id, at.actor.handle


@router.post(
    "/{project_id}/environment/prepare",
    **typed_response(ProjectEnvironmentPrepareOut),
)
async def prepare_project_environment(
    project_id: uuid.UUID, at: Edits, db: DbSession
) -> dict:
    """Bring up the project's shared environment for the caller; answers at once."""
    started = await project_machine.prepare(db, at.project.id, at.actor)
    return ok({"started": started, "reason": None if started else "preparing"})


@router.get(
    "/{project_id}/environment/status",
    **typed_response(ProjectEnvironmentStatusOut),
)
async def project_environment_status(
    project_id: uuid.UUID, at: Edits, db: DbSession
) -> dict:
    """Where bringing the project's shared environment up has got to."""
    now = await project_machine.status(db, at.project.id)
    return ok({"machine": now.machine, "failed": now.failed})


@router.post(
    "/{project_id}/environment/reset",
    **typed_response(ProjectEnvironmentResetOut),
)
async def reset_project_environment(
    project_id: uuid.UUID,
    at: Edits,
    db: DbSession,
    body: ProjectEnvironmentResetIn | None = None,
) -> dict:
    """Reset the project's shared container to a clean state, wiping installed
    junk and build outputs while keeping all saved project files intact."""
    restart = True if body is None else body.restart
    _had, preparing = await project_machine.reset(
        db, at.project.id, at.actor, restart=restart
    )
    return ok({"reset": True, "preparing": preparing})


@router.get("/{project_id}/terminals", **typed_response(ProjectTerminalsOut))
async def project_terminals(project_id: uuid.UUID, at: Edits, db: DbSession) -> dict:
    """The caller's own shells in the project's shared environment, oldest first."""
    pid, user_id, handle = await _person(db, at)
    refused = await terminals.project_refusal(db, pid, user_id, hub=device_hub)
    if refused is not None:
        return ok({"terminals": [], "refused": refused})
    shells = await terminals.project_shells_of(db, pid, user_id=user_id, handle=handle)
    await db.commit()
    if shells is None:
        return ok({"terminals": [], "refused": None})
    await preview_wake.wake_for_project_files(db.bind, pid, user_id=user_id)
    try:
        found = await device_hub.call_executor(
            shells.device_id,
            shells.state,
            "terminal_list",
            {"owner": shells.params["owner"]},
            timeout=LIST_TIMEOUT_S,
        )
    except DeviceCallError as exc:
        if terminals.UNKNOWN_METHOD in str(exc):
            return ok({"terminals": [], "refused": terminals.Refusal.outdated})
        logger.warning("listing terminals of project %s failed: %s", pid, exc)
        return ok({"terminals": [], "refused": None})
    except (DeviceOffline, TimeoutError):
        return ok({"terminals": [], "refused": None})
    return ok({"terminals": found.get("terminals", []), "refused": None})


@router.delete(
    "/{project_id}/terminals/{terminal_id}",
    **typed_response(ProjectTerminalClosedOut),
)
async def close_project_terminal(
    project_id: uuid.UUID, terminal_id: str, at: Edits, db: DbSession
) -> dict:
    """End one of the caller's shells in the project's shared environment."""
    pid, user_id, handle = await _person(db, at)
    shells = await terminals.project_shells_of(db, pid, user_id=user_id, handle=handle)
    await db.commit()
    if shells is None:
        return ok({"closed": False})
    try:
        closed = await device_hub.call_executor(
            shells.device_id,
            shells.state,
            "terminal_close",
            {"owner": shells.params["owner"], "id": terminal_id},
            timeout=LIST_TIMEOUT_S,
        )
    except (DeviceCallError, DeviceOffline, TimeoutError) as exc:
        logger.warning("closing a terminal of project %s failed: %s", pid, exc)
        return ok({"closed": False})
    return ok({"closed": bool(closed.get("closed"))})
