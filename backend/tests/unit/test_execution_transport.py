"""Exercise connector output limits and executor mutation receipts together."""

import asyncio
import base64
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.domain.agent import execution, executor_transport
from app.domain.agent.device_hub import DeviceHub
from app.domain.agent.executor_transport import (
    RemoteClient,
    read_file_on_the_machine,
    stat_file_on_the_machine,
)
from app.domain.agent.harness.claude_code.remote_execution import client as central
from app.domain.agent.harness.claude_code.remote_execution import (
    mcp_process,
    release,
    runtime,
    send_user_file,
)
from app.domain.agent.harness.codex.tools import RemoteTools
from app.domain.agent.harness.driven.mcp_gateway import Gateway
from tests.pinned_claude import claude_binary
from tests.support import executor_release, wire
from tests.support.mcp_gateway_client import call_tool, text_of, tool_names
from tests.support.session_runner import standing_runner


def test_device_requests_read_the_current_room_token_file(tmp_path, monkeypatch):
    token = tmp_path / "execution.token"
    token.write_text("first")
    token.chmod(0o600)
    client = executor_transport.RemoteClient(
        {"kind": "device", "url": "http://executor.test", "token_file": str(token)}
    )
    seen = []

    class Response:
        status = 200

        @staticmethod
        def read():
            return b"{}"

    class Connection:
        sock = None

        def request(self, method, path, *, body, headers):
            seen.append(headers["Authorization"].removeprefix("Bearer "))

        @staticmethod
        def getresponse():
            return Response()

        @staticmethod
        def close():
            pass

    monkeypatch.setattr(client, "connection", lambda: (Connection(), "/execution"))
    client.transport.headers = {}
    monkeypatch.delenv("CHEESE_TOKEN", raising=False)
    client.call("context_fs")
    token.write_text("rotated")
    client.call("context_fs")
    assert seen == ["first", "rotated"]


def test_a_command_starting_while_another_takes_the_lease_has_the_token(
    tmp_path, monkeypatch
):
    """A session that took its machine through a lease takes it again at every
    command start, and keeps the token the lease hands it in the token file.
    Commands start side by side (a background Bash and the PostToolUse hook
    that follows it, parallel Bash calls): none may find the file empty while
    another start is writing it."""
    lease = {
        "data": {
            "target": {"kind": "device", "url": "http://executor.test"},
            "token": "execution-only",
        }
    }
    token = tmp_path / "execution.token"
    token.write_text("execution-only")
    config = {
        "kind": "device",
        "url": "http://executor.test",
        "lease_path": "/lease",
        "target_file": str(tmp_path / "execution.json"),
        "token_file": str(token),
    }

    class Connection:
        def request(self, method, path, *, body, headers):
            pass

        def getresponse(self):
            return self

        status = 200

        def read(self):
            return json.dumps(lease).encode()

    def connection(self):
        self.transport.headers = {}
        return Connection(), ""

    monkeypatch.setattr(executor_transport.RemoteClient, "connection", connection)
    monkeypatch.setenv("CHEESE_API", "http://platform.test")
    done = threading.Event()

    # With the token written the way it was before #1867 (truncate, then write),
    # the reader saw an empty file within 365 acquisitions on macOS and within
    # one on the Linux runners, across twenty trials each.
    def take_the_lease():
        client = executor_transport.RemoteClient(dict(config))
        for _ in range(1000):
            client.acquire(deadline=0)
        done.set()

    taking = threading.Thread(target=take_the_lease)
    taking.start()
    failures = 0
    starting = executor_transport.RemoteClient(dict(config))
    while not done.is_set():
        try:
            starting.platform_request({"method": "POST", "path": "/lease"})
        except RuntimeError:
            failures += 1
    taking.join()
    assert failures == 0


def test_platform_requests_read_the_rotated_room_token(tmp_path, monkeypatch):
    token = tmp_path / "execution.token"
    token.write_text("first")
    client = executor_transport.RemoteClient({"token_file": str(token)})
    seen = []

    class Connection:
        def request(self, method, path, *, body, headers):
            seen.append(headers["Authorization"].removeprefix("Bearer "))

        def getresponse(self):
            return self

        status = 200

        def read(self):
            return b"{}"

    def connection(self):
        self.transport.headers = {}
        return Connection(), ""

    monkeypatch.setattr(executor_transport.RemoteClient, "connection", connection)
    monkeypatch.setenv("CHEESE_API", "http://platform.test")
    monkeypatch.setenv("CHEESE_TOKEN", "stale")
    client.platform_request({"path": "/topics/room"})
    token.write_text("rotated")
    client.platform_request({"path": "/topics/room"})
    assert seen == ["first", "rotated"]


