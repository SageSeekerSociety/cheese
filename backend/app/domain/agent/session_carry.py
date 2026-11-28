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

The bytes never pass through the backend or an exec's output, which the
connector caps at 1 MiB per stream. The bucket object is kept: it is a trace
of the agent's work, and every agent trace is kept (#4398).

Whatever stops the carry ends in the same place: the conversation is ended and
the room is told why (`session_move.end_moved`). The turn never waits for a
computer that is away: one that is not connected now is a new conversation now.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.storage import private_storage
from app.domain.agent import carry_files
from app.domain.agent.harness import SessionRef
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
    session there was given is not that person's to read."""
    if target == settings.agent_session_device_id:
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
    packed = await _run(
        hub,
        origin.device,
        {
            "action": "pack",
            "project": str(session.project_id),
            "resource": origin.resource,
            "room": str(session.topic_id),
            "seat": seat_name(seat_key(agent, session.inner_id)),
            "sid": token,
            "max_bytes": CARRY_MAX_BYTES,
            "url": await bucket.presign(key, "put_object", URL_TTL_S),
        },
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
