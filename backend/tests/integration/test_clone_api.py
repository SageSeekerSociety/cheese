"""POST /topics/{id}/clone-from — transcript-fork clone (fusion-design §6).

Covers the sdk-backend degrade path and, with the tmux backend + host-mounted
session dirs faked into tmp, a real clone that forks the source transcript onto
the target topic.
"""

import asyncio
import uuid

from app.domain.agent import clone
from app.domain.agent_session.repositories import AgentSessionRepository
from app.domain.identity.handles import CHEESE_HANDLE
from app.domain.repository import service as ws
from tests.integration.conftest import post_project


def _project_and_topics(client) -> tuple[str, str, str]:
    p = post_project(client, json={"name": "P"}).json()["data"]
    src = client.post(
        "/topics", json={"project_id": p["id"], "title": "源话题"}
    ).json()["data"]
    dst = client.post(
        "/topics", json={"project_id": p["id"], "title": "目标话题"}
    ).json()["data"]
    return p["id"], src["id"], dst["id"]


def _seed_session(client, topic_id: str, session_id: str) -> None:
    async def _run() -> None:
        async with client.test_factory() as s:
            await AgentSessionRepository(s).save(
                conversation_id=uuid.UUID(topic_id),
                agent_handle=CHEESE_HANDLE,
                resume_token=session_id,
                harness="claude-code",
                generation=0,
            )
            await s.commit()

    asyncio.run(_run())


def _read_session(client, topic_id: str) -> str | None:
    async def _run() -> str | None:
        async with client.test_factory() as s:
            found = await AgentSessionRepository(s).conversation(
                uuid.UUID(topic_id), CHEESE_HANDLE, "claude-code"
            )
            return found[0] if found else None

    return asyncio.run(_run())


def test_clone_missing_source_id_is_422(client):
    _, _, dst = _project_and_topics(client)
    r = client.post(f"/topics/{dst}/clone-from", json={})
    assert r.status_code == 422


def test_clone_source_without_session_is_422(client):
    _, src, dst = _project_and_topics(client)
    r = client.post(f"/topics/{dst}/clone-from", json={"source_topic_id": src})
    assert r.status_code == 422
    assert "还没工作过" in r.json()["message"]


def test_clone_forks_transcript_onto_target(client, monkeypatch, tmp_path):
    """Happy path: the source transcript is copied + session-id-forked under the
    target's session mount, and the target is pointed at the new id."""

    # Fake ws.session_dir → a per-topic tmp dir (the host mount stand-in). Patch
    # the module itself: the clone route hands that very object in as `paths`,
    # so the fake is what `clone_from` resolves at call time.
    def fake_session_dir(project_id, topic_id):
        d = tmp_path / topic_id.hex[:8]
        d.mkdir(parents=True, exist_ok=True)
        return d

    monkeypatch.setattr(ws, "session_dir", fake_session_dir)

    _, src, dst = _project_and_topics(client)
    old_sid = "source-session-uuid"
    _seed_session(client, src, old_sid)

    # Lay down a source transcript where the (faked) mount would hold it — under
    # the legacy /work slug, as every pre-project-mount session wrote it.
    src_file = clone.transcript_file(
        fake_session_dir(None, uuid.UUID(src)),
        old_sid,
        cwd=clone.LEGACY_CONTAINER_CWD,
    )
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text(f'{{"sessionId":"{old_sid}","text":"hi"}}', encoding="utf-8")

    r = client.post(f"/topics/{dst}/clone-from", json={"source_topic_id": src})
    assert r.status_code == 200
    # TopicOut doesn't surface session_id, so read the fork's new id from the DB.
    new_sid = _read_session(client, dst)
    assert new_sid and new_sid != old_sid

    # The forked transcript exists under the target topic's OWN workdir slug
    # (where its container's --resume will look), id rewritten.
    dst_dir = tmp_path / uuid.UUID(dst).hex[:8]
    dst_file = clone.transcript_file(
        dst_dir,
        new_sid,
        cwd=ws.sandbox_topic_workdir(uuid.UUID(dst)),
    )
    assert dst_file.is_file()
    body = dst_file.read_text(encoding="utf-8")
    assert old_sid not in body
    assert new_sid in body