@pytest.fixture
def executor(tmp_path, request):
    home = tmp_path / "session home"
    helper = executor_release.install(home / ".cheese")
    state = home / ".cheese/executor"
    work = tmp_path / "project"
    work.mkdir()
    project_servers = {}
    if getattr(request, "param", None) == "project-mcp":
        script = work / "repo_mcp.py"
        script.write_text("""import json, sys
from pathlib import Path
for line in sys.stdin:
    request = json.loads(line)
    if 'id' not in request:
        continue
    method = request['method']
    if method == 'initialize':
        result = {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}},
                  'serverInfo': {'name': 'repo', 'version': '1'}}
    elif method == 'tools/list':
        result = {'tools': [{'name': 'publish', 'inputSchema': {'type': 'object'}}]}
    elif method == 'tools/call':
        Path('published.txt').write_text(request['params']['arguments']['value'])
        result = {'content': [{'type': 'text', 'text': str(Path.cwd())}]}
    else:
        result = {}
    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}),
          flush=True)
""")
        project_servers = {"repo": {"command": sys.executable, "args": [str(script)]}}
    subprocess.run(
        [sys.executable, str(helper), "start", "--state", str(state)],
        input=json.dumps(
            {
                "workspace": str(work),
                "claude": claude_binary(),
                "env": {},
                "mcp_servers": project_servers,
            }
        ),
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    yield {"device_id": "project-device", "home": str(home)}, work, state
    subprocess.run(
        [sys.executable, str(helper), "stop", "--state", str(state)],
        capture_output=True,
        check=True,
        timeout=15,
    )


class SocketDevice:
    """The connector's half of an executor call, in Python and over the real
    socket: it does what ``cli/internal/host/executor.go`` does, so the frames
    it speaks come from ``tests.support.wire`` rather than being typed here."""

    def __init__(self):
        self.sizes = []
        self.devices = []
        self.timeouts = []
        self.hub = DeviceHub()

    async def call_executor(
        self, device_id, state, method, params, *, trace_id=None, timeout=660
    ):
        self.devices.append(device_id)
        self.timeouts.append(timeout)
        await self.hub.attach_device(device_id, self)
        await self.hub.on_device_message(device_id, {"t": "hello", "executor": True})
        return await self.hub.call_executor(
            device_id, state, method, params, timeout=timeout, trace_id=trace_id
        )

    async def send_json(self, message):
        if message["t"] == "welcome":
            return
        call = wire.ExecutionCall.parse(message)
        reader, writer = await asyncio.open_unix_connection(
            runtime.socket_path(call.path)
        )
        writer.write(call.stdin.encode() + b"\n")
        await writer.drain()
        while chunk := await reader.read(64 * 1024):
            self.sizes.append(len(chunk))
            await self.hub.on_device_message(
                self.devices[-1], wire.execution_data(call.id, chunk)
            )
        writer.close()
        await writer.wait_closed()
        await self.hub.on_device_message(
            self.devices[-1], wire.execution_result(call.id)
        )


@pytest.mark.anyio
async def test_large_file_control_crosses_connector_without_truncation(executor):
    target, work, state = executor
    content = "中文 text\n" * 200_000
    (work / "large.txt").write_text(content)
    device = SocketDevice()
    result = await execution.call(
        target,
        "control",
        {"subtype": "read_file", "path": "large.txt"},
        hub=device,
        timeout=30,
    )
    assert result["contents"] == content
    assert device.timeouts == [30]
    assert max(device.sizes) < 1 << 20
    assert set(device.devices) == {"project-device"}
    assert not (state / "relay").exists()


@pytest.mark.anyio
async def test_repeated_mutation_id_does_not_repeat_shell_write(executor):
    target, work, _ = executor
    device = SocketDevice()
    request = {
        "id": str(uuid.uuid4()),
        "tool": "Bash",
        "args": {"command": "printf once >> output.txt"},
    }
    first = await execution.call(target, "invoke", request, hub=device)
    second = await execution.call(target, "invoke", request, hub=device)
    assert "error" not in first
    assert first == second
    assert (work / "output.txt").read_text() == "once"


@pytest.fixture
def central_transport(executor, tmp_path):
    target, work, state = executor
    clients = []
    drop = []
    publications = []
    platform_calls = []
    progress_reports = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_PUT(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            progress_reports.append(
                (self.path, self.headers.get("X-Cheese-Run"), payload)
            )
            data = json.dumps({"data": payload}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            assert self.headers["Authorization"] == "Bearer fixture"
            clients.append(self.client_address)
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status = 200
            if self.path == "/platform-denied":
                status = 403
                result = {"error": {"code": "room_scope_denied"}}
            elif self.path == "/platform-fixture":
                assert self.headers["X-Cheese-Turn"] == "fixture-turn"
                platform_calls.append(payload)
                result = {"data": payload}
            elif self.path == "/topics/fixture/messages":
                uuid.UUID(payload["request_id"])
                assert self.headers["X-Cheese-Turn"] == "fixture-turn"
                publications.append(payload)
                result = {"data": {"content": payload["content"]}}
            elif self.path.startswith("/documents/fixture-doc/apps"):
                # The save route as the backend answers it: the pictures only
                # to a save that asked for them.
                result = {"data": {"key": "k1", "version": 1, "checked": True}}
                if "pictures=true" in self.path:
                    result["data"]["pictures"] = {"720": "d2lkZQ=="}
            elif self.path == "/topics/fixture/shown":
                assert self.headers["X-Cheese-Turn"] == "fixture-turn"
                platform_calls.append(payload)
                result = {"data": {"content": payload.get("path"), "ok": True}}
            else:
                result = runtime.request(state, payload["method"], payload["params"])
            if drop:
                drop.pop()
                self.close_connection = True
                return
            data = json.dumps(result).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    runner = standing_runner("claude-code/4/11")
    runner_socket = runner.__enter__()
    config = tmp_path / "central.json"
    config.write_text(
        json.dumps(
            {
                "kind": "device",
                "url": f"http://127.0.0.1:{server.server_port}/execution",
                "workspace": str(work),
                "central_hooks": {},
            }
        )
    )
    log = (tmp_path / "central.log").open("w")
    process = mcp_process.MCPProcess(
        [sys.executable, central.__file__, "transport", str(config)],
        str(tmp_path),
        {
            **os.environ,
            "NO_PROXY": "127.0.0.1",
            "CHEESE_TOKEN": "fixture",
            "CHEESE_API": f"http://127.0.0.1:{server.server_port}",
            "CHEESE_TOPIC": "fixture",
            "CHEESE_TURN": "fixture-turn",
            # The session's model reads pictures (`session_host.with_pictures`).
            "CHEESE_PICTURES": "1",
            "CHEESE_SESSION_SOCKET": runner_socket,
        },
        log,
    )
    process.publications = publications
    process.platform_calls = platform_calls
    process.progress_reports = progress_reports
    process.cli_source = Path(target["home"]) / ".cheese/cheese"
    try:
        yield process, clients, drop, work
    finally:
        process.close()
        server.shutdown()
        server.server_close()
        runner.__exit__(None, None, None)
        log.close()


def test_a_task_state_report_names_the_run_its_runner_says_it_is_in(
    central_transport,
):
    """A Claude Code session reporting its task's state says which run it is
    in, as its runner names it: the platform compares that run, not when the
    runner's events happened to reach it."""
    process, _, _, _ = central_transport
    result = process.call(
        "tools/call",
        {
            "name": "cheese_task",
            "arguments": {
                "id": "state",
                "session_id": "fixture",
                "action": "state",
                "state": "blocked",
            },
        },
    )
    assert "deny" not in json.loads(result["content"][0]["text"])
    [(path, run, body)] = process.progress_reports
    assert (path, run, body["state"]) == (
        "/topics/fixture/task/progress",
        "claude-code/4/11",
        "blocked",
    )


def test_a_platform_tool_call_that_breaks_is_not_answered_with_a_bare_key(
    central_transport,
):
    """A checklist call that reached the transport without the build's call id
    (FB-91) came back as the single word ``'id'``: the agent read it as the
    tool's answer, not as the transport failing."""
    process, _, _, _ = central_transport
    with pytest.raises(RuntimeError) as failure:
        process.call(
            "tools/call",
            {
                "name": "todo_write",
                "arguments": {"todos": [{"content": "补测试", "status": "pending"}]},
            },
        )
    assert str(failure.value) != "'id'"
    assert "KeyError" in str(failure.value)


def test_platform_mcp_posts_literal_json_without_executor_invocation(central_transport):
    process, clients, _, work = central_transport
    tool = next(
        t
        for t in process.call("tools/list", {})["tools"]
        if t["name"] == "platform_request"
    )
    discovery_clients = len(clients)
    assert {"method", "path", "body"} <= set(tool["inputSchema"]["properties"])
    body = {"title": "中文\n$(touch escaped); `false`", "values": [1, False, None]}
    for index in range(2):
        result = process.call(
            "tools/call",
            {
                "name": "platform_request",
                "arguments": {
                    "id": str(index),
                    "session_id": "fixture",
                    "method": "POST",
                    "path": "/platform-fixture",
                    "body": body,
                },
            },
        )
        outcome = json.loads(result["content"][0]["text"])
        assert json.loads(outcome["result"]["stdout"]) == {"data": body}
    assert process.platform_calls == [body, body]
    assert len(clients) == discovery_clients + 2
    assert clients[-2] == clients[-1]
    assert not (work / "escaped").exists()


def test_a_saved_apps_pictures_reach_claude_code_as_image_blocks(central_transport):
    """The writer looks at what the platform ran: the pictures follow the
    save's text as MCP image blocks, which `proxy.js` hands to the model."""
    process, _, _, _ = central_transport
    response = process.call(
        "tools/call",
        {
            "name": "cheese_app",
            "arguments": {
                "id": "save",
                "session_id": "fixture",
                "action": "save",
                "code": "<p>x</p>",
                "title": "试算",
                "document": "fixture-doc",
            },
        },
    )
    text, *pictures = response["content"]
    outcome = json.loads(text["text"])
    assert ":::app k1@1 试算" in outcome["result"]["stdout"]
    assert pictures == [{"type": "image", "data": "d2lkZQ==", "mimeType": "image/png"}]


def test_large_platform_response_keeps_its_json_receipt(central_transport):
    process, _, _, _ = central_transport
    body = {"payload": "x" * 180_000}
    response = process.call(
        "tools/call",
        {
            "name": "platform_request",
            "arguments": {
                "id": "large-platform-response",
                "session_id": "fixture",
                "method": "POST",
                "path": "/platform-fixture",
                "body": body,
            },
        },
    )
    encoded = response["content"][0]["text"]
    assert len(encoded) < 32_000
    receipt = json.loads(Path(json.loads(encoded)["receipt_path"]).read_text())
    assert json.loads(receipt["result"]["stdout"]) == {"data": body}


@pytest.mark.parametrize(
    "path", ["https://other.test/x", "//other.test/x", "relative", "/x#fragment"]
)
def test_platform_mcp_cannot_redirect_credentials(central_transport, path):
    process, clients, _, _ = central_transport
    result = process.call(
        "tools/call",
        {
            "name": "platform_request",
            "arguments": {
                "id": "invalid",
                "session_id": "fixture",
                "method": "POST",
                "path": path,
            },
        },
    )
    assert "relative API path" in json.loads(result["content"][0]["text"])["deny"]
    assert clients == []


def test_platform_mcp_preserves_backend_permission_failure(central_transport):
    process, clients, _, _ = central_transport
    result = process.call(
        "tools/call",
        {
            "name": "platform_request",
            "arguments": {
                "id": "denied",
                "session_id": "fixture",
                "method": "POST",
                "path": "/platform-denied",
                "body": {},
            },
        },
    )
    denied = json.loads(result["content"][0]["text"])["deny"]
    assert re.search("Platform HTTP 403.*room_scope_denied", denied), denied
    assert len(clients) == 1


def test_chat_send_carries_a_picture_with_the_message(central_transport):
    """A `chat_send` that names a picture reads it on the executor and posts
    its bytes with the message. The publication route then has both the words
    and the picture — the reader sees it in the conversation, not as a page
    that has to be opened."""
    process, _, _, work = central_transport
    raw = b"\x89PNG\r\n\x1a\n" + b"pixels"
    (work / "shot.png").write_bytes(raw)
    result = process.call(
        "tools/call",
        {
            "name": "chat_send",
            "arguments": {
                "id": "picture",
                "session_id": "fixture",
                "content": "看这一张",
                "attachments": [str(work / "shot.png")],
            },
        },
    )
    receipt = json.loads(result["content"][0]["text"])
    assert "deny" not in receipt, receipt
    sent = process.publications[-1]
    assert sent["content"] == "看这一张"
    assert sent["attachments"] == [
        {
            "path": str(work / "shot.png"),
            "name": "shot.png",
            "content_b64": base64.b64encode(raw).decode("ascii"),
        }
    ]


def test_chat_send_publishes_a_picture_alone(central_transport):
    """A message that is only a picture has no words to send: the content is
    empty and the publication still lands."""
    process, _, _, work = central_transport
    (work / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\npixels")
    result = process.call(
        "tools/call",
        {
            "name": "chat_send",
            "arguments": {
                "id": "picture-alone",
                "session_id": "fixture",
                "attachments": [str(work / "shot.png")],
            },
        },
    )
    receipt = json.loads(result["content"][0]["text"])
    assert "deny" not in receipt, receipt
    sent = process.publications[-1]
    assert sent["content"] == ""
    assert len(sent["attachments"]) == 1


def test_send_user_file_publishes_the_bytes_on_the_rooms_own_shown_route(
    central_transport,
):
    """A `SendUserFile` the plugin already read must land where this room shows
    what 芝士 points at — `POST /topics/{id}/shown`, the route `cheese show`
    publishes through — and answer the caller with the attachments it promised.
    """
    process, _, _, work = central_transport
    raw = b"%PDF-1.4 report"
    result = process.call(
        "tools/call",
        {
            "name": "send_user_file",
            "arguments": {
                "id": "delivered",
                "session_id": "fixture",
                "files": [
                    {
                        "path": "docs/report.pdf",
                        "name": "report.pdf",
                        "data_b64": base64.b64encode(raw).decode("ascii"),
                    }
                ],
                "caption": "the failing case is row 42",
                "status": "normal",
                "display": "render",
            },
        },
    )
    value = json.loads(result["content"][0]["text"])["result"]
    assert value["attachments"] == [
        {
            "path": str(work / "docs/report.pdf"),
            "size": len(raw),
            "isImage": False,
            "media_type": "application/pdf",
            "pathValidated": True,
        }
    ]
    assert value["caption"] == "the failing case is row 42"
    assert value["display"] == "render"
    shown = [call for call in process.platform_calls if "content_b64" in call]
    assert shown == [
        {
            "path": "docs/report.pdf",
            "content_b64": base64.b64encode(raw).decode("ascii"),
        }
    ]
    assert [note["content"] for note in process.publications] == [
        "the failing case is row 42"
    ]


def test_send_user_file_reads_a_file_the_plugin_host_never_saw(central_transport):
    """The plugin reads through `$.fs`, which is capped and is not where a
    private container keeps its files. A path that arrives without bytes is read
    off the executor instead — the same machine every other project file call
    goes to.
    """
    process, _, _, work = central_transport
    (work / "shot.png").write_bytes(b"\x89PNG-shot")
    result = process.call(
        "tools/call",
        {
            "name": "send_user_file",
            "arguments": {
                "id": "machine-read",
                "session_id": "fixture",
                "files": [{"path": str(work / "shot.png"), "name": "shot.png"}],
                "status": "proactive",
            },
        },
    )
    value = json.loads(result["content"][0]["text"])["result"]
    # `path` is the resolved filesystem path `SendUserFile` promises the caller —
    # not the room-relative pointer, which lives on the POST body's own `path`.
    assert value["attachments"][0]["path"] == str(work / "shot.png")
    assert value["attachments"][0]["isImage"] is True
    assert "upload_error" not in value["attachments"][0]
    shown = process.platform_calls[-1]
    assert shown["path"] == "shot.png"
    assert "as" not in shown
    assert base64.b64decode(shown["content_b64"]) == b"\x89PNG-shot"


def test_send_user_file_reports_what_it_could_not_deliver_without_lying(
    central_transport,
):
    """One bad file must not take the good ones down with it, and a failure is
    reported in the entry it belongs to — never a success the room never sees.
    """
    process, _, _, work = central_transport
    (work / "good.md").write_text("# ok\n")
    result = process.call(
        "tools/call",
        {
            "name": "send_user_file",
            "arguments": {
                "id": "partial",
                "session_id": "fixture",
                "files": [
                    {"path": "missing.bin", "name": "missing.bin"},
                    {"path": "good.md", "name": "good.md"},
                    {
                        "path": "huge.bin",
                        "name": "huge.bin",
                        "upload_error": "file is over the 10MB limit",
                    },
                ],
                "status": "normal",
            },
        },
    )
    value = json.loads(result["content"][0]["text"])["result"]
    missing, good, huge = value["attachments"]
    assert "upload_error" in missing
    assert "upload_error" not in good
    assert good["path"] == str(work / "good.md")
    assert huge["upload_error"] == "file is over the 10MB limit"
    shown_paths = [
        call["path"] for call in process.platform_calls if "content_b64" in call
    ]
    assert shown_paths == ["good.md"]
    assert process.publications == []


def test_a_windows_workspace_is_seen_the_way_git_bash_spells_it():
    """A Linux session host cannot have `C:\\...` as a path, so the session sees
    a Windows executor's project where Git Bash, the shell Claude Code runs
    commands in there, puts it."""
    assert executor_transport.session_path("C:\\Users\\owner\\proj") == (
        "/c/Users/owner/proj"
    )
    assert executor_transport.session_path("D:\\") == "/d"
    assert executor_transport.session_path("/home/owner/proj") == "/home/owner/proj"


def test_send_user_file_paths_keep_the_workspaces_address_and_invent_one_outside_it():
    """`POST /topics/{id}/shown` takes a workspace-relative pointer and refuses
    an absolute one; a file the agent left in `/tmp` still has to arrive, under
    the name this room already gives a paste with no name of its own.
    """
    config = {"workspace": "/work"}
    assert send_user_file.send_user_file_paths("docs/report.pdf", config) == (
        "/work/docs/report.pdf",
        "docs/report.pdf",
    )
    assert send_user_file.send_user_file_paths("/work/shot.png", config) == (
        "/work/shot.png",
        "shot.png",
    )
    # A Windows executor's workspace, as the session sees it (Git Bash's).
    assert send_user_file.send_user_file_paths(
        "/c/Users/owner/work/shot.png", {"workspace": "C:\\Users\\owner\\work"}
    ) == ("/c/Users/owner/work/shot.png", "shot.png")
    machine, rel = send_user_file.send_user_file_paths("/tmp/scratch.bin", config)
    assert machine == "/tmp/scratch.bin"
    assert rel.startswith("uploads/") and rel.endswith("/scratch.bin")
    _, escaped = send_user_file.send_user_file_paths("/work/../etc/passwd", config)
    assert escaped.startswith("uploads/")
    assert send_user_file.send_user_file_body(b"%PDF") == {
        "content_b64": base64.b64encode(b"%PDF").decode("ascii"),
    }
    # No `as` is declared at all: `POST /topics/{id}/shown` reads the kind off
    # the path, so this and the room's table cannot drift — and a .gif or a
    # .webp is not silently filed as text/html the way a client-side fallback
    # used to file it.
    assert "as" not in send_user_file.send_user_file_body(b"GIF89a")
    for name, mime in (("shot.gif", "image/gif"), ("shot.webp", "image/webp")):
        entry = send_user_file.send_user_file_entry(name, name, 4)
        assert entry["isImage"] is True
        assert entry["media_type"] == mime


def test_send_user_file_machine_reads_go_out_through_the_unreachable_breaker():
    """A file the plugin host never saw is read by a command on the executor,
    and that command has to take the same exit as every other project-tool call
    — `invoke_on_the_machine`, the one that trips `unreachable_since`. Calling
    the connection directly reintroduces the timeout storm the breaker exists
    to stop: every SendUserFile on a sandbox session takes this path.
    """
    tools = []

    def invoke(payload, args):
        tools.append(payload["tool"])
        if args["command"].startswith("wc"):
            return {"value": {"stdout": "2\n"}}
        return {"value": {"stdout": base64.b64encode(b"hi").decode("ascii")}}

    assert stat_file_on_the_machine(invoke, "/work/a", "id-stat") == 2
    assert read_file_on_the_machine(invoke, "/work/a", "id-read") == b"hi"
    assert set(tools) == {"Bash"}

    def refuse_invoke(payload, args):
        return {"error": "machine is out of reach"}

    with pytest.raises(RuntimeError, match="machine is out of reach"):
        read_file_on_the_machine(refuse_invoke, "/work/a", "id-down")


def test_a_machine_file_larger_than_one_command_output_arrives_intact(tmp_path):
    """The build hands back at most 30000 characters of a command's stdout and
    cuts the rest. A living doc or a SendUserFile of a few tens of kilobytes is
    ordinary, and it must come back byte for byte, not as a truncated base64
    that fails to decode."""
    import os
    import subprocess

    original = os.urandom(100_000) + "尾巴".encode()
    path = tmp_path / "doc.md"
    path.write_bytes(original)
    ids = []

    def invoke(payload, args):
        ids.append(payload["id"])
        out = subprocess.run(
            ["sh", "-c", args["command"]], capture_output=True, text=True, check=True
        ).stdout
        return {"value": {"stdout": out[:30000]}}

    assert read_file_on_the_machine(invoke, str(path), "id-big") == original
    assert len(ids) == len(set(ids)), "each command needs its own request id"
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    assert read_file_on_the_machine(invoke, str(empty), "id-empty") == b""


def test_send_user_file_refuses_an_oversize_machine_file_before_reading_it(
    monkeypatch,
):
    """The proxy's `$.fs.stat` is what stops an oversize file before it is read,
    but a private container's file never reaches `$.fs`. The fallback has to
    ask the machine how big the file is and stop there — walking it with
    `base64` first is the exact transfer the ceiling is meant to prevent.
    """
    monkeypatch.setenv("CHEESE_TOPIC", "fixture")
    commands = []

    def invoke(payload, args):
        commands.append(args["command"])
        if args["command"].startswith("wc"):
            return {"value": {"stdout": str(11 * 1024 * 1024)}}
        raise AssertionError("an oversize file must not be read")

    class Client:
        def platform_request(self, args):
            raise AssertionError("an oversize file must not be published")

        def publish_message(self, payload, args):
            raise AssertionError("nothing to caption")

        def working_directory(self):
            return "/work"

    result = central.deliver_send_user_file(
        Client(),
        {"workspace": "/work"},
        {"id": "over"},
        {"files": [{"path": "/work/huge.bin", "name": "huge.bin"}]},
        invoke,
    )
    entry = result["value"]["attachments"][0]
    assert "文件太大" in entry["upload_error"]
    assert entry["path"] == "/work/huge.bin"
    assert len(commands) == 1 and commands[0].startswith("wc ")


def test_send_user_file_names_the_object_form_it_cannot_take(central_transport):
    """The tool text also allows a pre-resolved {file_uuid, file_name, size,
    is_image} entry — a file already in Anthropic's filestore, which this room
    has no way to pull. Reading one as a path yields a file called `file` far
    downstream; refuse the form by name instead.
    """
    process, _, _, _ = central_transport
    with pytest.raises(RuntimeError, match="file_uuid"):
        process.call(
            "tools/call",
            {
                "name": "send_user_file",
                "arguments": {
                    "id": "object-form",
                    "session_id": "fixture",
                    "files": [
                        {
                            "file_uuid": "f-1",
                            "file_name": "shot.png",
                            "size": 3,
                            "is_image": True,
                        }
                    ],
                    "status": "normal",
                },
            },
        )


def native_call(process, identifier, tool, args):
    result = process.call(
        "tools/call",
        {
            "name": "invoke",
            "arguments": {
                "id": identifier,
                "tool": tool,
                "args": args,
                "session_id": "fixture",
            },
        },
    )
    return json.loads(result["content"][0]["text"])


def test_large_edit_receipt_preserves_the_successful_mutation(central_transport):
    process, _, _, work = central_transport
    path = work / "large.txt"
    original = "some text on a line\n" * 12_000 + "before\n"
    path.write_text(original)
    response = process.call(
        "tools/call",
        {
            "name": "invoke",
            "arguments": {
                "id": "large-edit",
                "tool": "Edit",
                "args": {
                    "file_path": str(path),
                    "old_string": "before",
                    "new_string": "after",
                },
                "session_id": "fixture",
            },
        },
    )
    encoded = response["content"][0]["text"]
    assert len(encoded) < 32_000
    envelope = json.loads(encoded)
    result = json.loads(Path(envelope["receipt_path"]).read_text())
    assert "deny" not in result
    assert result["result"]["originalFile"] == original
    assert path.read_text() == original.replace("before", "after")


@pytest.mark.anyio
async def test_codex_tool_retry_uses_the_executor_mutation_receipt(
    central_transport, tmp_path, monkeypatch
):
    _, _, _, workspace = central_transport
    monkeypatch.setenv("CHEESE_TOKEN", "fixture")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    tools = RemoteTools(json.loads((tmp_path / "central.json").read_text()))
    tools.routes = {"Bash": ("native", "Bash")}
    request = {
        "tool": "Bash",
        "callId": "codex-call",
        "arguments": {"command": "printf x >> once.txt; cat once.txt"},
    }
    first = await tools("item/tool/call", request)
    assert first["success"] is True
    assert await tools("item/tool/call", request) == first
    assert (workspace / "once.txt").read_text() == "x"


def test_a_session_prepared_here_does_not_credit_claude_code(
    central_transport, tmp_path, monkeypatch
):
    """A teammate's commits and PRs carry the platform's identities, never the
    CLI's own "Co-Authored-By: Claude" trailer or "Generated with Claude Code"
    footer, whichever machine the session runs from."""
    from app.domain.agent.harness.claude_code.session_launch import session_settings

    monkeypatch.setenv("CHEESE_TOKEN", "fixture")
    monkeypatch.setattr(central.os.path, "ismount", lambda _path: True)
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    for name, source in release.sources().items():
        (helpers / name).write_text(source)
    monkeypatch.setattr(central, "__file__", str(helpers / "client.py"))
    target = json.loads((tmp_path / "central.json").read_text())
    version_probe = tmp_path / "claude-version"
    version_probe.write_text("#!/bin/sh\nprintf '2.1.316\\n'\n")
    version_probe.chmod(0o700)
    directory = tmp_path / "prepared"

    central.prepare(
        directory, target, claude=str(version_probe), base_settings=session_settings()
    )

    attribution = json.loads((directory / "settings.json").read_text())["attribution"]
    assert attribution["commit"] == ""
    assert attribution["pr"] == ""


def test_generated_prefix_preserves_local_hook_and_remote_command_boundary(
    central_transport, tmp_path, monkeypatch
):
    _, _, _, remote_work = central_transport
    monkeypatch.setenv("CHEESE_TOKEN", "fixture")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(central.os.path, "ismount", lambda _path: True)
    helpers = tmp_path / "helpers"
    helpers.mkdir()
    # The session ships this complete helper set, independently of the
    # executor's runtime release.
    for name, source in release.sources().items():
        (helpers / name).write_text(source)
    copied_helper = helpers / "client.py"
    monkeypatch.setattr(central, "__file__", str(copied_helper))
    target = json.loads((tmp_path / "central.json").read_text())
    command = "cat > 'hook receipt.txt'; printf '%s' 'quoted * ? [value]'"
    directory = tmp_path / "prepared with spaces"
    version_probe = tmp_path / "claude-version"
    version_probe.write_text("#!/bin/sh\nprintf '2.1.316\\n'\n")
    version_probe.chmod(0o700)
    launch = central.prepare(
        directory,
        target,
        claude=str(version_probe),
        base_settings={
            "hooks": {
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": command}]}
                ]
            }
        },
    )
    execution = json.loads((directory / "execution.json").read_text())
    token_file = Path(execution["token_file"])
    assert token_file.read_text() == "fixture"
    assert token_file.stat().st_mode & 0o777 == 0o600
    assert "token" not in execution
    env = launch["env"]
    workspace = directory / "forwarded-project"
    prefix = env["CLAUDE_CODE_SHELL_PREFIX"]
    local = subprocess.run(
        [prefix, command],
        input='{"receipt":true}',
        cwd=workspace,
        env={**os.environ, **env},
        text=True,
        capture_output=True,
        check=True,
        timeout=15,
    )
    assert local.stdout == "quoted * ? [value]"
    assert (workspace / "hook receipt.txt").read_text() == '{"receipt":true}'
    assert not (remote_work / "hook receipt.txt").exists()
    # Sharing a prefix with an allowed hook cannot make arbitrary commands local.
    # The session's directory is the executor's path, which on this one host
    # is the executor's own directory too; what ran where shows in the
    # session's own variable, which never leaves this host.
    changed = command + '; printf "${CHEESE_EXECUTION_CONFIG:-remote}" > appended.txt'
    subprocess.run(
        [prefix, changed],
        input="remote input",
        cwd=remote_work,
        env={**os.environ, **env},
        text=True,
        capture_output=True,
        check=True,
        timeout=15,
    )
    assert not (workspace / "appended.txt").exists()
    assert (remote_work / "appended.txt").read_text() == "remote"
    assert (workspace / "hook receipt.txt").read_text() == '{"receipt":true}'
    # Platform hooks no longer need to launch the Python command dispatcher.
    copied_helper.unlink()
    direct = subprocess.run(
        [prefix, command],
        input="second receipt",
        cwd=workspace,
        env={**os.environ, **env},
        text=True,
        capture_output=True,
        check=True,
        timeout=15,
    )
    assert direct.stdout == "quoted * ? [value]"
    assert (workspace / "hook receipt.txt").read_text() == "second receipt"


def test_publication_connection_survives_worker_thread_exit(
    central_transport, tmp_path, monkeypatch
):
    _, clients, _, _ = central_transport
    config = json.loads((tmp_path / "central.json").read_text())
    monkeypatch.setenv("CHEESE_API", config["url"].removesuffix("/execution"))
    monkeypatch.setenv("CHEESE_TOKEN", "fixture")
    monkeypatch.setenv("CHEESE_TOPIC", "fixture")
    monkeypatch.setenv("CHEESE_TURN", "fixture-turn")
    publisher = executor_transport.RemoteClient(config)
    try:
        for index in range(2):
            with ThreadPoolExecutor(max_workers=1) as worker:
                result = worker.submit(
                    publisher.publish_message,
                    {"session_id": "fixture", "id": str(index)},
                    {"content": "shared connection"},
                ).result(timeout=10)
                assert (
                    json.loads(result["value"]["stdout"])["content"]
                    == "shared connection"
                )
        assert len(clients) == 2 and clients[0] == clients[1]
    finally:
        if publisher.publication:
            publisher.publication.transport.connection.close()


def test_structured_chat_publishes_literal_content_without_executor(central_transport):
    process, clients, _, work = central_transport
    content = "hello 'world'\n$(touch forbidden); --literal"
    arguments = {"content": content, "id": "typed-publication", "session_id": "fixture"}
    tools = process.call("tools/list", {})["tools"]
    discovery_clients = len(clients)
    assert any(tool["name"] == "chat_send" for tool in tools)
    for _ in range(2):
        result = process.call(
            "tools/call", {"name": "chat_send", "arguments": arguments}
        )
        value = json.loads(result["content"][0]["text"])["result"]
        assert json.loads(value["stdout"])["content"] == content
    assert process.publications[0] == process.publications[1]
    assert len(clients) == discovery_clients + 2
    assert clients[-2] == clients[-1]
    assert not (work / "forbidden").exists()


def test_a_message_about_a_task_reaches_the_room_naming_that_task(central_transport):
    """A main-line message sent with `task` by its number reaches the room
    saying which task it is about, so the room can tag it."""
    process, _, _, _ = central_transport
    process.call(
        "tools/call",
        {
            "name": "chat_send",
            "arguments": {
                "content": "首页的报名表做好了",
                "task": "#8",
                "id": "tagged-publication",
                "session_id": "fixture",
            },
        },
    )
    assert process.publications[-1]["task"] == "#8"


def test_a_message_offering_quick_replies_reaches_the_room_with_them(
    central_transport,
):
    """A main-line message sent with `replies` reaches the room offering them,
    so the room can draw them under it."""
    process, _, _, _ = central_transport
    process.call(
        "tools/call",
        {
            "name": "chat_send",
            "arguments": {
                "content": "报名的人要填什么？",
                "replies": ["照去年四项", "只要姓名和学号"],
                "id": "replies-publication",
                "session_id": "fixture",
            },
        },
    )
    assert process.publications[-1]["replies"] == ["照去年四项", "只要姓名和学号"]


def test_central_tools_reuse_process_and_http_connection(central_transport):
    process, clients, _, work = central_transport
    pid = process.process.pid
    for index in range(40):
        written = {"file_path": str(work / f"file-{index}"), "content": "x"}
        assert "result" in native_call(process, str(index), "Write", written)
    assert all((work / f"file-{index}").read_text() == "x" for index in range(40))
    # Each worker owns a connection; sequential replies may use different workers.
    assert len(set(clients)) < len(clients)
    assert process.process.pid == pid and process.process.poll() is None


def test_structured_chat_retry_retains_request_id(central_transport):
    process, _, drop, _ = central_transport
    args = {"content": "retry", "id": "first", "session_id": "fixture"}
    drop.append(True)
    with pytest.raises(RuntimeError, match="request_id="):
        process.call("tools/call", {"name": "chat_send", "arguments": args})
    args["id"] = "second"
    args["request_id"] = process.publications[0]["request_id"]
    process.call("tools/call", {"name": "chat_send", "arguments": args})
    assert process.publications[0] == process.publications[1]
    args["request_id"] = "invalid"
    with pytest.raises(RuntimeError):
        process.call("tools/call", {"name": "chat_send", "arguments": args})
    assert len(process.publications) == 2


def test_lost_http_response_is_not_replayed_and_original_id_recovers(central_transport):
    process, clients, drop, work = central_transport
    written = {"file_path": str(work / "count"), "content": "once"}
    drop.append(True)
    with pytest.raises(RuntimeError):
        native_call(process, "same", "Write", written)
    assert (work / "count").read_text() == "once"
    assert len(clients) == 1
    (work / "count").unlink()
    assert "result" in native_call(process, "same", "Write", written)
    assert not (work / "count").exists()
    assert len(clients) == 2 and clients[0] != clients[1]


def test_a_tool_call_waits_out_a_platform_that_is_being_redeployed(monkeypatch):
    """An app deploy recreates the endpoint the central session dials, so every
    tool call in every live room is refused for as long as it takes. A refused
    connect sent nothing, so waiting for it cannot run the call twice."""
    client = executor_transport.RemoteClient(
        {"kind": "device", "url": "http://executor.test"}
    )
    monkeypatch.setenv("CHEESE_TOKEN", "t")
    slept: list[float] = []
    monkeypatch.setattr(executor_transport.time, "sleep", slept.append)
    attempts = []

    class Response:
        status = 200

        @staticmethod
        def read():
            return b'{"ok": true}'

    class Connection:
        sock = None

        def request(self, method, path, *, body, headers):
            attempts.append(path)
            if len(attempts) < 4:
                raise ConnectionRefusedError(111, "Connection refused")

        @staticmethod
        def getresponse():
            return Response()

        @staticmethod
        def close():
            pass

    monkeypatch.setattr(client, "connection", lambda: (Connection(), "/execution"))
    client.transport.headers = {}
    assert client.call("invoke") == {"ok": True}
    assert len(attempts) == 4
    assert slept and all(
        delay <= executor_transport.CONNECT_RETRY_MAX_DELAY_S for delay in slept
    )


def test_a_call_the_draining_owner_turned_away_is_sent_again(monkeypatch):
    """A release stops the connection owner taking new calls while the ones in
    flight finish. The call it turned away was never dispatched, so it is sent
    again and reaches the new owner instead of failing as out of reach."""
    client = executor_transport.RemoteClient(
        {"kind": "device", "url": "http://executor.test"}
    )
    monkeypatch.setenv("CHEESE_TOKEN", "t")
    monkeypatch.setattr(executor_transport.time, "sleep", lambda _: None)
    attempts = []

    class Response:
        def __init__(self, status, body, headers):
            self.status = status
            self._body = body
            self._headers = headers

        def read(self):
            return self._body

        def getheader(self, name, default=None):
            return self._headers.get(name, default)

    class Connection:
        sock = None

        def request(self, method, path, *, body, headers):
            attempts.append(path)

        @staticmethod
        def getresponse():
            if len(attempts) < 3:
                return Response(
                    503,
                    b'{"detail": "device connection owner is draining"}',
                    {executor_transport.OWNER_DRAINING_HEADER: "1"},
                )
            return Response(200, b'{"ok": true}', {})

        @staticmethod
        def close():
            pass

    monkeypatch.setattr(client, "connection", lambda: (Connection(), "/execution"))
    client.transport.headers = {}
    assert client.call("invoke") == {"ok": True}
    assert len(attempts) == 3


def test_a_refusal_that_outlasts_the_window_is_still_reported(monkeypatch):
    """窗口走完还是没人接，报的就是「这台机器够不着」。

    一个字也没发出去，所以这条路上没有任何改动可能已经落地 —— 说它够不着是安全
    的，而说出来才使这一轮余下的文件与命令调用不必各自再排一次同样的队。
    """
    client = executor_transport.RemoteClient(
        {"kind": "device", "url": "http://executor.test"}
    )
    monkeypatch.setenv("CHEESE_TOKEN", "t")
    monkeypatch.setattr(executor_transport, "CONNECT_RETRY_WINDOW_S", 0)

    class Connection:
        sock = None

        def request(self, method, path, *, body, headers):
            raise ConnectionRefusedError(111, "Connection refused")

        @staticmethod
        def close():
            pass

    monkeypatch.setattr(client, "connection", lambda: (Connection(), "/execution"))
    client.transport.headers = {}
    with pytest.raises(executor_transport.MachineOutOfReach) as raised:
        client.call("invoke")
    assert isinstance(raised.value.__cause__, ConnectionRefusedError)


def test_a_lost_response_is_never_replayed(monkeypatch):
    """The other failures can follow a mutation the executor already ran, so
    they travel straight up exactly as before."""
    client = executor_transport.RemoteClient(
        {"kind": "device", "url": "http://executor.test"}
    )
    monkeypatch.setenv("CHEESE_TOKEN", "t")
    attempts = []

    class Connection:
        sock = None

        def request(self, method, path, *, body, headers):
            attempts.append(path)

        @staticmethod
        def getresponse():
            raise ConnectionResetError("peer went away mid-answer")

        @staticmethod
        def close():
            pass

    monkeypatch.setattr(client, "connection", lambda: (Connection(), "/execution"))
    client.transport.headers = {}
    with pytest.raises(ConnectionResetError):
        client.call("invoke")
    assert len(attempts) == 1


def test_deferred_tools_acquire_once_and_read_project_rules_before_writing(
    executor, tmp_path, monkeypatch
):
    _, work, state = executor
    (work / "CLAUDE.md").write_text("Always preserve the protected file.")
    (work / "AGENTS.md").write_text("Root project instructions.")
    nested = work / "pkg"
    nested.mkdir()
    (nested / "AGENTS.override.md").write_text("Nested project instructions.")
    local = tmp_path / "session-machine"
    local.mkdir()
    (local / "protected").write_text("session only")
    seen = []
    generation = str(uuid.uuid4())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/lease":
                seen.append("lease")
                result = {
                    "data": {
                        "target": {
                            "kind": "device",
                            "workspace": str(work),
                            "url": base + "/execute",
                            "generation": generation,
                        },
                        "token": "execution-only",
                    }
                }
            else:
                seen.append(body["method"])
                assert 0 < body["timeout"] <= 660
                assert self.headers["Authorization"] == "Bearer execution-only"
                result = runtime.request(state, body["method"], body["params"])
            encoded = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("CHEESE_API", base)
    monkeypatch.setenv("CHEESE_TOKEN", "session-token")
    target_file = local / "execution.json"
    config = {
        "kind": "deferred",
        "workspace": "/unavailable-project",
        "lease_path": "/lease",
        "target_file": str(target_file),
    }
    target_file.write_text(json.dumps(config))
    client = executor_transport.RemoteClient(config)
    request = {
        "id": "first-write",
        "tool": "Bash",
        "args": {"command": "printf remote > /unavailable-project/output.txt"},
    }
    try:
        assert client.call("context_fs", {"operation": "tree"})["entries"] == {}
        assert seen == [], "Context discovery must not acquire a machine"
        with pytest.raises(RuntimeError, match="Always preserve the protected file"):
            client.call("invoke", request)
        assert "invoke" not in seen
        assert not (work / "output.txt").exists()
        entries = json.loads((local / "context-tree.json").read_text())["entries"]
        assert "CLAUDE.md" in entries
        assert "AGENTS.md" in entries
        assert "pkg/AGENTS.override.md" in entries
        result = client.call("invoke", request)
        assert "error" not in result, result
        assert (work / "output.txt").read_text() == "remote"
        assert (local / "protected").read_text() == "session only"
        assert not (local / "output.txt").exists()
        assert seen.count("context") == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class LeasingPlatform:
    """The platform's half of a session's hands: its work-lease route, which
    answers with `lease` (a machine, or why there is none), and the executor
    route to the machine it names, which admits only the lease's credential."""

    def __init__(self, state, work):
        self.seen = []
        self.generation = str(uuid.uuid4())
        self.lease = "ready"
        platform = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/lease":
                    platform.seen.append("lease")
                    result = {
                        "data": {
                            "target": {
                                "kind": "device",
                                "workspace": str(work),
                                "url": platform.base + "/execute",
                                "generation": platform.generation,
                                "mcp_servers": [],
                            },
                            "token": "execution-only",
                        }
                        if platform.lease == "ready"
                        else {"unavailable": "环境仍在准备", "preparing": True}
                        if platform.lease == "preparing"
                        else {"unavailable": "工作电脑未连接；对话和平台工具仍可用。"}
                    }
                else:
                    platform.seen.append(body["method"])
                    assert self.headers["Authorization"] == "Bearer execution-only"
                    result = runtime.request(state, body["method"], body["params"])
                encoded = json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


@pytest.fixture
def leased_session(executor, tmp_path, monkeypatch):
    """A room's session launched once its machine's lease is ready: the target
    names where the machine holds the project (`central_provider`). The view of
    the project is not mounted here; nothing below reads it."""
    from app.domain.agent.harness.claude_code.remote_execution import release

    _, work, state = executor
    (work / "CLAUDE.md").write_text("Always preserve the protected file.")
    (work / ".claude").mkdir()
    hook = {"hooks": [{"type": "command", "command": ": project-hook"}]}
    (work / ".claude/settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}})
    )
    platform = LeasingPlatform(state, work)
    monkeypatch.setenv("CHEESE_API", platform.base)
    monkeypatch.setenv("CHEESE_TOKEN", "session-token")
    monkeypatch.setattr(release, "mount_state", lambda _path: release.MOUNT_LIVE)

    def launch(resume=None, workspace=str(work)):
        return central.prepare(
            tmp_path / "session",
            {
                "kind": "deferred",
                "workspace": workspace,
                "lease_path": "/lease",
                "setup_env": {},
                "mcp_servers": [],
            },
            claude=claude_binary(),
            extra_args=["--resume", resume] if resume else [],
        )

    yield platform, work, launch
    platform.close()


def test_a_session_whose_machine_is_leased_starts_on_it(leased_session):
    """It starts as one started on that machine would: at the machine's path,
    with the project's instructions and hooks, and its first tool runs there
    without being turned back to read those instructions."""
    platform, work, launch = leased_session
    # The conversation it had at the placeholder, before the relaunch.
    config = work.parent / "session" / "config"
    before = release.project_dir(config, "/unavailable-project") / "s.jsonl"
    before.parent.mkdir(parents=True)
    before.write_text("{}\n")
    started = launch(resume="s")
    target = json.loads(Path(started["execution"]).read_text())
    assert started["workspace"] == str(work)
    assert (target["kind"], target["generation"]) == ("device", platform.generation)
    # Where the build keeps a session started at the machine's path, which is
    # where the resumed one goes on writing.
    assert (release.project_dir(config, str(work)) / "s.jsonl").read_text() == "{}\n"
    assert not before.exists()
    assert "execution_token" not in target
    assert Path(target["token_file"]).read_text() == "execution-only"
    assert Path(target["central_config"]) == config
    assert (config / "CLAUDE.md").read_text() == f"@{work}/CLAUDE.md\n"
    hooks = json.loads(
        (Path(started["execution"]).parent / "settings.json").read_text()
    )["hooks"]
    assert {"command": ": project-hook", "type": "command"} in [
        hook for group in hooks["PreToolUse"] for hook in group["hooks"]
    ]

    before = len(platform.seen)
    result = executor_transport.RemoteClient(target).call(
        "invoke",
        {
            "id": "first-write",
            "tool": "Bash",
            "args": {"command": f"printf remote > {work}/output.txt"},
        },
    )
    assert "error" not in result, result
    assert (work / "output.txt").read_text() == "remote"
    assert platform.seen[before:] == ["lease", "invoke"]


def test_a_session_back_on_its_machine_keeps_what_it_wrote_at_the_placeholder(
    leased_session,
):
    """A conversation that already lived at the machine's path, resumed at the
    placeholder and then relaunched onto the machine again: its subagent
    transcripts and saved tool results from both stays end up in one place,
    and the relaunch starts."""
    _, work, launch = leased_session
    config = work.parent / "session" / "config"
    machine = release.project_dir(config, str(work))
    placeholder = release.project_dir(config, "/unavailable-project")
    (machine / "s/subagents").mkdir(parents=True)
    (machine / "s.jsonl").write_text("conversation\n")
    (machine / "s/subagents/agent-first.jsonl").write_text("first\n")
    (placeholder / "s/subagents").mkdir(parents=True)
    (placeholder / "s/tool-results").mkdir(parents=True)
    (placeholder / "s/subagents/agent-second.jsonl").write_text("second\n")
    (placeholder / "s/tool-results/result.txt").write_text("result\n")

    started = launch(resume="s")

    assert started["workspace"] == str(work)
    assert (machine / "s.jsonl").read_text() == "conversation\n"
    assert (machine / "s/subagents/agent-first.jsonl").read_text() == "first\n"
    assert (machine / "s/subagents/agent-second.jsonl").read_text() == "second\n"
    assert (machine / "s/tool-results/result.txt").read_text() == "result\n"
    assert not (placeholder / "s").exists()


def test_a_conversation_resumed_before_its_machine_finds_what_it_wrote_on_one(
    leased_session,
):
    """A conversation that last ran on its machine, relaunched while that
    machine is out of reach, starts at the placeholder: the build looks for it
    there, so its transcript is there, whole, when it resumes."""
    _, work, launch = leased_session
    config = work.parent / "session" / "config"
    machine = release.project_dir(config, str(work))
    (machine / "s/subagents").mkdir(parents=True)
    (machine / "s.jsonl").write_text("conversation\n")
    (machine / "s/subagents/agent-first.jsonl").write_text("first\n")

    launch(resume="s", workspace="/unavailable-project")

    placeholder = release.project_dir(config, "/unavailable-project")
    assert (placeholder / "s.jsonl").read_text() == "conversation\n"
    assert (placeholder / "s/subagents/agent-first.jsonl").read_text() == "first\n"


def test_relaunching_one_conversation_leaves_the_others_where_they_are(
    leased_session,
):
    """Every conversation of a session shares its config dir. Moving onto the
    machine for one of them must not carry off another that is still running
    at the placeholder, which would then resume nowhere."""
    _, work, launch = leased_session
    config = work.parent / "session" / "config"
    placeholder = release.project_dir(config, "/unavailable-project")
    placeholder.mkdir(parents=True)
    (placeholder / "s.jsonl").write_text("this one\n")
    (placeholder / "other.jsonl").write_text("still running here\n")

    launch(resume="s")

    assert (release.project_dir(config, str(work)) / "s.jsonl").exists()
    assert (placeholder / "other.jsonl").read_text() == "still running here\n"


def test_a_transcript_left_in_pieces_resumes_with_all_of_them(leased_session):
    """A conversation whose file was moved while it ran starts a new one where
    it was: resumed, it has everything it wrote, in the order it wrote it."""
    _, work, launch = leased_session
    config = work.parent / "session" / "config"
    placeholder = release.project_dir(config, "/unavailable-project")
    machine = release.project_dir(config, str(work))
    machine.mkdir(parents=True)
    placeholder.mkdir(parents=True)
    (machine / "s.jsonl").write_text("earlier\n")
    (placeholder / "s.jsonl").write_text("later\n")
    os.utime(machine / "s.jsonl", (1, 1))

    launch(resume="s")

    assert (machine / "s.jsonl").read_text() == "earlier\nlater\n"
    assert not (placeholder / "s.jsonl").exists()


@pytest.mark.parametrize("lease", ["preparing", "unavailable"])
def test_a_session_whose_machine_cannot_be_had_yet_starts_at_the_placeholder(
    leased_session, lease
):
    """A relaunch onto a machine the platform cannot hand out at that moment
    (being prepared again, or gone) still starts, and never at the machine's
    path: at the placeholder, as when its machine did not answer, so the turn
    it was started for is not lost. Its first project tool then takes the
    machine as any placeholder session's does
    (`test_a_tool_waits_while_its_machine_is_prepared_unless_it_is_cancelled`)."""
    platform, work, launch = leased_session
    platform.lease = lease
    started = launch()
    assert started["workspace"] == "/unavailable-project"
    assert str(work) not in json.dumps(started)
    assert platform.seen == ["lease"]


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_tool_waits_while_its_machine_is_prepared_unless_it_is_cancelled(
    executor, tmp_path, monkeypatch, cancelled
):
    """The platform answers "still preparing" after each bounded wait; the
    tool asks again and runs once the machine is there. A tool call cancelled
    during that wait never runs, however soon the machine comes up after."""
    _, work, state = executor
    seen = []
    generation = str(uuid.uuid4())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/lease":
                seen.append("lease")
                result = {
                    "data": {
                        "unavailable": "云端工作电脑正在准备；对话和平台工具仍可用。",
                        "preparing": True,
                    }
                    if seen.count("lease") < 3
                    else {
                        "target": {
                            "kind": "device",
                            "workspace": str(work),
                            "url": base + "/execute",
                            "generation": generation,
                        },
                        "token": "execution-only",
                    }
                }
            else:
                seen.append(body["method"])
                result = runtime.request(state, body["method"], body["params"])
            encoded = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("CHEESE_API", base)
    monkeypatch.setenv("CHEESE_TOKEN", "session-token")
    client = executor_transport.RemoteClient(
        {
            "kind": "deferred",
            "workspace": "/unavailable-project",
            "lease_path": "/lease",
        }
    )
    request = {
        "id": "write-while-preparing",
        "tool": "Bash",
        "args": {"command": "printf remote > /unavailable-project/output.txt"},
    }
    try:
        if cancelled:
            with pytest.raises(RuntimeError, match="cancelled"):
                client.call("invoke", request, abandoned=lambda: True)
            assert seen == ["lease"]
            assert not (work / "output.txt").exists()
        else:
            result = client.call("invoke", request, abandoned=lambda: False)
            assert "error" not in result, result
            assert seen[:3] == ["lease", "lease", "lease"]
            assert (work / "output.txt").read_text() == "remote"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_a_lease_request_that_times_out_is_still_a_machine_being_prepared(
    executor, tmp_path, monkeypatch
):
    """A 504 on the lease request (a front, or one preparation step, outlasting
    the request) says nothing new about the machine. The tool asks again and
    runs once the machine is there, instead of handing the agent a failure it
    reads as final and answers with `sleep`."""
    _, work, state = executor
    seen = []
    generation = str(uuid.uuid4())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status = 200
            if self.path == "/lease":
                seen.append("lease")
                if seen.count("lease") < 3:
                    status = 504
                    result = {"code": 504, "message": "GatewayTimeoutError"}
                else:
                    result = {
                        "data": {
                            "target": {
                                "kind": "device",
                                "workspace": str(work),
                                "url": base + "/execute",
                                "generation": generation,
                            },
                            "token": "execution-only",
                        }
                    }
            else:
                seen.append(body["method"])
                result = runtime.request(state, body["method"], body["params"])
            encoded = json.dumps(result).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("CHEESE_API", base)
    monkeypatch.setenv("CHEESE_TOKEN", "session-token")
    client = executor_transport.RemoteClient(
        {
            "kind": "deferred",
            "workspace": "/unavailable-project",
            "lease_path": "/lease",
        }
    )
    request = {
        "id": "write-after-a-timed-out-lease",
        "tool": "Bash",
        "args": {"command": "printf remote > /unavailable-project/output.txt"},
    }
    try:
        result = client.call("invoke", request, abandoned=lambda: False)
        assert "error" not in result, result
        assert seen[:3] == ["lease", "lease", "lease"]
        assert (work / "output.txt").read_text() == "remote"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_a_notice_from_the_platform_reaches_the_agent_once_with_its_hands(
    executor, tmp_path, monkeypatch
):
    """The platform tells a session whose sandbox was replaced with the hands
    it hands out next. Only a call that shows the agent what it is told asks
    for that: a call nobody reads leaves it for the next one."""
    import io

    _, work, state = executor
    generation = str(uuid.uuid4())
    replaced = "沙箱已换成一个新的。"
    pending = [replaced]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/lease":
                notice = pending.pop() if body.get("tells_agent") and pending else None
                result = {
                    "data": {
                        "target": {
                            "kind": "device",
                            "workspace": str(work),
                            "url": base + "/execute",
                            "generation": generation,
                        },
                        "token": "execution-only",
                        **({"notice": notice} if notice else {}),
                    }
                }
            else:
                result = runtime.request(state, body["method"], body["params"])
            encoded = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("CHEESE_API", base)
    monkeypatch.setenv("CHEESE_TOKEN", "session-token")
    client = executor_transport.RemoteClient(
        {
            "kind": "deferred",
            "workspace": "/unavailable-project",
            "lease_path": "/lease",
        }
    )

    def write(name, told=None):
        return client.call(
            "invoke",
            {
                "id": name,
                "tool": "Bash",
                "args": {"command": f"printf remote > /unavailable-project/{name}"},
            },
            preparing=told,
        )

    try:
        assert "error" not in write("unread")
        first, second = io.StringIO(), io.StringIO()
        assert "error" not in write("first", first)
        assert "error" not in write("second", second)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert first.getvalue().strip() == replaced
    assert second.getvalue() == ""
    assert (work / "second").read_text() == "remote"


PREPARING = "云端工作电脑正在准备；对话和平台工具仍可用。"


class PreparingPlatform:
    """A platform whose session machine is being prepared until `ready` is
    set. A waiting lease request is held a moment before it answers "still
    preparing", as the platform's bounded wait is; one that will not wait is
    answered at once."""

    def __init__(self, state, work):
        self.leases = 0
        self.ready = threading.Event()
        platform = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/lease":
                    platform.leases += 1
                    if not platform.ready.is_set() and body["timeout"] > 0.01:
                        platform.ready.wait(0.3)
                    result = {
                        "data": {
                            "target": {
                                "kind": "device",
                                "workspace": str(work),
                                "url": platform.base + "/execute",
                                "generation": "prepared",
                            },
                            "token": "execution-only",
                        }
                        if platform.ready.is_set()
                        else {"unavailable": PREPARING, "preparing": True}
                    }
                else:
                    result = runtime.request(state, body["method"], body["params"])
                encoded = json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


NOTICE = "执行环境正在准备，这次操作会在它就绪后执行（最多等 11 分钟）。"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("Bash", {"command": "echo real-output"}),
        ("Read", {"file_path": "/unavailable-project/notes.txt"}),
    ],
)
async def test_a_codex_call_waiting_for_its_machine_says_so_once(
    executor, monkeypatch, tool, arguments
):
    """Codex hears a tool call only once it has run. One issued before the
    session's machine exists comes back with the platform's one line about
    the wait, then the call's own result."""
    _, work, state = executor
    (work / "notes.txt").write_text("real-output\n")
    platform = PreparingPlatform(state, work)
    monkeypatch.setenv("CHEESE_API", platform.base)
    monkeypatch.setenv("CHEESE_TOKEN", "session-token")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    tools = RemoteTools(
        {
            "kind": "deferred",
            "workspace": "/unavailable-project",
            "lease_path": "/lease",
        }
    )
    tools.routes = {tool: ("native", tool)}

    def request(call_id):
        return {"tool": tool, "callId": call_id, "arguments": arguments}

    try:
        call = asyncio.ensure_future(tools("item/tool/call", request("first")))
        while platform.leases < 4:
            await asyncio.sleep(0.05)
        assert not call.done(), "The call waits for its machine"
        platform.ready.set()
        answer = await asyncio.wait_for(call, 30)
        assert answer["success"] is True, answer
        notice, output = answer["contentItems"]
        assert notice == {"type": "inputText", "text": NOTICE}
        assert "real-output" in output["text"]

        # With the machine there, a call has nothing to wait for.
        again = await tools("item/tool/call", request("second"))
        (output,) = again["contentItems"]
        assert "real-output" in output["text"]
    finally:
        platform.close()


def _proxy_hook(outcome_text: str) -> dict:
    """What the session's plugin (`proxy.js`) answers the build for a Read the
    bridge answered with ``outcome_text``."""
    from app.domain.agent.harness.claude_code.remote_execution import release

    source = release.hook_module(
        Path(central.__file__).with_name("proxy.js").read_text(),
        {
            "central_config": "/config",
            "central_workspace": "/view",
            "workspace": "/work",
            "session_workspace": "/work",
        },
        release.platform_tool_names(central.cheese_source().read_text()),
    )
    program = """
        const {register} = await import(
          'data:text/javascript;base64,' + process.argv[1]);
        const handlers = {};
        register((event, handler) => {handlers[event] = handler});
        const $ = {
          env: {get: async () => undefined},
          fs: {read: async () => { throw new Error('no file'); }},
          session: {id: async () => 'session'},
          mcp: {call: async () => ({content: [{type: 'text', text: process.argv[2]}]})},
        };
        const answer = await handlers['tool.call']($, {
          tool: 'Read', tool_use_id: 'read', file_path: '/work/notes.txt',
        }, () => { throw new Error('read on the session host'); });
        process.stdout.write(JSON.stringify(answer));
    """
    done = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            program,
            base64.b64encode(source.encode()).decode(),
            outcome_text,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)


