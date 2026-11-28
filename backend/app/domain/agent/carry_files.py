"""Move one conversation's Claude Code files from one room home to another.

Runs on a machine, piped to `python3 -` with a call to ``main`` appended
(`session_carry`): nothing of the backend is importable there. ``pack`` runs on
the computer the conversation was on and sends its files to the private bucket
by one presigned PUT; ``unpack`` runs on the computer the session starts on and
lays them into its room home from one presigned GET. Only a short JSON answer
comes back over the exec, whose output the connector caps. The backend uses
``repack`` itself, on a room's archive in the bucket (`session_carry`).

What moves is every piece of the conversation under the room's
`.claude/projects`: its transcript in each working directory that wrote one
(`<cwd>/<id>.jsonl`), and the directory beside each holding its subagents'
transcripts and saved tool results (`<cwd>/<id>/**`). Nothing else (`belongs`):
the seat's memory is laid out again by the platform on every turn, and a
runner's journal belongs to its machine. Each file keeps the time it was last
written, which is the order `release.carry_conversation` joins pieces in.

Neither end trusts the other. The sender reads only this conversation's files,
through directories it opened without following a link, and holds the seat's
runner off while it reads. The recipient is told by the backend which
conversation it is receiving, takes nothing else from the archive, reads no
more than a carry may hold, and lays the files down under directories it
opened the same way, all of them or none, never over a file it did not check,
while the seat's runner there is held off. Neither sends nor lays anything
down once the carry's time is up (`deadline_of`).
Neither runs on Windows, where a writer cannot be found and a link cannot be
refused (`pack`, `unpack`).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unicodedata
import urllib.request
import uuid
from pathlib import Path

# Copies of `resource_cleanup`'s names, for the same reason as there: this file
# runs with nothing of ours importable.
FOOTPRINT_ROOT = ".cheese"
SEATS_DIR = "seats"
TRANSCRIPTS_ROOT = "transcripts"
#: Where `pack` writes its archive before sending it: under the machine's own
#: platform root.
CARRY_TMP = "carry"
#: How a state directory the backend names begins (`place.machine_root`): the
#: connector expands it, and so does this program, the same way.
MACHINE_ROOT = "$HOME/${CHEESE_PROFILE_ROOT:-" + FOOTPRINT_ROOT + "}"
#: The lock a runner holds on its state directory for as long as it lives
#: (`driven.runner.Runner.claim`).
RUNNER_LOCK = "runner.lock"
#: What an archive holds besides its files' bytes, at most: tar headers and
#: gzip framing. The recipient reads no more than the cap and this.
FRAMING_BYTES = 8 * 1024 * 1024
CHUNK = 1 << 20

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW
_FILE = os.O_RDONLY | _NOFOLLOW


def deadline_of(payload: dict) -> float:
    """When, on this machine's monotonic clock, the carry this run is part of
    gives up (``budget_s`` from now, as the backend counts what is left of
    it): nothing is sent or laid down after that."""
    return time.monotonic() + float(payload["budget_s"])


def left(deadline: float) -> float:
    """The seconds left before ``deadline``; raises once there are none."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError("the carry ran out of time")
    return remaining


class TooLarge(Exception):
    """The conversation holds more than a carry takes: at least ``size``."""

    def __init__(self, size: int) -> None:
        super().__init__(size)
        self.size = size


def _profile() -> Path:
    return Path.home() / os.environ.get("CHEESE_PROFILE_ROOT", FOOTPRINT_ROOT)


def room_home(project: str, resource: str) -> Path:
    return _profile() / "home" / str(uuid.UUID(project)) / str(uuid.UUID(resource))


def _room_parts(project: str, resource: str) -> list[str]:
    return ["home", str(uuid.UUID(project)), str(uuid.UUID(resource))]


def _session(sid: str) -> str:
    """``sid`` as a conversation id: Claude Code names each by a UUID."""
    if str(uuid.UUID(sid)) != sid:
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError(f"{sid!r} is not a conversation id")
    return sid


def _name_ok(name: str) -> bool:
    """One path component that names nothing but itself."""
    return (
        bool(name) and name not in (".", "..") and not any(c in name for c in "/\\\0:")
    )


def belongs(path: str, sid: str) -> bool:
    """Whether ``path``, under a `projects` directory, is one of conversation
    ``sid``'s files: its transcript in one working directory's folder, or a
    file in the folder beside it."""
    parts = path.split("/")
    if not all(_name_ok(part) for part in parts):
        return False
    if len(parts) == 2:
        return parts[1] == f"{sid}.jsonl"
    return len(parts) >= 3 and parts[1] == sid


