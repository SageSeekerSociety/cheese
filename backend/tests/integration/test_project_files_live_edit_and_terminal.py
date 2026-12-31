"""Official project files live editing, `.gitignore` filtering, version restore,
and the project-level shared container with per-person isolated PTY shells and
one-click environment reset.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import socket
import subprocess
import sys
import threading
import time
import uuid
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.domain.agent.device_hub import device_hub
from app.domain.environment.models import (
    Environment,
    EnvironmentAttachment,
    ProjectEnvironment,
)
from app.domain.project.models import Project, ProjectMember
from app.domain.repository import forge_files, forge_writes
from app.domain.topic.models import Topic
from app.domain.user.models import User
from tests.integration.conftest import post_project, seed_user, session_token
from tests.support import executor_release

DEVICE = "project-terminal-device"


def _headers(handle: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {session_token(handle)}"}


def _blob_sha(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


class _FakeForge:
    """In-memory Forgejo repository for testing official project file edits,
    3-way merges, `.gitignore` exclusion, arranges and version restores."""

    def __init__(self, initial: dict[str, bytes]) -> None:
        self.files: dict[str, bytes] = dict(initial)
        self.commits: list[tuple[str, dict[str, bytes], str]] = []
        self._record("initial")

    def _record(self, message: str) -> str:
        sha = hashlib.sha1(
            f"{len(self.commits)}:{message}".encode(), usedforsecurity=False
        ).hexdigest()
        self.commits.append((sha, dict(self.files), message))
        return sha

    def _snapshot(self, ref: str | None) -> dict[str, bytes]:
        if not ref or ref == "main":
            return self.files
        for sha, snap, _ in self.commits:
            if sha == ref:
                return snap
        return {}

    async def binding(self, project_id, session):
        return SimpleNamespace(kind="forgejo", repo_full_name="org/demo")

    async def default_branch(self, project_id, session) -> str:
        return "main"

    async def branch_head(
        self, project_id, session, branch: str, *, release_session=False
    ) -> str:
        return self.commits[-1][0]

    def _blobs_by_sha(self) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for _, snap, _ in self.commits:
            for raw in snap.values():
                out[_blob_sha(raw)] = raw
        for raw in self.files.values():
            out[_blob_sha(raw)] = raw
        return out

    async def data(self, project_id, session, path: str, *, release_session=False):
        if path.startswith("/git/blobs/"):
            sha = unquote(path[len("/git/blobs/") :].split("?", 1)[0])
            raw = self._blobs_by_sha().get(sha)
            if raw is None:
                return None
            return {
                "content": base64.b64encode(raw).decode(),
                "encoding": "base64",
                "size": len(raw),
            }
        if path.startswith("/git/trees/"):
            ref_and_q = path[len("/git/trees/") :]
            ref_part, _, query = ref_and_q.partition("?")
            ref = unquote(ref_part)
            recursive = "recursive=" in query
            if "::" in ref:
                base_ref, folder = ref.split("::", 1)
                snap = self._snapshot(base_ref)
                prefix = folder + "/"
            else:
                base_ref = ref
                snap = self._snapshot(ref)
                prefix = ""
            if recursive:
                tree = [
                    {
                        "path": rel,
                        "type": "blob",
                        "mode": "100644",
                        "size": len(raw),
                        "sha": _blob_sha(raw),
                    }
                    for rel, raw in sorted(snap.items())
                ]
                return {"tree": tree, "truncated": False}
            entries: list[dict] = []
            seen_dirs: set[str] = set()
            for rel, raw in sorted(snap.items()):
                if prefix and not rel.startswith(prefix):
                    continue
                rest = rel[len(prefix) :]
                if "/" in rest:
                    child_dir = rest.split("/", 1)[0]
                    if child_dir not in seen_dirs:
                        seen_dirs.add(child_dir)
                        sub = f"{prefix}{child_dir}"
                        entries.append(
                            {
                                "path": child_dir,
                                "type": "tree",
                                "mode": "040000",
                                "sha": f"{base_ref}::{sub}",
                            }
                        )
                else:
                    entries.append(
                        {
                            "path": rest,
                            "type": "blob",
                            "mode": "100644",
                            "size": len(raw),
                            "sha": _blob_sha(raw),
                        }
                    )
            return {"tree": entries, "truncated": False}
        if path.startswith("/contents/"):
            raw_path, _, query = path[len("/contents/") :].partition("?")
            rel = unquote(raw_path)
            ref = "main"
            if "ref=" in query:
                ref = unquote(query.split("ref=", 1)[1].split("&", 1)[0])
            snap = self._snapshot(ref)
            if rel not in snap:
                return None
            blob = snap[rel]
            return {
                "type": "file",
                "path": rel,
                "sha": _blob_sha(blob),
                "size": len(blob),
                "content": base64.b64encode(blob).decode(),
            }
        return None

    async def raw(self, project_id, session, path: str, *, release_session=False):
        if path.startswith("/raw/"):
            raw_path, _, query = path[len("/raw/") :].partition("?")
            rel = unquote(raw_path)
            ref = "main"
            if "ref=" in query:
                ref = unquote(query.split("ref=", 1)[1].split("&", 1)[0])
            snap = self._snapshot(ref)
            return snap.get(rel)
        return None

    async def write(
        self,
        project_id,
        session,
        method: str,
        path: str,
        *,
        payload: dict | None = None,
        release_session: bool = False,
    ):
        payload = payload or {}
        message = str(payload.get("message") or "")
        if path == "/contents" and method == "POST":
            for item in payload.get("files") or []:
                op = item["operation"]
                rel = item["path"]
                if op == "create":
                    if rel in self.files:
                        return 422, {"message": "exists"}
                    self.files[rel] = base64.b64decode(item["content"])
                elif op == "update":
                    if rel not in self.files or _blob_sha(self.files[rel]) != item.get(
                        "sha"
                    ):
                        return 409, {"message": "sha mismatch"}
                    self.files[rel] = base64.b64decode(item["content"])
                elif op == "delete":
                    if rel not in self.files or _blob_sha(self.files[rel]) != item.get(
                        "sha"
                    ):
                        return 409, {"message": "sha mismatch"}
                    del self.files[rel]
            sha = self._record(message)
            return 200, {"commit": {"sha": sha}}

        if path.startswith("/contents/"):
            rel = unquote(path[len("/contents/") :])
            if method == "POST":
                if rel in self.files:
                    return 422, {"message": "exists"}
                self.files[rel] = base64.b64decode(payload["content"])
            elif method == "PUT":
                if rel not in self.files or _blob_sha(self.files[rel]) != payload.get(
                    "sha"
                ):
                    return 409, {"message": "sha mismatch"}
                self.files[rel] = base64.b64decode(payload["content"])
            elif method == "DELETE":
                if rel not in self.files or _blob_sha(self.files[rel]) != payload.get(
                    "sha"
                ):
                    return 409, {"message": "sha mismatch"}
                del self.files[rel]
            sha = self._record(message)
            return 200, {"commit": {"sha": sha}}
        return 404, {"message": "unknown"}


def _wire_forge(monkeypatch, forge: _FakeForge) -> None:
    monkeypatch.setattr(forge_files, "binding_for_project", forge.binding)
    monkeypatch.setattr(forge_files, "default_branch", forge.default_branch)
    monkeypatch.setattr(forge_files, "default_branch_if_any", forge.default_branch)
    monkeypatch.setattr(forge_files, "branch_head", forge.branch_head)
    monkeypatch.setattr(forge_files, "repository_data", forge.data)
    monkeypatch.setattr(forge_writes, "binding_for_project", forge.binding)
    monkeypatch.setattr(forge_writes, "default_branch", forge.default_branch)
    monkeypatch.setattr(forge_writes, "repository_data", forge.data)
    monkeypatch.setattr(forge_writes, "repository_write", forge.write)


def test_removed_edit_task_route_returns_404(client):
    seed_user(client, "alice")
    pid = post_project(client, json={"name": "P"}, owner="alice").json()["data"]["id"]

    res = client.post(
        f"/projects/{pid}/files/edit",
        json={"path": "README.md"},
        headers=_headers("alice"),
    )
    assert res.status_code == 404


def test_direct_live_edit_merge_arrange_restore_and_gitignore(client, monkeypatch):
    seed_user(client, "alice")
    seed_user(client, "mallory")
    pid = post_project(client, json={"name": "LiveEdit"}, owner="alice").json()["data"][
        "id"
    ]

    forge = _FakeForge(
        {
            ".gitignore": b"dist/\n*.o\n",
            "README.md": b"# Hello\n",
            "src/app.py": b"line1\nline2\nline3\n",
            "notes/.gitkeep": b"",
        }
    )
    _wire_forge(monkeypatch, forge)
    initial_sha = forge.commits[0][0]

    # 1. Listing hides .gitkeep and exposes empty folder in dirs
    listed = client.get(f"/projects/{pid}/files", headers=_headers("alice"))
    assert listed.status_code == 200, listed.text
    payload = listed.json()["data"]
    paths = [item["path"] for item in payload["data"]]
    assert "src/app.py" in paths
    assert "notes/.gitkeep" not in paths
    assert "notes" in payload["dirs"]

    # 2. Reading returns editable=True and blob SHA version
    read_res = client.get(
        f"/projects/{pid}/file",
        params={"path": "src/app.py"},
        headers=_headers("alice"),
    )
    assert read_res.status_code == 200, read_res.text
    v1 = read_res.json()["data"]
    assert v1["editable"] is True
    assert v1["content"] == "line1\nline2\nline3\n"

    # 3. Direct live save (no task) commits to official branch
    put_res = client.put(
        f"/projects/{pid}/file",
        json={
            "path": "src/app.py",
            "content": "line1-edited\nline2\nline3\n",
            "version": v1["version"],
            "base": v1["content"],
        },
        headers=_headers("alice"),
    )
    assert put_res.status_code == 200, put_res.text
    assert forge.files["src/app.py"] == b"line1-edited\nline2\nline3\n"

    # 4. Concurrent non-overlapping edit auto-merges cleanly (3-way merge)
    merge_res = client.put(
        f"/projects/{pid}/file",
        json={
            "path": "src/app.py",
            "content": "line1\nline2\nline3-bob\n",
            "version": v1["version"],
            "base": v1["content"],
        },
        headers=_headers("alice"),
    )
    assert merge_res.status_code == 200, merge_res.text
    merged = merge_res.json()["data"]
    assert merged["merged"] is True
    assert merged["content"] == "line1-edited\nline2\nline3-bob\n"

    # 5. Concurrent overlapping edit returns 409 with merge regions
    overlap_res = client.put(
        f"/projects/{pid}/file",
        json={
            "path": "src/app.py",
            "content": "line1-conflict\nline2\nline3\n",
            "version": v1["version"],
            "base": v1["content"],
        },
        headers=_headers("alice"),
    )
    assert overlap_res.status_code == 409
    assert overlap_res.json()["error"]["data"]["regions"]

    # 6. `.gitignore` excludes build artifacts from version history
    commits_before = len(forge.commits)
    ignored_save = client.put(
        f"/projects/{pid}/file",
        json={"path": "dist/bundle.js", "content": "console.log(1)\n", "version": "v0"},
        headers=_headers("alice"),
    )
    assert ignored_save.status_code == 422, ignored_save.text
    assert (
        ignored_save.json()["error"]["i18n"]["key"] == "projectFileIgnoredByGitignore"
    )
    assert "dist/bundle.js" not in forge.files
    assert len(forge.commits) == commits_before

    ignored_create = client.post(
        f"/projects/{pid}/file/arrange",
        json={"operation": "create", "path": "src/main.o"},
        headers=_headers("alice"),
    )
    assert ignored_create.status_code == 422

    # 7. Arrange: create, mkdir, move, delete directly on official branch
    created = client.post(
        f"/projects/{pid}/file/arrange",
        json={"operation": "create", "path": "src/util.py"},
        headers=_headers("alice"),
    )
    assert created.status_code == 200, created.text
    assert "src/util.py" in forge.files

    moved = client.post(
        f"/projects/{pid}/file/arrange",
        json={"operation": "move", "path": "src/util.py", "to": "src/helpers.py"},
        headers=_headers("alice"),
    )
    assert moved.status_code == 200, moved.text
    assert "src/util.py" not in forge.files and "src/helpers.py" in forge.files

    deleted = client.post(
        f"/projects/{pid}/file/arrange",
        json={"operation": "delete", "path": "src/helpers.py"},
        headers=_headers("alice"),
    )
    assert deleted.status_code == 200, deleted.text
    assert "src/helpers.py" not in forge.files

    # 8. Restore file to an earlier commit SHA (non-destructive new commit)
    restored = client.post(
        f"/projects/{pid}/file/restore",
        json={"path": "src/app.py", "sha": initial_sha},
        headers=_headers("alice"),
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["data"]["content"] == "line1\nline2\nline3\n"
    assert forge.files["src/app.py"] == b"line1\nline2\nline3\n"

    # 9. Non-member cannot write, arrange or restore
    for method, url, body in [
        ("put", f"/projects/{pid}/file", {"path": "src/app.py", "content": "x"}),
        (
            "post",
            f"/projects/{pid}/file/arrange",
            {"operation": "create", "path": "x.txt"},
        ),
        (
            "post",
            f"/projects/{pid}/file/restore",
            {"path": "src/app.py", "sha": initial_sha},
        ),
    ]:
        forbidden = getattr(client, method)(url, json=body, headers=_headers("mallory"))
        assert forbidden.status_code in (403, 404)


class _Connector:
    """Relays streams and RPC calls from `device_hub` to a local executor."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.sockets: dict[str, socket.socket] = {}

    def _up(self, frame: dict) -> None:
        asyncio.run_coroutine_threadsafe(
            device_hub.on_device_message(DEVICE, frame), self.loop
        )

    def _pump(self, stream_id: str, connection: socket.socket) -> None:
        while True:
            try:
                chunk = connection.recv(65536)
            except OSError:
                chunk = b""
            if not chunk:
                self._up({"t": "stream.close", "id": stream_id})
                return
            self._up(
                {
                    "t": "stream.data",
                    "id": stream_id,
                    "data": base64.b64encode(chunk).decode(),
                }
            )

    def _call(self, frame: dict) -> None:
        from app.domain.agent.harness.claude_code.remote_execution import runtime_core

        req = json.loads(frame["stdin"])
        answer = runtime_core.request(frame["path"], req["method"], req["params"])
        payload = json.dumps({"result": answer}).encode() + b"\n"
        self._up(
            {
                "t": "execution.data",
                "id": frame["id"],
                "data": base64.b64encode(payload).decode(),
            }
        )
        self._up({"t": "execution.result", "id": frame["id"]})

    async def send_json(self, frame: dict) -> None:
        from app.domain.agent.harness.claude_code.remote_execution import runtime_core

        kind, stream_id = frame.get("t"), frame.get("id", "")
        if kind == "execution.call":
            threading.Thread(target=self._call, args=(frame,), daemon=True).start()
        elif kind == "stream.open":
            conn = runtime_core.connect(frame["path"])
            conn.sendall(frame["header"].encode() + b"\n")
            self.sockets[stream_id] = conn
            threading.Thread(
                target=self._pump, args=(stream_id, conn), daemon=True
            ).start()
        elif kind == "stream.data" and stream_id in self.sockets:
            self.sockets[stream_id].sendall(base64.b64decode(frame["data"]))
        elif kind == "stream.close" and stream_id in self.sockets:
            conn = self.sockets.pop(stream_id)
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
            conn.close()


