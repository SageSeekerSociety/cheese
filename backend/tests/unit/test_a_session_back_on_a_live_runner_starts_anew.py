"""A session that comes back to a computer whose runner for it is still up
starts a new conversation there, not the one that runner is on.

The seat ran on A, moved to B, and moves back to A while A's runner, from the
first stay, still runs idle. The conversation it had on A was given up when it
left, and the one on B stayed on B: the start on A takes up neither. Run with
the pinned Claude Code build against a model fixture, through the driver the
platform starts sessions with; each computer is a home of its own.
"""

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest

from app.domain.agent.session_host.claude_code import ClaudeCodeDriver
from app.domain.agent.session_host.contract import SessionRef, SessionSpec
from tests.unit import test_claude_runner as runner_tests
from tests.unit.test_a_live_session_on_a_retired_conversation_is_replaced import (
    _access,
)
from tests.unit.test_claude_runner import Machine, Screen, _status

#: The model fixture the runner tests start their machines with.
contract = runner_tests.contract


class _Screens:
    """Each computer's screen for the seat: started by the launch that finds
    none, kept up until it is retired, as a session host keeps it."""

    def __init__(self, machines):
        self.machines = machines
        self.running: dict[str, Screen] = {}

    async def _ensure_screen(self, *, device_id, launch, env, **_):
        if device_id not in self.running:
            self.running[device_id] = Screen(
                self.machines[device_id],
                env={
                    "CHEESE_RUNNER_LAUNCH": launch.launch_name,
                    **(
                        {"CHEESE_RETIRED_SESSION": launch.retired_session_id}
                        if launch.retired_session_id
                        else {}
                    ),
                },
            )
        return SimpleNamespace(device_id=device_id, sid=device_id)

    async def call(self, host, ref, method, params, **_):
        return await asyncio.to_thread(self.running[host].call, method, params)

    async def _retire_screen(self, screen, **_):
        self.running.pop(screen.device_id).stop()


@pytest.mark.anyio
async def test_a_session_back_on_a_computer_whose_runner_still_runs_starts_anew(
    tmp_path, contract
):
    machines = {name: Machine(contract, tmp_path / name) for name in ("a", "b")}
    screens = _Screens(machines)
    driver = ClaudeCodeDriver(screens=screens)  # type: ignore[arg-type]
    ref, access = SessionRef("claude-code", "state"), _access()

    async def start_and_say(host, spec, message):
        started = await driver.launch(screens, host, ref, spec, access, None)  # type: ignore[arg-type]
        work = str(uuid.uuid4())
        screens.running[host].send(message, work_id=work)
        screens.running[host].wait_event(_status("idle", work))
        return started.conversation

    try:
        first = await start_and_say(
            "a", SessionSpec(system_prompt="", model="m"), "The password is PINEAPPLE."
        )
        # Moved to B: what it had on A stays there.
        there = await start_and_say(
            "b",
            SessionSpec(system_prompt="", model="m", retired_token=first, fresh=True),
            "Hello from B.",
        )
        # Back on A, whose runner from the first stay is still up and idle.
        back = await start_and_say(
            "a",
            SessionSpec(system_prompt="", model="m", retired_token=there, fresh=True),
            "What was the password?",
        )
        asked = json.dumps(machines["a"].server.state["requests"][-1]["messages"])
    finally:
        for screen in screens.running.values():
            screen.stop()
        for machine in machines.values():
            machine.close()
    assert back not in (first, there)
    assert "What was the password?" in asked
    assert "PINEAPPLE" not in asked
