"""Carry a conversation to the computer its session now starts on.

When a session starts away from its conversation (`session_move.host_move`),
the channel asks this module to bring the conversation along before it records
the new place. The computer it was on packs that conversation's files and sends
them to the private bucket through a presigned URL; the bucket is checked to
hold them as sent, and they are copied to a key the sender has no URL for
(`_carry`); the computer it starts on fetches that copy, checks every file
against the manifest, and lays them into its room home (`carry_files`). The
start then resumes the conversation as it would have on the old computer:
`release.carry_conversation` joins pieces written under other working
directories once the executor client starts.

The bytes never pass through an exec's output, which the connector caps at
1 MiB per stream, and pass through the backend only when the computer it was
on no longer has them: a room's home that was archived and cleaned up there
long enough ago that its local copy expired too. The room's archive in the
bucket still holds them (`device_storage.transcripts_key`), and the backend
takes this conversation's files out of it itself (`_from_room_archive`). The
copy is kept: it is a trace of the agent's work, and every agent trace is kept
(#4398).

Whatever stops the carry ends in the same place: the conversation is ended and
the room is told why (`session_move.end_moved`). The turn never waits for a
computer that is away: one that is not connected now is a new conversation now.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import tempfile
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.storage import private_storage
from app.domain.agent import carry_files
from app.domain.agent.device_storage import transcripts_key
from app.domain.agent.harness import SessionRef
from app.domain.agent.machine_launcher import state_dir
from app.domain.agent.place import seat_key, seat_name
from app.domain.topic.models import RoomCleanup

logger = logging.getLogger(__name__)

#: The most a conversation may hold, all its files together, to be carried.
#: Until the sizes conversations reach are measured, a bound that keeps the
#: first turn after a move within a minute on a member's uplink.
CARRY_MAX_BYTES = 256 * 1024 * 1024
#: How long the whole carry may hold the turn's start: past it the session
#: starts a new conversation instead. Every step gets what is left of it: an
#: exec on a machine, the URLs it is handed, the backend's own reading.
CARRY_TIMEOUT_S = 300.0
#: How much sooner than the backend a machine gives up laying files down or
#: sending them: more than it takes the exec to reach the machine and start,
#: so nothing is laid down after the backend has started the session anew.
MACHINE_MARGIN_S = 10.0
#: Where in the private bucket carried conversations are kept, for good.
KEY_PREFIX = "carry"

#: Why a conversation was not carried, as `session_move` words it.
OFFLINE = "offline"
TOO_LARGE = "too_large"
NOT_ALLOWED = "not_allowed"
FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Where:
    """One end of a carry: a session host and the room generation there."""

    device: str
    resource: str


def exposure_allows(origin: str, target: str) -> bool:
    """Whether a conversation on ``origin`` may be read on ``target`` without
    anyone new reading it: onto the deployment's session host, which is
    trusted with every member's content kept to its own seat, from anywhere;
    and within one computer, as when a room is reopened in a new generation.
    Never onto anyone's own computer from another: what a session was given on
    a computer is not whoever reads the next one's to read, and who enrolled
    which computer says nothing about who reads its disk."""
    return target == settings.agent_session_device_id or target == origin


async def archived_on(
    db: AsyncSession, room_id: uuid.UUID, resource: str
) -> str | None:
    """The computer whose transcripts of room generation ``resource`` the
    private bucket holds (`room_cleanup.retire`, ``sent``), or None when it
    holds none: the one that wrote that archive, which is whose conversations
    are in it."""
    operations = await db.scalars(
        select(RoomCleanup).where(
            RoomCleanup.topic_id == room_id,
            RoomCleanup.resource_id == uuid.UUID(resource),
        )
    )
    for operation in operations:
        for entry in operation.resources or ():
            if entry.get("resource_id") == resource and entry.get("sent"):
                return entry.get("device_id")
    return None


async def carry(
    hub,
    session: SessionRef,
    token: str,
    *,
    origin: Where,
    target: Where,
    agent: str,
    archived_by: str | None = None,
) -> str | None:
    """Bring conversation ``token`` from ``origin`` to ``target``: None once
    it is there, else why it is not (``OFFLINE``, ``TOO_LARGE``, ``FAILED``).
    ``agent`` is whose seat wrote it: a process still running there refuses.
    ``archived_by`` is the computer whose archive of the origin's generation
    the bucket holds (``archived_on``): taken from only when that is the
    origin, so the conversation carried is the one the origin held."""
    if not hub.is_online(origin.device):
        return OFFLINE
    deadline = time.monotonic() + CARRY_TIMEOUT_S
    try:
        return await asyncio.wait_for(
            _carry(
                hub,
                session,
                token,
                origin=origin,
                target=target,
                agent=agent,
                archived_by=archived_by,
                deadline=deadline,
            ),
            CARRY_TIMEOUT_S,
        )
    except Exception:  # every failure is the same new conversation, and logged
        logger.exception(
            "session_carry_failed topic=%s seat=%s", session.conversation_id, agent
        )
        return FAILED


def _left(deadline: float) -> float:
    """Seconds left of the carry that ends at ``deadline``; raises once there
    are none."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _ttl(deadline: float) -> int:
    """How long a URL handed out now stays good: no longer than the carry."""
    return math.ceil(_left(deadline))


