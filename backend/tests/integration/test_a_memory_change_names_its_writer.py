"""一条改动记录说得出它是从哪条路来的、是谁改的，而且记录只留一段时间。

同一个芝士的 handle 既可能是一轮对话里用 `cheese_memory` 改的，也可能是面板上有
人改的；人要撤销一次改动之前，先要知道它是哪一种。删掉的那一条，不论是哪条路删
的，都能从记录里撤销回来。
"""

from datetime import timedelta

import pytest
from sqlalchemy import update

from app.domain.day_windows import utc_now
from app.domain.memory import history
from app.domain.memory.files import Memory, MemoryFileScope, MemoryType
from app.domain.memory.files_store import MemoryFileStore
from app.domain.memory.models import MemoryFileChange
from app.domain.memory.writers import MemoryWriter
from tests.support.memory_tool import SEAT, call, in_a_channel, project_with_room

pytestmark = pytest.mark.anyio

_KEEP = Memory(
    name="keep-it",
    type=MemoryType.feedback,
    description="Keep it",
    body="Keep it.",
)


async def _changes(factory, project_id, scope=MemoryFileScope.team, owner=None):
    async with factory() as session:
        rows, _ = await history.changes(session, project_id, scope, owner)
        return rows


async def test_what_a_turn_wrote_is_recorded_as_that_turn_and_its_agent(
    business_db_factory,
):
    factory = business_db_factory
    project_id, room = await project_with_room(factory)

    await call(
        factory,
        in_a_channel(project_id, room),
        action="create",
        scope="team",
        name="tests-hit-a-real-db",
        type="project",
        description="集成测试不 mock 数据库",
        body="用真的 Postgres。",
    )

    (latest,) = await _changes(factory, project_id)
    assert (latest.name, latest.writer, latest.changed_by) == (
        "tests-hit-a-real-db",
        MemoryWriter.turn,
        SEAT,
    )
    assert latest.before is None
    assert "用真的 Postgres。" in (latest.after or "")


async def test_changes_older_than_the_retention_window_are_gone(
    business_db_factory, pinned_clock
):
    factory = business_db_factory
    project_id, _ = await project_with_room(factory)
    async with factory() as session:
        store = MemoryFileStore(session)
        await store.create(
            project_id=project_id,
            scope=MemoryFileScope.team,
            owner_handle=None,
            memory=_KEEP,
            by="alice",
            writer=MemoryWriter.panel,
        )
        await store.update(
            project_id=project_id,
            scope=MemoryFileScope.team,
            owner_handle=None,
            name=_KEEP.name,
            expected_version=1,
            body="Keep it, really.",
            by="alice",
            writer=MemoryWriter.panel,
        )
        await session.commit()
    recent, old = await _changes(factory, project_id)
    async with factory() as session:
        await session.execute(
            update(MemoryFileChange)
            .where(MemoryFileChange.id == old.id)
            .values(created_at=utc_now() - history.RETENTION - timedelta(hours=1))
        )
        await session.commit()

    await history.purge_expired(factory)

    assert [c.id for c in await _changes(factory, project_id)] == [recent.id]


@pytest.mark.parametrize("writer", [MemoryWriter.turn, MemoryWriter.panel])
async def test_a_deleted_memory_comes_back_whatever_deleted_it(
    business_db_factory, writer
):
    factory = business_db_factory
    project_id, room = await project_with_room(factory)
    async with factory() as session:
        await MemoryFileStore(session).create(
            project_id=project_id,
            scope=MemoryFileScope.team,
            owner_handle=None,
            memory=_KEEP,
            by="alice",
            writer=MemoryWriter.panel,
        )
        await session.commit()

    if writer is MemoryWriter.turn:
        await call(
            factory,
            in_a_channel(project_id, room),
            action="delete",
            scope="team",
            name=_KEEP.name,
            expected_version=1,
        )
    else:
        async with factory() as session:
            await MemoryFileStore(session).forget(
                project_id=project_id,
                scope=MemoryFileScope.team,
                owner_handle=None,
                names=[_KEEP.name],
                by="alice",
                writer=writer,
            )
            await session.commit()

    async with factory() as session:
        rows, _ = await history.changes(session, project_id, MemoryFileScope.team, None)
        deletion = next(c for c in rows if c.name == _KEEP.name and c.after is None)
        assert deletion.writer is writer
        await history.restore(session, deletion, by="alice")
        await session.commit()
        restored = await MemoryFileStore(session).get(
            project_id, MemoryFileScope.team, None, _KEEP.name
        )
    assert restored is not None and restored.memory() == _KEEP