def _main(path: str) -> bool:
    """Whether a file of the conversation is a transcript, not a subagent's."""
    return path.count("/") == 1


def _same_name(path: str) -> str:
    """What ``path`` is on a file system that ignores case or normalisation:
    two paths with the same answer are one file there."""
    return unicodedata.normalize("NFC", path).casefold()


def _is_claude(argv0: str) -> bool:
    # The runner's own test of a Claude Code process (`runner._is_claude`).
    return (
        argv0 == "claude" or "/claude/versions/" in argv0 or argv0.endswith("/claude")
    )


def still_running(config_dir: Path) -> list[int]:
    """Claude Code processes whose config directory is ``config_dir``: the
    seat's conversation is still being written while any is there. Not on
    Windows, where a process's environment cannot be read (`pack`)."""
    marker = f"CLAUDE_CONFIG_DIR={config_dir}"
    found = []
    proc = Path("/proc")
    if proc.is_dir():
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                argv0 = (entry / "cmdline").read_bytes().split(b"\0")[0].decode()
                environ = (entry / "environ").read_bytes().split(b"\0")
            except (OSError, UnicodeDecodeError):
                continue
            if _is_claude(argv0) and marker.encode() in environ:
                found.append(int(entry.name))
        return found
    listing = subprocess.run(
        ["ps", "-axo", "pid=,comm="], capture_output=True, text=True, timeout=10
    ).stdout
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(" ")
        if not pid.isdigit() or not _is_claude(command.strip()):
            continue
        detail = subprocess.run(
            ["ps", "eww", "-p", pid, "-o", "command="],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
        if marker in detail.split():
            found.append(int(pid))
    return found


# --- directories opened without following a link -----------------------------


class _Made:
    """What one unpack made outside its staging directory, to be taken away
    again if it does not finish: each entry under a descriptor of its own."""

    def __init__(self) -> None:
        self.entries: list[tuple[int, str, bool]] = []

    def add(self, parent: int, name: str, *, link: bool = False) -> None:
        self.entries.append((os.dup(parent), name, link))

    def undo(self) -> None:
        for parent, name, link in reversed(self.entries):
            try:
                if link:
                    os.unlink(name, dir_fd=parent)
                else:
                    os.rmdir(name, dir_fd=parent)
            except OSError:
                pass  # no longer empty: something else is in it now

    def close(self) -> None:
        for parent, _name, _link in self.entries:
            os.close(parent)
        self.entries.clear()


def _open_dir(parent: int, name: str, *, create: bool = False, made=None) -> int:
    """Directory ``name`` in the directory open as ``parent``, never through a
    link: a link there is refused (the open fails), not followed. ``create``
    makes it first, readable by this account alone, and adds it to ``made``."""
    if not _name_ok(name):
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError(f"{name!r} is not a directory name")
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            if made is not None:
                made.add(parent, name)
        except FileExistsError:
            pass
    return os.open(name, _DIR, dir_fd=parent)


def _descend(start: int, parts, *, create: bool = False, made=None) -> int:
    """The directory ``parts`` below the one open as ``start``, each step
    opened by `_open_dir`; a descriptor of its own, for the caller to close."""
    current = os.dup(start)
    try:
        for part in parts:
            following = _open_dir(current, part, create=create, made=made)
            os.close(current)
            current = following
    except BaseException:
        os.close(current)
        raise
    return current


def _open_beneath(top: Path, parts, *, create: bool = False, made=None) -> int:
    """``top`` (the machine's platform root, ours) and then ``parts`` below it,
    without following a link at any of them."""
    if create:
        top.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = os.open(top, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        return _descend(root, parts, create=create, made=made)
    finally:
        os.close(root)


# --- what a carry's archive holds ---------------------------------------------


class _Hashing:
    """A file read for the archive: no more than ``size`` bytes of it, and the
    sha256 of what was read."""

    def __init__(self, source, size: int) -> None:
        self.source, self.left = source, size
        self.digest = hashlib.sha256()

    def read(self, n: int = -1) -> bytes:
        n = self.left if n is None or n < 0 else min(n, self.left)
        data = self.source.read(n)
        self.left -= len(data)
        self.digest.update(data)
        return data


class Bundle:
    """A carry's archive while it is written, into a file of its own in
    ``directory``: the files of conversation ``sid`` and their manifest. Their
    bytes together may not pass ``limit``, and each file's size is known
    before it is read, so one that would pass it is never read."""

    def __init__(self, directory: Path, sid: str, limit: int) -> None:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=directory, suffix=".tar.gz")
        self.path = Path(name)
        self._out = os.fdopen(descriptor, "wb")
        self._archive = tarfile.open(
            fileobj=self._out, mode="w:gz", format=tarfile.PAX_FORMAT
        )
        self.sid, self.limit = sid, limit
        self.manifest: list[dict] = []
        self.total = 0
        self._names: set[str] = set()

    def add(self, path: str, size: int, mtime_ns: int, source) -> None:
        if not belongs(path, self.sid) or _same_name(path) in self._names:
            # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
            raise RuntimeError(f"{path} is not one file of this conversation")
        if self.total + size > self.limit:
            raise TooLarge(self.total + size)
        self._names.add(_same_name(path))
        self.total += size
        info = tarfile.TarInfo(path)
        info.size, info.mode, info.mtime = size, 0o600, mtime_ns / 1e9
        reader = _Hashing(source, size)
        self._archive.addfile(info, reader)
        self.manifest.append(
            {
                "path": path,
                "size": size,
                "sha256": reader.digest.hexdigest(),
                "mtime_ns": mtime_ns,
            }
        )

    def resumable(self) -> bool:
        """Whether it holds a transcript the runner would resume from: one with
        something in it (`runner.transcript`)."""
        return any(_main(item["path"]) and item["size"] for item in self.manifest)

    def close(self) -> None:
        self._archive.close()
        self._out.close()

    def discard(self) -> None:
        try:
            self._archive.close()
        except (OSError, ValueError):
            pass  # a half-written archive, about to go
        self._out.close()
        self.path.unlink(missing_ok=True)


def _take(projects: int, folder: int, path: str, name: str, real_root: str, bundle):
    """Add file ``name`` of directory ``folder`` (``path`` under the projects
    directory open as ``projects``) to ``bundle``.

    A link is followed only to a file of this same conversation: Claude Code
    links a resumed conversation's subagent files to the originals in the same
    tree. That file is then opened from ``projects`` down, never through a
    link, so a link swapped in after the check leads nowhere."""
    if stat.S_ISLNK(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode):
        real = os.path.realpath(Path(real_root) / path)
        try:
            inside = Path(real).relative_to(real_root).as_posix()
        except ValueError:
            # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
            raise RuntimeError(f"{path} leads out of the room") from None
        if not belongs(inside, bundle.sid):
            # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
            raise RuntimeError(f"{path} leads to another conversation's file")
        *above, last = inside.split("/")
        parent = _descend(projects, above)
        try:
            descriptor = os.open(last, _FILE, dir_fd=parent)
        finally:
            os.close(parent)
    else:
        descriptor = os.open(name, _FILE, dir_fd=folder)
    try:
        found = os.fstat(descriptor)
        if not stat.S_ISREG(found.st_mode):
            return
        if bundle.total + found.st_size > bundle.limit:
            raise TooLarge(bundle.total + found.st_size)
        with os.fdopen(os.dup(descriptor), "rb") as source:
            bundle.add(path, found.st_size, found.st_mtime_ns, source)
    finally:
        os.close(descriptor)


def _tree(projects: int, parent: int, name: str, path: str, real_root: str, bundle):
    """Every file under directory ``name`` of ``parent``; a link to a
    directory is not one of the conversation's directories."""
    try:
        folder = _open_dir(parent, name)
    except OSError:
        return
    try:
        for entry in sorted(os.listdir(folder)):
            kind = os.stat(entry, dir_fd=folder, follow_symlinks=False).st_mode
            inner = f"{path}/{entry}"
            if stat.S_ISDIR(kind):
                _tree(projects, folder, entry, inner, real_root, bundle)
            elif stat.S_ISREG(kind) or stat.S_ISLNK(kind):
                _take(projects, folder, inner, entry, real_root, bundle)
    finally:
        os.close(folder)


def seat_projects_parts(seat: str) -> list[str]:
    """Where, under a room home, seat ``seat``'s Claude Code keeps its
    conversations (`$CLAUDE_CONFIG_DIR/projects`, `device_launch`): a directory
    of the seat's own, or, from a launch that shares the room's transcripts
    between its seats, a link to the room's (``ROOM_PROJECTS``)."""
    return [FOOTPRINT_ROOT, SEATS_DIR, seat, ".claude", "projects"]


#: The room's own conversation directory under its home: every seat's, where a
#: launch links each seat's to it, and what such seats wrote before each kept
#: its own (the runner takes a conversation it goes on with out of it).
ROOM_PROJECTS = [".claude", "projects"]


def _live(home: Path, project: str, resource: str, seat: str, bundle) -> bool:
    """The conversation's pieces in a room home that is still there, into
    ``bundle``; whether the home has any of it. Read from the seat's own
    conversation directory when it is a directory of its own, else from the
    room's: a seat linked to the room's, or one whose conversation is still
    where every seat's were kept."""
    room = _room_parts(project, resource)
    for parts in (seat_projects_parts(seat), ROOM_PROJECTS):
        try:
            projects = _open_beneath(_profile(), [*room, *parts])
        except OSError:
            # Not there, or a link (a seat sharing the room's): no directory
            # of its own to read.
            continue
        try:
            if _gather(projects, os.path.realpath(home.joinpath(*parts)), bundle):
                return True
        finally:
            os.close(projects)
    return False


def gather(projects: Path, bundle) -> bool:
    """The conversation's pieces in the `projects` directory at ``projects``,
    which is no link, into ``bundle``; whether it has any. For a config
    directory outside a room home: `headless_contract`'s carried check."""
    descriptor = os.open(projects, _DIR)
    try:
        return _gather(descriptor, os.path.realpath(projects), bundle)
    finally:
        os.close(descriptor)


def _gather(projects: int, real_root: str, bundle) -> bool:
    """`gather`, from the `projects` directory open as ``projects``, whose
    real path is ``real_root``."""
    sid = bundle.sid
    before = len(bundle.manifest)
    for cwd in sorted(os.listdir(projects)):
        if not _name_ok(cwd):
            continue
        try:
            folder = os.open(cwd, _DIR, dir_fd=projects)
        except OSError:
            continue  # a file or a link: no working directory's folder
        try:
            names = set(os.listdir(folder))
            if f"{sid}.jsonl" in names:
                path = f"{cwd}/{sid}.jsonl"
                _take(projects, folder, path, f"{sid}.jsonl", real_root, bundle)
            if sid in names:
                _tree(projects, folder, sid, f"{cwd}/{sid}", real_root, bundle)
        finally:
            os.close(folder)
    return len(bundle.manifest) > before


def from_archive(source, bundle) -> None:
    """The conversation's pieces in a room's archive of its transcripts
    (`resource_cleanup.retain_transcripts`, under `projects/`), read as a
    stream from ``source`` into ``bundle``. A link there is not followed: the
    file it named is in the archive under its own name."""
    with tarfile.open(fileobj=source, mode="r|gz") as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            if not name.startswith("projects/") or not member.isfile():
                continue
            path = name.removeprefix("projects/")
            if not belongs(path, bundle.sid):
                continue
            if bundle.total + member.size > bundle.limit:
                raise TooLarge(bundle.total + member.size)
            bundle.add(
                path, member.size, int(member.mtime * 1e9), archive.extractfile(member)
            )


def send(archive: Path, url: str, deadline: float) -> dict:
    """Send ``archive`` by one PUT to ``url`` before ``deadline``; its size
    and MD5, which the platform holds against what the bucket reports."""
    digest = hashlib.md5()  # the bucket's ETag of one PUT
    with archive.open("rb") as source:
        for block in iter(lambda: source.read(CHUNK), b""):
            digest.update(block)
    size = archive.stat().st_size
    with archive.open("rb") as source:
        request = urllib.request.Request(
            url,
            data=source,
            method="PUT",
            headers={"Content-Length": str(size), "Content-Type": "application/gzip"},
        )
        with urllib.request.urlopen(request, timeout=left(deadline)) as response:
            if response.status // 100 != 2:
                # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
                raise RuntimeError(f"bucket answered {response.status}")
    return {"size": size, "md5": digest.hexdigest()}


def _state(named: str) -> list[str]:
    """The seat's runner state directory on this machine, below its platform
    root, from the string the backend names it by
    (`machine_launcher.state_dir`)."""
    rest = named.removeprefix(MACHINE_ROOT + "/")
    parts = rest.split("/")
    if rest == named or not all(_name_ok(part) for part in parts):
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError(f"{named!r} is not a runner's state directory")
    return parts


def _hold_runner(named: str) -> int:
    """Take the lock a runner of the seat takes for as long as it lives
    (`driven.runner.Runner.claim`: ``runner.lock`` in its state directory
    ``named``), so that none runs while the conversation is read or laid
    down; a descriptor to close when done. Raises BlockingIOError while a
    runner holds it.

    A seat that never had a runner here gets its state directory made, as
    its first runner would make it, so that one starting meanwhile finds the
    lock taken rather than a lock of its own."""
    # deferred-import: this file runs on every machine, and Windows has no fcntl
    import fcntl

    state = _open_beneath(_profile(), _state(named), create=True)
    try:
        descriptor = os.open(
            RUNNER_LOCK, os.O_RDWR | os.O_CREAT | _NOFOLLOW, 0o600, dir_fd=state
        )
    finally:
        os.close(state)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _seat_config(home: Path, seat: str) -> Path:
    """The seat's Claude Code config directory in room home ``home``
    (`device_launch`): what its processes name as theirs."""
    return home / FOOTPRINT_ROOT / SEATS_DIR / seat / ".claude"


def pack(payload: dict) -> dict:
    """Send conversation ``payload["sid"]`` of a room home to the bucket.

    Refuses while the seat's runner holds its state, or a Claude Code process
    of the seat runs before or after the files are read: either would go on
    writing what is being sent. Refuses on Windows, where a Claude Code that a
    runner left behind cannot be found. A room whose home is gone (it was
    archived and cleaned up) is read from the transcripts kept when it went.
    No transcript with something in it is ``missing``: the runner would not
    resume it either."""
    sid = _session(payload["sid"])
    if sys.platform == "win32":
        return {"unfenced": True}
    project, resource = payload["project"], payload["resource"]
    home = room_home(project, resource)
    deadline = deadline_of(payload)
    seat = _seat_config(home, payload["seat"])
    try:
        held = _hold_runner(payload["state"])
    except BlockingIOError:
        return {"running": True}
    bundle = Bundle(_profile() / CARRY_TMP, sid, payload["max_bytes"])
    try:
        if still_running(seat):
            return {"running": True}
        try:
            if not _live(
                home, project, resource, payload["seat"], bundle
            ) and payload.get("room"):
                archive = (
                    _profile()
                    / TRANSCRIPTS_ROOT
                    / str(uuid.UUID(project))
                    / str(uuid.UUID(payload["room"]))
                    / (str(uuid.UUID(resource)) + ".tar.gz")
                )
                if archive.is_file():
                    with archive.open("rb") as source:
                        from_archive(source, bundle)
        except TooLarge as too_large:
            return {"too_large": too_large.size}
        bundle.close()
        if still_running(seat):
            return {"running": True}
        if not bundle.resumable():
            return {"missing": True}
        return {
            "manifest": bundle.manifest,
            "sent": send(bundle.path, payload["url"], deadline),
        }
    finally:
        os.close(held)
        bundle.discard()


def repack(source, sid: str, limit: int, directory: Path) -> Bundle:
    """The archive a carry sends, of conversation ``sid``'s files in the room
    archive read from ``source`` (`from_archive`): the backend's own way to
    bring a conversation back from the bucket. The caller sends and discards
    it; it raises `TooLarge` past ``limit``."""
    bundle = Bundle(directory, _session(sid), limit)
    try:
        from_archive(source, bundle)
        bundle.close()
    except BaseException:
        bundle.discard()
        raise
    return bundle


# --- laying a conversation down -----------------------------------------------


class _Capped(io.BufferedIOBase):
    """A stream that refuses to be read past ``limit`` bytes."""

    def __init__(self, source, limit: int) -> None:
        super().__init__()
        self.source, self.left = source, limit

    def readable(self) -> bool:
        return True

    def read(self, n: int | None = -1) -> bytes:
        # One byte past the limit at most: enough to know it was passed.
        n = self.left + 1 if n is None or n < 0 else min(n, self.left + 1)
        data = self.source.read(n)
        self.left -= len(data)
        if self.left < 0:
            # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
            raise RuntimeError("the archive holds more than a carry may")
        return data


def _download(url: str, into: int, limit: int, deadline: float) -> None:
    """The object at ``url`` into the file open as ``into``, refused once it
    passes ``limit`` bytes or ``deadline``."""
    with urllib.request.urlopen(url, timeout=left(deadline)) as response:
        if int(response.headers.get("Content-Length") or 0) > limit:
            # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
            raise RuntimeError("the archive is larger than a carry may be")
        capped = _Capped(response, limit)
        with os.fdopen(os.dup(into), "wb") as out:
            while block := capped.read(CHUNK):
                left(deadline)
                out.write(block)


def _stage(staging: int, archive: int, payload: dict, sid: str) -> list[dict]:
    """Every file of the archive open as ``archive``, each into a file of its
    own in the directory open as ``staging`` and checked against the
    manifest: which conversation, which paths, how much, and that there is a
    transcript to resume are the backend's to say, not the sender's."""
    limit = payload["max_bytes"]
    expected = {item["path"]: item for item in payload["manifest"]}
    staged: list[dict] = []
    names: set[str] = set()
    total = 0
    with (
        os.fdopen(os.dup(archive), "rb") as compressed,
        gzip.GzipFile(fileobj=compressed) as stream,
        tarfile.open(
            fileobj=_Capped(stream, limit + FRAMING_BYTES), mode="r|"
        ) as bundle,
    ):
        for member in bundle:
            path = member.name
            item = expected.get(path)
            if (
                not member.isfile()
                or not belongs(path, sid)
                or _same_name(path) in names
                or item is None
                or item["size"] != member.size
            ):
                # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
                raise RuntimeError(f"{path} is not a file of this conversation")
            names.add(_same_name(path))
            total += member.size
            if total > limit:
                # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
                raise RuntimeError("the archive holds more than a carry may")
            name = str(len(staged))
            descriptor = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
                0o600,
                dir_fd=staging,
            )
            reader = _Hashing(bundle.extractfile(member), member.size)
            with os.fdopen(descriptor, "wb") as out:
                while block := reader.read(CHUNK):
                    out.write(block)
            if reader.left or reader.digest.hexdigest() != item["sha256"]:
                # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
                raise RuntimeError(f"{path} did not arrive as it was sent")
            mtime = int(item.get("mtime_ns") or member.mtime * 1e9)
            os.utime(name, ns=(mtime, mtime), dir_fd=staging)
            staged.append({"path": path, "name": name, "size": member.size})
    if {item["path"] for item in staged} != set(expected):
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError("the archive does not hold what its manifest says")
    if not any(_main(item["path"]) and item["size"] for item in staged):
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError("the archive holds no transcript to resume")
    return staged