def test_clone_cross_project_rejected(client, monkeypatch):
    p1 = post_project(client, json={"name": "P1"}).json()["data"]
    p2 = post_project(client, json={"name": "P2"}).json()["data"]
    src = client.post("/topics", json={"project_id": p1["id"], "title": "A"}).json()[
        "data"
    ]
    dst = client.post("/topics", json={"project_id": p2["id"], "title": "B"}).json()[
        "data"
    ]
    _seed_session(client, src["id"], "sess-x")
    r = client.post(
        f"/topics/{dst['id']}/clone-from",
        json={"source_topic_id": src["id"]},
    )
    assert r.status_code == 422
    assert "同一项目" in r.json()["message"]


def test_a_conversation_copied_in_while_the_session_moves_stays_the_rooms(
    client, monkeypatch, tmp_path
):
    """The target's session is being started on another computer than the
    one its conversation was on, and meanwhile someone copies a conversation
    into the room. Once the session has started, the copy is still what the
    room's next turn goes on with: only the conversation left behind is
    given up."""
    from app.core.config import settings
    from app.domain.agent.central_provider import CentralChannel
    from app.domain.agent.device_provider import DeviceChannel
    from app.domain.agent.harness import SessionRef
    from app.domain.agent.harness.channel import mint_session_token
    from app.domain.agent_session.services import AgentSessionService
    from tests.integration.test_own_agent_machine import _hub

    def fake_session_dir(project_id, topic_id):
        d = tmp_path / topic_id.hex[:8]
        d.mkdir(parents=True, exist_ok=True)
        return d

    monkeypatch.setattr(ws, "session_dir", fake_session_dir)
    project, src, dst = _project_and_topics(client)
    _seed_session(client, src, "source-session")
    _seed_session(client, dst, "left-on-the-old-computer")
    src_file = clone.transcript_file(
        fake_session_dir(None, uuid.UUID(src)),
        "source-session",
        cwd=clone.LEGACY_CONTAINER_CWD,
    )
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text('{"sessionId":"source-session"}', encoding="utf-8")
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")
    session = SessionRef(
        uuid.UUID(project), uuid.UUID(dst), CHEESE_HANDLE, harness="claude-code"
    )
    channel = CentralChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )

    async def start() -> None:
        async with client.test_request_factory() as db:
            row = await AgentSessionService(db).ensure(
                session.conversation_id, CHEESE_HANDLE, harness="claude-code"
            )
            row.runtime_location = {
                "device_id": "old-session-host",
                "resource_id": dst,
                "channel": "device",
            }
            await db.commit()
        precheck = await channel.precheck(session, needs_place=False)
        token = mint_session_token(session.project_id, session.topic_id, CHEESE_HANDLE)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            assert prepared.retired == "left-on-the-old-computer"
            copied = await asyncio.to_thread(
                client.post, f"/topics/{dst}/clone-from", json={"source_topic_id": src}
            )
            assert copied.status_code == 200, copied.text

    client.portal.call(start)

    copied_sid = _read_session(client, dst)
    assert copied_sid not in (None, "left-on-the-old-computer", "source-session")