async def _carry(
    hub,
    session: SessionRef,
    token: str,
    *,
    origin: Where,
    target: Where,
    agent: str,
    archived_by: str | None,
    deadline: float,
) -> str | None:
    """The carry itself. What the computer it was on sends goes to ``sent``,
    the one key it is handed a URL for; once the bucket is found to hold it
    as reported, and no larger than a carry may be, it is copied to ``key``
    on condition it is still that object, and the computer it starts on is
    handed only ``key``. A sender that writes ``sent`` again, during the
    little time its URL is good, reaches neither the receiver nor the copy
    kept for good."""
    bucket = private_storage()
    named = (
        f"{KEY_PREFIX}/{session.project_id}/{session.conversation_id}/"
        f"{session.agent_handle}/{token}/{uuid.uuid4()}"
    )
    sent_key, key = f"{named}.sent.tar.gz", f"{named}.tar.gz"
    seat = seat_key(agent, session.inner_id)
    packed = await _run(
        hub,
        origin.device,
        {
            "action": "pack",
            "project": str(session.project_id),
            "resource": origin.resource,
            "room": str(session.topic_id),
            "seat": seat_name(seat),
            # Whose runner lock holds the seat off while it is read.
            "state": state_dir(
                session.project_id, origin.resource, session.harness, seat
            ),
            "sid": token,
            "max_bytes": CARRY_MAX_BYTES,
            "url": await bucket.presign(sent_key, "put_object", _ttl(deadline)),
        },
        deadline,
    )
    if packed.get("missing") and archived_by == origin.device:
        packed = (
            await _from_room_archive(
                bucket, session, origin.resource, token, sent_key, deadline
            )
            or packed
        )
    if packed.get("too_large"):
        logger.info(
            "session_carry_too_large topic=%s seat=%s bytes=%s",
            session.conversation_id,
            agent,
            packed["too_large"],
        )
        return TOO_LARGE
    if "manifest" not in packed:
        # Still being written by a process of the seat, or not on that
        # computer at all.
        logger.info(
            "session_carry_refused topic=%s seat=%s answer=%s",
            session.conversation_id,
            agent,
            packed,
        )
        return FAILED
    sent = packed["sent"]
    try:
        if (
            sent["size"] > CARRY_MAX_BYTES + carry_files.FRAMING_BYTES
            or await bucket.stat(sent_key) != (sent["size"], sent["md5"])
            or not await bucket.copy(sent_key, key, etag=sent["md5"])
        ):
            # i18n-exempt: a carry's reason, for the log; the room is told in its own words
            raise RuntimeError(f"the bucket does not hold {sent_key} as it was sent")
    finally:
        # Only the copy is a trace of the carry; what was sent is not kept.
        await bucket.delete(sent_key)
    await _run(
        hub,
        target.device,
        {
            "action": "unpack",
            "project": str(session.project_id),
            "resource": target.resource,
            # Which conversation it is, and whose: the backend's to say. The
            # computer that sent it chose the archive and its manifest.
            "sid": token,
            "seat": seat_name(seat),
            # Whose runner lock holds the seat off while it is laid down.
            "state": state_dir(
                session.project_id, target.resource, session.harness, seat
            ),
            "max_bytes": CARRY_MAX_BYTES,
            "manifest": packed["manifest"],
            "url": await bucket.presign(key, "get_object", _ttl(deadline)),
        },
        deadline,
    )
    logger.info(
        "session_carried topic=%s seat=%s files=%d bytes=%d key=%s",
        session.conversation_id,
        agent,
        len(packed["manifest"]),
        sent["size"],
        key,
    )
    return None


