"""Carry a conversation to the computer its session now starts on.

When a session starts away from its conversation (`session_move.host_move`),
the channel asks this module to bring the conversation along before it records
the new place. The computer it was on packs that conversation's files and sends
them to the private bucket through a presigned URL; the bucket is checked to
hold them as sent; the computer it starts on fetches them, checks every file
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
bucket object is kept: it is a trace of the agent's work, and every agent
trace is kept (#4398).

Whatever stops the carry ends in the same place: the conversation is ended and
the room is told why (`session_move.end_moved`). The turn never waits for a
computer that is away: one that is not connected now is a new conversation now.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import tempfile
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.storage import private_storage
from app.domain.agent import carry_files
from app.domain.agent.device_storage import transcripts_key
from app.domain.agent.harness import SessionRef
from app.domain.agent.machine_launcher import state_dir
from app.domain.agent.place import seat_key, seat_name
from app.domain.agent_session.models import AgentEnvironment
from app.domain.device.models import DeviceRow, HostedDeviceRow
from app.domain.device.supply import Supply
from app.domain.project.models import Project
from app.domain.room_task.models import Task
from app.domain.team.models import Team
from app.domain.topic.models import Topic

logger = logging.getLogger(__name__)

#: The most a conversation may hold, all its files together, to be carried.
#: Until the sizes conversations reach are measured, a bound that keeps the
#: first turn after a move within a minute on a member's uplink.
CARRY_MAX_BYTES = 256 * 1024 * 1024
#: How long the whole carry may hold the turn's start: past it the session
#: starts a new conversation instead.
CARRY_TIMEOUT_S = 300.0
#: How long the URLs a machine is handed stay good.
URL_TTL_S = 3600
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


async def exposure_allows(db: AsyncSession, origin: str, target: str) -> bool:
    """Whether a conversation on ``origin`` may be read on ``target`` without
    anyone new reading it.

    The deployment's session host is trusted with every member's content, kept
    to its own seat: anything may be carried onto it. Otherwise only between
    two computers that are both one person's own (`_own_computer_of`): its
    owner reads such a computer, and nobody else does. Never off the session
    host or a team's computer onto a person's, whoever enrolled them: what a
    session there was given is not that person's to read. Within one computer
    (a room reopened in a new generation) nobody new reads it either."""
    if target == settings.agent_session_device_id or target == origin:
        return True
    owner = await _own_computer_of(db, origin)
    return owner is not None and owner == await _own_computer_of(db, target)


def _self_hosted_on(device: str):
    """Where an environment names ``device`` to run on without isolation
    (`agent.environment.SelfHosted`): an agent's own, or the default a task,
    room or project gives its new agents."""
    return or_(
        exists().where(
            AgentEnvironment.environment["kind"].astext == "self_hosted",
            AgentEnvironment.environment["device_id"].astext == device,
        ),
        exists().where(
            Task.default_environment["kind"].astext == "self_hosted",
            Task.default_environment["device_id"].astext == device,
        ),
        exists().where(
            Topic.default_environment["kind"].astext == "self_hosted",
            Topic.default_environment["device_id"].astext == device,
        ),
        exists().where(
            Project.settings["execution_environment"]["kind"].as_string()
            == "self_hosted",
            Project.settings["execution_environment"]["device_id"].as_string()
            == device,
        ),
    )


async def _own_computer_of(db: AsyncSession, device: str) -> int | None:
    """The person ``device`` is the own computer of, or None when it is
    anyone else's to read too.

    One's own: a computer a person enrolled into their personal team, which
    holds nobody else (`Team.personal_owner_user_id`), and that no environment
    hands to agents to run on without isolation (`_self_hosted_on`), which
    could read what a session leaves on its disk. Not the session host, a
    team's computer, a machine the platform provisioned, or a machine that
    only holds a model login (`ModelCredentialHost`, which is no device)."""
    if device == settings.agent_session_device_id:
        return None
    row = (
        await db.execute(
            select(DeviceRow.owner_user_id, Team.personal_owner_user_id)
            .join(HostedDeviceRow, HostedDeviceRow.device_id == DeviceRow.device_id)
            .join(Team, Team.id == DeviceRow.team_id)
            .where(
                DeviceRow.device_id == device,
                DeviceRow.supply == Supply.self_hosted,
                Team.deleted_at.is_(None),
                Team.personal_owner_user_id.is_not(None),
                DeviceRow.owner_user_id == Team.personal_owner_user_id,
                HostedDeviceRow.owner_user_id == Team.personal_owner_user_id,
            )
        )
    ).first()
    if row is None or await db.scalar(select(_self_hosted_on(device))):
        return None
    return row.owner_user_id


async def carry(
    hub,
    session: SessionRef,
    token: str,
    *,
    origin: Where,
    target: Where,
    agent: str,
) -> str | None:
    """Bring conversation ``token`` from ``origin`` to ``target``: None once
    it is there, else why it is not (``OFFLINE``, ``TOO_LARGE``, ``FAILED``).
    ``agent`` is whose seat wrote it: a process still running there refuses."""
    if not hub.is_online(origin.device):
        return OFFLINE
    try:
        return await asyncio.wait_for(
            _carry(hub, session, token, origin=origin, target=target, agent=agent),
            CARRY_TIMEOUT_S,
        )
    except Exception:  # every failure is the same new conversation, and logged
        logger.exception(
            "session_carry_failed topic=%s seat=%s", session.conversation_id, agent
        )
        return FAILED


async def _carry(
    hub, session: SessionRef, token: str, *, origin: Where, target: Where, agent: str
) -> str | None:
    bucket = private_storage()
    key = (
        f"{KEY_PREFIX}/{session.project_id}/{session.conversation_id}/"
        f"{session.agent_handle}/{token}/{uuid.uuid4()}.tar.gz"
    )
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
            "url": await bucket.presign(key, "put_object", URL_TTL_S),
        },
    )
    if packed.get("missing"):
        packed = (
            await _from_room_archive(bucket, session, origin.resource, token, key)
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
    if await bucket.stat(key) != (sent["size"], sent["md5"]):
        # i18n-exempt: a carry's reason, for the log; the room is told in its own words
        raise RuntimeError(f"the bucket does not hold {key} as it was sent")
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
            "max_bytes": CARRY_MAX_BYTES,
            "manifest": packed["manifest"],
            "url": await bucket.presign(key, "get_object", URL_TTL_S),
        },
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
    bucket, session: SessionRef, resource: str, token: str, key: str
) -> dict | None:
    """Conversation ``token``, from the archive the bucket keeps of room
    generation ``resource`` (`room_cleanup.retire`), sent to ``key`` as `pack`
    would have sent it: what `pack` answers, or None when the bucket holds no
    archive of that generation. Only this conversation's files are taken out
    of it, read as a stream, and no more than a carry may hold."""
    archive = transcripts_key(session.project_id, session.topic_id, resource)
    stored = await bucket.stat(archive)
    if stored is None:
        return None
    url = await bucket.presign(archive, "get_object", URL_TTL_S)
    sent_to = await bucket.presign(key, "put_object", URL_TTL_S)
    with tempfile.TemporaryDirectory() as scratch:
        return await asyncio.to_thread(
            _repack, url, stored, token, Path(scratch), sent_to
        )


class _Read:
    """A download as it is read: how many bytes, and their MD5, which the
    bucket gives an object written in one PUT as its ETag."""

    def __init__(self, source) -> None:
        self.source, self.size = source, 0
        self.digest = hashlib.md5()

    def read(self, n: int = -1) -> bytes:
        data = self.source.read(n)
        self.size += len(data)
        self.digest.update(data)
        return data

    def rest(self) -> None:
        for _ in iter(lambda: self.read(carry_files.CHUNK), b""):
            pass


def _repack(
    url: str, stored: tuple[int, str], token: str, scratch: Path, sent_to: str
) -> dict:
    """`_from_room_archive`'s reading and sending, off the event loop: the
    room archive at ``url``, checked to be the object the bucket holds
    (``stored``, its size and ETag) the way `device_storage.transcripts_kept`
    checks one; this conversation's archive made from it is sent by one PUT
    to ``sent_to``, as a computer sends its own (`carry_files.send`)."""
    # Not through a proxy the environment names: the bucket client does not
    # use one either.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=600) as response:
        read = _Read(response)
        try:
            bundle = carry_files.repack(read, token, CARRY_MAX_BYTES, scratch)
        except carry_files.TooLarge as too_large:
            return {"too_large": too_large.size}
        read.rest()
    if (read.size, read.digest.hexdigest()) != stored:
        # i18n-exempt: a carry's reason, for the log; the room is told in its own words
        raise RuntimeError("the room's archive did not arrive as the bucket holds it")
    if not bundle.resumable():
        return {"missing": True}
    digest = hashlib.md5()
    with bundle.path.open("rb") as made:
        for block in iter(lambda: made.read(carry_files.CHUNK), b""):
            digest.update(block)
    size = bundle.path.stat().st_size
    with bundle.path.open("rb") as made:
        request = urllib.request.Request(
            sent_to,
            data=made,
            method="PUT",
            headers={"Content-Length": str(size), "Content-Type": "application/gzip"},
        )
        with opener.open(request, timeout=600):
            pass
    return {
        "manifest": bundle.manifest,
        "sent": {"size": size, "md5": digest.hexdigest()},
    }


async def _run(hub, device: str, payload: dict) -> dict:
    """Run ``carry_files`` on ``device`` with ``payload``; its answer."""
    program = Path(carry_files.__file__).read_text()
    result = await hub.exec(
        device,
        ["python3", "-"],
        stdin=f"{program}\nmain(json.loads({json.dumps(payload)!r}))\n",
        timeout=CARRY_TIMEOUT_S,
    )
    if result.get("exit") != 0 or result.get("truncated"):
        # i18n-exempt: a carry's reason, for the log; the room is told in its own words
        raise RuntimeError(
            f"carry {payload['action']} on {device} failed: "
            f"{str(result.get('stderr') or '')[-1500:]}"
        )
    lines = str(result.get("stdout") or "").strip().splitlines()
    return json.loads(lines[-1]) if lines else {}