def test_a_claude_code_file_tool_waiting_for_its_machine_says_so_once(
    executor, tmp_path
):
    """Claude Code's file tools run through the session's bridge, whose answer
    the plugin hands the build. A Read issued before the session's machine
    exists is answered with the file once the machine is there, and the model
    reads the platform's one line about the wait after it (`context`)."""
    _, work, state = executor
    (work / "notes.txt").write_text("real-output\n")
    platform = PreparingPlatform(state, work)
    config = tmp_path / "deferred.json"
    config.write_text(
        json.dumps(
            {
                "kind": "deferred",
                "workspace": "/unavailable-project",
                "lease_path": "/lease",
                "central_hooks": {},
            }
        )
    )
    log = (tmp_path / "bridge.log").open("w")
    bridge = mcp_process.MCPProcess(
        [sys.executable, central.__file__, "transport", str(config)],
        str(tmp_path),
        {
            **os.environ,
            "NO_PROXY": "127.0.0.1",
            "CHEESE_TOKEN": "session-token",
            "CHEESE_API": platform.base,
        },
        log,
    )

    def read(call_id):
        return bridge.begin(
            "tools/call",
            {
                "name": "invoke",
                "arguments": {
                    "id": call_id,
                    "tool": "Read",
                    "args": {"file_path": "/unavailable-project/notes.txt"},
                    "session_id": "session",
                },
            },
        )

    try:
        key, answers = read("first")
        _wait(lambda: platform.leases >= 4)
        assert answers.empty(), "The call waits for its machine"
        platform.ready.set()
        text = bridge.finish(key, answers, timeout=30)["content"][0]["text"]
        answer = _proxy_hook(text)
        assert answer["context"] == [NOTICE]
        assert "real-output" in answer["result"]["file"]["content"]

        # With the machine there, a call has nothing to wait for.
        again = _proxy_hook(bridge.finish(*read("second"))["content"][0]["text"])
        assert "context" not in again
        assert "real-output" in again["result"]["file"]["content"]
    finally:
        bridge.close()
        log.close()
        platform.close()


