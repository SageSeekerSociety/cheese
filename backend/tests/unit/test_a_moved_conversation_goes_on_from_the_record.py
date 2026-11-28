"""A moved conversation goes on from the platform's record of it.

When a session starts on another computer, the platform rebuilds its Claude
Code conversation from what it recorded of it (`agent.session_restore`), and
the seat's runner lays that down before it resumes (`claude_code.restore`).
Whether the rebuilt transcript is as good as the original is the pinned
build's to say, so these drive the real runner and the pinned binary against
the deterministic model fixture, the way `test_claude_runner` does: what the
model is sent after resuming the rebuild is what it is sent after resuming
the original files, a subagent, an image and a compaction included.
"""

import asyncio
import base64
import hashlib
import importlib
import json
import os
import shutil
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.domain.agent import session_restore
from app.domain.agent.harness.claude_code.restore import (
    BACKUP_DIR,
    Restore,
    project_dir,
)
from app.domain.agent.harness.claude_code.runner import Runner
from app.domain.session_record import service as records
from tests.unit import test_claude_runner as runner_tests
from tests.unit.test_claude_runner import AGENT, Machine, Screen, _is, _status

pytestmark = pytest.mark.anyio

contract = runner_tests.contract


class Served:
    """One file over HTTP on loopback, as the bucket serves a presigned GET."""

    def __init__(self, body: bytes) -> None:
        served = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(served.body)))
                self.end_headers()
                self.wfile.write(served.body)

        self.body = body
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/restore.tar.gz"

    def restore(self, *, sha256: str | None = None) -> Restore:
        return Restore(
            self.url, sha256 or hashlib.sha256(self.body).hexdigest(), len(self.body)
        )

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    import struct
    import zlib

    def chunk(kind, data):
        body = struct.pack(">I", len(data)) + kind + data
        return body + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    row = b"\x00" + bytes(rgb) * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


def _turn(screen: Screen, text: str, images=None) -> None:
    work = str(uuid.uuid4())
    params = {"input_id": str(uuid.uuid4()), "work_id": work, "text": text}
    if images:
        params["images"] = images
    screen.call("send", params)
    screen.wait_event(_status("idle", work))


def _recorded(screen: Screen) -> tuple[list[dict], dict[str, bytes]]:
    """The runner's journal as the platform keeps it (`session_record`): its
    records scrubbed, its images by sha256."""
    raw = screen.records()
    images = {
        digest: base64.b64decode(encoded)
        for row in raw
        for digest, encoded in (row.get("images") or {}).items()
    }
    return records._entries(raw), images


async def _resumed(machine: Machine, monkeypatch, resume: str, **start) -> Runner:
    monkeypatch.chdir(machine.workspace)
    runner = Runner(machine.state)
    await runner.start(
        command=machine.command,
        env=machine.env,
        resume=resume,
        agent_handle=AGENT,
        **start,
    )
    return runner


async def _said(runner: Runner, text: str) -> None:
    """Say ``text`` and wait for the turn it opens to end."""

    def results() -> int:
        return sum(_is("result")(e["record"]) for e in runner.journal.read(0))

    before = results()
    await runner.send(str(uuid.uuid4()), text, work_id=str(uuid.uuid4()))
    async with asyncio.timeout(90):
        while results() == before:
            await asyncio.sleep(0.2)


def _conversation(request: dict) -> list[tuple[str, str]]:
    """What a request holds of the conversation proper: every block but the
    build's own reminders, which it rebuilds from its state on every start,
    with where a run happens left out."""
    said = []
    for message in request["messages"]:
        content = message["content"]
        blocks = (
            content
            if isinstance(content, list)
            else [{"type": "text", "text": content}]
        )
        for block in blocks:
            block = {k: v for k, v in block.items() if k != "cache_control"}
            if block.get("type") == "text" and block["text"].lstrip().startswith(
                "<system-reminder>"
            ):
                continue
            if block.get("type") == "tool_result" and isinstance(
                block.get("content"), str
            ):
                block["content"] = block["content"].split("\n\n<system-reminder>")[0]
            said.append((message["role"], json.dumps(block, sort_keys=True)))
    return said


def _first_request_with(machine: Machine, marker: str, *, child: bool) -> dict:
    # Beside `headless_contract`, on the path the `contract` fixture put it on.
    is_child = importlib.import_module("model_fixture").is_child

    return next(
        request
        for request in machine.server.state["requests"]
        if marker in json.dumps(request["messages"]) and is_child(request) == child
    )


def _normalised(said: list[tuple[str, str]], machine: Machine) -> list[tuple[str, str]]:
    root = str(machine.root)
    return [(role, block.replace(root, "<ROOT>")) for role, block in said]


