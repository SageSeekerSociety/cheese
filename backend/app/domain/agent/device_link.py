"""The ``link.Msg`` wire protocol — the device connector's control channel (P3).

The Go cli (``cli/internal/link/link.go``) speaks a single flat JSON union
in both directions over one dial-out WebSocket. This module is the Python side of
that exact contract: ``PROTOCOL_VERSION`` (must equal the cli's ``link.Version``),
typed constructors for every message the server sends down, and ``LinkMsg`` for
parsing what the device sends up. Kept pure + field-for-field with the Go struct
so it is unit-tested without a socket, and a wire-shape drift is caught by a test
rather than in production.

The field names are the Go ``json`` tags verbatim: ``t`` (type), ``sid`` (screen id),
``v`` (version), ``build``/``target`` (which connector binary said hello),
``name``/``args``/``id``/``value``/``error`` (rpc),
``command``/``env``/``screen``/``cols``/``rows``/``adopt`` (session),
``data`` (base64 raw screen bytes), ``path`` (the state directory an
``execution.call`` names),
and the exec set
``cwd``/``stdin``/``timeout``/``stream``/``stdout``/``stderr``/``exit``/``truncated``
(``exec.output`` carries one ``stderr`` line of a streamed exec while it runs).

本机目录授权 rides in ``value`` (``localfs.grants`` down with the grant set for the
machine, ``localfs.op`` down with one read/write/list, and ``localfs.*.result`` up),
so the union itself is unchanged.
"""

import base64
import json
from dataclasses import dataclass
from typing import Any

# Re-exported beside the rest of the wire (`app.core.device_programs`).
from app.core.device_programs import PLATFORM_PYTHON as PYTHON  # noqa: F401

# Must match cli/internal/link/link.go `Version`. Bump only for a breaking change.
PROTOCOL_VERSION = 1


@dataclass(frozen=True)
class LinkMsg:
    """One parsed inbound ``link.Msg`` from the device. Only the fields a given
    message type uses are meaningful; the rest keep their zero value (as the Go
    side omits them). ``raw`` keeps the original dict for forward-compatibility."""

    t: str
    sid: str = ""
    v: int | None = None
    # `hello` only: the sha256 of the connector's own executable and the
    # `<os>-<arch>` it was built for. Empty from a connector built before it
    # announced either — which is the whole point of asking (`connector_build`).
    build: str = ""
    target: str = ""
    executor: bool = False
    # `hello` only: the connector expands `place.ROOT_PLACEHOLDER` itself.
    profiles: bool = False
    # `hello` only: the connector opens the byte streams `stream_open` asks
    # for and relays them on credit (`cli/internal/host/stream.go`).
    streams: bool = False
    # `hello` only: the connector runs an exec of ``PYTHON`` on the Python it
    # placed.
    python: bool = False
    # `hello` only: the connector answers an ``execution_run`` (a program's
    # whole output as ``execution.data`` frames, uncapped).
    runs: bool = False
    # `hello` only: why the connector placed no Python of the platform's
    # (`CHEESE_NO_PYTHON`), in its words; empty where it placed one.
    no_python: str = ""
    name: str = ""
    value: Any = None
    id: str = ""
    error: str = ""
    data: str = ""
    path: str = ""
    stdout: str = ""
    stderr: str = ""
    exit: int = 0
    truncated: bool = False
    raw: dict[str, Any] | None = None

    @classmethod
    def parse(cls, m: dict[str, Any]) -> "LinkMsg":
        return cls(
            t=str(m.get("t", "")),
            sid=str(m.get("sid", "")),
            v=m.get("v"),
            build=str(m.get("build", "")),
            target=str(m.get("target", "")),
            executor=m.get("executor") is True,
            profiles=m.get("profiles") is True,
            streams=m.get("streams") is True,
            python=m.get("python") is True,
            runs=m.get("runs") is True,
            no_python=str(m.get("no_python") or ""),
            name=str(m.get("name", "")),
            value=m.get("value"),
            id=str(m.get("id", "")),
            error=str(m.get("error", "")),
            data=str(m.get("data", "")),
            path=str(m.get("path", "")),
            stdout=str(m.get("stdout", "")),
            stderr=str(m.get("stderr", "")),
            exit=int(m.get("exit", 0) or 0),
            truncated=bool(m.get("truncated", False)),
            raw=m,
        )

    def decoded_data(self) -> bytes:
        """The base64 ``data`` field (raw screen bytes) as bytes; empty on error."""
        if not self.data:
            return b""
        try:
            return base64.b64decode(self.data)
        except (ValueError, TypeError):
            return b""


# --- outbound constructors (server → device) -----------------------------------
# Every dict is a valid link.Msg the cli understands. Optional fields are
# omitted (not sent as null) to match the Go `omitempty` tags.


def machine_data(stream_id: str, payload: bytes) -> dict[str, Any]:
    """Bytes of the platform's answer on one machine stream."""
    return {
        "t": "machine.data",
        "id": stream_id,
        "data": base64.b64encode(payload).decode(),
    }


def machine_close(stream_id: str) -> dict[str, Any]:
    """The platform answered a machine stream in full."""
    return {"t": "machine.close", "id": stream_id}


def stream_open(stream_id: str, state: str, header: str) -> dict[str, Any]:
    """Open a stream to the executor under ``state`` and keep it open:
    ``header`` is the first line the connector writes to its socket, which
    says what the stream is for; from there bytes go both ways."""
    return {"t": "stream.open", "id": stream_id, "path": state, "header": header}


