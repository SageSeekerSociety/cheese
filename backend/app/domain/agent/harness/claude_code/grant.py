"""Whether a member's own Claude Code started holding its machine whole may
start another turn there.

A member's own Claude Code whose session holds its machine whole is kept from
nothing on that machine (`owner_provider`). What gave it that — its execution
environment is that machine, self-hosted, and the machine still serves the
project's team — can go while the process runs: the environment moves, the
machine is unbound or given to another team. The platform cannot count on
reaching the process when it does, nor on knowing every input that will reach
it, and the process can start work without any input at all: a command it put
in the background ends and wakes it.

So the runner asks, before every turn starts on such a process. Before it
writes an input of the platform's — a message, words said mid-turn, a command
such as a deferred `/compact` — it asks first; when the session starts work by
itself, the first record that says so (the build's ``system/init``, or a
message of its own while it was idle) pauses the session's process group until
the answer comes, so no tool it calls runs before then. The question goes to
the platform with the session's own credential, which answers from the
database whether the session still holds that machine
(``GET /topics/{conversation}/sessions/{session}/machine-grant``). A no, or no
answer within ``runner.GRANT_WAIT_S``, ends the session's process group at
once, without the grace a release gives it; the runner then exits as it does
when its session ends, and the input it was asked to write is reported never
read, so the platform offers it again to a process started as the session may
run now.

Only a process started unconfined asks: its target is a member's own
(``local``) and does not say ``whole_machine: false``; a target from before
targets said either way started unconfined too (`device_provider.unconfined`
is the same rule). A kept session and a session the platform runs never ask.
Nor does one on Windows, where nothing keeps any session from anything, so a
grant taken away changes nothing it can reach.

Standard library only: this module travels in the runner archive.
"""

import asyncio
import contextlib
import json
import os
import signal
import sys
import urllib.parse
import urllib.request

from app.domain.agent.harness.driven import lifecycle
from app.domain.agent.harness.driven import runner as driven

#: The reason a refused input is reported never read under.
REVOKED = "grant_revoked"


def unconfined(target: dict | None) -> bool:
    """Whether the process started with ``target`` was kept from nothing on its
    machine: `device_provider.unconfined`, which this archive cannot import."""
    target = target or {}
    return bool(target.get("local")) and target.get("whole_machine", True) is not False


class Gate:
    """``runner`` is the Claude Code runner, ``env`` the session's launch
    environment, ``wait_s`` how long an answer is waited for."""

    def __init__(self, runner, env: dict[str, str], *, wait_s: float) -> None:
        self.runner = runner
        self.wait_s = wait_s
        try:
            target = json.loads(env.get("CHEESE_EXECUTION_TARGET") or "null")
        except ValueError:
            target = None
        self.asks = (
            sys.platform != "win32" and isinstance(target, dict) and unconfined(target)
        )
        target = target if isinstance(target, dict) else {}
        api = (env.get("CHEESE_API") or "").rstrip("/")
        conversation = env.get("CHEESE_TOPIC") or ""
        session = str(target.get("session_id") or "")
        machine = str(target.get("machine") or "")
        # A target that does not name its machine or its session asks a
        # question nothing can answer yes to.
        self.url = (
            f"{api}/topics/{conversation}/sessions/{session}/machine-grant?"
            + urllib.parse.urlencode({"machine": machine})
            if api and conversation and session and machine
            else ""
        )
        self.token = env.get("CHEESE_TOKEN") or ""
        # A pause for work the session started by itself is under way, and
        # the work it paused was let through; both end with that work.
        self.asking = False
        self.cleared = False

    # --- before an input of the platform's ------------------------------------

    async def before(self, identifier: str | None, work: str | None) -> None:
        """Let an input be written, or end the session and raise. A refused
        message or steer (``identifier``, for ``work``) is reported never
        read."""
        if await self.holds():
            return
        if identifier is not None:
            self.runner._emit(
                lifecycle.INPUT,
                input_id=identifier,
                status=lifecycle.DROPPED,
                session_id=self.runner.session_id,
                work_id=work,
                reason=REVOKED,
            )
        self.end()
        raise RuntimeError(  # i18n-exempt: runner bundle, read by the platform
            "This session no longer holds its machine; it has ended"
        )

    # --- work the session starts by itself ------------------------------------

    def sign(self, record: dict) -> None:
        """One record read from the session: when it says the session starts
        work nothing of the platform's asked for, pause the session and ask."""
        runner = self.runner
        if (
            not self.asks
            or self.asking
            or self.cleared
            or runner.working
            or runner.sent
            or runner.closing
            or runner.process is None
            or record.get("parent_tool_use_id") is not None
        ):
            return
        kind = record.get("type")
        starts = (
            (kind == "system" and record.get("subtype") == "init")
            or kind == "stream_event"
            or (kind in ("assistant", "user") and not record.get("isReplay"))
        )
        if not starts:
            return
        self.asking = True
        self._signal(signal.SIGSTOP)
        runner.helpers.append(driven.watched(self._settle_pause()))

    async def _settle_pause(self) -> None:
        try:
            if await self.holds():
                self.cleared = True
                self._signal(signal.SIGCONT)
            else:
                self.end()
        finally:
            self.asking = False

    def ended(self) -> None:
        """The work under way ended: the next one is asked about again."""
        self.cleared = False

    # --- the question and its answer -------------------------------------------

    async def holds(self) -> bool:
        """Whether the session may start a turn here; True without asking for
        a process that never asks."""
        if not self.asks:
            return True
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._ask), self.wait_s)
        except Exception as error:  # no answer is not a yes
            print(
                f"machine grant not confirmed, ending the session: {error!r}",
                file=sys.stderr,
                flush=True,
            )
            return False

    def _ask(self) -> bool:
        if not self.url:
            # i18n-exempt: runner bundle, read by the platform's logs
            raise RuntimeError("the launch names no machine or session to ask about")
        request = urllib.request.Request(
            self.url, headers={"Authorization": f"Bearer {self.token}"}
        )
        with urllib.request.urlopen(request, timeout=self.wait_s) as answer:
            data = json.loads(answer.read()).get("data") or {}
        if data.get("holds") is not True:
            # i18n-exempt: runner bundle, read by the platform's logs
            raise RuntimeError("the platform says it no longer holds its machine")
        return True

    def end(self) -> None:
        """End the session's process group now: it may be paused, and nothing
        it would do in a grace period is still its to do."""
        print(
            "this session no longer holds its machine; ending it",
            file=sys.stderr,
            flush=True,
        )
        self._signal(signal.SIGKILL)

    def _signal(self, number: int) -> None:
        process = self.runner.process
        if process is None or process.returncode is not None:
            return
        # Its own session and process group (`Runner.start`): what it started
        # stops, goes on, or ends with it.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, number)
