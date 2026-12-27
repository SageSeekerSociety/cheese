"""Lay a conversation the platform rebuilt into this seat's config directory.

A session that starts away from its conversation is handed it as the platform
rebuilt it from its own record (`agent.session_restore`): a URL to a gzip tar
of ``main.jsonl`` and ``subagents/agent-<id>.jsonl`` with their ``.meta.json``,
its sha256 and its size. Before Claude Code starts, the runner fetches it,
checks it is what it was told, and lays it where the build resumes it from:
``$CLAUDE_CONFIG_DIR/projects/<cwd's directory>/<id>.jsonl`` and the
``<id>/subagents/`` beside it, every record naming this runner's cwd. Whatever
of that conversation this config directory held before (an older stay here)
goes to a backup under the runner's state directory first, so the build sees
the platform's conversation and only it.

It is all or nothing: the files are written into a directory beside where
they go and renamed into place, and a step that fails puts the old copy back.
Files are read and written by this account alone, and nothing is followed
through a link. Standard library only, and no POSIX-only call: this module
travels in the runner archive, Windows included.
"""

import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import time
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

#: A copy of `session_restore.MAX_BYTES`: this module travels in the runner
#: archive. The most the rebuilt files may hold together, and the most the
#: download may be.
MAX_BYTES = 256 * 1024 * 1024
#: How long the download may stall before it is given up.
FETCH_TIMEOUT_S = 60.0
#: Where in the runner's state directory a replaced copy is kept.
BACKUP_DIR = "restored-over"
CHUNK = 1 << 20

_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)
_BINARY = getattr(os, "O_BINARY", 0)
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_MEMBER = re.compile(
    r"main\.jsonl|subagents/agent-[A-Za-z0-9_-]{1,128}\.(?:jsonl|meta\.json)"
)


class Refused(Exception):
    """The restore was not laid down; its message says why."""


@dataclass(frozen=True, slots=True)
class Restore:
    """Where the rebuilt conversation is, and what it has to be."""

    url: str
    sha256: str
    size: int


def project_dir(config: Path, cwd: str) -> Path:
    """Where the pinned build keeps the transcripts of sessions started at
    ``cwd``. A copy of `remote_execution.release.project_dir`, which
    `headless_contract.py` holds to the build: this module travels without
    it."""
    units = memoryview(cwd.encode("utf-16-le")).cast("H")
    name = "".join(
        chr(unit) if chr(unit).isascii() and chr(unit).isalnum() else "-"
        for unit in units
    )
    if len(name) > 200:
        digest = 0
        for unit in units:
            digest = (digest * 31 + unit) & 0xFFFFFFFF
        digest = abs(digest - (1 << 32) if digest >= 1 << 31 else digest)
        spelled = ""
        while True:
            digest, digit = divmod(digest, 36)
            spelled = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + spelled
            if not digest:
                break
        name = f"{name[:200]}-{spelled}"
    return config / "projects" / name


def fetch(restore: Restore) -> bytes:
    """The rebuilt conversation, checked to be ``restore.size`` bytes with
    ``restore.sha256``."""
    if not 0 < restore.size <= MAX_BYTES:
        # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
        raise Refused(f"a restore of {restore.size} bytes")
    digest = hashlib.sha256()
    body = io.BytesIO()
    with urllib.request.urlopen(restore.url, timeout=FETCH_TIMEOUT_S) as response:
        while chunk := response.read(min(CHUNK, restore.size + 1 - body.tell())):
            body.write(chunk)
            digest.update(chunk)
            if body.tell() > restore.size:
                # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
                raise Refused("the restore is larger than it was said to be")
    if body.tell() != restore.size or digest.hexdigest() != restore.sha256:
        # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
        raise Refused("the restore did not arrive as it was sent")
    return body.getvalue()


