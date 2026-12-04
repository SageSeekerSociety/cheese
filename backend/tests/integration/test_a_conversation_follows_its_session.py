"""A conversation follows its session to the computer it starts on.

A seat's conversation is named by its session's row and held by the
platform's record of it. When the session starts on another computer, or in a
reopened room's new home, the start goes on with the same conversation,
rebuilt from that record and handed to the new computer's runner through the
private bucket: the computer it left need not be there. When it cannot go on
(nothing of it was recorded, it is too long, the runner could not lay it
down), the session starts a new conversation and the room is told why.

Only this seat's records of this conversation are rebuilt: another seat of
the room may have recorded a conversation with the same id, and the same seat
other conversations before it.
"""

import asyncio
import io
import tarfile
import threading
import time
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.domain.agent import central_provider, session_restore
from app.domain.agent.central_provider import CentralChannel
from app.domain.agent.device_provider import DeviceChannel
from app.domain.agent.harness import SessionRef
from app.domain.agent.harness.channel import ScreenSetupError, mint_session_token
from app.domain.agent_session.models import CONVERSATION_ON
from app.domain.agent_session.services import AgentSessionService
from app.domain.session_record import service as records
from app.domain.topic.models import Topic
from tests.integration.conftest import post_project, session_auth_headers
from tests.integration.test_kept_room_files import Bucket
from tests.support.environments import remember_place

pytestmark = pytest.mark.anyio

AGENT = "cheese"
CENTER = "center"
TOKEN = "11111111-1111-1111-1111-111111111111"
#: Another conversation: another seat's with the same id, or an older one.
OTHER = "22222222-2222-2222-2222-222222222222"


class Hub:
    """The connectors of the session host and a member's laptop."""

    def __init__(self, *devices: str) -> None:
        self.devices = set(devices)
        self.away: set[str] = set()

    def is_online(self, device):
        return device in self.devices and device not in self.away

    def reconnecting(self, _device):
        return False

    def target(self, _device):
        return "linux-amd64"

    def all_online_screens(self):
        return []


@pytest.fixture
def bucket(monkeypatch):
    """The private bucket the record and the restores are kept in."""
    answering = Bucket()
    endpoint = answering.storage._endpoint_url
    monkeypatch.setattr(settings, "s3_endpoint_url", endpoint)
    monkeypatch.setattr(settings, "s3_access_key", "test")
    monkeypatch.setattr(settings, "s3_secret_key", "test")
    monkeypatch.setattr(settings, "transcript_s3_bucket", Bucket.NAME)
    yield answering
    answering.close()


@pytest.fixture
def room(client):
    project = post_project(client, json={"name": "Carried"}, owner="alice").json()[
        "data"
    ]
    topic = client.post(
        "/topics",
        json={"project_id": project["id"], "title": "Work"},
        headers=session_auth_headers("alice"),
    ).json()["data"]
    return uuid.UUID(project["id"]), uuid.UUID(topic["id"])


def _central(client, hub, monkeypatch) -> CentralChannel:
    monkeypatch.setattr(settings, "agent_session_device_id", CENTER)
    return CentralChannel(
        DeviceChannel(hub=hub, session_factory=client.test_request_factory)
    )


def _seat(project, topic, agent=AGENT) -> SessionRef:
    return SessionRef(project, topic, agent, harness="claude-code")


class Started:
    """What a start was prepared with, and the rebuild its runner fetched."""

    def __init__(self, prepared, fetched: dict[str, bytes] | None) -> None:
        self.prepared = prepared
        self.fetched = fetched


def _fetch(url: str) -> dict[str, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=10) as response:
        body = response.read()
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as packed:
        return {
            member.name: packed.extractfile(member).read()  # type: ignore[union-attr]
            for member in packed
        }


def _start(client, central, session, *, came_up_on: str | None = None) -> Started:
    """Start ``session`` through ``central``: its runner fetches the rebuild
    it was handed, if any, and comes up on the conversation it was offered,
    or on ``came_up_on``."""

    async def start():
        precheck = await central.precheck(session, needs_place=False)
        token = mint_session_token(
            session.project_id, session.topic_id, precheck.agent_handle
        )
        async with central.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            fetched = None
            if prepared.restoring is not None:
                fetched = await asyncio.to_thread(
                    _fetch, prepared.restoring.restore.url
                )
                prepared.restoring.missed = came_up_on not in (
                    None,
                    prepared.restoring.token,
                )
            return Started(prepared, fetched)

    return client.portal.call(start)


