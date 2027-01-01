"""Direct commits to a project's official default branch on its forge, plus
`.gitignore` filtering so build outputs and temporary files never pollute
project version history.

Layer 3 (`app.domain.repository`): reads only `project.forge`, `repository.identity`,
and `core`. Both Forgejo and GitHub App bindings are supported atomically:
- Forgejo uses `/contents/{path}` for single-file create/update/delete and
  `POST /contents` for atomic multi-file moves and folder deletes.
- GitHub App uses the Git Data API (`/git/blobs`, `/git/trees`, `/git/commits`,
  `/git/refs/heads/{branch}` with `force: false`), which is atomic for every
  operation and rejects concurrent non-fast-forward updates with 422.
"""

from __future__ import annotations

import base64
import logging
import os
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, GatewayUnavailableError, ValidationError
from app.core.sentences import say
from app.domain.project.forge import (
    binding_for_project,
    default_branch,
    repository_data,
    repository_write,
)
from app.domain.repository.identity import (
    GitIdentity,
    platform_identity,
    resolve_for_handle,
)

logger = logging.getLogger(__name__)

_GITIGNORE = ".gitignore"


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }


def gitignore_ancestors(path: str) -> list[str]:
    """Every `.gitignore` path that can match ``path``, from the repository
    root down to ``path``'s own folder."""
    parts = [p for p in path.split("/") if p]
    if not parts:
        return [_GITIGNORE]
    candidates = [_GITIGNORE]
    for index in range(1, len(parts)):
        candidates.append("/".join(parts[:index]) + "/" + _GITIGNORE)
    return candidates


def is_ignored_by_rules(
    path: str, rules_by_gitignore: dict[str, bytes], *, is_dir: bool = False
) -> bool:
    """Whether git ignores ``path`` under ``rules_by_gitignore`` (mapping each
    `.gitignore` relative path to its raw bytes).

    Git itself decides (`git check-ignore --no-index`), never a hand-rolled
    glob matcher: negation rules (`!`), directory-only rules (`dist/`), nested
    `.gitignore` precedence and comments match git byte for byte.
    """
    if not rules_by_gitignore:
        return False
    clean = path.strip("/")
    if not clean:
        return False
    # `.gitignore` itself is configuration, not a build artifact.
    if clean.rsplit("/", 1)[-1] == _GITIGNORE:
        return False
    probe = clean + "/" if is_dir else clean
    env = _git_env()
    with tempfile.TemporaryDirectory(prefix="cheese-ignore-") as temporary:
        root = Path(temporary)
        init = subprocess.run(
            ["git", "-C", temporary, "init", "-q"],
            capture_output=True,
            env=env,
            timeout=30,
            check=False,
        )
        if init.returncode != 0:
            logger.warning("gitignore scratch init failed: %s", init.stderr.decode())
            return False
        for rel, content in rules_by_gitignore.items():
            target = (root / rel).resolve()
            try:
                target.relative_to(root.resolve())
            except ValueError:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        result = subprocess.run(
            ["git", "-C", temporary, "check-ignore", "--no-index", "--stdin", "-z"],
            input=probe.encode("utf-8") + b"\0",
            capture_output=True,
            env=env,
            timeout=30,
            check=False,
        )
    # 0: matched an ignore rule; 1: not ignored; anything else is git failing.
    return result.returncode == 0


@dataclass(frozen=True, slots=True)
class FileChange:
    """One file mutation in a commit to the default branch."""

    operation: str  # "create" | "update" | "delete"
    path: str
    content: bytes | None = None
    sha: str | None = None
    mode: str = "100644"


async def commit_author(session: AsyncSession, handle: str) -> GitIdentity:
    """The git author for a person's direct edit to a project file."""
    resolved = await resolve_for_handle(session, handle)
    return resolved or platform_identity(handle)


async def commit_changes(
    project_id: uuid.UUID,
    session: AsyncSession,
    changes: list[FileChange],
    *,
    message: str,
    author: GitIdentity,
    branch: str | None = None,
    release_session: bool = False,
) -> str:
    """Commit ``changes`` atomically to ``project_id``'s default branch.

    Returns the new commit SHA. Raises ``ConflictError`` when the branch or
    target blob moved concurrently so callers can retry or 3-way merge.
    """
    if not changes:
        raise ValidationError(say("pathEmpty"))
    binding = await binding_for_project(project_id, session)
    if binding is None:
        raise GatewayUnavailableError(say("forgeNoRepository"))
    target_branch = branch or await default_branch(project_id, session)
    if binding.kind == "github_app":
        return await _commit_github(
            project_id,
            session,
            target_branch,
            changes,
            message=message,
            author=author,
            release_session=release_session,
        )
    if binding.kind == "forgejo":
        return await _commit_forgejo(
            project_id,
            session,
            target_branch,
            changes,
            message=message,
            author=author,
            release_session=release_session,
        )
    raise GatewayUnavailableError(say("forgeKindUnknown"))


