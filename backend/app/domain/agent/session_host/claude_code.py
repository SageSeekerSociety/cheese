"""Claude Code, as the session core starts and reads it.

The process runs in a screen on the session host, one per owner (the agent in a
room): its program is the runner (``device_launch``), and the screen machinery
(``DeviceChannel._ensure_screen``) reuses the one there, reopens one whose
runner died or whose credential is expiring, and relaunches one started from a
different configuration once it is idle. The runner keeps its state where the
connector derives a socket from, and every call reaches it there. Reading is
what its runner reports in the lifecycle protocol (`harness/driven/lifecycle.py`),
read by ``driven.reporting``: its events, and its records shown in the room.
"""

import asyncio
import base64
import functools
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from app.domain.agent.device_hub import DeviceOffline
from app.domain.agent.harness import CLAUDE_CODE
from app.domain.agent.harness import SessionRef as Seat
from app.domain.agent.harness.claude_code import (
    NEVER_STARTED,
    Assembler,
    ClaudeLaunch,
    ended,
)
from app.domain.agent.harness.driven import lifecycle
from app.domain.agent.harness.driven.reporting import (
    Reading,
    Whose,
    launch_phases,
    launch_start,
)
from app.domain.agent.session_host.contract import (
    Access,
    Image,
    SessionError,
    SessionRef,
    SessionSpec,
)
from app.domain.agent.session_host.driver import (
    Launched,
    Readers,
    Wire,
    startup_refused,
)

if TYPE_CHECKING:
    from app.domain.agent.device_provider import DeviceChannel

logger = logging.getLogger(__name__)

# How long a first call waits for the runner to bind its socket, and how often
# it asks. The screen reports ready as soon as the machine has a program
# running, while the runner binds its socket only after the launcher has
# prepared the session (the executor's view of the project is mounted first),
# so a cold session's first question often arrives before there is anything to
# answer it. A runner that has already ended says so in its log, and the wait
# stops there.
#
# The first questions come quickly and then less often: a runner is usually up
# within a few hundred milliseconds, and a fixed one-second wait made every cold
# start cost at least a second (on dev, 1.05 s of the 1.25 s each person's first
# message spent starting the session). Reading the log for an ending is a
# program run on the host, so that still happens once a second, not per ping.
STARTUP_WAIT_S = 120.0
STARTUP_FIRST_POLL_S = 0.05
STARTUP_POLL_S = 1.0