async def _ran(client, topic, *, device: str, resource: str, channel: str) -> None:
    """The room's seat last ran conversation ``TOKEN`` on ``device``."""
    async with client.test_factory() as db:
        await AgentSessionService(db).remember(
            conversation_id=topic,
            agent_handle=AGENT,
            resume_token=TOKEN,
            harness="claude-code",
            generation=0,
        )
        await remember_place(
            db,
            conversation_id=topic,
            agent_handle=AGENT,
            environment=None,
            runtime_location={
                "device_id": device,
                "resource_id": resource,
                "channel": channel,
                "runtime": {"agent_handle": AGENT, "state": "/somewhere"},
            },
            harness="claude-code",
        )
        await db.commit()


async def _generation(client, topic) -> str:
    async with client.test_factory() as db:
        room = await db.get(Topic, topic)
        return str(room.resource_id or room.id)


def _said(token: str, words: list[str], *, start: datetime) -> list[dict]:
    """A runner's journal for conversation ``token``: the build naming it,
    then each of ``words`` said by the user and answered."""
    rows = [{"type": "system", "subtype": "init", "session_id": token}]
    for word in words:
        rows += [
            {
                "type": "user",
                "uuid": str(uuid.uuid4()),
                "session_id": token,
                "message": {"role": "user", "content": word},
            },
            {
                "type": "assistant",
                "uuid": str(uuid.uuid4()),
                "session_id": token,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": f"heard {word}"}],
                },
            },
        ]
    return [
        {
            "sequence": index + 1,
            "at": (start + timedelta(seconds=index)).isoformat(),
            "record": record,
        }
        for index, record in enumerate(rows)
    ]


async def _recorded(client, session: SessionRef, rows: list[dict]) -> None:
    await records.append(client.test_factory, session, rows)


def _told(client, topic) -> list[str]:
    blocks = client.get(
        f"/topics/{topic}/blocks", headers=session_auth_headers("alice")
    ).json()["data"]["data"]
    return [
        b["meta"]["i18n"]["content"]["key"]
        for b in blocks
        if (b.get("meta") or {}).get("event_type") == "conversation_not_carried"
    ]


async def _row(client, topic):
    async with client.test_factory() as db:
        return await AgentSessionService(db).ensure(topic, AGENT, harness="claude-code")


async def _continues(client, topic) -> str | None:
    async with client.test_factory() as db:
        return (
            await AgentSessionService(db).continuation(
                topic, AGENT, harness="claude-code", generation=0
            )
        ).resume


def _restored_from(bucket) -> list[str]:
    return [key for key in bucket.objects if key.startswith("restore/")]


async def test_a_move_onto_the_session_host_goes_on_while_the_laptop_is_away(
    client, room, bucket, monkeypatch
):
    """Back on the project's model after a member's own login ran it on their
    laptop, which is away now: the session goes on with its conversation, and
    nothing is said in the room."""
    project, topic = room
    hub = Hub(CENTER, "laptop")
    hub.away.add("laptop")
    central = _central(client, hub, monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["PINEAPPLE"], start=datetime.now(UTC) - timedelta(hours=1)),
    )

    started = _start(client, central, _seat(project, topic))

    assert started.prepared.device_id == CENTER
    assert started.prepared.retired is None
    assert await _continues(client, topic) == TOKEN
    assert _told(client, topic) == []
    assert started.fetched is not None
    assert b"PINEAPPLE" in started.fetched["main.jsonl"]
    assert CONVERSATION_ON not in ((await _row(client, topic)).runtime_location or {})
    # The record keeps the conversation; the start's copy of it is gone.
    assert _restored_from(bucket) == []