async def test_a_rebuilt_conversation_resumes_with_everything_the_original_did(
    contract, tmp_path, monkeypatch
):
    """A session talks, has a subagent run a command, reads an image it was
    handed, and is compacted; then it goes on on two other computers, one
    from its original files and one from the platform's rebuild. The model is
    sent the same conversation on both, the subagent's own history
    included."""
    original = Machine(contract, tmp_path / "original")
    do = contract.do
    try:
        screen = Screen(original)
        try:
            _turn(screen, "The password is PINEAPPLE.")
            _turn(
                screen,
                do(
                    "Agent",
                    description="child",
                    subagent_type="general-purpose",
                    run_in_background=False,
                    prompt=do("Bash", command="echo SUB_RAN", description="child echo"),
                ),
            )
            _turn(
                screen,
                "this turn carries an image",
                images=[
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": base64.b64encode(png(6, 6, (10, 200, 10))).decode(),
                        },
                    }
                ],
            )
            screen.call("compact", {})
            screen.wait(lambda r: bool(r.get("compact_result")))
            _turn(screen, "after the compaction")
            token = screen.call("ping")["session_id"]
            stored, images = _recorded(screen)
        finally:
            screen.stop()
        (held,) = [
            p
            for p in (original.config / "projects").iterdir()
            if (p / f"{token}.jsonl").is_file()
        ]
        child = next(held.glob(f"{token}/subagents/agent-*.jsonl")).stem.removeprefix(
            "agent-"
        )
    finally:
        original.close()

    served = Served(session_restore.archive(stored, token, images) or b"")
    arms = {}
    try:
        for arm in ("copied", "rebuilt"):
            machine = Machine(contract, tmp_path / arm)
            arms[arm] = machine
            start = {}
            if arm == "copied":
                # Where the build keeps this computer's transcripts.
                shutil.copytree(
                    held,
                    project_dir(machine.config, os.path.realpath(machine.workspace)),
                )
            else:
                start["restored"] = served.restore()
            runner = await _resumed(machine, monkeypatch, token, **start)
            try:
                await _said(runner, "RESUMED: what did we do so far?")
                await _said(
                    runner,
                    do(
                        "SendMessage",
                        to=child,
                        summary="continue child",
                        message=do(
                            "Bash", command="echo SUB_AGAIN", description="again"
                        ),
                    ),
                )
                assert runner.session_id == token
            finally:
                await runner.close()
    finally:
        served.close()
        for machine in arms.values():
            machine.close()

    for marker, child_side in (("RESUMED:", False), ("SUB_AGAIN", True)):
        sent = {
            arm: _normalised(
                _conversation(_first_request_with(machine, marker, child=child_side)),
                machine,
            )
            for arm, machine in arms.items()
        }
        assert sent["rebuilt"] == sent["copied"], marker
        # The history itself arrived, not only the new message.
        assert ("after the compaction" if not child_side else "SUB_RAN") in json.dumps(
            sent["rebuilt"]
        ), marker


def _session(contract, root: Path, texts: list[str]):
    """A machine whose runner said ``texts``, one turn each: the conversation,
    the platform's record of it, and a copy of its transcript after each
    turn."""
    machine = Machine(contract, root)
    screen = Screen(machine)
    copies = []
    try:
        for text in texts:
            _turn(screen, text)
            token = screen.call("ping")["session_id"]
            (path,) = (machine.config / "projects").glob(f"*/{token}.jsonl")
            copies.append(path.read_bytes())
        stored, images = _recorded(screen)
    finally:
        screen.stop()
    return machine, token, stored, images, path, copies


async def test_an_older_copy_on_the_computer_it_comes_back_to_is_replaced(
    contract, tmp_path, monkeypatch
):
    """The session said PINEAPPLE on this computer, went on elsewhere and
    said MANGO there, and comes back: this computer still holds the copy from
    before it left. The start goes on from the platform's record, which has
    both, and keeps the older copy aside."""
    machine, token, stored, images, path, copies = _session(
        contract,
        tmp_path / "here",
        ["The password is PINEAPPLE.", "The fruit is MANGO."],
    )
    served = Served(session_restore.archive(stored, token, images) or b"")
    try:
        # What this computer held when the session left it.
        path.write_bytes(copies[0])
        runner = await _resumed(machine, monkeypatch, token, restored=served.restore())
        try:
            await _said(runner, "What were the password and the fruit?")
        finally:
            await runner.close()
        asked = json.dumps(machine.server.state["requests"][-1]["messages"])
        assert "PINEAPPLE" in asked and "MANGO" in asked
        assert runner.session_id == token
        kept = list((machine.state / BACKUP_DIR).rglob(f"{token}.jsonl"))
        assert [p.read_bytes() for p in kept] == [copies[0]]
    finally:
        served.close()
        machine.close()


def test_a_rebuild_that_does_not_arrive_as_sent_starts_a_new_conversation(
    contract, tmp_path
):
    """The download is not what the platform said it would be: the runner
    lays none of it down, starts a new conversation rather than the older copy
    this computer holds, and says why in its status."""
    machine, token, stored, images, path, copies = _session(
        contract, tmp_path / "here", ["The password is PINEAPPLE."]
    )
    served = Served(session_restore.archive(stored, token, images) or b"")
    held = path.read_bytes()
    try:
        restore = served.restore(sha256="0" * 64)
        screen = Screen(
            machine,
            env={
                "CHEESE_RESUME_SESSION": token,
                "CHEESE_RESTORE_URL": restore.url,
                "CHEESE_RESTORE_SHA256": restore.sha256,
                "CHEESE_RESTORE_SIZE": str(restore.size),
            },
        )
        try:
            _turn(screen, "What was the password?")
            status = screen.call("ping")
        finally:
            screen.stop()
        assert status["session_id"] != token
        assert status.get("restore_failed")
        asked = json.dumps(machine.server.state["requests"][-1]["messages"])
        assert "PINEAPPLE" not in asked
        assert path.read_bytes() == held
    finally:
        served.close()
        machine.close()
