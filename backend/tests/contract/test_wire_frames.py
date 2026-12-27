"""The Python half of the executor wire contract.

`backend/tests/fixtures/wire/*.json` is one committed frame per file, and
`cli/internal/link/frames_test.go` reads the same files. Each fixture carries
the frame as it goes over the socket plus what it means, so both languages can
be asked the two questions that matter at a seam: does the side that *writes*
this frame produce these exact bytes, and does the side that *reads* it get that
meaning back out.

Here that is: `execution.call` is generated (the backend writes it) and the
`execution.*` answers are parsed (the machine writes them). Over in Go it is the
mirror image. Neither file can be made green by editing the other, which is the
whole point — a field renamed on one side turns one of the two red.

No process, no socket, no device: this reads four files.
"""

import base64

import pytest

from app.domain.agent import device_link
from tests.support import wire

FIXTURES = wire.fixtures()
IDS = [f"{f['type']}-{i}" for i, f in enumerate(FIXTURES)]


def _only(frame_type: str) -> dict:
    matches = [f for f in FIXTURES if f["type"] == frame_type]
    assert len(matches) == 1, f"{frame_type}: {len(matches)} fixtures"
    return matches[0]


def test_all_three_executor_frames_are_pinned() -> None:
    """A frame with no fixture is a frame the two languages agree on by luck."""
    assert {f["type"] for f in FIXTURES} >= {
        "execution.call",
        "execution.data",
        "execution.result",
    }


@pytest.mark.parametrize("fixture", FIXTURES, ids=IDS)
def test_a_fixture_says_who_writes_the_frame_and_why(fixture) -> None:
    assert set(fixture) == {"type", "origin", "why", "frame", "meaning"}
    assert fixture["origin"] in {"server", "device"}
    assert fixture["frame"]["t"] == fixture["type"]
    assert fixture["why"].strip()
    if "data" in fixture["frame"]:
        base64.b64decode(fixture["frame"]["data"], validate=True)


def test_the_backend_writes_the_execution_call_in_the_fixture() -> None:
    fixture = _only("execution.call")
    meaning = fixture["meaning"]
    assert (
        device_link.execution_call(
            call_id=meaning["call_id"],
            state=meaning["state"],
            method=meaning["method"],
            params=meaning["params"],
            timeout=meaning["timeout_seconds"],
        )
        == fixture["frame"]
    )


def test_the_call_reaches_the_executor_socket_as_a_method_and_params() -> None:
    """`stdin` is not an encoding detail — the connector writes it into the
    socket verbatim, so what the runner reads is fixed here."""
    fixture = _only("execution.call")
    meaning = fixture["meaning"]
    call = wire.ExecutionCall.parse(fixture["frame"])
    assert call.path == meaning["state"]
    assert call.timeout == meaning["timeout_seconds"]
    assert call.request == {"method": meaning["method"], "params": meaning["params"]}


def test_a_data_frame_carries_the_executors_bytes_unchanged() -> None:
    fixture = _only("execution.data")
    frame = fixture["frame"]
    payload = fixture["meaning"]["payload"]

    # Parsed the way the hub parses it: the answer comes back byte for byte,
    # non-ASCII included.
    parsed = device_link.LinkMsg.parse(frame)
    assert parsed.id == fixture["meaning"]["call_id"]
    assert parsed.decoded_data() == payload.encode()

    # And written the way a device double writes it.
    assert wire.execution_data(parsed.id, payload.encode()) == frame


@pytest.mark.parametrize(
    "fixture",
    [f for f in FIXTURES if f["type"] == "execution.result"],
    ids=lambda f: "error" if f["meaning"]["error"] else "clean",
)
def test_a_result_frame_carries_the_machines_own_words(fixture) -> None:
    frame = fixture["frame"]
    error = fixture["meaning"]["error"]

    parsed = device_link.LinkMsg.parse(frame)
    assert parsed.id == fixture["meaning"]["call_id"]
    assert parsed.error == error

    # An absent `error` and an empty one are different frames: Go's `omitempty`
    # never sends the key, so neither does a double.
    assert wire.execution_result(parsed.id, error) == frame
    assert ("error" in frame) is bool(error)


def test_the_backend_writes_the_streamed_exec_in_the_fixture() -> None:
    fixture = _only("exec")
    meaning = fixture["meaning"]
    assert (
        device_link.exec_cmd(
            exec_id=meaning["exec_id"],
            command=meaning["command"],
            timeout=meaning["timeout_seconds"],
            stdin=meaning["stdin"],
            stream=meaning["stream"],
        )
        == fixture["frame"]
    )


def test_an_output_frame_carries_one_stderr_line_of_its_exec() -> None:
    fixture = _only("exec.output")

    parsed = device_link.LinkMsg.parse(fixture["frame"])

    assert parsed.id == fixture["meaning"]["exec_id"]
    assert parsed.stderr == fixture["meaning"]["line"]


