"""Read committed files from the forge and unfinished files from their executor."""

import asyncio
import base64
import json
import logging
import uuid
from typing import Any
from urllib.parse import quote

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.db import release_read_session
from app.core.device_failures import (
    EXECUTOR_UNREACHABLE,
    DeviceCallError,
    DeviceOffline,
)
from app.core.errors import (
    ConflictError,
    GatewayUnavailableError,
    NotFoundError,
    UpstreamUnavailableError,
    ValidationError,
)
from app.core.redis import get_redis_client
from app.core.sentences import say
from app.domain.environment import services as environment_rows
from app.domain.project.forge import (
    binding_for_project,
    branch_head,
    default_branch,
    default_branch_if_any,
    repository_data,
)
from app.domain.project.models import Project
from app.domain.repository import forge_writes, merge3, task_rows
from app.domain.repository.kept_work import kept_work
from app.domain.repository.ports import (
    CompareStatus,
    ExecutorCall,
    PrepareWorkingCopy,
    WakeWorkingCopy,
)
from app.domain.textfile import (
    MAX_TEXT_BYTES,
    PREVIEW_TEXT_BYTES,
    compare_bytes,
    content_version,
    decode_text,
    head_text,
)
from app.domain.topic.models import Topic

logger = logging.getLogger(__name__)

#: How many changed files one comparison reads for a line diff.
MAX_DIFFED_FILES = 200
#: How many blob reads one comparison keeps in the air at the same time.
MAX_BLOB_READS = 8
#: The longest listing every committed file of one revision may take.
TREE_DEADLINE_S = 30
#: The longest text a task's copy is searched for (the executor's own bound).
SEARCH_QUERY_MAX = 200
#: How many matching lines one search answers, in all and of one file.
SEARCH_MAX_MATCHES = 500
SEARCH_MAX_PER_FILE = 100


def _file_entry(path: str, entry: dict) -> dict:
    return {
        "path": path,
        "bytes": entry.get("size", 0),
        "kind": entry["type"],
        "mode": entry["mode"],
        "oid": entry["sha"],
    }


def clean_path(path: str) -> str:
    if (
        not path
        or path.startswith("/")
        or any(part in ("..", ".git") for part in path.split("/"))
        or "\\" in path
    ):
        raise ValidationError(say("taskFilePathOutside"))
    return path


#: How long one head's changed paths are kept. The comparison is three-dot,
#: from the merge base, so it moves only when the head does; the expiry covers
#: the base branch being merged into the task branch's history some other way.
_CHANGED_FILES_TTL = 6 * 3600


def _changed_files_key(project_id: uuid.UUID, base: str, head: str) -> str:
    return f"cheesex:changed-files:{project_id}:{base}:{head}"


def _landed_head(task: Any) -> str | None:
    """The head the task's landed delivery left, while that is still the task's
    code: the task closed on it, or is being written up after its last step.

    A task that goes on after a step lands works on a new branch from the latest
    code (`TaskService.next_step`), so the landed head is the step before it,
    already on the default branch, and its files are not the open step's."""
    if not task_rows.is_open(task) or task.closing_since is not None:
        return task.delivered_head
    return None


#: The operations that ask for a task's whole working copy rather than one
#: file in it. Their ``not_found`` can only mean the task's directory is
#: missing, which is all an executor installed before ``not_found`` carried
#: ``missing`` can say: it answers a file operation the same way whether the
#: directory or the file is gone, and that answer stays "not on the machine".
_WHOLE_COPY = ("tree", "diff")
#: The operations that only read the task's files: answered from the forge
#: while no machine holds them.
_READS = ("tree", "diff", "read")
#: The operations that change the task's files: a person's save, and their
#: creating, renaming and deleting files and folders.
_WRITES = ("write", "write_bytes", "create", "mkdir", "move", "delete")
#: What a person does that brings the task's copy onto a machine when none
#: holds it (`ports.PrepareWorkingCopy`): the writes, and a search, which only
#: a copy on a machine answers. Reading and listing never do.
_BRINGS_UP = (*_WRITES, "search")


class _ExecutorAbsent(Exception):
    """No executor answered on the machine holding the task's copy: the
    connector found no state directory or socket for it (`EXECUTOR_UNREACHABLE`)."""


class _NoWorkingCopy(NotFoundError):
    """No machine holds the task's working copy and its branch is pushed: one
    file is read from the branch, and nothing can be written to it."""


class EnvironmentReleased(UpstreamUnavailableError):
    """No machine holds the task's copy any more: its sandbox was destroyed or
    parked (`_released` says what became of its work). The page reads the
    name (``error.name``) and knows the task's environment is gone, whatever
    it believed before."""


class EnvironmentNotResponding(UpstreamUnavailableError):
    """The machine holding the task's copy did not answer in time. The page
    reads the name and offers to ask for the environment again, which checks
    it end to end (`task_machine.prepare`)."""

    def __init__(self) -> None:
        super().__init__(say("taskMachineNotResponding"))


class SearchNeedsEnvironment(NotFoundError):
    """A search of a task's copy no machine holds, by someone it is not
    brought up for: a reader who may not edit the task's files, or a task
    that has ended. Asking again answers the same."""

    def __init__(self) -> None:
        super().__init__(say("taskSearchNeedsEnvironment"))


