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
import contextlib
import json
import os
import shlex
import signal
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
        # Answers given, in order, before ``holds`` is: one per question.
        self.answers: list[bool | None] = []
        self.released = threading.Event()
        # Set once the platform has been asked anything.
        self.asked = threading.Event()
        platform = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                # The machine taken from the session, by whatever does that.
                platform.holds = False
                self.send_response(204)
                self.end_headers()

            def do_GET(self):
                platform.asked.set()
                holds = platform.answers.pop(0) if platform.answers else platform.holds
                if holds is None:
                    platform.released.wait(30)
                    return
                body = json.dumps({"data": {"holds": holds}}).encode()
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


async def _started(
    place, monkeypatch, platform, *, whole=True, env=None, command=None, wait_s=1.0
) -> Runner:
    monkeypatch.chdir(place.workspace)
    # Short, so a test waits out an answer that never comes in moments.
    monkeypatch.setattr(claude_runner, "GRANT_WAIT_S", wait_s, raising=False)
    target = {"local": True, "whole_machine": whole, "session_id": SESSION}
    target["machine"] = "laptop"
    runner = Runner(place.state)
    await runner.start(
        command=command or place.command,
        env={
            **place.env,
            "CHEESE_API": platform.api,
            "CHEESE_TOPIC": CONVERSATION,
            "CHEESE_TOKEN": TOKEN,
            "CHEESE_EXECUTION_TARGET": json.dumps(target),
            **(env or {}),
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


def _late_reader(place, hold_s: float) -> str:
    """The build's command, its output reaching the runner ``hold_s`` late
    from the moment a background command's ending is announced: a runner
    busy elsewhere, or a pipe it has not got round to, while the build goes
    on by itself. Same process group, so what ends the session ends both."""
    relay = place.root / "late_reader.py"
    relay.write_text(
        "import subprocess, sys, threading, time\n"
        "build = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE,"
        " stdout=subprocess.PIPE)\n"
        "def feed():\n"
        "    for line in sys.stdin.buffer:\n"
        "        build.stdin.write(line)\n"
        "        build.stdin.flush()\n"
        "    build.stdin.close()\n"
        "threading.Thread(target=feed, daemon=True).start()\n"
        "held = False\n"
        "for line in build.stdout:\n"
        '    if not held and b\'"subtype":"task_notification"\' in line:\n'
        f"        time.sleep({hold_s})\n"
        "        held = True\n"
        "    sys.stdout.buffer.write(line)\n"
        "    sys.stdout.buffer.flush()\n"
        "sys.exit(build.wait())\n"
    )
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(relay))} {place.command}"


async def test_a_background_command_ending_does_not_wake_a_session_that_lost_its_machine(
    machine,  # noqa: F811
    monkeypatch,
    platform,
    tmp_path,
):
    """A command the session put in the background ends after the laptop
    was taken from its session, while its runner is slow to read what the
    build writes. The build wakes the session to tell it; that turn sends the
    model nothing and runs no tool, and the session ends."""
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
    runner = await _started(
        machine, monkeypatch, platform, command=_late_reader(machine, 2)
    )
    try:
        await runner.send(str(uuid.uuid4()), "start it", work_id=str(uuid.uuid4()))
        await _results(runner, 1)
        platform.holds = False
        asked = len(machine.server.state["requests"])

        await _ended(runner)

        assert not marker.exists()
        assert len(machine.server.state["requests"]) == asked
    finally:
        await runner.close()


async def test_a_screen_closed_while_the_platform_is_asked_ends_its_session(
    machine,  # noqa: F811
    monkeypatch,
    platform,
):
    """A command in the background wakes the session, and the platform has
    not answered yet whether it may go on when its screen is closed. The
    close finishes, and the session's process is gone with it."""
    machine.server.state["actions"] = [
        {
            "name": "Bash",
            "input": {
                "command": "sleep 3; echo BACKGROUND_DONE",
                "description": "background",
                "run_in_background": True,
            },
        },
        {"text": "started"},
        {"text": "woken"},
    ]
    # Longer than the test waits: the answer is still being waited for.
    runner = await _started(machine, monkeypatch, platform, wait_s=60.0)
    process = runner.process
    assert process is not None
    await runner.send(str(uuid.uuid4()), "start it", work_id=str(uuid.uuid4()))
    await _results(runner, 1)
    platform.asked.clear()
    platform.holds = None
    try:
        await asyncio.to_thread(platform.asked.wait, 30)

        await asyncio.wait_for(runner.close(), 15)

        assert process.returncode is not None
    finally:
        # The answer that never came lets its asker go.
        platform.released.set()
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


async def test_a_message_prepared_after_the_machine_went_reaches_no_turn(
    machine,  # noqa: F811
    monkeypatch,
    platform,
):
    """A message passes the check, then waits while the session's context is
    brought up to date; meanwhile the laptop is taken from its session. The
    message reaches no turn: it is reported never read, and the session
    ends."""
    # The context synchronized before the turn (`client.py catch-up`); the
    # laptop goes while it runs.
    client = machine.root / "client.py"
    client.write_text(
        "import json, sys, urllib.request\n"
        f"urllib.request.urlopen(urllib.request.Request({platform.api!r},"
        " data=b'', method='POST'))\n"
        "print(json.dumps({'changed': False}))\n"
    )
    execution = machine.root / "execution.json"
    execution.write_text(json.dumps({"helper": [sys.executable, str(client)]}))
    runner = await _started(
        machine,
        monkeypatch,
        platform,
        env={"CHEESE_EXECUTION_CONFIG": str(execution)},
    )
    message = str(uuid.uuid4())
    try:
        with pytest.raises(RuntimeError):
            await runner.send(message, "PREPARED_MESSAGE", work_id=str(uuid.uuid4()))
        await _ended(runner)

        assert not platform.holds
        assert not _said(machine, "PREPARED_MESSAGE")
        reported = [
            (e["status"], e.get("reason"))
            for e in runner.outbox.pending()
            if e["kind"] == "input" and e["input_id"] == message
        ]
        assert reported == [("dropped", "grant_revoked")]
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


