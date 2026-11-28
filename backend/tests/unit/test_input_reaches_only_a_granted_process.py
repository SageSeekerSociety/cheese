"""Every input to a session's process is held to what the process was started
with: one whose session no longer holds it is stopped before anything reaches
it (`room.sessions._submit`, `OwnerChannel.grant_holds`)."""

import uuid

import pytest

from app.domain.agent.harness import CLAUDE_CODE, SessionRef
from app.domain.agent.room.sessions import Live, RoomSessions
from app.domain.agent.session_host.contract import SessionRef as CoreRef
from app.domain.delivery.input_identity import InputNotSent

pytestmark = pytest.mark.anyio


class _Channel:
    """A member's own Claude Code whose first process was started holding its
    machine whole, which the session holds no longer: that process is stopped
    the first time it is asked about; the one started after it is kept."""

    name = "owner"

    def __init__(self) -> None:
        self.stopped: list[str] = []

    async def grant_holds(self, session) -> bool:
        if not self.stopped:
            self.stopped.append("first")
            return False
        return True


class _Host:
    """Runners that note what reaches them."""

    def __init__(self) -> None:
        self.heard: list[tuple[str, str]] = []

    async def send(self, ref, prompt, *, work_id):
        self.heard.append((ref.home, prompt.text))

    async def steer(self, ref, prompt, *, work_id):
        self.heard.append((ref.home, prompt.text))

    async def status(self, ref):
        return type("Status", (), {"working": True})()

    def reads_on_accept(self, ref):
        return False

    def takes(self, ref, feature):
        return False

    async def stop_listening(self, refs):
        pass

    def release(self, ref):
        pass


class _Inputs:
    def __init__(self) -> None:
        self.withdrawn = []

    async def __call__(self, identity):
        pass

    async def withdraw(self, identity):
        self.withdrawn.append(identity)


def _room(host, channel):
    session = SessionRef(uuid.uuid4(), uuid.uuid4(), "own", harness=CLAUDE_CODE)
    runtime = RoomSessions(channel, CLAUDE_CODE, host)
    seat = (session.topic_id, session.agent_handle)
    processes = iter(["first", "kept"])

    async def ensure(_session, **_):
        live = runtime.live.get(seat)
        if live is None:
            live = Live(session, CoreRef(CLAUDE_CODE, next(processes)), "own", "c")
            runtime.live[seat] = live
        return live

    async def nothing(*_args, **_kwargs):
        return None

    runtime.ensure = ensure  # type: ignore[method-assign]
    runtime.reconcile_memory = nothing  # type: ignore[method-assign]
    runtime._consume = nothing  # type: ignore[method-assign]
    runtime._listen = lambda _seat: None  # type: ignore[method-assign]
    return runtime, session, seat


async def test_a_turns_message_goes_to_a_process_started_as_it_may_run_now():
    host, channel = _Host(), _Channel()
    runtime, session, _seat = _room(host, channel)
    await runtime.ensure(session)

    assert await runtime.send(
        session,
        "do the work",
        system_prompt="",
        work_id=uuid.uuid4(),
        on_mark=lambda _: None,
        register_input=_Inputs(),
    )

    assert channel.stopped == ["first"]
    assert host.heard == [("kept", "do the work")]


async def test_a_message_mid_turn_does_not_reach_a_process_that_lost_its_grant():
    host, channel = _Host(), _Channel()
    runtime, session, seat = _room(host, channel)
    await runtime.ensure(session)
    runtime.work[seat] = uuid.uuid4()
    inputs = _Inputs()

    landed = await runtime.steer(
        session.topic_id, "one more thing", register_input=inputs, agent_handle="own"
    )

    assert not landed
    assert host.heard == []
    assert len(inputs.withdrawn) == 1
    assert seat not in runtime.live


class _Unacknowledged:
    """A process whose session no longer holds its machine, on a machine
    that does not acknowledge being told to stop it."""

    name = "owner"

    async def grant_holds(self, session) -> bool:
        raise TimeoutError


class _NeverGranted:
    """A process stopped, and the one started in its place stopped too."""

    name = "owner"

    async def grant_holds(self, session) -> bool:
        return False


async def _say(runtime, session, seat, how, inputs):
    if how == "steer":
        runtime.work[seat] = uuid.uuid4()
        return await runtime.steer(
            session.topic_id, "the message", register_input=inputs, agent_handle="own"
        )
    return await runtime.send(
        session,
        "the message",
        system_prompt="",
        work_id=uuid.uuid4(),
        on_mark=lambda _: None,
        register_input=inputs,
    )


@pytest.mark.parametrize("channel", [_Unacknowledged, _NeverGranted])
@pytest.mark.parametrize("how", ["send", "steer"])
async def test_a_message_no_process_was_given_is_offered_again(how, channel):
    """A message that reached no process is not left registered as held: the
    next turn would read it as already delivered and leave it out. Its
    registration is withdrawn, so it waits for the next turn, whether the
    check before it could not finish or no process may be given it."""
    host = _Host()
    runtime, session, seat = _room(host, channel())
    await runtime.ensure(session)
    inputs = _Inputs()

    try:
        landed = await _say(runtime, session, seat, how, inputs)
    except InputNotSent:
        landed = False

    assert not landed
    assert host.heard == []
    assert len(inputs.withdrawn) == 1


async def test_a_message_whose_replacement_process_cannot_start_is_offered_again():
    """The process a message was for is stopped before anything reaches it,
    and the one that would take its place cannot be started: its machine
    went away meanwhile. No process was given the message, so its
    registration is withdrawn and the next turn offers it again."""
    host, channel = _Host(), _Channel()
    runtime, session, seat = _room(host, channel)
    await runtime.ensure(session)
    started = runtime.ensure

    async def machine_gone(_session, **kwargs):
        if seat not in runtime.live:
            raise ConnectionError("the machine went away")
        return await started(_session, **kwargs)

    runtime.ensure = machine_gone  # type: ignore[method-assign]
    inputs = _Inputs()

    with pytest.raises(ConnectionError):
        await runtime.send(
            session,
            "the message",
            system_prompt="",
            work_id=uuid.uuid4(),
            on_mark=lambda _: None,
            register_input=inputs,
        )

    assert host.heard == []
    assert len(inputs.withdrawn) == 1