def _files(archive: bytes, cwd: str) -> dict[str, bytes]:
    """The archive's files by name, each transcript record naming ``cwd``.
    Only the names a rebuild writes, regular files, within ``MAX_BYTES``."""
    files: dict[str, bytes] = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as packed:
        for member in packed:
            if not member.isfile() or not _MEMBER.fullmatch(member.name):
                # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
                raise Refused(f"the restore holds {member.name!r}")
            if member.name in files:
                # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
                raise Refused(f"the restore holds {member.name!r} twice")
            total += member.size
            if total > MAX_BYTES:
                # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
                raise Refused("the restore unpacks past its bound")
            source = packed.extractfile(member)
            assert source is not None
            body = source.read(member.size + 1)
            if len(body) != member.size:
                # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
                raise Refused(f"{member.name!r} is not the size it says")
            if member.name.endswith(".jsonl"):
                lines = [json.loads(line) for line in body.splitlines() if line.strip()]
                if not all(isinstance(line, dict) for line in lines):
                    # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
                    raise Refused(f"{member.name!r} holds a line that is no record")
                body = "".join(
                    json.dumps({**line, "cwd": cwd}, ensure_ascii=False) + "\n"
                    for line in lines
                ).encode()
            else:
                json.loads(body)
            files[member.name] = body
    if "main.jsonl" not in files:
        # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
        raise Refused("the restore holds no transcript")
    return files


def _plain(path: Path, root: Path) -> bool:
    """Whether ``path`` is ``root`` or below it with no link at any level."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    current = root
    for part in ("", *relative.parts):
        current = current / part if part else current
        if current.is_symlink() or part == "..":
            return False
    return True


def _directory(path: Path) -> None:
    path.mkdir(mode=0o700)
    # A umask may have narrowed it; nothing widens it.
    os.chmod(path, 0o700)


def _write(path: Path, body: bytes) -> None:
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NO_FOLLOW | _BINARY, 0o600
    )
    with os.fdopen(descriptor, "wb") as out:
        out.write(body)


def _pieces(projects: Path, session_id: str) -> list[Path]:
    """What this config directory holds of the conversation, under whichever
    cwd's directory wrote it: its transcripts and its own directories."""
    return sorted(
        piece
        for pattern in (f"*/{session_id}.jsonl", f"*/{session_id}")
        for piece in projects.glob(pattern)
        if piece.parent.parent == projects and (piece.is_file() or piece.is_dir())
    )


def lay_down(
    restore: Restore, *, config: Path, session_id: str, cwd: str, state: Path
) -> None:
    """Lay ``restore`` down as conversation ``session_id`` in config
    directory ``config``, under the directory the build keeps for ``cwd``,
    replacing whatever of it was there, which is kept under ``state``. Raises
    `Refused`, or what the download raised, with nothing changed."""
    if not _SESSION.fullmatch(session_id):
        # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
        raise Refused(f"a conversation named {session_id!r}")
    files = _files(fetch(restore), cwd)
    projects = config / "projects"
    if not projects.exists():
        projects.mkdir(mode=0o700, parents=True)
    destination = project_dir(config, cwd)
    if not _plain(projects, config) or not _plain(destination, config):
        # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
        raise Refused("the seat's transcripts are behind a link")
    # Written beside where it goes, on the same filesystem, and renamed in;
    # outside ``projects``, where nothing takes it for a conversation.
    scratch = config / f".restore-{uuid.uuid4().hex}"
    _directory(scratch)
    try:
        _write(scratch / f"{session_id}.jsonl", files.pop("main.jsonl"))
        if files:
            _directory(scratch / session_id)
            _directory(scratch / session_id / "subagents")
            for name, body in files.items():
                _write(scratch / session_id / name, body)
        backup = state / BACKUP_DIR / f"{session_id}-{time.time_ns()}"
        moved: list[tuple[Path, Path]] = []
        placed: list[Path] = []
        try:
            for piece in _pieces(projects, session_id):
                if not _plain(piece, projects):
                    # i18n-exempt: runs on the machine; why a restore was refused, for the runner's log
                    raise Refused(f"{piece} is a link")
                kept = backup / piece.parent.name / piece.name
                kept.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.move(str(piece), str(kept))
                moved.append((kept, piece))
            if not destination.exists():
                _directory(destination)
            for name in (session_id, f"{session_id}.jsonl"):
                if (scratch / name).exists():
                    os.replace(scratch / name, destination / name)
                    placed.append(destination / name)
        except BaseException:
            for path in placed:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink()
            for kept, piece in reversed(moved):
                shutil.move(str(kept), str(piece))
            raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