async def test_the_heartbeat_the_connector_writes_keeps_its_link_watched() -> None:
    """The connector's heartbeat is what lets the hub tell a link that went
    quiet from one that is merely idle; a frame the hub did not recognise as
    one would leave a sleeping machine reading as online."""
    from app.domain.agent.device_hub import LINK_SILENCE_S, DeviceHub

    hub = DeviceHub()
    await hub.attach_device("dev", wire.RecordingDevice())
    assert hub.silence_allowed("dev") is None
    await hub.on_device_message("dev", _only("heartbeat")["frame"])
    assert hub.silence_allowed("dev") == LINK_SILENCE_S


@pytest.mark.parametrize(
    "fixture",
    [
        f
        for f in FIXTURES
        if f["type"].startswith("machine.") and f["origin"] == "server"
    ],
    ids=lambda f: f"{f['type']}-down",
)
def test_the_backend_writes_the_machine_frames_in_the_fixtures(fixture) -> None:
    meaning = fixture["meaning"]
    if fixture["type"] == "machine.data":
        built = device_link.machine_data(
            meaning["stream_id"], meaning["payload"].encode()
        )
    else:
        built = device_link.machine_close(meaning["stream_id"])
    assert built == fixture["frame"]


@pytest.mark.parametrize(
    "fixture",
    [
        f
        for f in FIXTURES
        if f["type"].startswith("machine.") and f["origin"] == "device"
    ],
    ids=lambda f: f"{f['type']}-up",
)
def test_a_machine_frame_up_is_read_as_the_connector_wrote_it(fixture) -> None:
    parsed = device_link.LinkMsg.parse(fixture["frame"])
    meaning = fixture["meaning"]
    assert parsed.id == meaning["stream_id"]
    if "state" in meaning:
        assert parsed.path == meaning["state"]
    if "payload" in meaning:
        assert parsed.decoded_data() == meaning["payload"].encode()


@pytest.mark.parametrize(
    "fixture",
    [
        f
        for f in FIXTURES
        if f["type"].startswith("stream.") and f["origin"] == "server"
    ],
    ids=lambda f: f"{f['type']}-down",
)
def test_the_backend_writes_the_stream_frames_in_the_fixtures(fixture) -> None:
    meaning = fixture["meaning"]
    built = {
        "stream.open": lambda: device_link.stream_open(
            meaning["stream_id"], meaning["state"], meaning["header"]
        ),
        "stream.data": lambda: device_link.stream_data(
            meaning["stream_id"], meaning.get("payload", "").encode()
        ),
        "stream.ack": lambda: device_link.stream_ack(
            meaning["stream_id"], meaning.get("bytes", 0)
        ),
        "stream.close": lambda: device_link.stream_close(meaning["stream_id"]),
    }[fixture["type"]]()
    assert built == fixture["frame"]


@pytest.mark.parametrize(
    "fixture",
    [
        f
        for f in FIXTURES
        if f["type"].startswith("stream.") and f["origin"] == "device"
    ],
    ids=lambda f: f"{f['type']}-up",
)
def test_a_stream_frame_up_is_read_as_the_connector_wrote_it(fixture) -> None:
    parsed = device_link.LinkMsg.parse(fixture["frame"])
    meaning = fixture["meaning"]
    assert parsed.id == meaning["stream_id"]
    if "payload" in meaning:
        assert parsed.decoded_data() == meaning["payload"].encode()
    if "error" in meaning:
        assert parsed.error == meaning["error"]


@pytest.mark.parametrize(
    "fixture",
    [f for f in FIXTURES if f["type"] == "hello"],
    ids=lambda f: "no-python" if "no_python" in f["meaning"] else "placed",
)
def test_the_hello_the_connector_writes_says_it_runs_the_platforms_python(
    fixture,
) -> None:
    """The server sends an exec of the platform's own Python only to a
    connector whose `hello` says so (`device_hub.calls.exec`), and no screen's
    launch to one whose `hello` says why it placed none."""
    hello = device_link.LinkMsg.parse(fixture["frame"])
    assert hello.python is fixture["meaning"]["python"] is True
    assert hello.no_python == fixture["meaning"].get("no_python", "")
    assert (hello.build, hello.target) == (
        fixture["meaning"]["build"],
        fixture["meaning"]["target"],
    )


def test_the_backend_writes_the_execution_run_in_the_fixture() -> None:
    fixture = _only("execution.run")
    meaning = fixture["meaning"]
    assert (
        device_link.execution_run(
            call_id=meaning["call_id"],
            command=meaning["command"],
            stdin=meaning["input"],
            timeout=meaning["timeout_seconds"],
        )
        == fixture["frame"]
    )


@pytest.mark.parametrize(
    "fixture",
    [f for f in FIXTURES if f["type"] == "hello"],
    ids=lambda f: "no-python" if "no_python" in f["meaning"] else "placed",
)
def test_the_hello_the_connector_writes_says_it_runs_programs(fixture) -> None:
    """The server sends an `execution.run` only to a connector whose `hello`
    says it answers one (`device_hub.calls.run`)."""
    hello = device_link.LinkMsg.parse(fixture["frame"])
    assert hello.runs is fixture["meaning"]["runs"] is True