def _read_until(ws, seen, timeout=15.0) -> tuple[str, list[dict]]:
    output, controls = bytearray(), []
    deadline = time.monotonic() + timeout
    while not seen(output.decode(errors="replace"), controls):
        assert time.monotonic() < deadline, output.decode(errors="replace")[-2000:]
        msg = ws.receive()
        if msg.get("bytes") is not None:
            output.extend(msg["bytes"])
            ws.send_text(json.dumps({"type": "ack", "bytes": len(msg["bytes"])}))
        elif msg.get("text") is not None:
            controls.append(json.loads(msg["text"]))
        else:
            break
    return output.decode(errors="replace"), controls


@pytest.mark.skipif(
    sys.platform == "win32", reason="a terminal is a POSIX pseudo-terminal"
)
def test_project_shared_terminal_isolates_per_person_and_resets_environment(
    client, tmp_path
):
    runtime = executor_release.install(tmp_path / "platform")
    home = tmp_path / "home"
    checkout = home / ".cheese" / "checkout"
    checkout.mkdir(parents=True)
    (home / "room").mkdir(parents=True)
    state = tmp_path / "state"
    subprocess.run(
        [sys.executable, str(runtime), "start", "--state", str(state)],
        input=json.dumps({"workspace": str(home / "room"), "env": {"HOME": str(home)}}),
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )

    seed_user(client, "alice")
    seed_user(client, "bob")
    seed_user(client, "mallory")
    pid = post_project(client, json={"name": "SharedTerm"}, owner="alice").json()[
        "data"
    ]["id"]
    links: list[_Connector] = []

    async def seat():
        async with client.test_factory() as db:
            project_row = await db.get(Project, uuid.UUID(pid))
            assert project_row is not None and project_row.root_topic_id is not None
            root_topic = await db.get(Topic, project_row.root_topic_id)
            assert root_topic is not None
            gen = str(root_topic.resource_id or root_topic.id)
            db.add(ProjectMember(project_id=uuid.UUID(pid), user_handle="bob"))
            env_row = Environment(
                topic_id=project_row.root_topic_id,
                project_id=uuid.UUID(pid),
                device_id=DEVICE,
                resource_id=gen,
                room_resource_id=gen,
                choice={"kind": "device", "device_id": DEVICE},
                executor={"kind": "device", "device_id": DEVICE, "state": str(state)},
                status="ready",
            )
            db.add(env_row)
            await db.flush()
            db.add(
                ProjectEnvironment(project_id=uuid.UUID(pid), environment_id=env_row.id)
            )
            alice_id = await db.scalar(select(User.id).where(User.username == "alice"))
            bob_id = await db.scalar(select(User.id).where(User.username == "bob"))
            for uid in (alice_id, bob_id):
                db.add(
                    EnvironmentAttachment(
                        environment_id=env_row.id,
                        user_id=uid,
                        conversation_id=project_row.root_topic_id,
                        generation=str(uuid.uuid4()),
                    )
                )
            await db.commit()
        connector = _Connector(asyncio.get_running_loop())
        links.append(connector)
        await device_hub.attach_device(DEVICE, connector)
        await device_hub.on_device_message(
            DEVICE, {"t": "hello", "v": 1, "executor": True, "streams": True}
        )

    async def unlink():
        for connector in links:
            await device_hub.detach_device(DEVICE, connector)

    try:
        client.portal.call(seat)

        def ws_url(tid: str, handle: str) -> str:
            return (
                f"/connector/projects/{pid}/terminals/{tid}"
                f"?token={session_token(handle)}&cols=100&rows=30"
            )

        # Status reports the shared project environment is ready
        status_res = client.get(
            f"/projects/{pid}/environment/status", headers=_headers("alice")
        )
        assert status_res.status_code == 200
        assert status_res.json()["data"]["machine"] == "ready"

        # Alice and Bob open shells on the SAME shared checkout, isolated per owner
        with client.websocket_connect(ws_url("p1", "alice")) as ws_a:
            _read_until(ws_a, lambda _, c: any(m["type"] == "attached" for m in c))
            ws_a.send_bytes(
                b"pwd && echo from-alice > team.txt && echo ALICE-$((40 + 2))\n"
            )
            out_a, _ = _read_until(ws_a, lambda o, _: "ALICE-42" in o)
            assert str(checkout.resolve()) in out_a

        with client.websocket_connect(ws_url("p1", "bob")) as ws_b:
            _read_until(ws_b, lambda _, c: any(m["type"] == "attached" for m in c))
            ws_b.send_bytes(b"cat team.txt; echo BOB-$((20 + 2))\n")
            out_b, _ = _read_until(ws_b, lambda o, _: "BOB-22" in o)
            assert "from-alice" in out_b
            assert "ALICE-42" not in out_b

        # Each person's terminal list shows only their own shell
        assert (
            len(
                client.get(
                    f"/projects/{pid}/terminals", headers=_headers("alice")
                ).json()["data"]["terminals"]
            )
            == 1
        )
        assert (
            len(
                client.get(
                    f"/projects/{pid}/terminals", headers=_headers("bob")
                ).json()["data"]["terminals"]
            )
            == 1
        )

        # Closing Alice's shell does not affect Bob's shell
        close_a = client.delete(
            f"/projects/{pid}/terminals/p1", headers=_headers("alice")
        )
        assert close_a.json()["data"] == {"closed": True}
        assert (
            client.get(f"/projects/{pid}/terminals", headers=_headers("alice")).json()[
                "data"
            ]["terminals"]
            == []
        )
        assert (
            len(
                client.get(
                    f"/projects/{pid}/terminals", headers=_headers("bob")
                ).json()["data"]["terminals"]
            )
            == 1
        )

        # Non-member Mallory is refused on REST and WebSocket (1008)
        assert client.get(
            f"/projects/{pid}/terminals", headers=_headers("mallory")
        ).status_code in (403, 404)
        assert client.post(
            f"/projects/{pid}/environment/reset",
            json={"restart": False},
            headers=_headers("mallory"),
        ).status_code in (403, 404)
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect(ws_url("p1", "mallory")) as ws_m:
                ws_m.receive()
        assert closed.value.code == 1008

        # One-click reset tears down the shared container binding cleanly
        reset_res = client.post(
            f"/projects/{pid}/environment/reset",
            json={"restart": False},
            headers=_headers("alice"),
        )
        assert reset_res.status_code == 200, reset_res.text
        assert reset_res.json()["data"] == {"reset": True, "preparing": False}

        after_status = client.get(
            f"/projects/{pid}/environment/status", headers=_headers("alice")
        )
        assert after_status.status_code == 200
        assert after_status.json()["data"]["machine"] is None
    finally:
        subprocess.run(
            [sys.executable, str(runtime), "stop", "--state", str(state)],
            capture_output=True,
            timeout=30,
        )
        client.portal.call(unlink)