async def test_only_this_seats_records_of_this_conversation_are_handed_on(
    client, room, bucket, monkeypatch
):
    """Another seat of the room recorded a conversation with the same id, and
    this seat recorded an older conversation before: neither reaches the
    computer the session moves to."""
    project, topic = room
    central = _central(client, Hub(CENTER, "laptop"), monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )
    earlier = datetime.now(UTC) - timedelta(hours=2)
    await _recorded(
        client, _seat(project, topic), _said(OTHER, ["OLDER_ONE"], start=earlier)
    )
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["THIS_SEAT"], start=earlier + timedelta(hours=1)),
    )
    await _recorded(
        client,
        _seat(project, topic, "someone-else"),
        _said(TOKEN, ["ANOTHER_SEAT"], start=earlier + timedelta(minutes=90)),
    )

    started = _start(client, central, _seat(project, topic))

    assert started.fetched is not None
    handed = b"".join(started.fetched.values())
    assert b"THIS_SEAT" in handed
    assert b"ANOTHER_SEAT" not in handed
    assert b"OLDER_ONE" not in handed


async def test_a_conversation_nothing_was_recorded_of_starts_anew_and_says_so(
    client, room, bucket, monkeypatch
):
    project, topic = room
    central = _central(client, Hub(CENTER, "laptop"), monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )

    started = _start(client, central, _seat(project, topic))

    assert started.prepared.retired == TOKEN
    assert started.prepared.restoring is None
    assert await _continues(client, topic) is None
    assert _told(client, topic) == ["conversationNotCarried"]


async def test_a_conversation_over_the_bound_starts_anew_and_says_it_was_too_long(
    client, room, bucket, monkeypatch
):
    project, topic = room
    central = _central(client, Hub(CENTER, "laptop"), monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["x" * 4096], start=datetime.now(UTC) - timedelta(hours=1)),
    )
    monkeypatch.setattr(session_restore, "MAX_BYTES", 1024)

    started = _start(client, central, _seat(project, topic))

    assert started.prepared.retired == TOKEN
    assert _told(client, topic) == ["conversationNotCarriedTooLarge"]
    assert _restored_from(bucket) == []


async def test_only_this_conversation_counts_against_the_bound(
    client, room, bucket, monkeypatch
):
    """The seat had a long conversation in the room before this short one:
    only the one moving counts against the bound, and it goes on."""
    project, topic = room
    central = _central(client, Hub(CENTER, "laptop"), monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )
    earlier = datetime.now(UTC) - timedelta(hours=3)
    await _recorded(
        client, _seat(project, topic), _said(OTHER, ["y" * 8192], start=earlier)
    )
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["PINEAPPLE"], start=earlier + timedelta(hours=1)),
    )
    monkeypatch.setattr(session_restore, "MAX_BYTES", 4096)

    started = _start(client, central, _seat(project, topic))

    assert started.prepared.restoring is not None
    assert started.prepared.retired is None
    assert _told(client, topic) == []


async def test_a_start_that_fails_before_its_session_is_up_leaves_nothing_in_the_bucket(
    client, room, bucket, monkeypatch
):
    """The conversation was rebuilt, and the start then failed before the
    session came up, three times over: nothing of it is left in the bucket,
    and nothing is told until a start succeeds."""
    project, topic = room
    central = _central(client, Hub(CENTER, "laptop"), monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["PINEAPPLE"], start=datetime.now(UTC) - timedelta(hours=1)),
    )

    async def unreachable(*_args, **_kwargs):
        raise ScreenSetupError("session host offline")

    monkeypatch.setattr(central_provider.remote_mcp, "session_target", unreachable)
    for _ in range(3):
        with pytest.raises(ScreenSetupError):
            _start(client, central, _seat(project, topic))

    assert _restored_from(bucket) == []
    assert _told(client, topic) == []