def test_a_conversation_copied_in_after_a_failed_move_is_not_given_up(
    client, monkeypatch, tmp_path
):
    """The session's start on another computer failed, so the room still
    names where its conversation was; then someone copies a conversation into
    the room. That copy is the room's: the next start goes on with it rather
    than giving it up as the conversation left behind."""
    from app.core.config import settings
    from app.domain.agent.central_provider import CentralChannel
    from app.domain.agent.device_provider import DeviceChannel
    from app.domain.agent.harness import SessionRef
    from app.domain.agent.harness.channel import mint_session_token
    from app.domain.agent_session.services import AgentSessionService
    from tests.integration.test_own_agent_machine import _hub

    def fake_session_dir(project_id, topic_id):
        d = tmp_path / topic_id.hex[:8]
        d.mkdir(parents=True, exist_ok=True)
        return d

    monkeypatch.setattr(ws, "session_dir", fake_session_dir)
    project, src, dst = _project_and_topics(client)
    _seed_session(client, src, "source-session")
    _seed_session(client, dst, "left-on-the-old-computer")
    src_file = clone.transcript_file(
        fake_session_dir(None, uuid.UUID(src)),
        "source-session",
        cwd=clone.LEGACY_CONTAINER_CWD,
    )
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text('{"sessionId":"source-session"}', encoding="utf-8")
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")
    session = SessionRef(
        uuid.UUID(project), uuid.UUID(dst), CHEESE_HANDLE, harness="claude-code"
    )
    channel = CentralChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )

    async def placed() -> None:
        async with client.test_request_factory() as db:
            row = await AgentSessionService(db).ensure(
                session.conversation_id, CHEESE_HANDLE, harness="claude-code"
            )
            row.runtime_location = {
                "device_id": "old-session-host",
                "resource_id": dst,
                "channel": "device",
            }
            await db.commit()

    async def start(fail: bool):
        precheck = await channel.precheck(session, needs_place=False)
        token = mint_session_token(session.project_id, session.topic_id, CHEESE_HANDLE)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            if fail:
                raise ConnectionError("the new session host went away")
            return prepared

    client.portal.call(placed)
    try:
        client.portal.call(start, True)
    except ConnectionError:
        pass
    copied = client.post(f"/topics/{dst}/clone-from", json={"source_topic_id": src})
    assert copied.status_code == 200, copied.text
    copied_sid = _read_session(client, dst)

    assert client.portal.call(start, False).retired is None
    assert _read_session(client, dst) == copied_sid


def test_a_conversation_copied_in_while_a_session_starts_is_not_overwritten_by_it(
    client, monkeypatch, tmp_path
):
    """A session is starting on another computer (a new conversation there)
    when someone copies a conversation into the room. The runner that start
    began then reports its conversation: the copy stays the room's, and the
    next start goes on with it."""
    from app.core.config import settings
    from app.domain.agent.central_provider import CentralChannel
    from app.domain.agent.chat_places import ConversationPlaces
    from app.domain.agent.device_provider import DeviceChannel
    from app.domain.agent.harness import SessionRef
    from app.domain.agent.harness.channel import mint_session_token
    from app.domain.agent_session.services import AgentSessionService
    from tests.integration.test_own_agent_machine import _hub

    def fake_session_dir(project_id, topic_id):
        d = tmp_path / topic_id.hex[:8]
        d.mkdir(parents=True, exist_ok=True)
        return d

    monkeypatch.setattr(ws, "session_dir", fake_session_dir)
    project, src, dst = _project_and_topics(client)
    _seed_session(client, src, "source-session")
    _seed_session(client, dst, "left-on-the-old-computer")
    src_file = clone.transcript_file(
        fake_session_dir(None, uuid.UUID(src)),
        "source-session",
        cwd=clone.LEGACY_CONTAINER_CWD,
    )
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text('{"sessionId":"source-session"}', encoding="utf-8")
    monkeypatch.setattr(settings, "agent_session_device_id", "new-session-host")
    session = SessionRef(
        uuid.UUID(project), uuid.UUID(dst), CHEESE_HANDLE, harness="claude-code"
    )
    channel = CentralChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )

    class _Places(ConversationPlaces):
        _sessions = client.test_request_factory
        live = type("Live", (), {"dead_sessions": set()})()

    async def start() -> None:
        async with client.test_request_factory() as db:
            row = await AgentSessionService(db).ensure(
                session.conversation_id, CHEESE_HANDLE, harness="claude-code"
            )
            row.runtime_location = {
                "device_id": "old-session-host",
                "resource_id": dst,
                "channel": "device",
            }
            await db.commit()
        precheck = await channel.precheck(session, needs_place=False)
        token = mint_session_token(session.project_id, session.topic_id, CHEESE_HANDLE)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as prepared:
            copied = await asyncio.to_thread(
                client.post, f"/topics/{dst}/clone-from", json={"source_topic_id": src}
            )
            assert copied.status_code == 200, copied.text
            # The start's runner came up on a new conversation, and says so.
            await channel.record_started(
                session,
                "new-on-the-new-host",
                offered=None,
                retired=prepared.retired,
            )
            await _Places()._save_session_pointer(
                session.conversation_id,
                "new-on-the-new-host",
                agent_handle=CHEESE_HANDLE,
                harness="claude-code",
            )

    client.portal.call(start)

    copied_sid = _read_session(client, dst)
    assert copied_sid not in (None, "new-on-the-new-host", "left-on-the-old-computer")


