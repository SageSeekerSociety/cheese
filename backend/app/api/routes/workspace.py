"""Workspace routes — files, git log, git diff (Phase 4 执行面板)."""

import asyncio
import mimetypes
import uuid
from functools import partial
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from app.api.auth import (
    ActorResolverDep,
    PresentedCredential,
    require_seated_in_its_room,
)
from app.api.deps import get_chat_service
from app.api.doc_access import require_role
from app.api.place import rooms_seen
from app.api.request_deps import DbSession
from app.api.response import ok, page, typed_response
from app.api.write_access import ROUTE_DECIDES, Can, InProject
from app.auth.project_access import may_read_project
from app.auth.project_roles import may
from app.core.errors import (
    AuthenticationRequiredError,
    GatewayUnavailableError,
    NotFoundError,
    ValidationError,
)
from app.core.sandbox_auth import verify_scoped_token
from app.core.sentences import say
from app.domain.agent import execution
from app.domain.agent.chat import ChatService
from app.domain.agent.file_edits import announce_edit
from app.domain.agent_session.services import AgentSessionService
from app.domain.machine.preview_wake import wake_for_files, wake_for_project_files
from app.domain.machine.task_machine import SEARCH_WAIT_S, prepare_for_person
from app.domain.project.services import ProjectService
from app.domain.project_permissions import Permission
from app.domain.repository.forge_files import SEARCH_QUERY_MAX, ProjectFiles
from app.domain.repository.ports import PrepareWorkingCopy, WakeWorkingCopy
from app.domain.review import forge_clients
from app.domain.review.landed import tasks_that_landed
from app.domain.room_task.place import Task, TaskStatus, TopicStatus, place_or_404
from app.domain.room_task.services import TaskService
from app.domain.topic.services import TopicService

router = APIRouter(prefix="/projects", tags=["workspace"])


async def _may_read(resolver, db, project_id: uuid.UUID) -> bool:
    """Whether the person this request acts as may read the project's
    conversations (`app.auth.project_access`). A sign-in that was presented and
    did not verify is a 401, not 「no such project」: the browser refreshes on a
    401 and has nothing to do with a 404."""
    person = await resolver.person()
    if person is None and resolver.presented_sign_in():
        raise AuthenticationRequiredError(say("sessionExpired"))
    return await may_read_project(
        db, project_id=project_id, handle=person.handle if person else None
    )


async def require_place_access(
    project_id: uuid.UUID,
    request: Request,
    db: DbSession,
    resolver: ActorResolverDep,
    credential: PresentedCredential,
    topic: uuid.UUID | None = None,
    task: uuid.UUID | None = None,
) -> Task | None:
    """Reject a caller with no claim on this project; answer the task it names.

    These routes return the source itself and checked only that the project
    EXISTS — not a check on the caller, so an unauthenticated request carrying a
    project id was served the file list and file contents.

    Both legitimate callers keep working: a human in the browser (member or
    owner, resolved by HANDLE — see app.auth.caller.handle_named_by for why
    user id is not enough) and the agent on a machine (its project-scoped token). Anything else
    gets NotFound, so the answer does not confirm the project exists.

    A route dependency rather than a line in each handler: the per-handler shape
    is exactly how six routes came to share one hole.
    """
    scoped = bool(credential) and verify_scoped_token(
        credential, project_id=str(project_id)
    )
    if not scoped and not await _may_read(resolver, db, project_id):
        raise NotFoundError(say("projectNotFound"))

    # Files and Git diffs contain the private room's source, not just its title.
    # The path-bound room wins over a query parameter on work-summary requests.
    room_id = request.path_params.get("topic_id") or topic
    # A task's conversation in the path is that task, in its room.
    if task is None and room_id is not None:
        try:
            named = await TaskService(db).get(uuid.UUID(str(room_id)))
        except ValueError:
            named = None
        if named is not None:
            task, room_id = named.id, None
    work = await TaskService(db).get(task) if task is not None else None
    if task is not None:
        if work is None or work.project_id != project_id:
            raise NotFoundError(say("taskNotFound"))
        if room_id is not None and str(work.room_id) != str(room_id):
            raise NotFoundError(say("taskNotFoundInRoom"))
        room_id = work.room_id
    if scoped and room_id is None:
        # The whole project's source, to an agent that still sits in the room
        # its credential was minted in.
        await require_seated_in_its_room(db, credential, project_id=project_id)
    if room_id is not None:
        try:
            room_uuid = uuid.UUID(str(room_id))
        except ValueError as exc:
            raise NotFoundError(say("topicNotFound")) from exc
        room = await TopicService(db).get_or_404(room_uuid)
        if room.project_id != project_id:
            raise NotFoundError(say("topicNotFound"))
        actor = await resolver.resolve(project_id=project_id, topic_id=room.id)
        await resolver.authorize_topic(actor, project_id=project_id, topic_id=room.id)
        if request.method != "GET" and room.status == TopicStatus.archived:
            raise ValidationError(say("roomArchivedFilesReadOnly"))
    if work is not None and request.method != "GET" and work.status != TaskStatus.open:
        raise ValidationError(say("taskEndedFilesReadOnly"))
    return work


