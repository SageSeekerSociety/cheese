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

So the runner asks before every turn starts on such a process, and the build
itself waits for the answer. Before the runner writes an input of the
platform's — a message, words said mid-turn, a command such as a deferred
`/compact` — it asks, right before the write, after whatever prepared the
input. And at launch it registers a ``UserPromptSubmit`` hook with the build
over the control protocol (``initialize`` with ``hookCallbackIds``): every
turn the build starts, one woken by a background command's ending included,
first sends the runner a ``hook_callback`` request and starts nothing — no
model request, no tool — until the runner answers it. A runner slow to read
the build's output only delays that turn, and a question left unanswered for
the build's own 30 seconds blocks it. The question goes to the platform with
the session's own credential, which answers from the database whether the
session still holds that machine
(``GET /topics/{conversation}/sessions/{session}/machine-grant``). A no, or no
answer to the question asked twice, ``runner.GRANT_WAIT_S`` each, blocks the
turn and ends the session's process group at once, without the grace a release gives it; the runner then
exits as it does when its session ends, and the input it was asked to write
is reported never read, so the platform offers it again to a process started
as the session may run now. The build asks before the turn's input is echoed
as read (pinned 2.1.316: ``hook_callback``, then the ``isReplay`` echo only
once the answer allows the turn), so a turn the hook refuses leaves its input
unread, and the input is reported never read when the process ends. Until the
build has confirmed the hook, no input is written; a build that refuses it is
ended, and one that has not answered yet is waited for while it lives.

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
#: The id the runner's ``UserPromptSubmit`` hook is registered under.
CALLBACK = "cheese-machine-grant"
#: How many times the platform is asked before no answer counts as a no.
ASKS = 2


class Refused(RuntimeError):
    """The platform answered that the session does not hold its machine, or
    the launch gives nothing to ask about: asking again changes nothing."""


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
        # The build's confirmation of the hook (`register`), once asked for.
        self.registered: asyncio.Future | None = None

    # --- the build asks before every turn it starts ---------------------------

    def register(self) -> None:
        """Have the build ask before every turn it starts; called once its
        output is being read. Its answer is waited for as long as the process
        lives (`_hooked`), not for a set time: the launch can take longer than
        any such bound before the build reads it (a machine being prepared,
        the project's context synchronized), and the build answers as soon as
        it does."""
        if self.asks:
            self.registered = driven.watched(
                self.runner.control(
                    {
                        "subtype": "initialize",
                        "hooks": {
                            "UserPromptSubmit": [
                                {"matcher": None, "hookCallbackIds": [CALLBACK]}
                            ]
                        },
                    },
                    timeout=None,
                )
            )
            self.runner.helpers.append(self.registered)

    async def _hooked(self) -> bool:
        if self.registered is None:
            return not self.asks
        process = self.runner.process
        if not self.registered.done() and process is not None:
            ended = asyncio.ensure_future(process.wait())
            try:
                await asyncio.wait(
                    {self.registered, ended}, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                ended.cancel()
            if not self.registered.done():
                print(
                    "the session ended before it took its turn hook",
                    file=sys.stderr,
                    flush=True,
                )
                return False
        try:
            answer = await asyncio.shield(self.registered)
        except Exception as error:
            print(
                f"the session did not take its turn hook: {error!r}",
                file=sys.stderr,
                flush=True,
            )
            return False
        return answer.get("subtype") == "success"

    def answer(self, record: dict) -> bool:
        """A request the build sent: True when it is the hook's question,
        which is answered once the platform has (`_answer`)."""
        request = record.get("request") or {}
        if (
            request.get("subtype") != "hook_callback"
            or request.get("callback_id") != CALLBACK
        ):
            return False
        self.runner.helpers.append(
            driven.watched(self._answer(record.get("request_id")))
        )
        return True

    async def _answer(self, request_id) -> None:
        held = await self.holds()
        verdict = (
            {}
            if held
            else {
                "continue": False,
                "decision": "block",
                # i18n-exempt: runner bundle, read by the build and its logs
                "stopReason": "This session no longer holds its machine",
            }
        )
        try:
            await self.runner._write(
                {
                    "type": "control_response",
                    "response": {
                        "subtype": "success",
                        "request_id": request_id,
                        "response": verdict,
                    },
                }
            )
        finally:
            if not held:
                self.end()

    # --- before an input of the platform's ------------------------------------

    async def before(self, identifier: str | None, work: str | None) -> None:
        """Let an input be written now, or end the session and raise. A
        refused message or steer (``identifier``, for ``work``) is reported
        never read."""
        if await self._hooked() and await self.holds():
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

    # --- the question and its answer -------------------------------------------

    async def holds(self) -> bool:
        """Whether the session may start a turn here; True without asking for
        a process that never asks.

        A question that got no answer is asked once more before the session
        is ended: one lost request should not cost a session that still holds
        its machine its process and whatever it runs in the background. The
        build starts nothing while it waits, and two waits fit well inside the
        30 seconds it gives the hook. A no is final."""
        if not self.asks:
            return True
        for attempt in range(ASKS):
            try:
                return await asyncio.wait_for(asyncio.to_thread(self._ask), self.wait_s)
            except Refused as error:
                reason = error
                break
            except Exception as error:  # no answer is not a yes
                reason = error
                print(
                    f"machine grant not answered (attempt {attempt + 1}): {error!r}",
                    file=sys.stderr,
                    flush=True,
                )
        print(
            f"machine grant not confirmed, ending the session: {reason!r}",
            file=sys.stderr,
            flush=True,
        )
        return False

    def _ask(self) -> bool:
        if not self.url:
            # i18n-exempt: runner bundle, read by the platform's logs
            raise Refused("the launch names no machine or session to ask about")
        request = urllib.request.Request(
            self.url, headers={"Authorization": f"Bearer {self.token}"}
        )
        with urllib.request.urlopen(request, timeout=self.wait_s) as answer:
            data = json.loads(answer.read()).get("data") or {}
        if data.get("holds") is not True:
            # i18n-exempt: runner bundle, read by the platform's logs
            raise Refused("the platform says it no longer holds its machine")
        return True

    def end(self) -> None:
        """End the session's process group now: nothing it would do in a
        grace period is still its to do."""
        print(
            "this session no longer holds its machine; ending it",
            file=sys.stderr,
            flush=True,
        )
        process = self.runner.process
        if process is None or process.returncode is not None:
            return
        # Its own session and process group (`Runner.start`): what it started
        # ends with it.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
