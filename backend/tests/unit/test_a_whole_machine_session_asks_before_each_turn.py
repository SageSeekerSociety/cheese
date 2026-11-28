"""A member's own Claude Code started holding its machine whole starts no turn
there once its session no longer holds that machine, whatever starts the turn.

The runner asks the platform before each turn of such a process — a message,
words said mid-turn, a deferred `/compact`, and work the session starts by
itself when a command it put in the background ends — and ends the session
instead of running the turn when the answer is no, or does not come in time
(`claude_code.grant`). A kept process never asks, so nothing changes for it.
These run the runner against the pinned Claude Code build and the model
fixture, with a stand-in for the platform's answer.
"""

import asyncio
import json
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.domain.agent.harness.claude_code import runner as claude_runner
from app.domain.agent.harness.claude_code.runner import Runner
from tests.unit.test_claude_runner import (  # noqa: F401  fixtures
    AGENT,
    _results,
    contract,
    machine,
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform == "win32", reason="Windows never asks"),
]

CONVERSATION = str(uuid.uuid4())
SESSION = str(uuid.uuid4())
TOKEN = "session-credential"


class Platform:
    """What the platform answers about this session's machine: ``holds`` is
    True, False, or None for an answer that never comes."""

    def __init__(self) -> None:
        self.holds: bool | None = True
        self.released = threading.Event()
        platform = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if platform.holds is None:
                    platform.released.wait(30)
                    return
                body = json.dumps({"data": {"holds": platform.holds}}).encode()
                asked = (
                    self.path.startswith(
                        f"/topics/{CONVERSATION}/sessions/{SESSION}/machine-grant?"
                    )
                    and "machine=laptop" in self.path
                    and self.headers.get("Authorization") == f"Bearer {TOKEN}"
                )
                self.send_response(200 if asked else 403)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def api(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.released.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def platform():
    made = Platform()
    try:
        yield made
    finally:
        made.close()


async def _started(place, monkeypatch, platform, *, whole=True) -> Runner:
    monkeypatch.chdir(place.workspace)
    # Short, so a test waits out an answer that never comes in moments.
    monkeypatch.setattr(claude_runner, "GRANT_WAIT_S", 1.0, raising=False)
    target = {"local": True, "whole_machine": whole, "session_id": SESSION}
    target["machine"] = "laptop"
    runner = Runner(place.state)
    await runner.start(
        command=place.command,
        env={
            **place.env,
            "CHEESE_API": platform.api,
            "CHEESE_TOPIC": CONVERSATION,
            "CHEESE_TOKEN": TOKEN,
            "CHEESE_EXECUTION_TARGET": json.dumps(target),
        },
        resume=None,
        agent_handle=AGENT,
    )
    runner.outbox.register(1)
    return runner


async def _ended(runner: Runner) -> int | None:
    assert runner.process is not None
    return await asyncio.wait_for(runner.process.wait(), 30)


def _said(place, text: str) -> bool:
    """Whether any request the model was sent carries ``text``."""
    return any(text in json.dumps(body) for body in place.server.state["requests"])


@pytest.mark.parametrize("answer", [False, None], ids=["no", "no_answer"])
async def test_a_message_starts_no_turn_on_a_machine_the_session_no_longer_holds(
    machine,  # noqa: F811
    monkeypatch,
    platform,
    answer,
):
    """The session was moved off the laptop, or the laptop unbound, while its
    process ran; or the platform cannot be reached to say. The next message
    is not given to it: the session ends, and the message is reported never
    read, so the platform offers it to a process started as it may run now."""
    runner = await _started(machine, monkeypatch, platform)
    platform.holds = answer
    message = str(uuid.uuid4())
    try:
        with pytest.raises(RuntimeError):
            await runner.send(
                message, "MESSAGE_AFTER_REVOCATION", work_id=str(uuid.uuid4())
            )
        await _ended(runner)

        assert not _said(machine, "MESSAGE_AFTER_REVOCATION")
        dropped = [
            e
            for e in runner.outbox.pending()
            if e["kind"] == "input" and e["input_id"] == message
        ]
        assert [e["status"] for e in dropped] == ["dropped"]
    finally:
        await runner.close()


async def test_a_session_that_still_holds_its_machine_takes_its_message(
    machine,  # noqa: F811
    monkeypatch,
    platform,
):
    runner = await _started(machine, monkeypatch, platform)
    try:
        await runner.send(str(uuid.uuid4()), "STILL_HELD", work_id=str(uuid.uuid4()))
        await _results(runner, 1)

        assert _said(machine, "STILL_HELD")
        assert runner.alive()
    finally:
        await runner.close()


async def test_a_kept_session_runs_its_turn_whatever_the_platform_would_say(
    machine,  # noqa: F811
    monkeypatch,
    platform,
):
    """A process kept to its own seat was given nothing a grant could take
    back, so its turns never wait on the platform's answer."""
    platform.holds = False
    runner = await _started(machine, monkeypatch, platform, whole=False)
    try:
        await runner.send(str(uuid.uuid4()), "KEPT_SESSION", work_id=str(uuid.uuid4()))
        await _results(runner, 1)

        assert _said(machine, "KEPT_SESSION")
        assert runner.alive()
    finally:
        await runner.close()


async def test_words_mid_turn_do_not_reach_a_session_that_lost_its_machine(
    machine,  # noqa: F811
    monkeypatch,
    platform,
    contract,  # noqa: F811
):
    runner = await _started(machine, monkeypatch, platform)
    try:
        await runner.send(
            str(uuid.uuid4()),
            contract.do("Bash", command="sleep 6; echo HELD", description="hold"),
            work_id=str(uuid.uuid4()),
        )
        async with asyncio.timeout(60):
            while not runner.tasks:
                await asyncio.sleep(0.1)
        platform.holds = False

        with pytest.raises(RuntimeError):
            await runner.send(
                str(uuid.uuid4()),
                "STEER_AFTER",
                work_id=str(uuid.uuid4()),
                steering=True,
            )
        await _ended(runner)

        assert not _said(machine, "STEER_AFTER")
    finally:
        await runner.close()


async def test_a_background_command_ending_does_not_wake_a_session_that_lost_its_machine(
    machine,  # noqa: F811
    monkeypatch,
    platform,
    tmp_path,
):
    """A command the session put in the background ends after the laptop
    was taken from its session. The build wakes the session to tell it, and
    the model answers with a tool call; that call never runs, and the session
    ends."""
    marker = tmp_path / "ran-after-revocation"
    machine.server.state["actions"] = [
        {
            "name": "Bash",
            "input": {
                "command": "sleep 4; echo BACKGROUND_DONE",
                "description": "background",
                "run_in_background": True,
            },
        },
        {"text": "started"},
        {
            "name": "Bash",
            "input": {"command": f"touch {marker}", "description": "after"},
        },
        {"text": "done"},
    ]
    runner = await _started(machine, monkeypatch, platform)
    try:
        await runner.send(str(uuid.uuid4()), "start it", work_id=str(uuid.uuid4()))
        await _results(runner, 1)
        platform.holds = False

        await _ended(runner)

        assert not marker.exists()
    finally:
        await runner.close()


async def test_a_compaction_asked_mid_turn_is_not_run_once_the_machine_is_gone(
    machine,  # noqa: F811
    monkeypatch,
    platform,
    contract,  # noqa: F811
):
    """The session asked to compact its context mid-turn, which is written
    when the turn ends; by then the laptop is no longer its session's."""
    runner = await _started(machine, monkeypatch, platform)
    try:
        await runner.send(
            str(uuid.uuid4()),
            contract.do("Bash", command="sleep 3; echo HELD", description="hold"),
            work_id=str(uuid.uuid4()),
        )
        # Asked from inside the turn, while its command runs.
        async with asyncio.timeout(60):
            while not runner.working:
                await asyncio.sleep(0.1)
        assert runner.request_compact() == {"requested": True, "already": False}
        platform.holds = False

        await _ended(runner)

        assert not any(
            entry["record"].get("status") == "compacting"
            for entry in runner.journal.read(0)
        )
    finally:
        await runner.close()