async def test_a_start_cancelled_while_its_rebuild_uploads_leaves_nothing_in_the_bucket(
    client, room, bucket, monkeypatch
):
    """The start is cancelled while the rebuild is still being sent to the
    bucket: the upload finishes, and the object is removed after it."""
    project, topic = room
    central = _central(client, Hub(CENTER, "laptop"), monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["PINEAPPLE"], start=datetime.now(UTC) - timedelta(hours=1)),
    )
    sending = threading.Event()
    put = session_restore._put

    def slow_put(url, body):
        sending.set()
        time.sleep(0.6)
        put(url, body)

    monkeypatch.setattr(session_restore, "_put", slow_put)
    session = _seat(project, topic)

    async def cancelled_mid_upload():
        precheck = await central.precheck(session, needs_place=False)
        token = mint_session_token(
            session.project_id, session.topic_id, precheck.agent_handle
        )

        async def start():
            async with central.prepare_session(
                session=session, token=token, env={}, precheck=precheck
            ):
                await asyncio.sleep(5)

        task = asyncio.create_task(start())
        while not sending.is_set():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Long enough for an upload left running to land.
        await asyncio.sleep(1.0)

    client.portal.call(cancelled_mid_upload)

    assert _restored_from(bucket) == []


async def test_a_rebuild_that_could_not_be_put_in_the_bucket_starts_anew_and_says_so(
    client, room, bucket, monkeypatch
):
    project, topic = room
    central = _central(client, Hub(CENTER, "laptop"), monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["PINEAPPLE"], start=datetime.now(UTC) - timedelta(hours=1)),
    )

    async def refused(*_args, **_kwargs):
        raise OSError("the bucket refused it")

    monkeypatch.setattr(session_restore, "stage", refused)

    started = _start(client, central, _seat(project, topic))

    assert started.prepared.restoring is None
    assert started.prepared.retired == TOKEN
    assert _told(client, topic) == ["conversationNotCarried"]
    assert _restored_from(bucket) == []


async def test_a_runner_that_could_not_lay_it_down_leaves_a_new_conversation_and_a_line(
    client, room, bucket, monkeypatch
):
    """The runner on the new computer could not lay the rebuild down and came
    up on a new conversation: the one it was offered is given up, and the room
    is told, once."""
    project, topic = room
    central = _central(client, Hub(CENTER, "laptop"), monkeypatch)
    await _ran(
        client,
        topic,
        device="laptop",
        resource=await _generation(client, topic),
        channel="owner",
    )
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["PINEAPPLE"], start=datetime.now(UTC) - timedelta(hours=1)),
    )

    _start(client, central, _seat(project, topic), came_up_on=str(uuid.uuid4()))

    assert await _continues(client, topic) is None
    assert _told(client, topic) == ["conversationNotCarried"]
    assert _restored_from(bucket) == []
    # Started again, it is where its conversation is now: nothing more is said.
    _start(client, central, _seat(project, topic))
    assert _told(client, topic) == ["conversationNotCarried"]


async def _reopened(client, central, topic) -> None:
    """The room's seat had conversation ``TOKEN`` on the session host, and the
    room was archived and reopened: a new generation, with a new home there."""
    async with client.test_factory() as db:
        room = await db.get(Topic, topic)
        before = str(room.resource_id or room.id)
    await _ran(client, topic, device=CENTER, resource=before, channel=central.name)
    async with client.test_factory() as db:
        room = await db.get(Topic, topic)
        room.resource_id = uuid.uuid4()
        await AgentSessionService(db).reopen_room(topic)
        await db.commit()


async def test_a_reopened_room_goes_on_with_its_conversation(
    client, room, bucket, monkeypatch
):
    project, topic = room
    central = _central(client, Hub(CENTER), monkeypatch)
    await _recorded(
        client,
        _seat(project, topic),
        _said(TOKEN, ["PINEAPPLE"], start=datetime.now(UTC) - timedelta(hours=1)),
    )
    await _reopened(client, central, topic)

    started = _start(client, central, _seat(project, topic))

    assert started.prepared.retired is None
    assert started.fetched is not None
    assert b"PINEAPPLE" in started.fetched["main.jsonl"]
    assert await _continues(client, topic) == TOKEN
    assert _told(client, topic) == []


async def test_a_reopened_room_whose_conversation_was_not_recorded_starts_anew_and_says_so(
    client, room, bucket, monkeypatch
):
    project, topic = room
    central = _central(client, Hub(CENTER), monkeypatch)
    await _reopened(client, central, topic)

    started = _start(client, central, _seat(project, topic))

    assert started.prepared.retired == TOKEN
    assert await _continues(client, topic) is None
    assert _told(client, topic) == ["conversationNotCarriedReopened"]