async def _commit_forgejo(
    project_id: uuid.UUID,
    session: AsyncSession,
    branch: str,
    changes: list[FileChange],
    *,
    message: str,
    author: GitIdentity,
    release_session: bool,
) -> str:
    author_obj = {"name": author.name, "email": author.email}
    if len(changes) == 1:
        one = changes[0]
        encoded_path = quote(one.path, safe="/")
        payload: dict[str, Any] = {
            "branch": branch,
            "message": message,
            "author": author_obj,
            "committer": author_obj,
        }
        if one.operation == "create":
            payload["content"] = base64.b64encode(one.content or b"").decode()
            method = "POST"
        elif one.operation == "update":
            if not one.sha:
                raise ConflictError(say("taskFileChangedReload"))
            payload["content"] = base64.b64encode(one.content or b"").decode()
            payload["sha"] = one.sha
            method = "PUT"
        elif one.operation == "delete":
            if not one.sha:
                raise ConflictError(say("taskFileChangedReload"))
            payload["sha"] = one.sha
            method = "DELETE"
        else:
            # i18n-exempt: internal FileChange.operation enum guard
            raise ValueError(f"Unknown forge change operation: {one.operation}")
        status, body = await repository_write(
            project_id,
            session,
            method,
            f"/contents/{encoded_path}",
            payload=payload,
            release_session=release_session,
        )
        if status in (404, 409, 422):
            raise ConflictError(say("taskFileChangedReload"))
        return str(((body or {}).get("commit") or {}).get("sha") or "")

    files_payload: list[dict[str, Any]] = []
    for change in changes:
        item: dict[str, Any] = {
            "operation": change.operation,
            "path": change.path,
        }
        if change.operation in ("create", "update"):
            item["content"] = base64.b64encode(change.content or b"").decode()
        if change.operation in ("update", "delete"):
            if not change.sha:
                raise ConflictError(say("taskFileChangedReload"))
            item["sha"] = change.sha
        files_payload.append(item)
    status, body = await repository_write(
        project_id,
        session,
        "POST",
        "/contents",
        payload={
            "branch": branch,
            "message": message,
            "author": author_obj,
            "committer": author_obj,
            "files": files_payload,
        },
        release_session=release_session,
    )
    if status in (404, 409, 422):
        raise ConflictError(say("taskFileChangedReload"))
    return str(((body or {}).get("commit") or {}).get("sha") or "")


async def _commit_github(
    project_id: uuid.UUID,
    session: AsyncSession,
    branch: str,
    changes: list[FileChange],
    *,
    message: str,
    author: GitIdentity,
    release_session: bool,
) -> str:
    ref_path = f"/git/ref/heads/{quote(branch, safe='/')}"
    ref_data = await repository_data(
        project_id, session, ref_path, release_session=release_session
    )
    if not ref_data or not (ref_data.get("object") or {}).get("sha"):
        raise GatewayUnavailableError(say("forgeNoDefaultBranch"))
    head_sha = str(ref_data["object"]["sha"])
    commit_data = await repository_data(
        project_id,
        session,
        f"/git/commits/{quote(head_sha, safe='')}",
        release_session=release_session,
    )
    if not commit_data or not (commit_data.get("tree") or {}).get("sha"):
        raise GatewayUnavailableError(say("forgeReadFailed", status=502))
    base_tree_sha = str(commit_data["tree"]["sha"])

    tree_entries: list[dict[str, Any]] = []
    for change in changes:
        if change.operation == "delete":
            tree_entries.append(
                {
                    "path": change.path,
                    "mode": change.mode,
                    "type": "blob",
                    "sha": None,
                }
            )
            continue
        blob_status, blob_body = await repository_write(
            project_id,
            session,
            "POST",
            "/git/blobs",
            payload={
                "content": base64.b64encode(change.content or b"").decode(),
                "encoding": "base64",
            },
            release_session=release_session,
        )
        if blob_status in (404, 409, 422) or not (blob_body or {}).get("sha"):
            raise ConflictError(say("taskFileChangedReload"))
        tree_entries.append(
            {
                "path": change.path,
                "mode": change.mode,
                "type": "blob",
                "sha": str(blob_body["sha"]),
            }
        )

    tree_status, tree_body = await repository_write(
        project_id,
        session,
        "POST",
        "/git/trees",
        payload={"base_tree": base_tree_sha, "tree": tree_entries},
        release_session=release_session,
    )
    if tree_status in (404, 409, 422) or not (tree_body or {}).get("sha"):
        raise ConflictError(say("taskFileChangedReload"))

    commit_status, commit_body = await repository_write(
        project_id,
        session,
        "POST",
        "/git/commits",
        payload={
            "message": message,
            "tree": str(tree_body["sha"]),
            "parents": [head_sha],
            "author": {"name": author.name, "email": author.email},
        },
        release_session=release_session,
    )
    if commit_status in (404, 409, 422) or not (commit_body or {}).get("sha"):
        raise ConflictError(say("taskFileChangedReload"))
    new_sha = str(commit_body["sha"])

    patch_status, _ = await repository_write(
        project_id,
        session,
        "PATCH",
        f"/git/refs/heads/{quote(branch, safe='/')}",
        payload={"sha": new_sha, "force": False},
        release_session=release_session,
    )
    if patch_status in (404, 409, 422):
        raise ConflictError(say("taskFileChangedReload"))
    return new_sha
