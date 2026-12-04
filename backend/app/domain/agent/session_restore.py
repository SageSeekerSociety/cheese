"""A moved session goes on from the platform's own record of its conversation.

A seat's conversation is named by its row (`agent_sessions.resume_token`) and
held by the platform's record of it (`session_record`: the rows of that seat
in that conversation, and the images beside them). What a computer keeps on
its disk is only a cache of that record. So when a session starts away from
its conversation (`session_move.host_move`), nothing moves between computers:
where the conversation may land (``may_land``), the backend rebuilds the
transcript from the record (``rebuild``), puts it in the private bucket under
a key of this start's own (``stage``), and the seat's runner, handed a URL to
it, lays it into its own config directory before it resumes
(`harness.claude_code.restore`). The object goes once the session has started
(``forget``): the record keeps the conversation for good.

The rebuild is the recipe the resume-from-journal probe held to the pinned
build: what reaches the model when the rebuilt transcript resumes is what
reached it when the original did, but for one prompt-cache miss. The record is
read as written (`records.read(as_written=True)`), credentials included: it
goes back to the same seat's own conversation, which held them already, and
lands only where ``may_land`` allows. Every other reader of the record gets it
scrubbed. Records kept before the platform stored them as written carry the
scrub they were stored with.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import io
import json
import re
import tarfile
import urllib.request
import uuid
from dataclasses import dataclass

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.storage import StorageBackend
from app.domain.agent.harness import CLAUDE_CODE, SessionRef
from app.domain.agent_instance.own import owned_by_session
from app.domain.agent_session.models import AgentEnvironment
from app.domain.device.models import DeviceClaudeLoginRow, DeviceRow, HostedDeviceRow
from app.domain.device.supply import Supply
from app.domain.environment.models import RELEASED, Environment
from app.domain.project.models import Project
from app.domain.room_task.models import Task
from app.domain.session_record import service as records
from app.domain.session_record.images import image_key
from app.domain.team.models import Team
from app.domain.topic.models import Topic, is_private_chat

#: The most a rebuilt conversation may hold, its files together, and the most
#: of the record read to rebuild it: a bound that keeps the first turn after a
#: move within a minute on a member's uplink. The runner holds the same bound
#: (`restore.MAX_BYTES`).
MAX_BYTES = 256 * 1024 * 1024
#: How long the URL a start is handed stays good: long enough for the launch
#: to reach the runner, short because the object it names is gone once the
#: session has started.
URL_TTL_S = 900
#: Where in the private bucket a start's rebuilt conversation waits for its
#: runner.
KEY_PREFIX = "restore"
#: How many records one read of the record takes.
_PAGE = 1000

#: Why a conversation did not come along, as `session_move` words it: the
#: policy refuses, the record holds nothing of it, it is over ``MAX_BYTES``,
#: or anything else stopped it (the rebuild, the upload, the runner).
NOT_ALLOWED = "not_allowed"
NO_RECORDS = "no_records"
TOO_LARGE = "too_large"
FAILED = "failed"

#: The pinned build the rebuilt records name (`device_launch.CLAUDE_PINNED_VERSION`).
VERSION = "2.1.316"
#: The build's own agent types (``isBuiltIn`` in a subagent's meta file).
BUILT_IN_AGENTS = frozenset(
    {"general-purpose", "Explore", "Plan", "statusline-setup", "claude"}
)
#: The line the build writes before a local command (``/compact``) it ran.
LOCAL_COMMAND_CAVEAT = (
    "<local-command-caveat>The command below was run directly in Claude Code, "
    "not sent to you as a request, and its output goes straight to the user. "
    "It's recorded here as context for later messages.</local-command-caveat>"
)
_AGENT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


class TooLarge(Exception):
    """The conversation is over ``MAX_BYTES``."""


@dataclass(frozen=True, slots=True)
class Staged:
    """A rebuilt conversation in the bucket, as a start hands it to its
    runner."""

    url: str
    sha256: str
    size: int
    key: str


# --- where it may land ---------------------------------------------------------


async def may_land(
    db: AsyncSession,
    session: SessionRef,
    origin: str,
    target: str,
    *,
    from_session_host: bool | None = False,
) -> bool:
    """Whether the conversation ``session`` had on computer ``origin`` may be
    laid down on ``target``, where it starts now, without anyone reading it
    who may not.

    - The deployment's session host is trusted with every member's content,
      kept to its own seat: anything lands there.
    - Within one computer (a room reopened in a new generation) whoever reads
      it read the conversation already.
    - A channel's or a task's conversation lands, from anywhere, on the
      computer holding the subscription login its teammate runs on
      (`_login_computer`): the project's team subscription, on a computer
      its administrator chose to run the team's teammates, or, for an
      assistant (a teammate on a member's own connection), its owner's own
      subscription on its owner's computer. Everyone in a channel already
      accepts that a teammate runs on the computer holding its subscription
      and sees what is said there; the communication notes a conversation
      carried from the session host are of that same kind (owner ruling
      2026-11-30), and so is every `cheese_memory` call on a person's
      private memory it holds, with its result: in a channel or a task that
      tool reads and writes nothing of a person's but the communication
      notes of the people a turn answered (`memory.grants`).
    - Between two computers that are both one person's own
      (`_own_computer_of`), only that person reads either.
    - Nothing else. A private chat takes neither login row, and one that
      ran on the session host stays there, its person's own computer
      included: there it carried that person's whole private memory — the
      index of it given each turn (`streaming._private_index`) and every
      `cheese_memory` call on it, with its result
      (`turn_speakers.private_memory_for`).

    A conversation that ran on the session host as it was configured then
    (``from_session_host``) is everyone's still, after the deployment has
    moved its session host: of the last two rows only the login's takes
    it. The same holds for one whose row was written before that was
    recorded (None): it may have run there."""
    if target == settings.agent_session_device_id or target == origin:
        return True
    if await _login_computer(db, session, target):
        return True
    if from_session_host is not False:
        return False
    owner = await _own_computer_of(db, origin)
    return owner is not None and owner == await _own_computer_of(db, target)


async def _login_computer(db: AsyncSession, session: SessionRef, target: str) -> bool:
    """Whether ``target`` holds the subscription login ``session``'s teammate
    runs on, and the session is a channel's or a task's rather than a private
    chat's. The login is a team connection of its project's team (no owner),
    or the teammate's owner's own connection: its assistant's."""
    room = await db.get(Topic, session.topic_id)
    if room is None or is_private_chat(room):
        return False
    owned = await owned_by_session(db, session.project_id, session.agent_handle)
    if owned is None or owned.login_id is None:
        return False
    login = await db.get(DeviceClaudeLoginRow, owned.login_id)
    if login is None or login.host_id != target:
        return False
    if login.owner_user_id is not None:
        return login.owner_user_id == owned.owner_user_id
    project = await db.get(Project, session.project_id)
    return project is not None and login.team_id == project.team_id


def _whole_machine_on(device: str):
    """Where an environment hands ``device`` to agents to run on without
    isolation (`agent.environment.SelfHosted`): one an agent works in now
    (an environment that is not released, attached or not), an agent's own
    choice, or the default a task, room or project gives its new agents."""
    return or_(
        exists().where(
            Environment.device_id == device,
            Environment.choice["kind"].astext == "self_hosted",
            Environment.status != RELEASED,
        ),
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
    """The person ``device`` is the own computer of, or None when it is anyone
    else's to read too.

    One's own: a computer a person enrolled into their personal team, which
    holds nobody else (`Team.personal_owner_user_id`), and that no environment
    hands to agents to run on without isolation (`_whole_machine_on`): those
    agents could read what a session leaves on its disk. Not the session host,
    a team's computer, a machine the platform provisioned, or a machine that
    only holds a model login, which is no enrolled device."""
    if device == settings.agent_session_device_id:
        return None
    row = (
        await db.execute(
            select(DeviceRow.owner_user_id)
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
    if row is None or await db.scalar(select(_whole_machine_on(device))):
        return None
    return row.owner_user_id


# --- the rebuild ---------------------------------------------------------------


async def rebuild(
    db: AsyncSession,
    storage: StorageBackend | None,
    conversation_id: uuid.UUID,
    agent_handle: str,
    token: str,
) -> bytes | None:
    """Claude Code conversation ``token`` of seat ``agent_handle`` in
    ``conversation_id``, rebuilt from the platform's record of it alone, as a
    gzip tar the runner lays down (`restore.lay_down`): ``main.jsonl``, and
    ``subagents/agent-<id>.jsonl`` with its ``.meta.json``, each record
    without the ``cwd`` the runner fills in. None when the record holds
    nothing of that conversation. Raises `TooLarge` past ``MAX_BYTES``."""
    stored = await _records(db, storage, conversation_id, agent_handle, token)
    digests = set(_digests([entry["record"] for entry in stored]))
    images: dict[str, bytes] = {}
    if digests:
        if storage is None:
            # i18n-exempt: a restore's reason, for the log; the room is told in its own words
            raise RuntimeError("the record's images are in a bucket that is not there")
        total = 0
        for digest in sorted(digests):
            data = await storage.download(image_key(conversation_id, digest))
            if data is None or hashlib.sha256(data).hexdigest() != digest:
                # i18n-exempt: a restore's reason, for the log
                raise RuntimeError(f"the record's image {digest} is not as kept")
            total += len(data)
            if total > MAX_BYTES:
                raise TooLarge
            images[digest] = data
    return archive(stored, token, images)


def archive(stored: list[dict], token: str, images: dict[str, bytes]) -> bytes | None:
    """The gzip tar `rebuild` answers, from a seat's records (``stored``,
    each ``{"sequence", "at", "record"}``, in the order written) and the
    images they refer to by sha256: only conversation ``token``'s records
    count (`_of_conversation`). None when nothing of it was said; raises
    `TooLarge` past ``MAX_BYTES``."""
    files = transcript(_of_conversation(stored, token), token, images)
    if files is None:
        return None
    if sum(len(body) for body in files.values()) > MAX_BYTES:
        raise TooLarge
    return _pack(files)


async def _records(
    db: AsyncSession,
    storage: StorageBackend | None,
    conversation_id: uuid.UUID,
    agent_handle: str,
    token: str,
) -> list[dict]:
    """The Claude Code records seat ``agent_handle`` kept of conversation
    ``token`` (`_of_conversation`), in the order it wrote them, as written:
    the one reader of the record that is handed its credentials. Read page by page and kept only when
    they are that conversation's: the seat's other conversations in the room
    are neither held nor counted. Raises `TooLarge` once the kept ones are
    past ``MAX_BYTES``."""
    found: list[dict] = []
    total = 0
    after = None
    current = None
    while True:
        page = await records.read(
            db,
            conversation_id,
            after=after,
            limit=_PAGE,
            storage=storage,
            author=agent_handle,
            reader=None,
            as_written=True,
        )
        for item in page.items:
            if item["harness"] != CLAUDE_CODE or item["agent_handle"] != agent_handle:
                continue
            # Named or not, as `_of_conversation` reads them.
            current = item["record"].get("session_id") or current
            if current != token:
                continue
            total += records.size(item)
            if total > MAX_BYTES:
                raise TooLarge
            found.append(item)
        if page.next is None:
            return found
        after = records.decode_cursor(page.next)


def _of_conversation(stored: list[dict], token: str) -> list[dict]:
    """The records of Claude Code conversation ``token``. A record that names
    no conversation (a subagent's line read from its own file) belongs to the
    one the record before it named: a runner reads those files only for the
    conversation it runs, and each launch begins with the build naming its
    own."""
    kept = []
    current = None
    for entry in stored:
        named = entry["record"].get("session_id")
        if named:
            current = named
        if current == token:
            kept.append(entry)
    return kept


def _digests(value):
    if isinstance(value, list):
        for item in value:
            yield from _digests(item)
    elif isinstance(value, dict):
        if value.get("type") == "session_image" and isinstance(
            value.get("sha256"), str
        ):
            yield value["sha256"]
        else:
            for item in value.values():
                yield from _digests(item)


def _images_back(value, images: dict[str, bytes]):
    """``session_image`` references back to the inline base64 sources the
    build wrote."""
    if isinstance(value, list):
        return [_images_back(item, images) for item in value]
    if isinstance(value, dict):
        if value.get("type") == "session_image":
            return {
                "type": "base64",
                "media_type": value["media_type"],
                "data": base64.b64encode(images[value["sha256"]]).decode(),
            }
        return {key: _images_back(item, images) for key, item in value.items()}
    return value


def _camel(value):
    """stream-json's snake_case compaction metadata back to the transcript's
    camelCase."""
    if isinstance(value, list):
        return [_camel(item) for item in value]
    if isinstance(value, dict):
        return {
            re.sub(r"_([a-z])", lambda m: m.group(1).upper(), key): _camel(item)
            for key, item in value.items()
        }
    return value


#: What the build puts before a subagent's last reply when it hands it back,
#: which the subagent's own transcript does not hold.
_TOOLS_USED = "<tools-used-before-summary>"


def _tools_used(block) -> bool:
    return (
        isinstance(block, dict)
        and block.get("type") == "text"
        and str(block.get("text", "")).startswith(_TOOLS_USED)
    )


def _local_command(record: dict) -> bool:
    content = (record.get("message") or {}).get("content")
    return isinstance(content, str) and content.lstrip().startswith(
        ("<command-name>", "<local-command-stdout>")
    )


def _in_time_order(stored: list[dict]) -> list[dict]:
    """The build echoes a local command's output before the command itself,
    and its transcript has the command first: each run of them in the order
    they happened."""
    ordered: list[dict] = []
    run: list[dict] = []
    for entry in stored:
        record = entry["record"]
        if (
            record.get("type") == "user"
            and record.get("isReplay")
            and _local_command(record)
        ):
            run.append(entry)
            continue
        ordered += sorted(run, key=lambda e: e["record"].get("timestamp", ""))
        run = []
        ordered.append(entry)
    ordered += sorted(run, key=lambda e: e["record"].get("timestamp", ""))
    return ordered


def transcript(
    stored: list[dict], token: str, images: dict[str, bytes]
) -> dict[str, bytes] | None:
    """The transcript files of conversation ``token`` rebuilt from its
    records (``stored``, each ``{"sequence", "at", "record"}``, in the order
    written) and the images they refer to, by name (``main.jsonl``,
    ``subagents/...``): every record without the ``cwd`` the runner fills in.
    None when nothing of the conversation was said."""
    base = {
        "isSidechain": False,
        "userType": "external",
        "sessionId": token,
        "version": VERSION,
        "gitBranch": "",
    }
    main: list[dict] = []
    subagents: dict[str, list[dict]] = {}
    meta: dict[str, dict] = {}
    last_main: str | None = None
    last_sub: dict[str, str | None] = {}
    last_assistant: str | None = None
    seen: set[str] = set()
    after_boundary = False
    in_local_command = False

    def said(record: dict) -> dict:
        message = _images_back(copy.deepcopy(record["message"]), images)
        message.pop("context_management", None)  # stream-json only
        return message

    for entry in _in_time_order(stored):
        record = entry["record"]
        kind = record.get("type")
        if kind == "system" and record.get("subtype") == "compact_boundary":
            main.append(
                {
                    **base,
                    "parentUuid": None,
                    "logicalParentUuid": record.get("logical_parent_uuid") or last_main,
                    "type": "system",
                    "subtype": "compact_boundary",
                    "content": "Conversation compacted",
                    "isMeta": False,
                    "level": "info",
                    "compactMetadata": _camel(record.get("compact_metadata") or {}),
                    "uuid": record["uuid"],
                    "timestamp": record.get("timestamp") or entry["at"],
                }
            )
            last_main = record["uuid"]
            after_boundary = True
            continue
        if (
            kind == "system"
            and record.get("subtype") == "task_started"
            and record.get("task_type") == "local_agent"
        ):
            agent_type = record.get("subagent_type") or "general-purpose"
            meta[record["task_id"]] = {
                "agentType": agent_type,
                "isBuiltIn": agent_type in BUILT_IN_AGENTS,
                "description": record.get("description", ""),
                "toolUseId": record.get("tool_use_id"),
                "spawnDepth": record.get("spawn_depth", 1),
                "requestShape": "background"
                if record.get("is_backgrounded")
                else "foreground",
                "requestNonInteractive": True,
            }
        if kind == "system" and record.get("subtype") in (
            "task_updated",
            "task_notification",
        ):
            status = (record.get("patch") or {}).get("status") or record.get("status")
            if record.get("task_id") in meta and status in (
                "completed",
                "failed",
                "killed",
                "stopped",
            ):
                meta[record["task_id"]]["finished"] = True
        if kind == "cheese_file":
            # A nested or workflow agent's transcript line, read from its own
            # file: already in the transcript's shape, less its chain.
            line = record.get("entry") or {}
            agent = line.get("agentId") or record.get("agent_id")
            if not line.get("uuid") or line["uuid"] in seen or not agent:
                continue
            seen.add(line["uuid"])
            subagents.setdefault(agent, []).append(
                {
                    **base,
                    "isSidechain": True,
                    "agentId": agent,
                    "parentUuid": last_sub.get(agent),
                    "type": line["type"],
                    "message": _images_back(line["message"], images),
                    "uuid": line["uuid"],
                    "timestamp": line.get("timestamp", entry["at"]),
                }
            )
            last_sub[agent] = line["uuid"]
            continue
        if kind not in ("user", "assistant") or not record.get("uuid"):
            continue
        if record["uuid"] in seen:
            continue
        seen.add(record["uuid"])
        line = {
            "type": kind,
            "message": said(record),
            "uuid": record["uuid"],
            "timestamp": record.get("timestamp") or entry["at"],
        }
        done = record.get("tool_use_result")
        if kind == "user" and done is not None:
            line["toolUseResult"] = done
            if (
                isinstance(done, dict)
                and done.get("agentId") in subagents
                and isinstance(done.get("content"), list)
            ):
                # A subagent's last reply never reaches stdout; its hand-back
                # carries the same content, and closes the child's chain.
                agent = done["agentId"]
                final = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{token}/{agent}/final"))
                subagents[agent].append(
                    {
                        **base,
                        "isSidechain": True,
                        "agentId": agent,
                        "parentUuid": last_sub.get(agent),
                        "type": "assistant",
                        "uuid": final,
                        "timestamp": line["timestamp"],
                        "message": {
                            "id": f"msg_reconstructed_{agent}",
                            "type": "message",
                            "role": "assistant",
                            "model": done.get("resolvedModel", ""),
                            "content": [
                                block
                                for block in done["content"]
                                if not _tools_used(block)
                            ],
                            "stop_reason": "end_turn",
                            "stop_sequence": None,
                            "usage": {"input_tokens": 0, "output_tokens": 0},
                        },
                    }
                )
                last_sub[agent] = final
        agent = record.get("agent_id")
        if agent:  # a subagent's message, reported on stdout
            line.update(
                {
                    **base,
                    "isSidechain": True,
                    "agentId": agent,
                    "parentUuid": last_sub.get(agent),
                }
            )
            subagents.setdefault(agent, []).append(line)
            last_sub[agent] = record["uuid"]
            continue
        local = kind == "user" and record.get("isReplay") and _local_command(record)
        if local and not in_local_command:
            # The build says what a local command is before it records one;
            # the record holds the command and its output, not that line.
            caveat = str(
                uuid.uuid5(uuid.NAMESPACE_URL, f"{token}/{record['uuid']}/caveat")
            )
            main.append(
                {
                    **base,
                    "parentUuid": last_main,
                    "type": "user",
                    "message": {"role": "user", "content": LOCAL_COMMAND_CAVEAT},
                    "isMeta": True,
                    "uuid": caveat,
                    "timestamp": line["timestamp"],
                }
            )
            last_main = caveat
        in_local_command = bool(local)
        line.update({**base, "parentUuid": last_main})
        if after_boundary and kind == "user" and record.get("isSynthetic"):
            # The compaction's summary: shown to the model, not in the UI.
            line.update({"isCompactSummary": True, "isVisibleInTranscriptOnly": True})
        after_boundary = False
        content = line["message"].get("content")
        if (
            kind == "user"
            and isinstance(content, list)
            and any(
                isinstance(block, dict) and block.get("type") == "tool_result"
                for block in content
            )
            and last_assistant
        ):
            line["sourceToolAssistantUUID"] = last_assistant
        if kind == "assistant":
            last_assistant = record["uuid"]
        main.append(line)
        last_main = record["uuid"]

    if not any(line["type"] in ("user", "assistant") for line in main):
        return None
    files = {"main.jsonl": _lines(main)}
    for agent, lines in subagents.items():
        if not _AGENT_ID.fullmatch(agent):
            # i18n-exempt: a restore's reason, for the log
            raise ValueError(f"a subagent id the transcript cannot name: {agent!r}")
        files[f"subagents/agent-{agent}.jsonl"] = _lines(lines)
        files[f"subagents/agent-{agent}.meta.json"] = json.dumps(
            meta.get(agent)
            or {
                # Started before the record kept how (an older runner): the
                # build's own agent, finished.
                "agentType": "general-purpose",
                "isBuiltIn": True,
                "description": "",
                "spawnDepth": 1,
                "requestShape": "foreground",
                "requestNonInteractive": True,
                "finished": True,
            }
        ).encode()
    return files


def _lines(lines: list[dict]) -> bytes:
    return "".join(
        json.dumps(line, ensure_ascii=False) + "\n" for line in lines
    ).encode()


def _pack(files: dict[str, bytes]) -> bytes:
    """``files`` as the gzip tar a runner lays down: regular files only, read
    and written by their owner alone, at a fixed time, so the same
    conversation packs to the same bytes."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
        for name, body in sorted(files.items()):
            member = tarfile.TarInfo(name)
            member.size, member.mode, member.mtime = len(body), 0o600, 0
            archive.addfile(member, io.BytesIO(body))
    return out.getvalue()


# --- the bucket ----------------------------------------------------------------


def key_for(session: SessionRef) -> str:
    """A key of one start's own in the private bucket."""
    return (
        f"{KEY_PREFIX}/{session.project_id}/{session.conversation_id}/"
        f"{session.agent_handle}/{uuid.uuid4()}.tar.gz"
    )


async def stage(storage, key: str, body: bytes) -> Staged:
    """``body`` in the private bucket under ``key`` (`key_for`), and the URL
    its runner fetches it by."""
    # By one presigned PUT, the way a machine sends what it keeps: one
    # request whose length is the body's, through no proxy the environment
    # names (the bucket client uses none either).
    sent_to = await storage.presign(key, "put_object", URL_TTL_S)
    # The thread sends the body whatever becomes of this start: a start
    # cancelled meanwhile waits for it to finish, so the delete that follows
    # (`forget`) comes after the object exists rather than before.
    upload = asyncio.ensure_future(asyncio.to_thread(_put, sent_to, body))
    try:
        await asyncio.shield(upload)
    except asyncio.CancelledError:
        await asyncio.gather(upload, return_exceptions=True)
        raise
    return Staged(
        url=await storage.presign(key, "get_object", URL_TTL_S),
        sha256=hashlib.sha256(body).hexdigest(),
        size=len(body),
        key=key,
    )


def _put(url: str, body: bytes) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        url,
        data=body,
        method="PUT",
        headers={"Content-Length": str(len(body)), "Content-Type": "application/gzip"},
    )
    with opener.open(request, timeout=URL_TTL_S):
        pass


async def forget(storage, key: str) -> None:
    """The start's object is gone: its runner has laid the conversation down,
    or will not."""
    await storage.delete(key)
