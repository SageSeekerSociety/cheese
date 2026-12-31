"""A stand-in for the collaboration service, for tests that write the living
document through the backend.

The real service (frontend/collab) holds every task's document live and is the
only thing that stores it. This one holds no document of its own: with no
editor connected, the live document is exactly what the backend stored last.
It answers ``replace`` the way the service does — refuse a writer whose base is
not the live document, otherwise store the result through the backend's own
internal route — so the backend side is exercised for real: its HTTP client,
the internal route's authentication and parsing, the store transaction and the
error it answers with.

``edit`` changes passages of that text the way the service's ``/edit`` does,
as plain string replacement: each ``old`` must occur exactly once. A
suggestion leaves the text alone and is kept here as pending, and every store
reports what is pending, as the service does. A change that lands on a pending
suggestion is refused like the service refuses it — unless the writer
(``editor_is_agent``) and the suggestion's author (``agent_authors``) are both
agent seats, when the suggestion is dropped; and a whole-document write
(``replace``) is refused while a person's suggestion is still pending.

``told`` keeps what the backend told each document's open editors (``tell``),
in order, so a test can read what an editor would have heard.

``type_in`` is somebody typing in an editor: a store carrying their handle.
``type_unsaved`` is typing the service holds but has not stored yet; like the
service, this one stores it before refusing a writer that did not see it.
"""

import base64
import uuid

import httpx

from app.domain.living_doc import collab

SECRET = "test-collab-secret"


