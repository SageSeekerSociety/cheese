"""A project whose dream keeps failing is not asked again on every sweep.

The sweep comes every ten minutes, and a failed dream does not count as one,
so without a wait the same refusal is fetched six times an hour, all day: on
dev, one project failed 312 dreams in a row in two and a half days (one call
for the team and one per person each time) while the platform's allowance at
a model provider was spent. After a failure the project waits, longer after each
failure in a row, until a dream goes through.
"""

from datetime import timedelta
from typing import Any, cast

import pytest
from sqlalchemy import select, update

from app.api import deps as session_turn_deps
from app.domain.agent import memory_ledger
from app.domain.agent.chat import ChatService
from app.domain.agent.compute import ComputePool
from app.domain.memory.models import (
    MemoryDreamRun,
    MemoryDreamRunStatus,
    MemoryDreamState,
)
from tests.integration.test_gateway_usage import FakeGateway
from tests.integration.test_what_a_dream_leaves_behind import WorstScreen, _dream
from tests.support.dream_gateway import answer_dream_calls, refuse_dream_calls

#: How long the first wait after a failure is (`FIRST_WAIT`).
FIRST_WAIT = timedelta(minutes=30)

#: What the provider said on dev when the platform's monthly allowance in its
#: organisation there was spent.
ALLOWANCE_SPENT = {
    "error": "本月成员额度已用完，无法继续使用组织付费资源，请申请临时额度或调整成员额度后重试。"
}


async def _age_runs(client, project_id, by: timedelta) -> None:
    """Move every recorded dream of the project ``by`` into the past."""
    async with client.test_request_factory() as session:
        await session.execute(
            update(MemoryDreamRun)
            .where(MemoryDreamRun.project_id == project_id)
            .values(
                started_at=MemoryDreamRun.started_at - by,
                finished_at=MemoryDreamRun.finished_at - by,
            )
        )
        await session.commit()


def test_a_failed_dream_waits_longer_after_each_failure(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    asked = refuse_dream_calls(monkeypatch, 400, ALLOWANCE_SPENT)
    screen = WorstScreen(tmp_path)
    result, ids = client.portal.call(lambda: _dream(client, screen))
    assert result["status"] == "failed", result
    project = ids["project"]

    async def again():
        svc = ChatService(
            work_runner=session_turn_deps.get_work_runner(),
            session_factory=client.test_request_factory,
            compute=ComputePool([screen.runtime]),
            base_system_prompt="You are Cheese.",
            workspace_root=str(tmp_path / "ws"),
            gateway=cast(Any, FakeGateway()),  # duck-typed LlmGateway
        )
        try:
            return await svc.run_memory_dream(project_id=project)
        finally:
            await screen.runtime.stop_listening()

    # The next sweep, ten minutes on: nothing is asked.
    asked.clear()
    client.portal.call(lambda: _age_runs(client, project, timedelta(minutes=10)))
    assert client.portal.call(again)["status"] == "not_due"
    assert asked == []

    # Past the first wait it is tried again, and fails again.
    client.portal.call(lambda: _age_runs(client, project, FIRST_WAIT))
    assert client.portal.call(again)["status"] == "failed"
    assert asked

    # Two failures in a row: the first wait is no longer enough.
    asked.clear()
    client.portal.call(
        lambda: _age_runs(client, project, FIRST_WAIT + timedelta(minutes=1))
    )
    assert client.portal.call(again)["status"] == "not_due"
    assert asked == []

    # Twice the first wait is, and once the provider answers again the
    # dream goes through.
    client.portal.call(lambda: _age_runs(client, project, FIRST_WAIT))
    answer_dream_calls(monkeypatch)
    assert client.portal.call(again)["status"] == "completed"


def test_a_dream_that_errors_midway_is_closed_as_failed_and_frees_its_lock(
    client, tmp_path, monkeypatch
):
    """A dream that raises in the middle (here: keeping its spend) is closed on
    the spot: its run reads `failed` and the project's lock is free again,
    instead of the run staying `running` and the lock held until it expires six
    hours later."""
    monkeypatch.setenv("HOME", str(tmp_path))
    answer_dream_calls(monkeypatch)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("the gateway's spend could not be read")

    monkeypatch.setattr(memory_ledger, "drain_dream_spend", broken)
    screen = WorstScreen(tmp_path)
    with pytest.raises(RuntimeError):
        client.portal.call(lambda: _dream(client, screen))

    async def stored():
        async with client.test_request_factory() as session:
            runs = (await session.execute(select(MemoryDreamRun))).scalars().all()
            states = (await session.execute(select(MemoryDreamState))).scalars().all()
            return [r.status for r in runs], [s.claimed_at for s in states]

    statuses, claims = client.portal.call(stored)
    assert statuses == [MemoryDreamRunStatus.failed.value]
    assert claims == [None]