def _seat_projects(home: int, home_path: Path, seat: str, made: _Made) -> int:
    """The conversation directory the seat's Claude Code reads
    (`seat_projects_parts`), open: a directory of the seat's own, or the
    room's through the link a launch sharing it makes. A seat that has not
    started on this computer yet gets that link, as such a launch would make
    it; a launch that keeps each seat's own takes the conversation out of the
    room's when it goes on with it. Refused unless it is a directory inside
    the room home."""
    room_projects = _descend(home, ROOM_PROJECTS, create=True, made=made)
    os.close(room_projects)
    config = _descend(home, seat_projects_parts(seat)[:-1], create=True, made=made)
    try:
        try:
            os.stat("projects", dir_fd=config, follow_symlinks=False)
        except FileNotFoundError:
            os.symlink(home_path.joinpath(*ROOM_PROJECTS), "projects", dir_fd=config)
            made.add(config, "projects", link=True)
    finally:
        os.close(config)
    seat_path = home_path.joinpath(*seat_projects_parts(seat))
    real_home = os.path.realpath(home_path)
    try:
        inside = Path(os.path.realpath(seat_path)).relative_to(real_home)
    except ValueError:
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError("the seat's conversations lead out of its room") from None
    return _descend(home, inside.parts)


def _identity(found: os.stat_result) -> tuple[int, int, int]:
    return found.st_ino, found.st_size, found.st_mtime_ns