class FakeCollab:
    def __init__(self, app):
        self._app = app
        #: The service's write check is its own (frontend/collab/writeCheck.ts,
        #: tested there); here a test says what it would answer: (message, line)
        #: for every checked write, or None to take them.
        self.refuse_writes: tuple[str, int] | None = None
        #: Which change can be a suggestion is also the service's to judge
        #: (frontend/collab/edit.ts, tested there); here a test says it: True
        #: refuses every suggestion as one that cannot be suggested (reason 'structure').
        self.refuse_suggestions = False
        #: Per document: the suggestions pending in it.
        self.pending: dict[str, list[dict]] = {}
        #: Per document: (text, handle, is_agent) typed since the last store.
        self._unsaved: dict[str, tuple[str, str, bool]] = {}
        #: Per document: the frames told to whoever has it open.
        self.told: dict[str, list[dict]] = {}

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            # Over HTTP, a failure in the backend is a 500, not an exception.
            transport=httpx.ASGITransport(app=self._app, raise_app_exceptions=False),
            base_url="http://backend",
            headers={"Authorization": f"Bearer {collab._key('internal')}"},
        )

    async def handle(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.split("/")[3]
        body = _json(request)
        if request.url.path.endswith("/tell"):
            self.told.setdefault(name, []).append(body)
            return httpx.Response(200, json={})
        if request.url.path.endswith("/edit"):
            return await self._edit(name, body)
        # A whole-document write drops every pending suggestion; together with
        # the service, it is refused while one a person left is still waiting.
        agents = set(body.get("agent_authors") or [])
        human = [s for s in self.pending.get(name, []) if s["author"] not in agents]
        if human:
            return httpx.Response(
                409, json={"error": "suggestions", "count": len(human)}
            )
        if body.get("check") and self.refuse_writes is not None:
            message, line = self.refuse_writes
            return httpx.Response(
                422, json={"error": "content", "message": message, "line": line}
            )
        async with self._client() as backend:
            loaded = (await backend.get(f"/internal/collab/documents/{name}")).json()
            unsaved = self._unsaved.pop(name, None)
            if unsaved and not unsaved[2] and body.get("refuse_on_unsaved_human"):
                await self._store(backend, name, unsaved[0], unsaved[1])
                return httpx.Response(409, json={"error": "policy_suggest"})
            live = unsaved[0] if unsaved else loaded["content"]
            stale = live.strip() if body["base"] is None else live != body["base"]
            if stale:
                if unsaved:
                    await self._store(backend, name, unsaved[0], unsaved[1])
                    loaded = (
                        await backend.get(f"/internal/collab/documents/{name}")
                    ).json()
                return httpx.Response(409, json={"doc_version": loaded["doc_version"]})
            if unsaved:
                await self._store(backend, name, unsaved[0], unsaved[1])
            stored = await backend.put(
                f"/internal/collab/documents/{name}",
                json={
                    "state": base64.b64encode(b"yjs").decode(),
                    "content": body["content"],
                    "actors": [body["actor"]],
                    "operation": body["operation"],
                    # Rewriting the whole document from Markdown drops every
                    # suggestion; only agent seats' ones were left to drop.
                    "suggestions": [],
                },
            )
        if stored.status_code == 200:
            self.pending.pop(name, None)
        if stored.status_code == 409:
            return httpx.Response(
                409,
                json={
                    "error": "operation",
                    "message": stored.json()["error"]["message"],
                },
            )
        if stored.status_code != 200:
            return httpx.Response(502, json={"message": stored.text})
        return httpx.Response(200, json={"stored": stored.json()})

    async def _edit(self, name: str, body: dict) -> httpx.Response:
        async with self._client() as backend:
            unsaved = self._unsaved.pop(name, None)
            if unsaved:
                await self._store(backend, name, unsaved[0], unsaved[1])
                text = unsaved[0]
            else:
                text = (await backend.get(f"/internal/collab/documents/{name}")).json()[
                    "content"
                ]
            suggest = body["mode"] == "suggest"
            if (
                not suggest
                and body.get("suggest_on_unsaved_human")
                and unsaved is not None
                and not unsaved[2]
            ):
                suggest = True
            agents = set(body.get("agent_authors") or [])
            editor_is_agent = bool(body.get("editor_is_agent"))
            pending = list(self.pending.get(name, []))
            applied = []
            for index, edit in enumerate(body["edits"]):
                found = text.count(edit["old"])
                if found != 1:
                    reason = "not_found" if found == 0 else "ambiguous"
                    return httpx.Response(
                        422, json={"error": "edit", "index": index, "reason": reason}
                    )
                # The change lands on a pending suggestion: an agent seat may
                # drop one of theirs, but never a person's, and a person's
                # change may drop neither.
                hit = [s for s in pending if _touches(text, edit["old"], s["old"])]
                if hit and not (
                    editor_is_agent and all(s["author"] in agents for s in hit)
                ):
                    return httpx.Response(
                        409,
                        json={"error": "edit", "index": index, "reason": "suggested"},
                    )
                pending = [s for s in pending if s not in hit]
                if suggest and self.refuse_suggestions:
                    return httpx.Response(
                        422,
                        json={"error": "edit", "index": index, "reason": "structure"},
                    )
                if suggest:
                    sid = f"{body['actor']}:{len(pending) + 1}"
                    pending.append({"id": sid, "author": body["actor"], **_pair(edit)})
                    applied.append({**_pair(edit), "suggestion_id": sid})
                else:
                    text = text.replace(edit["old"], edit["new"])
                    applied.append(_pair(edit))
            self.pending[name] = pending
            stored = await backend.put(
                f"/internal/collab/documents/{name}",
                json={
                    "state": base64.b64encode(b"yjs").decode(),
                    "content": text,
                    "actors": [body["actor"]],
                    "suggestions": pending,
                    "edits": applied,
                    "suggested": suggest,
                    "reason": body.get("reason"),
                },
            )
        if stored.status_code != 200:
            return httpx.Response(502, json={"message": stored.text})
        return httpx.Response(
            200,
            json={
                "stored": stored.json(),
                "edits": applied,
                "mode": "suggest" if suggest else "direct",
            },
        )

    async def type_in(self, task_id: uuid.UUID, content: str, *actors: str) -> dict:
        name = await self._task_document(task_id)
        async with self._client() as backend:
            return await self._store(backend, name, content, *actors)

    async def type_unsaved(
        self, task_id: uuid.UUID, content: str, actor: str, *, agent: bool = False
    ) -> None:
        self._unsaved[await self._task_document(task_id)] = (content, actor, agent)

    async def _task_document(self, task_id: uuid.UUID) -> str:
        """The service name of the task's document. An editor holds a ticket
        before it types, and signing one is what makes the document exist."""
        from app.core.db import get_db
        from app.domain.room_task.models import Task
        from app.domain.room_task.services import TaskService

        # The database the app is answering from, which a test may override.
        sessions = self._app.dependency_overrides.get(get_db, get_db)()
        session = await anext(sessions)
        try:
            task = await session.get(Task, task_id)
            assert task is not None, "only a task has a living document"
            name = collab.document_name(
                await TaskService(session).ensure_document(task)
            )
            await session.commit()
        finally:
            await sessions.aclose()
        return name

    async def _store(
        self, backend: httpx.AsyncClient, name: str, content: str, *actors: str
    ) -> dict:
        response = await backend.put(
            f"/internal/collab/documents/{name}",
            json={
                "state": base64.b64encode(b"yjs").decode(),
                "content": content,
                "actors": list(actors),
                "suggestions": self.pending.get(name, []),
            },
        )
        response.raise_for_status()
        return response.json()


def _pair(edit: dict) -> dict:
    return {"old": edit["old"], "new": edit["new"]}


def _touches(text: str, edit_old: str, suggestion_old: str) -> bool:
    """Whether an edit's ``old`` overlaps a suggestion's ``old`` in the text.
    The service decides this on the suggestion's marks; here, on where the two
    passages sit. A suggestion that removes nothing (an insertion) sits nowhere
    this can see, and never blocks."""
    if not edit_old or not suggestion_old:
        return False
    at = text.find(edit_old)
    there = text.find(suggestion_old)
    if at < 0 or there < 0:
        return False
    return at < there + len(suggestion_old) and there < at + len(edit_old)


def _json(request: httpx.Request) -> dict:
    import json

    return json.loads(request.content)


def install(monkeypatch, app) -> FakeCollab:
    from app.core.config import settings

    fake = FakeCollab(app)
    monkeypatch.setattr(settings, "collab_secret", SECRET)
    monkeypatch.setattr(collab, "transport", httpx.MockTransport(fake.handle))
    return fake
