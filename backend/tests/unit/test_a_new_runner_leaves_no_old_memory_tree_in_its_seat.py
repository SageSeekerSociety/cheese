"""A seat's runner that starts where an earlier runner laid the project's
memory down as files leaves none of them behind for its session to read.

Before memory was read and written through the `cheese_memory` tool, the
runner laid a copy of it beside the seat's execution configuration
(``memory/``) and the session handed changes back through ``memory-handoff/``.
Those files can hold an earlier turn's private notes — another person's among
them — and a session that can still read them reads around every check the
tool makes. Starting the runner removes both; the seat's other files stay.
"""

import json

import pytest

from app.domain.agent.harness.claude_code.runner import Runner

# The runner's own test machine: an isolated home and the pinned build.
from tests.unit.test_claude_runner import AGENT, contract, machine  # noqa: F401


@pytest.mark.anyio
async def test_starting_removes_the_old_memory_tree_and_handoff(
    machine,  # noqa: F811
    monkeypatch,
):
    seat = machine.home / ".cheese/seats" / AGENT / "remote-session"
    execution = seat / "execution.json"
    seat.mkdir(parents=True)
    execution.write_text(json.dumps({"kind": "deferred"}))
    old = seat / "memory/private/bob/salary.md"
    old.parent.mkdir(parents=True)
    old.write_text("鲍勃的薪资是保密的")
    (seat / "memory/MEMORY.md").write_text("- [salary](private/bob/salary.md)")
    handed = seat / "memory-handoff/00000000000000000001-abc/private/bob/salary.md"
    handed.parent.mkdir(parents=True)
    handed.write_text("鲍勃的薪资是保密的")

    monkeypatch.chdir(machine.workspace)
    runner = Runner(machine.state)
    await runner.start(
        command=machine.command,
        env={**machine.env, "CHEESE_EXECUTION_CONFIG": str(execution)},
        resume=None,
        agent_handle=AGENT,
    )
    try:
        assert not (seat / "memory").exists()
        assert not (seat / "memory-handoff").exists()
        assert execution.exists()
    finally:
        await runner.close()