def _starts_with(here: int, staged: int, name: str, size: int) -> bool:
    """Whether the first ``size`` bytes of the file open as ``here`` are the
    first ``size`` of staged file ``name``."""
    arriving = os.open(name, _FILE, dir_fd=staged)
    try:
        done = 0
        while done < size:
            block = os.pread(here, min(CHUNK, size - done), done)
            if not block or os.pread(arriving, len(block), done) != block:
                return False
            done += len(block)
    finally:
        os.close(arriving)
    return True


def _same_or_longer(staged: int, name: str, folder: int, target: str, size: int):
    """How file ``target`` of ``folder``, already there, stands to the staged
    file arriving for it: ``"same"`` bytes, or what the arriving one goes on
    from (``"longer"``, the conversation went on elsewhere), with the identity
    it was compared at; None for any other file, which stays as it is."""
    found = os.stat(target, dir_fd=folder, follow_symlinks=False)
    if not stat.S_ISREG(found.st_mode) or found.st_size > size:
        return None
    here = os.open(target, _FILE, dir_fd=folder)
    try:
        if not _starts_with(here, staged, name, found.st_size):
            return None
    finally:
        os.close(here)
    return ("same" if found.st_size == size else "longer"), _identity(found)


def _plan(projects: int, staged_dir: int, staged: list[dict], sid: str, made, opened):
    """What laying each staged file down does: ``new`` where nothing is, or
    ``longer`` over a file it goes on from (`_same_or_longer`). Refuses the
    whole carry over any other file already there.

    A transcript of the conversation here in a working directory's folder no
    arriving file is for is ``retire``d when an arriving transcript holds all
    of it: the conversation went elsewhere from here, was resumed under
    another working directory, and comes back with what it had. Left beside
    the arriving one, it would be joined in twice
    (`release.carry_conversation`)."""
    plan = []
    for item in staged:
        *above, target = item["path"].split("/")
        key = tuple(above)
        if key not in opened:
            opened[key] = _descend(projects, above, create=True, made=made)
        folder = opened[key]
        try:
            os.stat(target, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            plan.append(("new", folder, target, item, None))
            continue
        standing = _same_or_longer(
            staged_dir, item["name"], folder, target, item["size"]
        )
        if standing is None:
            # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
            raise RuntimeError(f"{item['path']} is here already with other bytes")
        kind, seen = standing
        if kind == "longer":
            plan.append(("longer", folder, target, item, seen))
    arriving = {item["path"] for item in staged}
    transcripts = [item for item in staged if _main(item["path"])]
    name = f"{sid}.jsonl"
    for cwd in sorted(os.listdir(projects)):
        if not _name_ok(cwd) or f"{cwd}/{name}" in arriving:
            continue
        try:
            folder = os.open(cwd, _DIR, dir_fd=projects)
        except OSError:
            continue  # a file or a link: no working directory's folder
        opened[(cwd, name)] = folder
        try:
            os.stat(name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            continue
        for item in transcripts:
            standing = _same_or_longer(
                staged_dir, item["name"], folder, name, item["size"]
            )
            if standing is not None:
                plan.append(("retire", folder, name, item, standing[1]))
                break
    return plan


def _append_rest(here: int, staged: int, name: str, start: int) -> None:
    """Staged file ``name`` from byte ``start`` on, onto the end of the file
    open as ``here``."""
    arriving = os.open(name, _FILE, dir_fd=staged)
    try:
        os.lseek(arriving, start, os.SEEK_SET)
        while block := os.read(arriving, CHUNK):
            while block:
                block = block[os.write(here, block) :]
    finally:
        os.close(arriving)


def _publish(staged_dir: int, plan) -> None:
    """Lay the planned files down, all of them or none, while the seat's
    runner is held off (`_lay_down`).

    A new file is linked in, which fails rather than replace one that
    appeared since it was planned. A longer one is not put in place of the
    file it goes on from, which would lose whatever was written there after
    the check: only the bytes past what is there are appended to it, once it
    is found still to be the file that was compared, through a descriptor
    opened without following a link. A retired transcript is taken away last,
    once everything else is down, and only while it is the file compared.
    Whatever fails puts back what this run did: a new file unlinked, an
    appended one cut back to its length and time, a retired one linked back
    from the staging directory, where it waits until the carry is done."""
    done: list[tuple] = []
    retired: list[tuple[int, str, str, tuple]] = []
    try:
        for kind, folder, target, item, seen in plan:
            if kind == "new":
                os.link(
                    item["name"],
                    target,
                    src_dir_fd=staged_dir,
                    dst_dir_fd=folder,
                    follow_symlinks=False,
                )
                done.append(("new", folder, target))
            elif kind == "longer":
                here = os.open(
                    target, os.O_RDWR | os.O_APPEND | _NOFOLLOW, dir_fd=folder
                )
                try:
                    found = os.fstat(here)
                except BaseException:
                    os.close(here)
                    raise
                done.append(("longer", here, found))
                if _identity(found) != seen or not _starts_with(
                    here, staged_dir, item["name"], found.st_size
                ):
                    # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
                    raise RuntimeError(f"{item['path']} changed while it was laid down")
                _append_rest(here, staged_dir, item["name"], found.st_size)
                written = os.stat(item["name"], dir_fd=staged_dir).st_mtime_ns
                os.utime(here, ns=(written, written))
            else:
                kept = f"retired-{len(retired)}"
                os.link(
                    target,
                    kept,
                    src_dir_fd=folder,
                    dst_dir_fd=staged_dir,
                    follow_symlinks=False,
                )
                retired.append((folder, target, kept, seen))
        for _folder, target, kept, seen in retired:
            if _identity(os.stat(kept, dir_fd=staged_dir)) != seen:
                # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
                raise RuntimeError(f"{target} changed while it was laid down")
        for folder, target, kept, _seen in retired:
            os.unlink(target, dir_fd=folder)
            done.append(("retired", folder, target, kept))
    except BaseException:
        for entry in reversed(done):
            if entry[0] == "new":
                os.unlink(entry[2], dir_fd=entry[1])
            elif entry[0] == "longer":
                _kind, here, found = entry
                os.ftruncate(here, found.st_size)
                os.utime(here, ns=(found.st_atime_ns, found.st_mtime_ns))
            else:
                _kind, folder, target, kept = entry
                os.link(
                    kept,
                    target,
                    src_dir_fd=staged_dir,
                    dst_dir_fd=folder,
                    follow_symlinks=False,
                )
        raise
    finally:
        for entry in done:
            if entry[0] == "longer":
                os.close(entry[1])


def _lay_down(home, home_path, platform, payload, sid, made, opened) -> list[dict]:
    """`unpack`'s work, in a staging directory of the room home's platform
    directory (open as ``platform``): on the same file system as the files it
    is laid down beside, so a file is linked into place, never copied.

    Everything is fetched and checked before the seat's runner lock is taken
    (`_hold_runner`); what is there is compared, and the files laid down,
    while it is held and no Claude Code of the seat runs, and not once the
    carry's time is up: by then the backend has started the session without
    them."""
    deadline = deadline_of(payload)
    staging_name = f"carry-{uuid.uuid4().hex}"
    os.mkdir(staging_name, 0o700, dir_fd=platform)
    staging = os.open(staging_name, _DIR, dir_fd=platform)
    projects = None
    try:
        archive = os.open(
            "archive",
            os.O_RDWR | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
            0o600,
            dir_fd=staging,
        )
        try:
            _download(
                payload["url"], archive, payload["max_bytes"] + FRAMING_BYTES, deadline
            )
            os.lseek(archive, 0, os.SEEK_SET)
            staged = _stage(staging, archive, payload, sid)
        finally:
            os.close(archive)
        try:
            held = _hold_runner(payload["state"])
        except BlockingIOError:
            # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
            raise RuntimeError("the seat's runner is running here") from None
        try:
            if still_running(_seat_config(home_path, payload["seat"])):
                # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
                raise RuntimeError("a Claude Code of the seat is running here")
            projects = _seat_projects(home, home_path, payload["seat"], made)
            plan = _plan(projects, staging, staged, sid, made, opened)
            left(deadline)
            _publish(staging, plan)
        finally:
            os.close(held)
        return staged
    finally:
        for folder in opened.values():
            os.close(folder)
        opened.clear()
        if projects is not None:
            os.close(projects)
        for name in os.listdir(staging):
            os.unlink(name, dir_fd=staging)
        os.close(staging)
        os.rmdir(staging_name, dir_fd=platform)


def unpack(payload: dict) -> dict:
    """Lay conversation ``payload["sid"]``, as the bucket holds it, into the
    seat's conversation directory in this room home (`_seat_projects`).

    Everything is read into a staging directory and checked first (`_stage`),
    then laid down all at once (`_publish`), readable by this account alone.
    A file already there stays as it is unless the arriving one goes on from
    it: one with other bytes is a conversation this machine already has, and
    refuses the carry. So does the seat's runner, or a Claude Code of the
    seat, running here (`_lay_down`)."""
    sid = _session(payload["sid"])
    if sys.platform == "win32":
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError("a conversation is not laid down on Windows")
    if not _name_ok(payload["seat"]):
        # i18n-exempt: runs on the machine; a carry's reason, for the backend's log
        raise RuntimeError(f"{payload['seat']!r} is not a seat")
    home_path = room_home(payload["project"], payload["resource"])
    made = _Made()
    opened: dict = {}
    try:
        home = _open_beneath(
            _profile(),
            _room_parts(payload["project"], payload["resource"]),
            create=True,
            made=made,
        )
        try:
            platform = _descend(home, [FOOTPRINT_ROOT], create=True, made=made)
            try:
                staged = _lay_down(
                    home, home_path, platform, payload, sid, made, opened
                )
            finally:
                os.close(platform)
        finally:
            os.close(home)
    except BaseException:
        made.undo()
        raise
    finally:
        made.close()
    return {"placed": len(staged)}


def main(payload: dict) -> None:
    action = {"pack": pack, "unpack": unpack}[payload["action"]]
    print(json.dumps(action(payload)))