def stream_data(stream_id: str, payload: bytes) -> dict[str, Any]:
    """Bytes for the executor on an open stream."""
    return {
        "t": "stream.data",
        "id": stream_id,
        "data": base64.b64encode(payload).decode(),
    }


def stream_ack(stream_id: str, taken: int) -> dict[str, Any]:
    """``taken`` more bytes of the stream's output were passed on: the
    connector may read that much more from the executor."""
    return {"t": "stream.ack", "id": stream_id, "bytes": int(taken)}


def stream_close(stream_id: str) -> dict[str, Any]:
    """The server is done with a stream."""
    return {"t": "stream.close", "id": stream_id}


def welcome() -> dict[str, Any]:
    return {"t": "welcome", "v": PROTOCOL_VERSION}


def session_create(
    *,
    sid: str,
    command: list[str],
    screen_token: str,
    cols: int,
    rows: int,
    env: dict[str, str] | None = None,
    adopt: bool = False,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "t": "session.create",
        "sid": sid,
        "command": command,
        "screen": screen_token,
        "cols": cols,
        "rows": rows,
    }
    if env:
        msg["env"] = env
    if adopt:
        msg["adopt"] = True
    return msg


def session_close(sid: str) -> dict[str, Any]:
    return {"t": "session.close", "sid": sid}


def screen_subscribe(sid: str, cols: int, rows: int) -> dict[str, Any]:
    return {"t": "screen.subscribe", "sid": sid, "cols": cols, "rows": rows}


def screen_unsubscribe(sid: str) -> dict[str, Any]:
    return {"t": "screen.unsubscribe", "sid": sid}


def screen_input(sid: str, data: bytes) -> dict[str, Any]:
    return {"t": "screen.input", "sid": sid, "data": base64.b64encode(data).decode()}


def screen_resize(sid: str, cols: int, rows: int) -> dict[str, Any]:
    return {"t": "screen.resize", "sid": sid, "cols": cols, "rows": rows}


def exec_cmd(
    *,
    exec_id: str,
    command: list[str],
    timeout: int,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    stdin: str | None = None,
    stream: bool = False,
) -> dict[str, Any]:
    """``stream`` asks for each stderr line as the command writes it, one
    ``exec.output`` frame per line ahead of ``exec.result``. A connector built
    before that frame ignores the field and sends the result alone."""
    msg: dict[str, Any] = {
        "t": "exec",
        "id": exec_id,
        "command": command,
        "timeout": timeout,
    }
    if cwd:
        msg["cwd"] = cwd
    if env:
        msg["env"] = env
    if stdin:
        msg["stdin"] = stdin
    if stream:
        msg["stream"] = True
    return msg


def exec_cancel(exec_id: str) -> dict[str, Any]:
    return {"t": "exec.cancel", "id": exec_id}


def local_fs_grants(
    *, grants_id: str, device_id: str, grants: list[dict[str, Any]]
) -> dict[str, Any]:
    """Hand the device its copy of the grant set (本机目录授权).

    The device keeps its own copy and enforces from it, so this is not a
    notification — it is what the device is allowed to do. ``grants`` is the
    complete live set for this machine, not a delta: a grant missing from it is a
    revoked grant, and a device that merged deltas could not express a revoke.

    The payload rides in ``value``, the same way session.list carries its screens,
    so no new field is added to the frozen ``link.Msg`` union.
    """
    return {
        "t": "localfs.grants",
        "id": grants_id,
        "value": {"device_id": device_id, "grants": grants},
    }


def local_fs_op(*, op_id: str, op: dict[str, Any]) -> dict[str, Any]:
    """Ask the device to read, write or list inside a granted directory.

    ``op`` is ``localfs.Op`` on the Go side: kind, path, project_id, and for a
    write the content. The device decides again, with the disk in front of it —
    this message is a question, never an instruction the device is expected to
    obey. See cli/internal/localfs/wire.go.
    """
    return {"t": "localfs.op", "id": op_id, "value": op}


def execution_call(
    *, call_id: str, state: str, method: str, params: dict[str, Any], timeout: int
) -> dict[str, Any]:
    """Ask the resident executor under ``state`` to run one method.

    ``stdin`` is the request the connector writes verbatim into the executor
    socket (``cli/internal/host/executor.go``), so its bytes are part of the
    contract, not an encoding detail of this process: the frame is pinned by
    ``backend/tests/fixtures/wire/execution-call.json``, which the Go side reads
    too.
    """
    return {
        "t": "execution.call",
        "id": call_id,
        "path": state,
        "stdin": json.dumps({"method": method, "params": params}),
        "timeout": int(timeout),
    }


def execution_run(
    *, call_id: str, command: list[str], stdin: str, timeout: int
) -> dict[str, Any]:
    """Run one program on the machine and hand back everything it prints.

    Answered as an ``execution_call`` is, by ``execution.data`` frames and an
    ``execution.result`` (``cli/internal/host/executor.go`` ``runProgram``), so
    its output is as large as the program made it: the one-shot ``exec_cmd``
    caps each stream at 1 MiB. ``stdin`` goes to the program's standard input
    verbatim. Pinned by ``backend/tests/fixtures/wire/execution-run.json``.
    """
    return {
        "t": "execution.run",
        "id": call_id,
        "command": list(command),
        "stdin": stdin,
        "timeout": int(timeout),
    }


def update() -> dict[str, Any]:
    """Tell the device to replace its connector binary and hand off to it.

    Understood by every connector we have ever shipped, which is what makes it
    the way out of version drift: the machine that is too old to receive a new
    frame is not too old to receive this one.
    """
    return {"t": "update"}