def test_a_runner_reporting_before_a_start_at_a_new_place_is_recorded_names_nothing(
    client, monkeypatch
):
    """The session is placed somewhere new without a move to end (its
    conversation was given up), while the runner at its last place is still in
    a turn. That runner's report, arriving before the start at the new place
    has recorded its conversation, names nothing; the runner started there does,
    and the next start there is no move."""
    from datetime import UTC, datetime

    from app.core.config import settings
    from app.domain.agent.central_provider import CentralChannel
    from app.domain.agent.chat_places import ConversationPlaces
    from app.domain.agent.device_provider import DeviceChannel
    from app.domain.agent.harness import SessionRef
    from app.domain.agent.harness.channel import mint_session_token
    from app.domain.agent_session.services import AgentSessionService
    from tests.integration.test_own_agent_machine import _hub

    project, _src, dst = _project_and_topics(client)
    _seed_session(client, dst, "b-first")
    monkeypatch.setattr(settings, "agent_session_device_id", "host-c")
    session = SessionRef(
        uuid.UUID(project), uuid.UUID(dst), CHEESE_HANDLE, harness="claude-code"
    )
    channel = CentralChannel(
        DeviceChannel(hub=_hub(), session_factory=client.test_request_factory)
    )

    class _Places(ConversationPlaces):
        _sessions = client.test_request_factory
        live = type("Live", (), {"dead_sessions": set()})()

    places = _Places()

    async def row():
        async with client.test_request_factory() as db:
            r = await AgentSessionService(db).ensure(
                session.conversation_id, CHEESE_HANDLE, harness="claude-code"
            )
            return r.resume_token, r.abandoned_at, dict(r.runtime_location or {})

    async def run():
        # State right after a completed move A -> B: the conversation left on A
        # is given up, B's runner started b-first and has not reported yet.
        async with client.test_request_factory() as db:
            r = await AgentSessionService(db).ensure(
                session.conversation_id, CHEESE_HANDLE, harness="claude-code"
            )
            r.resume_token = "a-left"
            r.abandoned_at = datetime.now(UTC)
            r.runtime_location = {
                "device_id": "host-b",
                "resource_id": dst,
                "channel": "device",
                "session_id": str(r.id),
                "started_conversation": "b-first",
            }
            await db.commit()
        precheck = await channel.precheck(session, needs_place=False)
        token = mint_session_token(session.project_id, session.topic_id, CHEESE_HANDLE)
        # The session is now placed on host C.
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ):
            # B's runner finishes the turn it was in and reports, while C's
            # runner is still being started.
            await places._save_session_pointer(
                session.conversation_id,
                "b-first",
                agent_handle=CHEESE_HANDLE,
                harness="claude-code",
            )
            # C's runner came up on a new conversation (offered nothing: the row's
            # conversation was given up when the spec was built).
            await channel.record_started(session, "c-new", offered=None, retired=None)
        await places._save_session_pointer(
            session.conversation_id,
            "c-new",
            agent_handle=CHEESE_HANDLE,
            harness="claude-code",
        )
        final = await row()
        # The next message, still on host C.
        precheck = await channel.precheck(session, needs_place=False)
        async with channel.prepare_session(
            session=session, token=token, env={}, precheck=precheck
        ) as again:
            assert again.retired is None
        return final

    token, abandoned, location = client.portal.call(run)
    assert token == "c-new", f"C's runner did the turn, but the room names {token!r}"