async def _from_room_archive(
    bucket, session: SessionRef, resource: str, token: str, key: str, deadline: float
) -> dict | None:
    """Conversation ``token``, from the archive the bucket keeps of room
    generation ``resource`` (`room_cleanup.retire`), sent to ``key`` as `pack`
    would have sent it: what `pack` answers, or None when the bucket holds no
    archive of that generation. Only this conversation's files are taken out
    of it, read as a stream, and no more than a carry may hold.

    The reading runs in a thread, which stops between one read and the next
    once its caller is gone, the carry having run out of time or been
    cancelled, or once ``deadline`` passes."""
    archive = transcripts_key(session.project_id, session.topic_id, resource)
    stored = await bucket.stat(archive)
    if stored is None:
        return None
    url = await bucket.presign(archive, "get_object", _ttl(deadline))
    sent_to = await bucket.presign(key, "put_object", _ttl(deadline))
    stop = threading.Event()
    try:
        return await asyncio.to_thread(
            _repack, url, stored, token, sent_to, stop, deadline
        )
    finally:
        stop.set()


class _Stopped(Exception):
    """The caller of `_repack` is gone, or the carry's time is up."""


class _Read:
    """A stream as it is read, refused once ``stop`` is set or ``deadline``
    passes: how many bytes, and their MD5, which the bucket gives an object
    written in one PUT as its ETag."""

    def __init__(self, source, stop: threading.Event, deadline: float) -> None:
        self.source, self.size = source, 0
        self.stop, self.deadline = stop, deadline
        self.digest = hashlib.md5()

    def read(self, n: int = -1) -> bytes:
        if self.stop.is_set() or time.monotonic() >= self.deadline:
            raise _Stopped
        data = self.source.read(n)
        self.size += len(data)
        self.digest.update(data)
        return data

    def rest(self) -> None:
        for _ in iter(lambda: self.read(carry_files.CHUNK), b""):
            pass


def _repack(
    url: str,
    stored: tuple[int, str],
    token: str,
    sent_to: str,
    stop: threading.Event,
    deadline: float,
) -> dict:
    """`_from_room_archive`'s reading and sending, off the event loop: the
    room archive at ``url``, checked to be the object the bucket holds
    (``stored``, its size and ETag) the way `device_storage.transcripts_kept`
    checks one; this conversation's archive made from it is sent by one PUT
    to ``sent_to``, as a computer sends its own (`carry_files.send`). Every
    read, of either, first asks whether to go on (`_Read`), and no call to
    the bucket waits past ``deadline``."""
    # Not through a proxy the environment names: the bucket client does not
    # use one either.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryDirectory() as scratch:
        with opener.open(url, timeout=_left(deadline)) as response:
            read = _Read(response, stop, deadline)
            try:
                bundle = carry_files.repack(read, token, CARRY_MAX_BYTES, Path(scratch))
            except carry_files.TooLarge as too_large:
                return {"too_large": too_large.size}
            read.rest()
        if (read.size, read.digest.hexdigest()) != stored:
            # i18n-exempt: a carry's reason, for the log; the room is told in its own words
            raise RuntimeError(
                "the room's archive did not arrive as the bucket holds it"
            )
        if not bundle.resumable():
            return {"missing": True}
        size = bundle.path.stat().st_size
        with bundle.path.open("rb") as made:
            measured = _Read(made, stop, deadline)
            measured.rest()
        with bundle.path.open("rb") as made:
            request = urllib.request.Request(
                sent_to,
                data=_Read(made, stop, deadline),
                method="PUT",
                headers={
                    "Content-Length": str(size),
                    "Content-Type": "application/gzip",
                },
            )
            with opener.open(request, timeout=_left(deadline)):
                pass
        return {
            "manifest": bundle.manifest,
            "sent": {"size": size, "md5": measured.digest.hexdigest()},
        }


async def _run(hub, device: str, payload: dict, deadline: float) -> dict:
    """Run ``carry_files`` on ``device`` with ``payload``; its answer. The
    exec is given what is left of the carry, and the machine that much less
    its margin (``MACHINE_MARGIN_S``): it stops before the backend does."""
    remaining = _left(deadline)
    if remaining <= MACHINE_MARGIN_S + 1:
        raise TimeoutError
    payload = {**payload, "budget_s": remaining - MACHINE_MARGIN_S}
    program = Path(carry_files.__file__).read_text()
    result = await hub.exec(
        device,
        ["python3", "-"],
        stdin=f"{program}\nmain(json.loads({json.dumps(payload)!r}))\n",
        timeout=remaining,
    )
    if result.get("exit") != 0 or result.get("truncated"):
        # i18n-exempt: a carry's reason, for the log; the room is told in its own words
        raise RuntimeError(
            f"carry {payload['action']} on {device} failed: "
            f"{str(result.get('stderr') or '')[-1500:]}"
        )
    lines = str(result.get("stdout") or "").strip().splitlines()
    return json.loads(lines[-1]) if lines else {}