class ProjectFiles:
    def __init__(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        *,
        release_session: bool = False,
        executor: ExecutorCall | None = None,
        compare_status: CompareStatus | None = None,
        wake: WakeWorkingCopy | None = None,
        prepare: PrepareWorkingCopy | None = None,
    ):
        """``executor`` 是在任务那台机器上跑一次文件操作的东西（`ports.ExecutorCall`）；
        ``compare_status`` 是问托管方「这个提交交付过没有」那一次调用
        （`ports.CompareStatus`）。

        谁构造谁给：只有走进 ``live()`` 的那几条路要 ``executor``，只有点名比一个
        提交和当前版本（``diff`` 带 ``ref``）的那条路要 ``compare_status``，其余不接线，
        ``None`` 就是不给。真的走到要它的那条路上还是没有它，就是有个门漏了，当场炸掉，
        不会静默跳过这一次检查。
        """
        self.session, self.project_id, self.task_id = session, project_id, task_id
        self.release_session = release_session
        self._executor = executor
        self._compare_status = compare_status
        # 叫醒冻住的环境（`ports.WakeWorkingCopy`）；不给就不叫醒。
        self._wake = wake
        # Brings the task's copy onto a machine for a person's write
        # (`ports.PrepareWorkingCopy`); without it a write goes only to a
        # machine that holds the copy already.
        self._prepare = prepare
        # The task's laid-back kept snapshot, once asked (`_laid_back`).
        self._kept: tuple[str] | None = None

    async def _data(self, *args, **kwargs):
        if self.release_session:
            kwargs["release_session"] = True
        return await repository_data(*args, **kwargs)

    async def _head(self, *args, **kwargs):
        if self.release_session:
            kwargs["release_session"] = True
        return await branch_head(*args, **kwargs)

    async def _release(self):
        if self.release_session:
            await release_read_session(self.session)

    async def task(self):
        """The task's row, or None when this view is not about one task.

        Read as columns of the `tasks` table (`task_rows`): `room_task` is a
        layer above this package.
        """
        if not self.task_id:
            return None
        task = await task_rows.one(self.session, self.task_id)
        if task is None or task.project_id != self.project_id:
            raise NotFoundError(say("projectTaskNotFound"))
        return task

    async def source(self, requested: str):
        task = await self.task()
        if task is None:
            if requested != "live" or self._executor is None:
                return "committed"
            found = await self._project_working_copy()
            if found is not None and not found[1]:
                return "live"
            return "committed"
        if requested != "live" or not task_rows.is_open(task):
            return "committed"
        found = await self._working_copy(task)
        if (found is None or found[1]) and await self._pushed(task):
            # No machine holds a working copy of it now, and the next one
            # starts from the forge (`cheese worktree`): its files are read
            # there, and not edited, until a machine has them.
            return await self._forge_source(task)
        return "live"

    async def _working_copy(self, task: Any):
        room = await self.session.get(Topic, task.room_id)
        if room is None:
            return None
        return await environment_rows.working_copy(
            self.session, task.id, str(room.resource_id or room.id)
        )

    async def _project_working_copy(self) -> tuple[dict, bool] | None:
        """The project's shared environment holding its official checkout, if
        one is active for the root room's current generation."""
        if self.session is None or self._executor is None:
            return None
        project = await self.session.get(Project, self.project_id)
        if project is None or project.root_topic_id is None:
            return None
        room = await self.session.get(Topic, project.root_topic_id)
        if room is None:
            return None
        return await environment_rows.project_working_copy(
            self.session, self.project_id, str(room.resource_id or room.id)
        )

    async def _on_project_machine(
        self, target: dict, operation: str, params: dict
    ) -> dict:
        """One file operation on the project's shared environment checkout."""
        if self._executor is None:
            # i18n-exempt: internal wiring bug, never shown to a user
            raise RuntimeError("executor was not handed in")
        await self._release()
        if self._wake is not None:
            await self._wake(self.project_id)
        try:
            async with asyncio.timeout(30):
                result = await self._executor(
                    target,
                    "task_fs",
                    {
                        "in_project": True,
                        "operation": operation,
                        **params,
                    },
                )
        except (TimeoutError, DeviceOffline) as exc:
            raise EnvironmentNotResponding() from exc
        except DeviceCallError as exc:
            logger.warning(
                "project %s: %s on its shared environment failed: %s",
                self.project_id,
                operation,
                exc,
            )
            if exc.failure_code == EXECUTOR_UNREACHABLE:
                raise _ExecutorAbsent from exc
            raise EnvironmentNotResponding() from exc
        if result.get("error") == "conflict":
            raise ConflictError(say("taskFileChangedReload"))
        return result

    async def _project_live(self, operation: str, **params) -> dict | None:
        """Run ``operation`` against the project's live shared environment when
        one is ready; returns None when none holds a live checkout or the
        executor is unreachable so callers fall back cleanly to the forge."""
        if self._executor is None:
            return None
        found = await self._project_working_copy()
        if found is None or found[1]:
            return None
        try:
            result = await self._on_project_machine(found[0], operation, params)
        except (_ExecutorAbsent, EnvironmentNotResponding):
            return None
        if result.get("error") == "not_found" and (
            result.get("missing") == "worktree" or operation in _WHOLE_COPY
        ):
            return None
        return result

    async def _laid_back(self, task: Any) -> str | None:
        """The task's kept snapshot (`kept_work`) when a new checkout lays it
        back over the branch: the commit whose tree is the files its last
        machine had, committed or not. None when nothing was kept, when the
        branch moved on since, when the forge does not hold it, or when the
        forge cannot say: the branch is then what is read. Asked once per
        view."""
        if not task.branch_name:
            return None
        if self._kept is None:
            try:
                kept = await kept_work(
                    self.project_id,
                    self.session,
                    task.id,
                    task.branch_name,
                    task.base_branch,
                )
            except Exception:  # the branch is still there to read
                logger.info(
                    "could not read kept work of task %s", task.id, exc_info=True
                )
                kept = None
            # A snapshot the platform keeps for a repository not its own is
            # a bundle of objects nobody can read files out of here: the
            # branch stands for it.
            self._kept = (
                kept.commit
                if kept is not None and kept.laid_back and kept.on_forge
                else "",
            )
        return self._kept[0] or None

    async def _copy_revision(self, task: Any) -> str | None:
        """The commit a new checkout of the task starts as: its laid-back kept
        snapshot, else its committed one (`_committed_revision`). None while
        the forge has nothing of it."""
        laid_back = await self._laid_back(task)
        if laid_back:
            return laid_back
        return await self._committed_revision(task)

    async def _committed_revision(self, task: Any) -> str | None:
        """The task's commits as a checkout would hold them: the head it
        landed, else its branch's head, else — a task nothing was pushed for
        yet, or one with no branch of its own — the head of the branch its
        checkout would start from (`cheese worktree`): its base, or the
        project's default. None when the project has no repository to read."""
        landed = _landed_head(task)
        if landed:
            return landed
        if task.branch_name:
            head = await self._head(self.project_id, self.session, task.branch_name)
            if head:
                return head
        base = task.base_branch or await default_branch_if_any(
            self.project_id, self.session
        )
        if not base:
            return None
        return await self._head(self.project_id, self.session, base)

    async def _forge_source(self, task: Any) -> str:
        """How a copy read off the forge is named: the task's own files
        (``live``) when they are its kept snapshot, its commits otherwise."""
        return "live" if await self._laid_back(task) else "committed"

    async def _pushed(self, task: Any) -> bool:
        """Whether the forge has a version of the task to start a copy from."""
        return bool(await self._copy_revision(task))

    async def _without_working_copy(self, task: Any, operation: str) -> dict[str, Any]:
        """The task's files and changes while no machine holds them: what a new
        working copy would start from (`_copy_revision`). A task that has
        pushed and kept nothing yet has no files and no changes of its own.

        The changes are the branch's: a kept snapshot's own are not compared
        here, since the comparison would need the merge base the platform's
        forge does not answer."""
        if operation == "search":
            # Searched where the copy is, on its machine: the forge has no
            # search of its own, and reading every file off it is not one.
            raise SearchNeedsEnvironment()
        revision = await self._copy_revision(task)
        if not revision:
            if operation not in _WHOLE_COPY:
                raise NotFoundError(say("taskFileNotOnMachine"))
            return {
                "tree": {"files": []},
                "diff": {"diff": "", "source": "committed"},
            }[operation]
        if operation == "tree":
            return {"files": await self._listing(revision)}
        if operation == "diff":
            text, _ = await self.diff("committed")
            return {"diff": text, "source": "committed"}
        raise _NoWorkingCopy(say("taskFileNotOnMachine"))

    async def live(self, operation: str, **params):
        if self.task_id is None:
            got = await self._project_live(operation, **params)
            if got is not None and got.get("error") != "not_found":
                return got
            raise _NoWorkingCopy(say("committedFileNotFound"))
        task = await self.task()
        if task is None:
            raise ValidationError(say("taskRequired"))
        if operation in _BRINGS_UP and self._prepare is not None:
            return await self._bringing_up(task, operation, params)
        found = await self._working_copy(task)
        if (
            found is not None
            and found[1]
            and (operation not in _READS or not await self._pushed(task))
        ):
            # Its sandbox was destroyed with its home (idle, or given up with
            # its host) or parked with its processes stopped, and its lease
            # says so until a placement replaces it. What it held is read from
            # the forge; a task with nothing there is told what became of its
            # work.
            raise EnvironmentReleased(await self._released(task))
        if found is None or found[1]:
            # No machine holds a working copy of it: the same as a machine
            # without one.
            return await self._without_working_copy(task, operation)
        try:
            result = await self._on_machine(task, found[0], operation, params)
        except _ExecutorAbsent as exc:
            raise EnvironmentNotResponding() from exc
        if result.get("error") == "not_found":
            if result.get("missing") == "worktree" or operation in _WHOLE_COPY:
                return await self._without_working_copy(task, operation)
            raise NotFoundError(say("taskFileNotOnMachine"))
        return result

    async def _bringing_up(self, task: Any, operation: str, params: dict):
        """A person's write or search, on the machine holding the task's copy.

        A copy no machine holds yet — none was ever placed, its sandbox was
        destroyed or parked, or the machine has no checkout of the task — and
        an executor that is not there to answer (it stopped for sitting idle)
        are all the same to the person: the copy is brought onto a machine
        for them first (`ports.PrepareWorkingCopy`), and then written or
        searched. Bringing it takes a while; one not ready within the time the
        request waits is answered as a machine still being prepared, which the
        request can be sent again after."""
        assert self._prepare is not None
        found = await self._working_copy(task)
        if found is not None and not found[1]:
            try:
                result = await self._on_machine(task, found[0], operation, params)
                if result.get("missing") != "worktree":
                    return self._answered(result)
            except _ExecutorAbsent:
                pass
        await self._release()
        await self._prepare(task.id)
        found = await self._working_copy(task)
        if found is None or found[1]:
            raise EnvironmentReleased(await self._released(task))
        try:
            result = await self._on_machine(task, found[0], operation, params)
        except _ExecutorAbsent as exc:
            raise EnvironmentNotResponding() from exc
        return self._answered(result)

    def _answered(self, result: dict) -> dict:
        if result.get("error") == "not_found":
            raise NotFoundError(say("taskFileNotOnMachine"))
        return result

    async def _on_machine(
        self, task: Any, target: dict, operation: str, params: dict
    ) -> dict:
        """One file operation on the task's copy, on the machine ``target``
        names. Raises ``_ExecutorAbsent`` when no executor there answered it."""
        if self._executor is None:  # pragma: no cover - 接线漏了才会走到
            # i18n-exempt: developer miswiring, not a refusal a reader can act on
            raise RuntimeError("executor was not handed in")
        await self._release()
        if self._wake is not None:
            # Frozen while idle, it answers nothing until it is woken.
            await self._wake(task.id)
        try:
            # Interactive file requests must not inherit the agent's 11-minute
            # command timeout; cancellation also cancels the pending device call.
            async with asyncio.timeout(30):
                # A task with no branch has no checkout of its own: its work is
                # where its session works, the room's workspace.
                result = await self._executor(
                    target,
                    "task_fs",
                    {
                        "task_id": str(task.id),
                        "operation": operation,
                        "in_workspace": not task.branch_name,
                        **params,
                    },
                )
        except (TimeoutError, DeviceOffline) as exc:
            raise EnvironmentNotResponding() from exc
        except DeviceCallError as exc:
            # The machine's own words name its sockets and paths: they go to
            # the log, and the person is told what they can act on.
            logger.warning(
                "task %s: %s on its machine failed: %s", task.id, operation, exc
            )
            if exc.failure_code == EXECUTOR_UNREACHABLE:
                raise _ExecutorAbsent from exc
            raise EnvironmentNotResponding() from exc
        if result.get("error") == "conflict":
            raise ConflictError(say("taskFileChangedReload"))
        return result

    async def _released(self, task: Any):
        """What a person is told of a task whose sandbox is gone: what it had
        not committed was kept (`kept_work`), and whether the next one lays it
        back. A forge that cannot say leaves the plain sentence."""
        try:
            kept = (
                await kept_work(
                    self.project_id,
                    self.session,
                    task.id,
                    task.branch_name,
                    task.base_branch,
                )
                if task.branch_name
                else None
            )
        except Exception:  # the sentence without it is still true
            kept = None
        if kept is None:
            return say("taskSandboxReleased")
        if kept.laid_back:
            return say("taskSandboxReleasedKept")
        return say("taskSandboxReleasedKeptBranchMoved")

    async def revision(self):
        task = await self.task()
        if task is not None:
            found = await self._committed_revision(task)
            if not found:
                raise NotFoundError(say("taskNothingCommitted"))
            return found
        branch = await default_branch(self.project_id, self.session)
        if not branch:
            raise NotFoundError(say("taskNoOwnFileVersion"))
        head = await self._head(self.project_id, self.session, branch)
        if not head:
            raise NotFoundError(say("taskNothingCommitted"))
        return head

    async def files(self, source: str):
        """The copy's files, the source they were read from, and the folders
        that hold no file yet (only a machine's copy or `.gitkeep` folders have
        those)."""
        source = await self.source(source)
        if source == "live":
            if self.task_id is None:
                tree = await self._project_live("tree")
                if tree is not None:
                    return tree["files"], "live", tree.get("dirs", [])
                source = "committed"
            else:
                tree = await self.live("tree")
                return tree["files"], source, tree.get("dirs", [])
        listed = await self._listing(await self.revision())
        if self.task_id is not None:
            return listed, source, []
        # Folders created directly on the forge hold a `.gitkeep` placeholder:
        # hide the placeholder itself and expose empty folders in `dirs`.
        visible: list[dict] = []
        keep_dirs: set[str] = set()
        non_empty_dirs: set[str] = set()
        for entry in listed:
            path = entry["path"]
            parts = path.split("/")
            if parts[-1] == ".gitkeep" and len(parts) > 1:
                keep_dirs.add("/".join(parts[:-1]))
                continue
            visible.append(entry)
            for idx in range(1, len(parts)):
                non_empty_dirs.add("/".join(parts[:idx]))
        empty_dirs = sorted(keep_dirs - non_empty_dirs)
        return visible, source, empty_dirs

    async def search(self, query: str, source: str) -> dict:
        """The lines of the task's copy that hold ``query``, by file: what
        the 文件 tree lists (tracked and untracked files, the ignored ones
        left out), binary files skipped, case ignored. ``truncated`` says
        some were left out (`SEARCH_MAX_MATCHES`, `SEARCH_MAX_PER_FILE`, or a
        search that ran too long).

        Only a copy on a machine is searched. One no machine holds is brought
        onto one first when this view was given what brings it
        (`ports.PrepareWorkingCopy`), as a save is; without it, and for a
        task's committed files, the answer is that they cannot be searched."""
        if source != "live" or (
            self._prepare is None and await self.source(source) != "live"
        ):
            raise SearchNeedsEnvironment()
        found = await self.live(
            "search",
            query=query,
            max_matches=SEARCH_MAX_MATCHES,
            max_per_file=SEARCH_MAX_PER_FILE,
        )
        if found.get("error") == "search_failed":
            # git on the machine could not search (a broken checkout, say).
            raise UpstreamUnavailableError(say("taskSearchFailed"))
        return {"files": found["files"], "truncated": found["truncated"]}

    async def _listing(self, revision: str) -> list[dict]:
        """Every file one commit has, as the 文件 panel lists them."""
        return [
            {"path": entry["path"], "bytes": entry["bytes"]}
            for entry in await self.committed_entries(revision)
            if entry["kind"] == "blob"
        ]

    async def committed_entries(self, revision: str):
        """List immutable entries, retaining unsafe modes for release validation.

        One recursive tree read (paged on Forgejo) rather than one request per
        directory, and the whole listing has one deadline: a page waiting on
        it is a person waiting on the file panel or the site settings."""
        try:
            async with asyncio.timeout(TREE_DEADLINE_S):
                entries = await self._tree(revision, recursive=True)
        except TimeoutError as exc:
            raise GatewayUnavailableError(say("forgeTimeout")) from exc
        return sorted(
            (_file_entry(e["path"], e) for e in entries if e["type"] != "tree"),
            key=lambda f: f["path"],
        )

    async def _changed_entries(
        self, before: str, after: str
    ) -> tuple[dict[str, dict], dict[str, dict]]:
        """The files that differ between two commits, as each side has them.

        The two trees are walked together and a directory is only opened when
        its id differs on the two sides: the same id means the same files, so a
        comparison costs the directories that changed, not the whole repository.
        """
        old: dict[str, dict] = {}
        new: dict[str, dict] = {}
        pending: list[tuple[str, str | None, str | None]] = [("", before, after)]
        while pending:
            prefix, left_sha, right_sha = pending.pop()
            left = (
                {e["path"]: e for e in await self._tree(left_sha)} if left_sha else {}
            )
            right = (
                {e["path"]: e for e in await self._tree(right_sha)} if right_sha else {}
            )
            for name in left.keys() | right.keys():
                was, now = left.get(name), right.get(name)
                if (
                    was
                    and now
                    and was["sha"] == now["sha"]
                    and was["mode"] == now["mode"]
                ):
                    continue
                path = prefix + name
                was_dir = was["sha"] if was and was["type"] == "tree" else None
                now_dir = now["sha"] if now and now["type"] == "tree" else None
                if was_dir or now_dir:
                    pending.append((path + "/", was_dir, now_dir))
                if was and not was_dir:
                    old[path] = _file_entry(path, was)
                if now and not now_dir:
                    new[path] = _file_entry(path, now)
        return old, new

    async def committed_blobs(self, oids: list[str]):
        """Read many blobs at once, each read on a session of its own.

        One `AsyncSession` runs one statement at a time, and every read goes
        through `repository_data`, which looks the project's binding and its
        tokens up in the session it is handed (`project/forge.py`) — so reads
        running together cannot share one. Each takes a session minted off this
        one's engine, not the module-level factory, which the test harness binds
        to another database (`review/services/polling.py` does the same).
        `MAX_BLOB_READS` of them are in the air at a time; the answer holds
        every oid asked for, as reading them one by one did.

        The reads are collected in the order they were asked for, so a failure
        reaches the caller where reading one file after another would have put
        it; the reads still in the air are then cancelled, rather than left
        asking the forge after the call that wanted them has already failed."""
        unique = list(dict.fromkeys(oids))
        if not unique:
            return {}
        sessions = async_sessionmaker(self.session.bind, expire_on_commit=False)
        at_once = asyncio.Semaphore(MAX_BLOB_READS)

        async def read(oid: str) -> bytes:
            async with at_once, sessions() as session:
                return await self._blob({"sha": oid}, session)

        running = [asyncio.create_task(read(oid)) for oid in unique]
        try:
            return dict(zip(unique, [await task for task in running], strict=True))
        finally:
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)

    async def compare_revisions(self, before: str, after: str) -> list[dict]:
        """Compare two delivered trees, never a moving branch or PR merge-base.

        Only the first `MAX_DIFFED_FILES` changed files are read for a line
        diff; the rest are listed as changed. Two deliveries far apart in a
        large repository differ in thousands of files, each one a request, so
        the reads go out together, `MAX_BLOB_READS` at a time, rather than one
        file after another — the first pass decides every file's lot in listing
        order without reading anything, and only then are the blobs the diffed
        files share asked for."""
        old, new = await self._changed_entries(before, after)
        listed: list[tuple[str, dict | None, dict | None, str | None]] = []
        diffed = 0
        for path in sorted(old.keys() | new.keys()):
            left, right = old.get(path), new.get(path)
            if left == right:
                continue
            entries = [entry for entry in (left, right) if entry]
            note = None
            if diffed >= MAX_DIFFED_FILES:
                # Past the cap, a file is listed as `many` whether or not it
                # could have been diffed at all.
                note = "many"
            elif all(
                entry["kind"] == "blob" and entry["bytes"] <= MAX_TEXT_BYTES
                for entry in entries
            ):
                diffed += 1
            else:
                note = "unsupported"
            listed.append((path, left, right, note))
        blobs = await self.committed_blobs(
            [
                entry["oid"]
                for _, left, right, note in listed
                if note is None
                for entry in (left, right)
                if entry
            ]
        )
        changes = []
        for path, left, right, note in listed:
            if note is None:
                result = await asyncio.to_thread(
                    compare_bytes,
                    blobs[left["oid"]] if left else b"",
                    blobs[right["oid"]] if right else b"",
                    path if left else "/dev/null",
                    path if right else "/dev/null",
                )
                if result["diff"] is None:
                    result["note"] = "unsupported"
            else:
                result = {"identical": False, "diff": None, "note": note}
            changes.append(
                {
                    "path": path,
                    "status": "added"
                    if left is None
                    else "removed"
                    if right is None
                    else "modified",
                    "before_mode": left["mode"] if left else None,
                    "after_mode": right["mode"] if right else None,
                    **result,
                }
            )
        return changes

    async def _refs(self) -> tuple[str, str] | None:
        """The base branch and head commit the task's changes are read between,
        or None while the task has no pushed commit."""
        task = await self.task()
        if task is None or not task.branch_name:
            return None
        head = _landed_head(task) or await self._head(
            self.project_id, self.session, task.branch_name
        )
        if not head:
            return None  # The task has not pushed its first commit yet.
        base = task.base_branch or await default_branch(self.project_id, self.session)
        return base, head

    async def comparison(self, refs: tuple[str, str] | None = None):
        refs = refs or await self._refs()
        if refs is None:
            return None
        base, head = refs
        comparison = await self._data(
            self.project_id,
            self.session,
            f"/compare/{quote(base, safe='')}...{quote(head, safe='')}",
        )
        if comparison is None:
            raise NotFoundError(say("taskBaseVersionMissing"))
        if len(comparison.get("files") or []) >= 300:
            binding = await binding_for_project(self.project_id, self.session)
            if binding is not None and binding.kind == "github_app":
                # GitHub caps compare.files at 300, including paginated replies.
                # Compare against the merge base, as the PR's three-dot diff does.
                ancestor = comparison["merge_base_commit"]["sha"]
                before = {
                    entry["path"]: (entry["oid"], entry["mode"])
                    for entry in await self.committed_entries(ancestor)
                }
                after = {
                    entry["path"]: (entry["oid"], entry["mode"])
                    for entry in await self.committed_entries(head)
                }
                comparison["files"] = [
                    {
                        "filename": path,
                        "status": (
                            "added"
                            if path not in before
                            else "removed"
                            if path not in after
                            else "modified"
                        ),
                    }
                    for path in sorted(before.keys() | after.keys())
                    if before.get(path) != after.get(path)
                ]
        return comparison

    async def history(self):
        if self.task_id:
            comparison = await self.comparison()
            commits = (comparison or {}).get("commits", [])
        else:
            head = await self.revision()
            commits = (
                await self._data(
                    self.project_id,
                    self.session,
                    f"/commits?sha={head}&per_page=50&limit=50",
                )
                or []
            )
        return [
            {
                "hash": item["sha"][:12],
                "sha": item["sha"],
                "author": item["commit"]["author"]["name"],
                "message": item["commit"]["message"].splitlines()[0],
            }
            for item in commits
        ]

    async def commits(self, path: str | None = None, limit: int = 30) -> list[dict]:
        """The default branch's commits, newest first: what landed, when, and
        whose name the commit carries. With ``path``, only the commits that
        changed that one file.

        The project's current version, never a task's: this is the history the
        project's files show, the one every task's delivery lands on."""
        if path is not None:
            path = clean_path(path)
        head = await self.revision()
        query = (
            f"/commits?sha={head}&per_page={limit}&limit={limit}"
            "&stat=false&files=false&verification=false"
        )
        if path:
            query += f"&path={quote(path, safe='')}"
        items = await self._data(self.project_id, self.session, query) or []
        return [
            {
                "sha": item["sha"],
                "subject": (item["commit"]["message"].splitlines() or [""])[0],
                "author": item["commit"]["author"]["name"],
                "at": item["commit"]["committer"]["date"],
            }
            for item in items
        ]

    async def changed_files(self):
        """The task's changed paths. A head commit's changes against its base
        stay what they were, so they are kept by commit (`_CHANGED_FILES_TTL`)
        and an unchanged branch costs one head lookup instead of a comparison."""
        refs = await self._refs()
        if refs is None:
            return []
        key = _changed_files_key(self.project_id, *refs)
        redis = get_redis_client()
        if redis is not None:
            # The comparison is the answer; a cache that is slow, down or holds
            # something this code did not write is a miss, never the page's
            # error. `request_limit_redis_timeout_s` is the request path's bound.
            try:
                cached = await asyncio.wait_for(
                    redis.get(key),
                    timeout=settings.request_limit_redis_timeout_s,
                )
            except (RedisError, TimeoutError):
                cached = None
            if cached is not None:
                # Only the shape this code writes counts: valid JSON of another
                # shape (`null`, a string, an object) is not a list of paths
                # and is a miss too, not a TypeError in the route's `sorted`.
                try:
                    paths = json.loads(cached)
                except (TypeError, ValueError):
                    paths = None
                if isinstance(paths, list) and all(
                    isinstance(path, str) for path in paths
                ):
                    return paths
        comparison = await self.comparison(refs)
        if comparison is None:
            return []
        if comparison.get("files") is None:
            raise GatewayUnavailableError(say("forgeNoChangedFiles"))
        paths = [entry["filename"] for entry in comparison["files"]]
        if redis is not None:
            try:
                await asyncio.wait_for(
                    redis.set(key, json.dumps(paths), ex=_CHANGED_FILES_TTL),
                    timeout=settings.request_limit_redis_timeout_s,
                )
            except (RedisError, TimeoutError):
                pass
        return paths

    async def diff(self, source: str, ref: str | None = None) -> tuple[str, str]:
        """The changes, and the source they were read from: ``live`` only when
        a machine holding the task's copy answered them, ``committed`` when
        they came off the forge — asked for, or because no machine holds the
        copy."""
        if ref and ref.startswith("-"):
            raise ValidationError(say("commitInvalid"))
        task = await self.task()
        if await self.source(source) == "live":
            assert task is not None  # Only open tasks have a live source.
            base = task.base_branch or await default_branch(
                self.project_id, self.session
            )
            found = await self.live("diff", base_branch=base)
            return found["diff"], found.get("source", "live")
        binding = await binding_for_project(self.project_id, self.session)
        if binding is None:
            raise NotFoundError(say("forgeNoRepository"))
        if task:
            if not task.pr_number:
                if not task.branch_name or not await self._head(
                    self.project_id, self.session, task.branch_name
                ):
                    return "", "committed"
                raise GatewayUnavailableError(say("committedReviewNotReady"))
            path = f"/pulls/{task.pr_number}" + (
                ".diff" if binding.kind == "forgejo" else ""
            )
        else:
            head = await self.revision()
            if ref and ref != head:
                if self._compare_status is None:  # pragma: no cover - 接线漏了才会走到
                    # i18n-exempt: developer miswiring, not a readable refusal
                    raise RuntimeError("compare_status was not handed in")
                relation = await self._compare_status(
                    self.project_id,
                    self.session,
                    base=ref,
                    head=head,
                    release_session=self.release_session,
                )
                if relation not in ("ahead", "identical"):
                    raise NotFoundError(say("commitNotDelivered"))
            return await self.commit_diff(ref or head), "committed"
        data = await self._data(self.project_id, self.session, path, diff=True)
        if data is None:
            raise NotFoundError(say("revisionDiffNotFound"))
        return data, "committed"

    async def commit_diff(self, revision: str):
        binding = await binding_for_project(self.project_id, self.session)
        if binding is None:
            raise NotFoundError(say("forgeNoRepository"))
        revision = quote(revision, safe="")
        path = (
            f"/git/commits/{revision}.diff"
            if binding.kind == "forgejo"
            else f"/commits/{revision}"
        )
        data = await self._data(self.project_id, self.session, path, diff=True)
        if data is None:
            raise NotFoundError(say("revisionDiffNotFound"))
        return data

    async def _tree(self, sha, *, recursive: bool = False):
        entries, page_number = [], 1
        # GitHub answers a recursive tree in one response (`truncated` past its
        # size limit, which is raised below); Forgejo pages it like any tree.
        recurse = "&recursive=1" if recursive else ""
        while True:
            data = await self._data(
                self.project_id,
                self.session,
                f"/git/trees/{quote(sha, safe='')}?per_page=500&page={page_number}"
                + recurse,
            )
            if data is None:
                raise NotFoundError(say("committedDirNotFound"))
            # Forgejo serializes an empty tree as null.
            entries.extend(data["tree"] or [])
            if not data.get("truncated"):
                return entries
            if "page" not in data or not data["tree"]:
                raise GatewayUnavailableError(say("forgeIncompleteDirectory"))
            page_number += 1

    async def _entry(self, path, revision):
        parts = clean_path(path).split("/")
        sha = revision
        for index, part in enumerate(parts):
            entry = next(
                (item for item in await self._tree(sha) if item["path"] == part), None
            )
            if entry is None:
                raise NotFoundError(say("committedFileNotFound"))
            if index == len(parts) - 1:
                if entry["type"] != "blob" or entry.get("mode") == "120000":
                    raise NotFoundError(say("pathNotReadableFile"))
                return entry
            if entry["type"] != "tree":
                raise NotFoundError(say("fileDirectoryNotFound"))
            sha = entry["sha"]
        raise NotFoundError(say("committedFileNotFound"))

    async def _blob(self, entry, session):
        """The blob's bytes, read on `session`.

        The caller passes the session to read on: one blob read at a time is
        this object's own (`self.session`), while reads that go out together
        each take one of their own (`committed_blobs`)."""
        data = await self._data(self.project_id, session, f"/git/blobs/{entry['sha']}")
        if not data or data.get("encoding") != "base64":
            raise GatewayUnavailableError(say("forgeNoFileContent"))
        return base64.b64decode(data["content"])

    async def raw(self, path: str, source: str):
        path = clean_path(path)
        source = await self.source(source)
        head = None
        if source == "live":
            if self.task_id is None:
                live_bytes = await self._project_live_bytes(path)
                if live_bytes is not None:
                    return live_bytes, "live"
                source = "committed"
            else:
                try:
                    return await self._live_bytes(path), source
                except _NoWorkingCopy:
                    head, source = await self._forge_copy()
        head = head or await self.revision()
        return await self._blob(await self._entry(path, head), self.session), source

    async def _project_live_bytes(self, path: str) -> bytes | None:
        first = await self._project_live("read", path=path, size=2 * 1024 * 1024)
        if first is None or first.get("error") == "not_found":
            return None
        chunks = [base64.b64decode(first["data"])]
        offset = len(chunks[0])
        while offset < first["bytes"]:
            part = await self._project_live(
                "read",
                path=path,
                offset=offset,
                size=2 * 1024 * 1024,
                version=first["version"],
            )
            if part is None or part.get("error") == "not_found":
                return None
            chunk = base64.b64decode(part["data"])
            if not chunk:
                raise ConflictError(say("fileChangedWhileReading"))
            chunks.append(chunk)
            offset += len(chunk)
        return b"".join(chunks)

    async def _forge_copy(self) -> tuple[str, str]:
        """The commit a task's files are read from while no machine holds
        them, and the source that names it (`_forge_source`)."""
        task = await self.task()
        assert task is not None  # Only a task's live read gets here.
        revision = await self._copy_revision(task)
        if revision is None:  # pragma: no cover - `_without_working_copy` said
            raise NotFoundError(say("taskFileNotOnMachine"))
        return revision, await self._forge_source(task)

    async def _live_bytes(self, path: str) -> bytes:
        first = await self.live("read", path=path, size=2 * 1024 * 1024)
        chunks = [base64.b64decode(first["data"])]
        offset = len(chunks[0])
        while offset < first["bytes"]:
            part = await self.live(
                "read",
                path=path,
                offset=offset,
                size=2 * 1024 * 1024,
                version=first["version"],
            )
            chunk = base64.b64decode(part["data"])
            if not chunk:
                raise ConflictError(say("fileChangedWhileReading"))
            chunks.append(chunk)
            offset += len(chunk)
        return b"".join(chunks)

    async def raw_at(self, path: str, revision: str) -> bytes | None:
        """The file as one commit has it; None when that commit has no such file."""
        try:
            entry = await self._entry(clean_path(path), revision)
        except NotFoundError:
            return None
        return await self._blob(entry, self.session)

    async def base_revision(self) -> str | None:
        """The commit this task's work started from: the merge base with the
        branch it goes into, which is the last version taken in."""
        comparison = await self.comparison()
        if not comparison:
            return None
        return (comparison.get("merge_base_commit") or {}).get("sha")

    async def text(self, path: str, source: str):
        path = clean_path(path)
        source = await self.source(source)
        read = None
        revision = None
        if source == "live":
            try:
                read = await self.live("read", path=path, size=MAX_TEXT_BYTES)
            except _NoWorkingCopy:
                if self.task_id is None:
                    source = "committed"
                else:
                    revision, source = await self._forge_copy()
        if read is not None:
            size, version = read["bytes"], read["version"]
            data = base64.b64decode(read["data"])
        else:
            entry = await self._entry(path, revision or await self.revision())
            size = entry.get("size", 0)
            data = (
                await self._blob(entry, self.session) if size <= MAX_TEXT_BYTES else b""
            )
            version = content_version(data) if size <= MAX_TEXT_BYTES else None
        large = size > MAX_TEXT_BYTES
        text = None if large else decode_text(data)
        if not large:
            head = text
        elif data:
            # live 那一支读的是前 `MAX_TEXT_BYTES`，手里有开头，给得出来。
            head = head_text(data[:PREVIEW_TEXT_BYTES])
        else:
            # committed 那一支超上限时一个字节都没读（不为了开头把整份拉回来），
            # 那就没有开头可给：空串会被读者当成「是文本、但一个字都没有」。
            head = None
        return {
            "path": path,
            "bytes": size,
            "content": text,
            # 读者看的那一份：整份，或者开头（见 `textfile.text_payload`）。这一格
            # 用的是编辑器，读的是 `content`；`head` 只为同一份契约在别处一致。
            "head": head,
            "binary": not large and text is None,
            "too_large": large,
            "version": version,
            "source": source,
            # Official project files (`task_id is None`) are directly editable
            # even when read from the forge; task files need a machine copy.
            "editable": (read is not None or self.task_id is None)
            and not large
            and text is not None,
        }

    async def write(self, path: str, content: str, version: str | None):
        task = await self.task()
        if task is None or not task_rows.is_open(task):
            raise ValidationError(say("taskFinishedFilesReadOnly"))
        if not version:
            raise ConflictError(say("taskFileReadBeforeSave"))
        return await self.live(
            "write", path=clean_path(path), content=content, version=version
        )

    async def save(
        self, path: str, content: str, version: str | None, base: str | None
    ) -> dict:
        """A person's save, merged with whatever changed the file since they read it.

        `base` is the text they read, the one `version` names. When the file
        moved on in between, their edits and the other ones are merged against
        it: a clean merge is written, overlapping edits come back as a 409
        carrying the regions to pick from and the version to save over. Without
        a `base` (or one that is not the text `version` names) there is nothing
        to merge against, and the save is refused as before. Answers the saved
        version and the text it replaced.
        """
        try:
            saved = await self.write(path, content, version)
            return {**saved, "previous": base, "merged": False}
        except ConflictError:
            if base is None or content_version(base.encode()) != version:
                raise
        now = await self.text(path, "live")
        theirs, theirs_version = now.get("content"), now.get("version")
        if theirs is None:
            raise ConflictError(say("taskFileChangedReload"))
        regions = merge3.merge(base, content, theirs)
        merged = merge3.merged_text(regions)
        if merged is None:
            raise ConflictError(
                say("taskFileEditsOverlap"),
                data={
                    "regions": [region.as_dict() for region in regions],
                    "version": theirs_version,
                    "base": theirs,
                },
            )
        saved = await self.write(path, merged, theirs_version)
        return {**saved, "previous": theirs, "merged": True, "content": merged}

    async def arrange(self, operation: str, path: str, to: str | None = None) -> dict:
        """A person creating (``create``, ``mkdir``), renaming (``move``) or
        deleting (``delete``) a file or folder of the task's copy. Nothing is
        replaced: an entry already at the name is refused."""
        task = await self.task()
        if task is None or not task_rows.is_open(task):
            raise ValidationError(say("taskFinishedFilesReadOnly"))
        params = {"path": clean_path(path)}
        if to is not None:
            params["to"] = clean_path(to)
        result = await self.live(operation, **params)
        if result.get("error") == "exists":
            raise ConflictError(say("taskFileExists"))
        return result

    async def write_bytes(self, path: str, data: bytes, version: str):
        task = await self.task()
        if task is None or not task_rows.is_open(task):
            raise ValidationError(say("taskFinishedFilesReadOnly"))
        return await self.live(
            "write_bytes",
            path=clean_path(path),
            data=base64.b64encode(data).decode(),
            version=version,
        )

    async def _gitignore_rules(self, path: str, revision: str) -> dict[str, bytes]:
        """Collect `.gitignore` files along ``path``'s ancestor directories so
        git can decide whether ``path`` is excluded from version history."""
        rules: dict[str, bytes] = {}
        for ignore_path in forge_writes.gitignore_ancestors(path):
            live = await self._project_live("read", path=ignore_path, size=256 * 1024)
            if live is not None and live.get("error") != "not_found":
                rules[ignore_path] = base64.b64decode(live["data"])
                continue
            blob = await self.raw_at(ignore_path, revision)
            if blob is not None:
                rules[ignore_path] = blob
        return rules

    async def _sync_project_live(
        self,
        operation: str,
        path: str,
        *,
        content: str | None = None,
        to: str | None = None,
    ) -> None:
        """Mirror a committed project-file change into the running shared
        environment if one is ready, so open terminals see the edit right away.
        Best effort: the forge commit is authoritative."""
        if self._executor is None:
            return
        try:
            params: dict[str, Any] = {"path": path, "force": True}
            if content is not None:
                params["content"] = content
            if to is not None:
                params["to"] = to
            await self._project_live(operation, **params)
        except Exception:
            logger.warning(
                "project %s: syncing %s %s to shared environment failed",
                self.project_id,
                operation,
                path,
                exc_info=True,
            )

    async def save_project(
        self,
        path: str,
        content: str,
        version: str | None,
        base: str | None,
        *,
        author_handle: str,
    ) -> dict:
        """Save an edited official project file directly to the project's
        default branch, with 3-way merge on concurrent edits, `.gitignore`
        exclusion, and immediate sync to any running shared environment."""
        path = clean_path(path)
        raw_content = content.encode("utf-8")
        if len(raw_content) > MAX_TEXT_BYTES:
            raise ValidationError(
                say("fileTooLarge", size=f"{MAX_TEXT_BYTES // (1024 * 1024)} MB")
            )
        if not version:
            raise ConflictError(say("taskFileReadBeforeSave"))

        revision = await self.revision()
        rules = await self._gitignore_rules(path, revision)
        if forge_writes.is_ignored_by_rules(path, rules):
            # Build artifacts / temporary files matched by `.gitignore` never
            # enter git version history.
            live = await self._project_live(
                "write", path=path, content=content, version=version
            )
            if live is not None:
                if live.get("error") == "conflict":
                    raise ConflictError(say("taskFileChangedReload"))
                if "version" in live and "error" not in live:
                    return {
                        "path": path,
                        "version": live["version"],
                        "source": "live",
                        "merged": False,
                        "committed": False,
                        "ignored": True,
                    }
            raise ValidationError(say("projectFileIgnoredByGitignore"))

        author = await forge_writes.commit_author(self.session, author_handle)
        final_content = content
        merged = False
        for attempt in range(2):
            head = revision if attempt == 0 else await self.revision()
            try:
                entry = await self._entry(path, head)
                blob = await self._blob(entry, self.session)
                theirs_version = content_version(blob)
                theirs_text = decode_text(blob)
                if theirs_text is None:
                    raise ValidationError(say("pathNotReadableFile"))
                exists_on_forge = True
                existing_sha = entry["sha"]
            except NotFoundError:
                exists_on_forge = False
                existing_sha = None
                theirs_version = None
                theirs_text = None

            if exists_on_forge and theirs_version != version:
                if base is None or content_version(base.encode("utf-8")) != version:
                    raise ConflictError(say("taskFileChangedReload"))
                assert theirs_text is not None
                regions = merge3.merge(base, content, theirs_text)
                combined = merge3.merged_text(regions)
                if combined is None:
                    raise ConflictError(
                        say("taskFileEditsOverlap"),
                        data={
                            "regions": [region.as_dict() for region in regions],
                            "version": theirs_version,
                            "base": theirs_text,
                        },
                    )
                final_content = combined
                merged = True
            else:
                final_content = content
                merged = False

            final_bytes = final_content.encode("utf-8")
            change = forge_writes.FileChange(
                operation="update" if exists_on_forge else "create",
                path=path,
                content=final_bytes,
                sha=existing_sha,
            )
            try:
                commit_sha = await forge_writes.commit_changes(
                    self.project_id,
                    self.session,
                    [change],
                    message=f"Update {path}" if exists_on_forge else f"Create {path}",
                    author=author,
                    release_session=self.release_session,
                )
            except ConflictError:
                if attempt == 0 and base is not None:
                    continue
                raise
            await self._sync_project_live("write", path, content=final_content)
            return {
                "path": path,
                "version": content_version(final_bytes),
                "source": "committed",
                "merged": merged,
                "committed": True,
                "commit": commit_sha,
                **({"content": final_content} if merged else {}),
            }
        raise ConflictError(say("taskFileChangedReload"))

    async def arrange_project(
        self,
        operation: str,
        path: str,
        to: str | None = None,
        *,
        author_handle: str,
    ) -> dict:
        """Create, mkdir, rename/move, or delete a file or folder directly on
        the project's official default branch, respecting `.gitignore`."""
        path = clean_path(path.strip("/"))
        target = clean_path(to.strip("/")) if to is not None else None
        revision = await self.revision()
        author = await forge_writes.commit_author(self.session, author_handle)
        entries = await self.committed_entries(revision)
        by_path = {entry["path"]: entry for entry in entries if entry["kind"] == "blob"}

        if operation in ("create", "mkdir"):
            rules = await self._gitignore_rules(path, revision)
            if forge_writes.is_ignored_by_rules(
                path, rules, is_dir=(operation == "mkdir")
            ):
                raise ValidationError(say("projectFileIgnoredByGitignore"))
            prefix = path + "/"
            if path in by_path or any(p.startswith(prefix) for p in by_path):
                raise ConflictError(say("taskFileExists"))
            file_path = f"{path}/.gitkeep" if operation == "mkdir" else path
            commit_sha = await forge_writes.commit_changes(
                self.project_id,
                self.session,
                [
                    forge_writes.FileChange(
                        operation="create", path=file_path, content=b""
                    )
                ],
                message=f"Create {path}",
                author=author,
                release_session=self.release_session,
            )
            await self._sync_project_live(operation, path)
            return {
                "path": path,
                "commit": commit_sha,
                **({"version": content_version(b"")} if operation == "create" else {}),
            }

        prefix = path + "/"
        matched = [
            entry for p, entry in by_path.items() if p == path or p.startswith(prefix)
        ]
        if not matched:
            raise NotFoundError(say("committedFileNotFound"))

        if operation == "delete":
            changes = [
                forge_writes.FileChange(
                    operation="delete", path=entry["path"], sha=entry["oid"]
                )
                for entry in matched
            ]
            commit_sha = await forge_writes.commit_changes(
                self.project_id,
                self.session,
                changes,
                message=f"Delete {path}",
                author=author,
                release_session=self.release_session,
            )
            await self._sync_project_live("delete", path)
            return {"path": path, "commit": commit_sha}

        if operation == "move":
            if not target:
                raise ValidationError(say("pathEmpty"))
            if target == path or target.startswith(prefix):
                raise ValidationError(say("taskFilePathOutside"))
            is_dir = any(p.startswith(prefix) for p in by_path)
            rules = await self._gitignore_rules(target, revision)
            if forge_writes.is_ignored_by_rules(target, rules, is_dir=is_dir):
                raise ValidationError(say("projectFileIgnoredByGitignore"))
            target_prefix = target + "/"
            if target in by_path or any(p.startswith(target_prefix) for p in by_path):
                raise ConflictError(say("taskFileExists"))
            blobs = await self.committed_blobs([entry["oid"] for entry in matched])
            changes = []
            for entry in matched:
                old_p = entry["path"]
                new_p = target + old_p[len(path) :]
                changes.append(
                    forge_writes.FileChange(
                        operation="create",
                        path=new_p,
                        content=blobs[entry["oid"]],
                        mode=entry["mode"],
                    )
                )
                changes.append(
                    forge_writes.FileChange(
                        operation="delete",
                        path=old_p,
                        sha=entry["oid"],
                        mode=entry["mode"],
                    )
                )
            commit_sha = await forge_writes.commit_changes(
                self.project_id,
                self.session,
                changes,
                message=f"Move {path} to {target}",
                author=author,
                release_session=self.release_session,
            )
            await self._sync_project_live("move", path, to=target)
            return {"path": target, "commit": commit_sha}

        raise ValidationError(say("pathEmpty"))

    async def restore_project_file(
        self, path: str, sha: str, *, author_handle: str
    ) -> dict:
        """Restore ``path`` in the project's official version to its exact
        bytes at historical commit ``sha``, creating a new commit without
        rewriting history."""
        path = clean_path(path)
        sha = sha.strip()
        if not sha or sha.startswith("-"):
            raise ValidationError(say("commitInvalid"))
        restored_bytes = await self.raw_at(path, sha)
        if restored_bytes is None:
            raise NotFoundError(say("projectFileRestoreNotFound"))
        revision = await self.revision()
        rules = await self._gitignore_rules(path, revision)
        if forge_writes.is_ignored_by_rules(path, rules):
            raise ValidationError(say("projectFileIgnoredByGitignore"))
        try:
            current_entry = await self._entry(path, revision)
            exists_now = True
            current_sha = current_entry["sha"]
        except NotFoundError:
            exists_now = False
            current_sha = None
        author = await forge_writes.commit_author(self.session, author_handle)
        commit_sha = await forge_writes.commit_changes(
            self.project_id,
            self.session,
            [
                forge_writes.FileChange(
                    operation="update" if exists_now else "create",
                    path=path,
                    content=restored_bytes,
                    sha=current_sha,
                )
            ],
            message=f"Restore {path} to {sha[:7]}",
            author=author,
            release_session=self.release_session,
        )
        decoded = decode_text(restored_bytes)
        if decoded is not None:
            await self._sync_project_live("write", path, content=decoded)
        return {
            "path": path,
            "version": content_version(restored_bytes),
            "content": decoded,
            "commit": commit_sha,
        }