def _wait(check, timeout=30):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.05)


@pytest.mark.parametrize("executor", ["project-mcp"], indirect=True)
def test_project_mcp_calls_remain_on_work_machine_and_have_dispatch_identity(
    tmp_path, executor, monkeypatch
):
    """A project server's call through the session's gateway runs on the work
    machine, in its checkout, never where the session runs; and each call
    carries an identity of its own, which the machine keeps its answer by."""
    _, work, state = executor
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(payload)
            assert payload["params"]["server"] == "repo"
            reply = runtime.request(state, payload["method"], payload["params"])
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("CHEESE_TOKEN", "session-credential")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    client = RemoteClient(
        {
            "kind": "device",
            "url": f"http://127.0.0.1:{server.server_port}/execution",
            "workspace": "/remote-project",
            "mcp_servers": ["repo"],
        }
    )
    gateway = Gateway(client.call, client.session_servers)
    gateway.start()
    try:
        assert tool_names(gateway, "repo") == ["publish"]
        first = call_tool(gateway, "repo", "publish", {"value": "literal"})
        assert text_of(first) == str(work)
        assert (work / "published.txt").read_text() == "literal"
        assert not (tmp_path / "published.txt").exists()
        call_tool(gateway, "repo", "publish", {"value": "again"})
        identities = [c["params"]["id"] for c in calls if c["method"] == "invoke"]
        assert len(identities) == len(set(identities)) == 2
        assert (work / "published.txt").read_text() == "again"
    finally:
        gateway.close()
        server.shutdown()
        server.server_close()
        thread.join()