async def _wake(
    db: DbSession,
    resolver: ActorResolverDep,
    task: uuid.UUID | None = None,
) -> WakeWorkingCopy:
    """What wakes a task's or project's sandbox before this request reaches it:
    `wake_for_files` for a task, `wake_for_project_files` for the project's
    shared official environment."""
    person = await resolver.person()
    fn = wake_for_files if task is not None else wake_for_project_files
    return partial(fn, db.bind, user_id=person.user_id if person is not None else None)


Wake = Annotated[WakeWorkingCopy, Depends(_wake)]


@router.get("/{project_id}/files", dependencies=[Depends(require_place_access)])
async def list_files(
    project_id: uuid.UUID,
    db: DbSession,
    wake: Wake,
    topic: uuid.UUID | None = None,
    task: uuid.UUID | None = None,
    source: Literal["live", "committed"] = "live",
) -> dict:
    await ProjectService(db).get_or_404(project_id)
    # A selected task owns its worktree; otherwise show the project base.
    files, actual_source, dirs = await ProjectFiles(
        db,
        project_id,
        task,
        release_session=True,
        executor=execution.call,
        wake=wake,
    ).files(source)
    return ok({**page(files, len(files)), "source": actual_source, "dirs": dirs})


@router.get("/{project_id}/file", dependencies=[Depends(require_place_access)])
async def read_file(
    project_id: uuid.UUID,
    path: str,
    db: DbSession,
    wake: Wake,
    topic: uuid.UUID | None = None,
    task: uuid.UUID | None = None,
    source: Literal["live", "committed"] = "live",
) -> dict:
    """Read a worktree file for the 文件 panel.

    The payload carries more than the text: `binary` / `too_large` tell the panel
    to render a read-only view (a text editor would corrupt the file on save, and
    a 52MB file would never have made it through the browser anyway), and
    `version` is what a later write echoes back so a lost race is caught.
    """
    await ProjectService(db).get_or_404(project_id)
    return ok(
        await ProjectFiles(
            db,
            project_id,
            task,
            release_session=True,
            executor=execution.call,
            wake=wake,
        ).text(path, source)
    )


class FileSearchLineOut(BaseModel):
    line: int
    #: The line, or a window of a long one around its first match.
    text: str
    #: Where in ``text`` each match is, as ``[start, end)`` in UTF-16 code
    #: units (how the browser indexes a string).
    columns: list[tuple[int, int]]
    #: The window leaves out the start or the end of the line.
    cut_before: bool
    cut_after: bool


class FileSearchFileOut(BaseModel):
    path: str
    matches: list[FileSearchLineOut]


class FileSearchOut(BaseModel):
    files: list[FileSearchFileOut]
    #: Some matches were left out: too many of them, or the search ran too long.
    truncated: bool


async def _search_prepare(
    db, resolver, project_id: uuid.UUID, work: Task | None
) -> PrepareWorkingCopy | None:
    """What brings a task's copy onto a machine for a search, as a save brings
    it (`write_file`): for a person who may edit the task's files, in a task
    still open, signed in as themselves. Nobody else starts an environment by
    searching — a reader who may only look, an AI teammate (its own turn has
    its machine) — and their search of a copy no machine holds is refused as
    one that needs it."""
    if work is None or work.status != TaskStatus.open:
        return None
    actor = await resolver.resolve(project_id=project_id, topic_id=work.id)
    if actor.via != "token":
        return None
    if not await may(db, project_id, actor.handle, Permission.edit_content):
        return None
    # A search is a read: started and answered at once (`SEARCH_WAIT_S`).
    return partial(prepare_for_person, db.bind, actor, wait_s=SEARCH_WAIT_S)