def _kills_land_late(monkeypatch, delay_s: float = 0.3) -> None:
    """Every signal sent to a process group from here on lands ``delay_s``
    late, as on a loaded machine or after whatever else the runner does
    first: the build goes on meanwhile with whatever it was already told."""
    real = os.killpg

    def deliver(pid: int, sig: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            real(pid, sig)

    def late(pid: int, sig: int) -> None:
        threading.Timer(delay_s, deliver, (pid, sig)).start()

    monkeypatch.setattr(os, "killpg", late)


@pytest.mark.parametrize("answer", [False, None], ids=["no", "no_answer"])
async def test_a_message_the_turn_hook_refuses_is_offered_again(
    machine,  # noqa: F811
    monkeypatch,
    platform,
    answer,
):
    """The laptop is taken from the session between the runner's check
    before writing a message and the build's question at the start of the
    turn that message begins, or the platform does not answer that question.
    The turn does not run, and the message is reported never read, so the
    platform offers it again to a process started as the session may run
    now: it is not lost as one the session read, however late the end of
    the session's process lands."""
    runner = await _started(machine, monkeypatch, platform)
    _kills_land_late(monkeypatch)
    platform.answers = [True]
    platform.holds = answer
    message = str(uuid.uuid4())
    try:
        with contextlib.suppress(Exception):
            await runner.send(
                message, "MESSAGE_AT_TURN_START", work_id=str(uuid.uuid4())
            )
        await _ended(runner)
        # Once the runner has told the process's ending.
        async with asyncio.timeout(30):
            while not any(e["kind"] == "exited" for e in runner.outbox.pending()):
                await asyncio.sleep(0.1)

        assert not _said(machine, "MESSAGE_AT_TURN_START")
        reported = [
            e["status"]
            for e in runner.outbox.pending()
            if e["kind"] == "input" and e["input_id"] == message
        ]
        assert reported[-1:] == ["dropped"]
        assert "read" not in reported
    finally:
        await runner.close()


async def test_a_slow_launch_does_not_cost_the_first_message(
    machine,  # noqa: F811
    monkeypatch,
    platform,
):
    """The launch takes longer to bring Claude Code up than the build is ever
    given to answer the runner (a machine being prepared, a slow context
    sync). The session's first message waits for the build and starts its
    turn: it is not refused as if the build had refused to ask before each
    turn."""
    # Every request the runner makes of the build is given a second; the
    # launch takes three before the build starts reading.
    monkeypatch.setattr(Runner.control, "__defaults__", (1.0,))
    slow = f"sleep 3; exec {machine.command}"
    runner = await _started(
        machine, monkeypatch, platform, command=f"sh -c {shlex.quote(slow)}"
    )
    try:
        await runner.send(
            str(uuid.uuid4()), "AFTER_SLOW_LAUNCH", work_id=str(uuid.uuid4())
        )
        await _results(runner, 1)

        assert _said(machine, "AFTER_SLOW_LAUNCH")
        assert runner.alive()
    finally:
        await runner.close()


async def test_one_unanswered_question_does_not_end_a_session_that_holds_its_machine(
    machine,  # noqa: F811
    monkeypatch,
    platform,
):
    """The platform's answer to the runner's question before a message is
    lost once; asked again, it says the session still holds its laptop. The
    message starts its turn and the session goes on running."""
    runner = await _started(machine, monkeypatch, platform)
    platform.answers = [None]
    try:
        await runner.send(
            str(uuid.uuid4()), "AFTER_ONE_LOST", work_id=str(uuid.uuid4())
        )
        await _results(runner, 1)

        assert _said(machine, "AFTER_ONE_LOST")
        assert runner.alive()
    finally:
        await runner.close()


async def test_a_build_that_never_takes_its_turn_hook_does_not_hold_a_message(
    machine,  # noqa: F811
    monkeypatch,
    platform,
):
    """The launch's Claude Code stays up but never answers the runner's
    request to ask before each turn. A message for it does not wait on it
    for ever: the session ends, and the message is reported never read, so
    the platform offers it to a process started again."""
    monkeypatch.setattr(claude_runner, "HOOK_WAIT_S", 1.0, raising=False)
    runner = await _started(machine, monkeypatch, platform, command="sleep 600 #")
    message = str(uuid.uuid4())
    try:
        async with asyncio.timeout(30):
            with pytest.raises(RuntimeError):
                await runner.send(
                    message, "TO_A_SILENT_BUILD", work_id=str(uuid.uuid4())
                )
            await _ended(runner)

        reported = [
            e["status"]
            for e in runner.outbox.pending()
            if e["kind"] == "input" and e["input_id"] == message
        ]
        assert reported == ["dropped"]
    finally:
        await runner.close()