class ClaudeCodeDriver:
    harness = CLAUDE_CODE
    label = "Claude Code"
    read_failure = "Claude Code journal read failed"
    # Written to stdin like any message; the build reads it at the next tool
    # boundary. `steer` rather than `send` only so a message the session reads
    # after its turn ended opens a turn of its own instead of the one it was
    # said to.
    steer = "steer"
    stop: tuple[str, str] = ("interrupt", "interrupted")
    # Written is not read: its runner reports the echo (`lifecycle`).
    receipt_on_accept = False

    def __init__(self, screens: "DeviceChannel"):
        self.screens = screens

    def working(self, status: dict) -> bool:
        return bool(status.get("working"))

    def conversation(self, status: dict) -> str:
        return str(status.get("session_id") or "")

    @staticmethod
    def _runs_retired(spec: SessionSpec, conversation: str) -> bool:
        """Whether a runner on ``conversation`` is on the one ``spec`` retires."""
        return bool(spec.retired_token) and conversation == spec.retired_token

    @staticmethod
    def _starts_anew(spec: SessionSpec) -> bool:
        """Whether ``spec`` has its runner start on a conversation no runner
        here holds as it should: a new one (``fresh``), or the one the
        platform rebuilt (``restore``), which an older stay here holds an
        older copy of."""
        return spec.fresh or spec.restore is not None

    def _goes_on_elsewhere(self, spec: SessionSpec, status: dict, name: str) -> bool:
        """Whether the runner that answered ``status`` is on a conversation
        ``spec`` does not go on with: the one it retires, or, for a start that
        begins anew (``_starts_anew``), any it did not start itself (``name``,
        this start's launch)."""
        return (
            self._runs_retired(spec, self.conversation(status))
            or (self._starts_anew(spec) and status.get("launch") != name)
            or (
                status.get("launch") != name
                and self._offered_another(
                    spec, self.conversation(status), status.get("offered")
                )
            )
        )

    @staticmethod
    def _offered_another(
        spec: SessionSpec, conversation: str, offered: str | None
    ) -> bool:
        """Whether ``spec`` offers a conversation to go on with other than the
        one a runner is on, as when one was copied into the room while that
        runner started a new one: the offer wins over a runner an earlier start
        left, which is started again on it (``resume_session_id``). A runner
        this start began, or one an earlier start offered the same
        (``offered``), tried it already, and is on a new conversation only
        because the offered one is not on this computer."""
        return (
            bool(spec.resume_token)
            and conversation != spec.resume_token
            and offered != spec.resume_token
        )

    def speaks(self, status: dict) -> bool:
        """Whether the runner that answered ``status`` speaks the lifecycle
        protocol this release reads; one the previous release started does
        not, and is replaced rather than read."""
        return status.get("lifecycle") == lifecycle.PROTOCOL

    async def launch(
        self,
        wire: Wire,
        host: str,
        ref: SessionRef,
        spec: SessionSpec,
        access: Access,
        known: Launched | None,
    ) -> Launched:
        owner = access.owner
        if owner is None or owner.user_id is None:
            raise SessionError("A Claude Code session is started for an owner")
        # Names this start of the runner (``runner.LAUNCH``); new every time,
        # so it is never part of what a live session is compared against.
        name = uuid.uuid4().hex
        screen_for = functools.partial(
            self.screens._ensure_screen,
            device_id=host,
            agent_user_id=owner.user_id,
            agent_handle=owner.handle,
            project_id=owner.project_id,
            topic_id=owner.place_id,
            seat=owner.seat,
            token=access.credential,
            env={
                **spec.env,
                # Claude Code reads the effort from its environment.
                **(
                    {"CLAUDE_CODE_EFFORT_LEVEL": spec.model_settings.effort}
                    if spec.model_settings.effort
                    else {}
                ),
            },
            launch=ClaudeLaunch(
                system_prompt=spec.system_prompt,
                model=spec.model or None,
                resume_session_id=spec.resume_token,
                retired_session_id=spec.retired_token,
                restore=spec.restore,
                launch_name=name,
            ),
            environment_before={},
        )
        screen = await screen_for(runner_alive=known is not None)
        if (
            known is not None
            and known.launch == screen.sid
            and not self._runs_retired(spec, known.conversation)
            and not self._offered_another(spec, known.conversation, known.offered)
            and not self._starts_anew(spec)
        ):
            # The runner that answered the last read is the one this screen
            # still runs, so greeting it would say what is already known.
            return known
        status = await self._greet(wire, host, ref, name)
        if not self.speaks(status):
            # A runner the previous release started, still on the screen: this
            # release does not read its protocol. Its screen is closed, which
            # ends it and its build, and a runner of this release is started in
            # its place on the same conversation (``resume_session_id``).
            await self.screens._retire_screen(
                screen, topic_id=owner.place_id, reason="runner_protocol_outdated"
            )
            screen = await screen_for(runner_alive=False)
            status = await self._greet(wire, host, ref, name)
        elif (
            self._starts_anew(spec)
            or (
                status.get("launch") != name
                and self._offered_another(
                    spec, self.conversation(status), status.get("offered")
                )
            )
        ) and self._goes_on_elsewhere(spec, status, name):
            # The session comes from another computer and this runner is still
            # on what an earlier stay here left (an older conversation, or an
            # older copy of the one the platform rebuilt), or the platform
            # offers another conversation than this runner's (one copied into
            # the room meanwhile). The start begins the one the platform names
            # or does not complete: one that went on with this runner's would
            # put the room's next message where the platform's own record has
            # moved past. Work this runner
            # still does in the background (a task of that older conversation)
            # ends with it; a turn it is in the middle of is a start to try
            # again once it is over.
            if self.working(status):
                # i18n-exempt: the start fails and the turn says so in its own words
                raise SessionError(
                    "A runner from an earlier stay on this computer is still "
                    "in a turn; the session starts here once it is over"
                )
            await self.screens._retire_screen(
                screen, topic_id=owner.place_id, reason="conversation_retired"
            )
            screen = await screen_for(runner_alive=False)
            status = await self._greet(wire, host, ref, name)
        elif self._goes_on_elsewhere(spec, status, name) and not (
            self.working(status) or status.get("tasks")
        ):
            # Still on a conversation the platform no longer continues (given
            # up on, started under rules its kind has replaced, or older than
            # the one the session left on another computer). Once it is
            # idle its screen is closed and the runner started again, which
            # does not take that conversation up (``RETIRED_ENV``). While it
            # works it goes on as it is, as a changed launch waits
            # (``_ensure_screen``), and the next idle turn replaces it.
            await self.screens._retire_screen(
                screen, topic_id=owner.place_id, reason="conversation_retired"
            )
            screen = await screen_for(runner_alive=False)
            status = await self._greet(wire, host, ref, name)
        if status.get("restore_failed"):
            # The runner could not lay the platform's rebuild down and began a
            # new conversation; the start reads that off the conversation it
            # came up on (`room.sessions.starting`), this says why.
            logger.info(
                "session_restore_failed topic=%s seat=%s reason=%s",
                owner.place_id,
                owner.name,
                status["restore_failed"],
            )
        if (phases := launch_phases(status.get("launch_timing"))) is not None:
            # How the launch came up as far as the greeting: the host's share
            # of starting a session, which only its runner sees. The rest
            # follows once Claude Code is ready (``Reading.drain``).
            logger.info(
                "session_launch_timing topic=%s seat=%s launch=%s stage=greeted "
                "start=%s phases_ms=%s",
                owner.place_id,
                owner.name,
                status.get("launch") or name,
                launch_start(status.get("launch_start")),
                phases,
            )
        return Launched(
            status["session_id"],
            frozenset(status.get("capabilities") or ()),
            screen.sid,
            status.get("lifecycle"),
            # The runner's own name for its launch: a screen that still runs
            # an earlier runner answers with that one's, not the name chosen
            # for a runner this start would have started.
            status.get("launch") or name,
            # Only a runner this call started carries the name it chose.
            spawned=status.get("launch") in (None, name),
            offered=status.get("offered"),
        )

    async def _greet(self, wire: Wire, host: str, ref: SessionRef, name: str) -> dict:
        """The first call into a runner that may still be starting.

        A refused socket is retried while the runner may still be on its way,
        and reported as soon as its log says this launch has ended: the socket
        went with it, and nothing will answer however long the wait. Past the
        window with no such record, the session is not coming either, and
        whatever the log last said travels back with the refusal.
        """
        # Hand-written, not tenacity: it retries on answers as well as errors,
        # reads the log between tries and words the final error from both.
        deadline = time.monotonic() + STARTUP_WAIT_S
        interval = STARTUP_FIRST_POLL_S
        log_read_at = time.monotonic() + STARTUP_POLL_S
        while True:
            try:
                status = await wire.call(host, ref, "ping", {})
                if status.get("alive") and not status.get("starting"):
                    return status
                # A launch still inside its first moments may yet end on its
                # own (`Runner.starting`); asked again, it answers either way.
                failure: Exception = RuntimeError(
                    "Claude Code is starting"
                    if status.get("starting")
                    else "Claude Code exited"
                )
            except DeviceOffline:
                raise
            except Exception as exc:  # a ping that does not come back
                # The hub the backend holds is usually a proxy whose failures
                # arrive as HTTP errors; whatever shape it takes, a ping that
                # does not come back means the session cannot be reached yet.
                failure = exc
            if time.monotonic() >= log_read_at:
                if record := await self._ended(wire, host, ref.state, name):
                    raise startup_refused(record, harness=self.label)
                log_read_at = time.monotonic() + STARTUP_POLL_S
            if time.monotonic() >= deadline:
                raise startup_refused(
                    await self._why(wire, host, ref.state, failure),
                    harness=self.label,
                    timed_out=True,
                )
            await asyncio.sleep(interval)
            interval = min(interval * 2, STARTUP_POLL_S)

    async def _ended(self, wire: Wire, host: str, state: str, name: str) -> str:
        """What this launch's runner wrote on ending, or nothing yet.

        The log is appended across launches, and an earlier launch's ending
        says nothing about this one, so only the part from this launch's own
        record on is read. The machine puts the record's name on a line of its
        own first, and only an answer that starts with it counts: the tail of
        a long record loses its first line, and a reply that is not this
        command's output names no ending at all.
        """
        marker = ended(name)
        try:
            result = await wire.hub.exec(
                host,
                [
                    "sh",
                    "-c",
                    f'record="$(sed -n "/{marker}/,\\$p" "{state}/runner.log" '
                    '2>/dev/null)"; [ -n "$record" ] || exit 0; '
                    f'printf "%s\\n" "{marker}"; '
                    'printf "%s" "$record" | tail -c 1200',
                ],
                timeout=15,
            )
        except Exception:  # a failed read is not the runner's ending
            return ""
        said = result.get("stdout") or ""
        if not said.startswith(marker + "\n"):
            return ""
        return said[len(marker) + 1 :].strip()

    async def _why(self, wire: Wire, host: str, state: str, failure: Exception) -> str:
        """The log's last words, when the window ran out with no record of
        this launch ending: a runner that died before it could name its
        launch still left a traceback there."""
        try:
            result = await wire.hub.exec(
                host,
                ["sh", "-c", f'tail -c 1200 "{state}/runner.log" 2>/dev/null'],
                timeout=15,
            )
        except Exception:  # a failed read must not replace the failure
            return str(failure)
        return (result.get("stdout") or "").strip() or str(failure)

    def reading(
        self,
        seat: Seat,
        acting: str,
        call: Callable[[str, dict], Awaitable[dict]],
        launched: Launched,
        readers: Readers,
    ) -> Reading:
        key = readers.key
        assembler = Assembler(launched.conversation)

        async def show(work, event, eid, unsolicited):
            await readers.consume(
                seat.project_id, seat.topic_id, work, event, eid, False, unsolicited
            )

        return Reading(
            Whose(
                seat,
                acting,
                key.conversation_id,
                key.agent_handle,
                key.harness,
                self.label,
            ),
            call,
            epoch=readers.epoch,
            assemble=assembler.accept,
            show=show,
            hand=readers.report,
            records=readers.records,
            controls=readers.announce,
        )

    async def last_words(
        self, wire: Wire, host: str, ref: SessionRef, launched: Launched
    ) -> str:
        """Its runner's record of this launch never coming up, which the
        runner writes before it says the process is gone."""
        if launched.name is None:
            return ""
        # The same record carries other lines this launch signed (a memory sync
        # held back); only these words say it never came up.
        record = await self._ended(wire, host, ref.state, launched.name)
        return record if NEVER_STARTED in record else ""

    async def adopt(self, wire: Wire, found: list[tuple[str, Access]]) -> None:
        """The screen machinery forgets every screen when the backend restarts,
        and a screen it does not know is one the next start opens a second copy
        of; so the screens of the sessions found are adopted first, once per
        place and host."""
        scopes = list(
            dict.fromkeys(
                (access.owner.project_id, access.owner.place_id, host)
                for host, access in found
                if access.owner is not None and wire.hub.is_online(host)
            )
        )
        if scopes:
            await self.screens.restore_screens(scopes)

    def images(self, images: tuple[Image, ...]) -> list:
        """Claude Code takes images inline, so the bytes travel with the message.

        Not also written to the machine: an attachment the platform puts in the
        agent's checkout is an untracked file in somebody's repository (结论 49，
        不变量 I21b), and the model reads the picture from the message itself.
        """
        return [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": base64.b64encode(image.data).decode(),
                },
            }
            for image in images
        ]