@router.get(
    "/{project_id}/files/search",
    **typed_response(FileSearchOut),
)
async def search_files(
    project_id: uuid.UUID,
    db: DbSession,
    wake: Wake,
    resolver: ActorResolverDep,
    work: Annotated[Task | None, Depends(require_place_access)],
    q: Annotated[str, Query(min_length=1, max_length=SEARCH_QUERY_MAX)],
    topic: uuid.UUID | None = None,
    task: uuid.UUID | None = None,
    source: Literal["live", "committed"] = "live",
) -> dict:
    """Search the text of a task's files for the 编辑器 form's 搜索: the lines
    holding ``q`` as typed, case ignored, grouped by file. When no machine
    holds the task's copy, a person who may edit it brings one up, as a save
    does, and is answered that it is being prepared
    (`task_machine.MachinePreparing`) until it is."""
    await ProjectService(db).get_or_404(project_id)
    return ok(
        await ProjectFiles(
            db,
            project_id,
            task,
            release_session=True,
            executor=execution.call,
            wake=wake,
            prepare=await _search_prepare(db, resolver, project_id, work),
        ).search(q, source)
    )


@router.get("/{project_id}/file/raw", dependencies=[Depends(require_place_access)])
async def read_file_raw(
    project_id: uuid.UUID,
    path: str,
    db: DbSession,
    wake: Wake,
    topic: uuid.UUID | None = None,
    task: uuid.UUID | None = None,
    download: bool = False,
    source: Literal["live", "committed"] = "live",
) -> Response:
    """Raw bytes of a worktree file — the 文件 panel renders images as images
    (the text endpoint would mangle binary content)."""
    await ProjectService(db).get_or_404(project_id)
    data, actual_source = await ProjectFiles(
        db,
        project_id,
        task,
        release_session=True,
        executor=execution.call,
        wake=wake,
    ).raw(path, source)
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    # Arbitrary uploads must never execute in the app's origin.
    download = download or not mime.startswith("image/")
    headers = {
        "X-Cheese-File-Source": actual_source,
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if download:
        headers["Content-Disposition"] = (
            f"attachment; filename*=UTF-8''{quote(path.rsplit('/', 1)[-1], safe='')}"
        )
    return Response(
        content=data,
        media_type="application/octet-stream" if download else mime,
        headers=headers,
    )


@router.put(
    "/{project_id}/file", dependencies=[ROUTE_DECIDES, Depends(require_place_access)]
)
async def write_file(
    project_id: uuid.UUID,
    body: dict,
    db: DbSession,
    wake: Wake,
    resolver: ActorResolverDep,
    chat: Annotated[ChatService, Depends(get_chat_service)],
    topic: uuid.UUID | None = None,
    task: uuid.UUID | None = None,
) -> dict:
    """Save an edited file: directly to the project's official version when
    ``task`` is omitted, or to the task's isolated worktree when ``task`` is
    given (人改文件即指令).

    `version` is the one the caller read and `base` the text it read. If the
    file moved on in between, the two sets of edits are merged against `base`:
    a clean merge is saved, overlapping edits answer 409 with the regions to
    pick from. For a task, a person's save is also announced to the task's AI
    teammate.
    """
    project = await ProjectService(db).get_or_404(project_id)
    await require_role(
        db,
        await resolver.resolve(project_id=project_id),
        project_id,
        Permission.edit_content,
    )
    path = (body.get("path") or "").strip()
    content = body.get("content")
    if not isinstance(content, str):
        content = ""
    version = body.get("version") or None
    base = body.get("base")
    if not path:
        raise ValidationError(say("pathEmpty"))
    if task is None:
        if project.archived_at is not None:
            raise ValidationError(say("projectArchived"))
        actor = await resolver.resolve(project_id=project_id)
        saved = await ProjectFiles(
            db,
            project_id,
            None,
            release_session=True,
            executor=execution.call,
            wake=wake,
        ).save_project(
            path,
            content,
            version,
            base if isinstance(base, str) else None,
            author_handle=actor.handle,
        )
        return ok(saved)
    actor = await resolver.resolve(project_id=project_id, topic_id=task)
    saved = await ProjectFiles(
        db,
        project_id,
        task,
        release_session=True,
        executor=execution.call,
        wake=wake,
        # A save brings the task's machine back when none holds its copy.
        prepare=partial(prepare_for_person, db.bind, actor),
    ).save(path, content, version, base if isinstance(base, str) else None)
    row = await TaskService(db).get(task)
    if row is not None and actor.authenticated and actor.via != "cheese":
        said = await announce_edit(
            db,
            task=row,
            who=actor.handle,
            path=path,
            previous=saved["previous"],
            content=saved.get("content", content),
            working=chat.work_in_flight(row.id),
        )
        await db.commit()
        if said is not None:
            line, told, unheard = said
            if unheard:
                await chat.notify_running_session(row.id, told, blocks=[line.id])
    return ok(
        {
            "path": path,
            "version": saved["version"],
            "source": "live",
            "merged": saved["merged"],
            **({"content": saved["content"]} if saved["merged"] else {}),
        }
    )


class FileArrangeIn(BaseModel):
    #: ``create`` a file, ``mkdir`` a folder, ``move`` (rename) or ``delete``
    #: a file or folder.
    operation: Literal["create", "mkdir", "move", "delete"]
    path: str
    #: The new name, for ``move``.
    to: str | None = None


class FileArrangeOut(BaseModel):
    path: str


@router.post(
    "/{project_id}/file/arrange",
    dependencies=[Depends(require_place_access)],
    **typed_response(FileArrangeOut),
)
async def arrange_file(
    project_id: uuid.UUID,
    body: FileArrangeIn,
    db: DbSession,
    wake: Wake,
    resolver: ActorResolverDep,
    at: Annotated[InProject, Can(Permission.edit_content)],
    task: uuid.UUID | None = None,
) -> dict:
    """Create, rename or delete a file or folder: directly on the project's
    official version when ``task`` is omitted, or in the task's isolated copy
    when ``task`` is given."""
    if body.operation == "move" and not body.to:
        raise ValidationError(say("pathEmpty"))
    if task is None:
        done = await ProjectFiles(
            db,
            project_id,
            None,
            release_session=True,
            executor=execution.call,
            wake=wake,
        ).arrange_project(
            body.operation,
            body.path.strip(),
            body.to.strip() if body.to else None,
            author_handle=at.actor.handle,
        )
        return ok({"path": done.get("path", body.path)})
    actor = await resolver.resolve(project_id=project_id, topic_id=task)
    done = await ProjectFiles(
        db,
        project_id,
        task,
        release_session=True,
        executor=execution.call,
        wake=wake,
        prepare=partial(prepare_for_person, db.bind, actor),
    ).arrange(body.operation, body.path.strip(), body.to.strip() if body.to else None)
    return ok({"path": done.get("path", body.path)})


class FileRestoreIn(BaseModel):
    #: The project file to restore.
    path: str = Field(min_length=1, max_length=1024)
    #: The commit SHA from `GET /projects/{id}/history` whose version to restore.
    sha: str = Field(min_length=4, max_length=64)


class FileRestoreOut(BaseModel):
    path: str
    version: str
    content: str | None = None
    commit: str


@router.post(
    "/{project_id}/file/restore",
    dependencies=[Depends(require_place_access)],
    **typed_response(FileRestoreOut),
)
async def restore_project_file(
    project_id: uuid.UUID,
    body: FileRestoreIn,
    db: DbSession,
    wake: Wake,
    at: Annotated[InProject, Can(Permission.edit_content)],
) -> dict:
    """Restore one project file to its exact content at historical commit
    ``sha``, recording a new commit on the default branch without rewriting
    history and syncing to the shared environment when running."""
    restored = await ProjectFiles(
        db,
        project_id,
        None,
        release_session=True,
        executor=execution.call,
        wake=wake,
    ).restore_project_file(
        body.path.strip(), body.sha.strip(), author_handle=at.actor.handle
    )
    return ok(restored)


class LandedTaskOut(BaseModel):
    id: str
    title: str
    room_id: str


class ProjectChangeOut(BaseModel):
    sha: str
    subject: str
    author: str
    at: str
    task: LandedTaskOut | None


class ProjectHistoryOut(BaseModel):
    commits: list[ProjectChangeOut]


@router.get(
    "/{project_id}/history",
    dependencies=[Depends(require_place_access)],
    **typed_response(ProjectHistoryOut),
)
async def project_history(
    project_id: uuid.UUID,
    db: DbSession,
    resolver: ActorResolverDep,
    path: str | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 30,
) -> dict:
    """The project's current version, change by change, newest first: when each
    landed, whose name it carries, and the task it came from. With ``path``,
    the changes to that one file.

    A task is named only when an accept in this project merged the commit
    (`review.landed`) and the reader can see the channel the task is in: a
    private channel's task is not named to someone outside it, so that change
    reads as one with no task."""
    await ProjectService(db).get_or_404(project_id)
    commits = await ProjectFiles(db, project_id, None, release_session=True).commits(
        path, limit
    )
    landed = await tasks_that_landed(db, project_id, [c["sha"] for c in commits])
    seen: set[uuid.UUID] = set()
    if landed:
        actor = await resolver.resolve(project_id=project_id)
        seen = await rooms_seen(db, resolver, actor, project_id)
    out = []
    for commit in commits:
        task = landed.get(commit["sha"])
        named = None
        if task is not None and task.room_id in seen:
            named = {
                "id": str(task.id),
                "title": task.title,
                "room_id": str(task.room_id),
            }
        out.append({**commit, "task": named})
    return ok({"commits": out})


@router.get("/{project_id}/git/diff", dependencies=[Depends(require_place_access)])
async def git_diff(
    project_id: uuid.UUID,
    db: DbSession,
    wake: Wake,
    ref: str | None = None,
    topic: uuid.UUID | None = None,
    task: uuid.UUID | None = None,
    source: Literal["live", "committed"] = "committed",
) -> dict:
    await ProjectService(db).get_or_404(project_id)
    diff, actual_source = await ProjectFiles(
        db,
        project_id,
        task,
        release_session=True,
        executor=execution.call,
        wake=wake,
        compare_status=forge_clients.compare_status,
    ).diff(source, ref)
    # `source`: ``live`` only when the machine holding the task's copy answered;
    # ``committed`` when the changes came off the forge, asked for or because
    # no machine holds the copy.
    return ok({"diff": diff, "source": actual_source})


@router.get(
    "/{project_id}/topics/{topic_id}/work-summary",
    dependencies=[Depends(require_place_access)],
)
async def topic_work_summary(
    project_id: uuid.UUID, topic_id: uuid.UUID, db: DbSession
) -> dict:
    """What work this topic is holding — asked while the panels are CLOSED.

    The 工作面板 offers a tab only where the thing it shows exists, and puts the
    change count on 改动 without opening it. Both are facts about tabs nobody is
    looking at, so both have to be answerable without fetching the thing itself:
    pulling a whole diff to arrive at one integer is the shape that got the 资源
    drawer's 20-second poll deleted.

    ``has_run`` is the topic's captured session, not its message count: 现场
    shows what 芝士 did, and a room where only people talked has no 现场 to open.

    ``changed_files`` is a task's own changed paths, for the badge on its 改动
    tab. A channel has no 改动 tab (changes belong to tasks and are read on the
    task's page, #2422), so it answers none and compares no branch: comparing
    every open task in a busy channel took past the timeout on every visit.
    """
    await ProjectService(db).get_or_404(project_id)
    place = await place_or_404(db, topic_id)
    one = (
        await TaskService(db).get(place.task_id) if place.task_id is not None else None
    )
    has_run = await AgentSessionService(db).has_run(place.conversation_id)
    paths: list[str] = []
    if one is not None and one.branch_name and one.status == "open":
        try:
            async with asyncio.timeout(15):
                paths = await ProjectFiles(
                    db, project_id, one.id, release_session=True
                ).changed_files()
        except TimeoutError as exc:
            raise GatewayUnavailableError(say("changeSummaryTimeout")) from exc
    return ok({"changed_files": sorted(paths), "has_run": has_run})