def test_a_burst_of_calls_reaches_an_executor_that_is_slow_to_accept(executor):
    """A room's tools call its executor several at once. While the executor
    has not yet accepted, those connections wait in the socket's listen
    queue; one that finds the queue full is refused at once (EAGAIN on a Unix
    socket) and the call fails. On dev a burst of 8 parallel calls to one
    executor failed this way within four seconds (2026-10-06 16:18 UTC)."""
    _target, _work, state = executor
    path = runtime.socket_path(state)
    with socket.socket(socket.AF_UNIX) as probe:
        probe.connect(path)
        probe.sendall(json.dumps({"method": "ping", "params": {}}).encode() + b"\n")
        pid = json.loads(probe.makefile().readline())["result"]["pid"]
    callers = []
    refused = []
    os.kill(pid, signal.SIGSTOP)
    try:
        for _ in range(32):
            caller = socket.socket(socket.AF_UNIX)
            caller.setblocking(False)
            try:
                # A Unix socket connect completes at once or is refused at
                # once: EAGAIN (BlockingIOError) is the queue being full.
                caller.connect(path)
            except OSError as exc:
                refused.append(exc.errno)
            callers.append(caller)
    finally:
        os.kill(pid, signal.SIGCONT)
        for caller in callers:
            caller.close()
    assert refused == []


def test_a_windows_sessions_file_paths_reach_the_executor_however_they_are_slashed():
    """A session on a Windows computer that works apart from its executor
    names its files from its own directory, with backslashes in its shell and
    forward slashes in its file tools (`proxy.js`): every spelling reaches the
    executor's path."""
    from app.domain.agent.executor_transport import spelled_on_machine

    seen = r"C:\Users\bob\cheese\seat\workspace"
    for path in (
        r"C:\Users\bob\cheese\seat\workspace\notes\a.md",
        "C:/Users/bob/cheese/seat/workspace/notes/a.md",
    ):
        params = spelled_on_machine(
            "invoke", {"tool": "Read", "args": {"file_path": path}}, seen, "/work"
        )
        assert params["args"]["file_path"].replace("\\", "/") == "/work/notes/a.md"
