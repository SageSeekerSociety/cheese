"""What a person's own 芝士 remembers about them.

It is kept on the platform's memory files in a scope of the person's own: 芝士
lists, reads, creates, updates and deletes it in their panel and in their
routines' runs, the next conversation starts with its index, the person
reads, edits, deletes and turns it off on their settings page, every change
is kept in the memory's history until they clear it, and nothing of it
reaches a project.
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.api.routes import assistant_agent
from app.core.errors import BadRequestError
from app.core.sandbox_auth import mint_delegated_credential
from app.domain.assistant import changes, gate
from app.domain.assistant import memory as assistant_memory
from app.domain.assistant.models import AssistantChange, AssistantMessage
from app.domain.memory.files import MemoryFileScope
from app.domain.memory.files_store import memory_index, private_index
from app.domain.memory.models import MemoryFileChange, MemoryFileRecord
from app.domain.memory.writers import MemoryWriter
from tests.conftest import seed_user
from tests.integration.conftest import new_project
from tests.integration.test_assistant import _auth, _events, _ledger_user
from tests.integration.test_assistant import gateway as gateway  # the fixture

FORMAL = {
    "action": "create",
    "name": "formal-to-teachers",
    "description": "给老师写东西用书面语",
    "type": "feedback",
    "body": "给老师写的消息和邮件用书面语，不用「哈」「呀」。她纠正过一次。",
}


def _acting(client, handle: str, work: str | None = None) -> dict:
    seed_user(client, handle)
    return {
        "Authorization": f"Bearer {
            mint_delegated_credential(
                user_id=_ledger_user(client, handle)[0],
                handle=handle,
                work=work or str(uuid.uuid4()),
                ttl_s=300,
                read_only=False,
            )
        }"
    }


def _call(client, acting: dict, **fields):
    return client.post("/assistant/agent/memory", json=fields, headers=acting)


def _remember(client, acting: dict, **fields) -> dict:
    r = _call(client, acting, **{**FORMAL, **fields})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _memory(client, me: dict) -> dict:
    r = client.get("/assistant/memory", headers=me)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _db(client, fn):
    async def run():
        async with client.test_factory() as db:
            out = await fn(db)
            await db.commit()
            return out

    return asyncio.run(run())


def _history(client, handle: str) -> list[tuple[str, str]]:
    """The person's memory history: (writer, name), oldest first."""

    async def read(db):
        rows = await db.scalars(
            select(MemoryFileChange)
            .where(
                MemoryFileChange.scope == MemoryFileScope.personal,
                MemoryFileChange.owner_handle == handle,
            )
            .order_by(MemoryFileChange.created_at, MemoryFileChange.id)
        )
        return [(r.writer.value, r.name) for r in rows]

    return _db(client, read)


def _version(client, acting: dict, name: str) -> int:
    said = _call(client, acting, action="read", name=name).json()["data"]["text"]
    return int(said.split("version ", 1)[1].split("，", 1)[0])


def test_what_cheese_creates_reads_and_updates_is_on_the_settings_page(client):
    me, acting = _auth(client, "alice"), _acting(client, "alice")

    assert _remember(client, acting)["text"].startswith("已记住：给老师写东西用书面语")
    r = _call(
        client,
        acting,
        action="update",
        name="formal-to-teachers",
        expected_version=_version(client, acting, "formal-to-teachers"),
        body="给老师写东西用书面语，称呼用「老师」。",
    )
    assert r.status_code == 200, r.text

    [item] = _memory(client, me)["items"]
    assert item["description"] == "给老师写东西用书面语"
    assert item["text"] == "给老师写东西用书面语，称呼用「老师」。"
    read = _call(client, acting, action="read", name="formal-to-teachers")
    assert "称呼用「老师」" in read.json()["data"]["text"]
    listed = _call(client, acting, action="list").json()["data"]["text"]
    assert "formal-to-teachers" in listed and "version 2" in listed


def test_a_name_taken_or_a_version_moved_is_a_conflict_not_an_overwrite(client):
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)

    again = _call(client, acting, **{**FORMAL, "body": "别的内容。"})
    assert again.status_code == 409, again.text
    stale = _call(
        client,
        acting,
        action="update",
        name="formal-to-teachers",
        expected_version=7,
        body="旧版本上改的。",
    )
    assert stale.status_code == 409, stale.text
    gone = _call(
        client, acting, action="delete", name="formal-to-teachers", expected_version=7
    )
    assert gone.status_code == 409, gone.text
    [item] = _memory(client, me)["items"]
    assert item["text"] == FORMAL["body"]


def test_a_saved_memory_is_undone_from_the_panel(client):
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)

    async def change_id(db):
        return await db.scalar(
            select(AssistantChange.id).where(AssistantChange.kind == "memory")
        )

    r = client.post(
        f"/assistant/changes/{_db(client, change_id)}/undo", json={}, headers=me
    )

    assert r.status_code == 200, r.text
    assert _memory(client, me)["items"] == []


def test_a_card_kept_from_before_memories_were_rows_still_undoes(client):
    """A card written while memories were files holds the file, ``name.md``
    as its target and its markdown as the snapshot; undoing it puts that
    memory back."""
    me = _auth(client, "alice")
    user_id = _ledger_user(client, "alice")[0]
    old_file = (
        "---\nname: ta-os-course\ndescription: 在带操作系统助教课\ntype: user\n"
        "---\n\n第 3、4 次实验。\n"
    )

    async def kept(db):
        card = AssistantChange(
            user_id=user_id,
            work=str(uuid.uuid4()),
            kind="memory",
            target="ta-os-course.md",
            payload={
                "title": "记忆",
                "changed": {
                    "memory": {
                        "label": "在带操作系统助教课",
                        "before": old_file,
                        "after": None,
                    }
                },
            },
            undone=[],
        )
        db.add(card)
        await db.flush()
        return card.id

    r = client.post(f"/assistant/changes/{_db(client, kept)}/undo", json={}, headers=me)

    assert r.status_code == 200, r.text
    [item] = _memory(client, me)["items"]
    assert item["name"] == "ta-os-course"
    assert item["text"] == "第 3、4 次实验。"


def test_every_road_that_changes_the_memory_is_in_its_history(client):
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)
    client.put(
        "/assistant/memory/formal-to-teachers",
        json={"description": "给老师写东西要正式", "text": "用书面语。"},
        headers=me,
    )
    # A later answer of 芝士's deletes it, and the person undoes that answer.
    later = _acting(client, "alice")
    _call(
        client,
        later,
        action="delete",
        name="formal-to-teachers",
        expected_version=_version(client, later, "formal-to-teachers"),
    )
    r = client.post(
        f"/assistant/changes/{_last_card(client)}/undo", json={}, headers=me
    )
    assert r.status_code == 200, r.text

    assert _history(client, "alice") == [
        (MemoryWriter.assistant.value, "formal-to-teachers"),
        (MemoryWriter.panel.value, "formal-to-teachers"),
        (MemoryWriter.assistant.value, "formal-to-teachers"),
        (MemoryWriter.restore.value, "formal-to-teachers"),
    ]


def _last_card(client) -> int:
    async def newest(db):
        return await db.scalar(
            select(AssistantChange.id)
            .where(AssistantChange.kind == "memory")
            .order_by(AssistantChange.id.desc())
            .limit(1)
        )

    return _db(client, newest)


def test_after_clearing_no_card_puts_a_memory_back(client):
    """Clearing promises nothing can be restored: the cards of earlier answers
    keep the text they would undo to, and lose it with the rest."""
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)
    later = _acting(client, "alice")
    _call(
        client,
        later,
        action="delete",
        name="formal-to-teachers",
        expected_version=_version(client, later, "formal-to-teachers"),
    )
    card = _last_card(client)

    client.delete("/assistant/memory", headers=me)
    r = client.post(f"/assistant/changes/{card}/undo", json={}, headers=me)

    assert r.status_code == 400, r.text
    assert _memory(client, me)["items"] == []

    async def kept(db):
        return [c.payload for c in await db.scalars(select(AssistantChange))]

    assert FORMAL["body"] not in json.dumps(_db(client, kept), ensure_ascii=False)


def test_only_the_persons_own_cheese_reaches_their_memory(client):
    """A credential a project's teammate answers under, or one bound to a
    room, is not the person's own 芝士, even though it acts as the person."""
    me = _auth(client, "alice")
    user_id = _ledger_user(client, "alice")[0]
    for bound in ({"agent": "cheese-0a1b2c3d4e5f"}, {"topic_id": str(uuid.uuid4())}):
        token = mint_delegated_credential(
            user_id=user_id,
            handle="alice",
            work=str(uuid.uuid4()),
            ttl_s=300,
            read_only=False,
            **bound,
        )
        r = _call(client, {"Authorization": f"Bearer {token}"}, **FORMAL)
        assert r.status_code in (401, 403), (bound, r.text)
    assert _memory(client, me)["items"] == []


def test_the_person_edits_deletes_and_clears_and_clearing_leaves_no_history(client):
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)
    _remember(client, acting, name="ta-os-course", description="在带操作系统助教课")

    edited = client.put(
        "/assistant/memory/formal-to-teachers",
        json={"description": "给老师写东西要正式", "text": "用书面语。"},
        headers=me,
    ).json()["data"]
    assert [i["description"] for i in edited["items"]] == [
        "给老师写东西要正式",
        "在带操作系统助教课",
    ]
    left = client.delete("/assistant/memory/ta-os-course", headers=me).json()["data"]
    assert [i["name"] for i in left["items"]] == ["formal-to-teachers"]
    assert _history(client, "alice")
    assert client.delete("/assistant/memory", headers=me).json()["data"]["items"] == []
    assert _history(client, "alice") == []


def test_cheese_cannot_reach_the_settings_page_of_its_memory(client):
    acting = _acting(client, "alice")
    assert client.get("/assistant/memory", headers=acting).status_code in (401, 403)
    assert client.delete("/assistant/memory", headers=acting).status_code in (401, 403)
    assert client.get("/assistant/memory/tidies", headers=acting).status_code in (
        401,
        403,
    )


def test_turned_off_nothing_is_read_or_written_and_what_is_kept_stays(client):
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)

    off = client.put("/assistant/memory", json={"enabled": False}, headers=me)
    assert off.json()["data"]["enabled"] is False

    assert _call(client, acting, **{**FORMAL, "name": "x"}).status_code == 400
    read = _call(client, acting, action="read", name="formal-to-teachers")
    assert read.status_code == 400
    assert FORMAL["body"] not in read.text
    listed = _call(client, acting, action="list")
    assert listed.status_code == 400
    assert "formal-to-teachers" not in listed.text
    assert [i["name"] for i in _memory(client, me)["items"]] == ["formal-to-teachers"]


def test_a_routine_run_writes_and_its_change_is_kept_and_undone(client, monkeypatch):
    me, acting = _auth(client, "alice"), _acting(client, "alice")

    async def nobody_there(questions, work):
        return True

    monkeypatch.setattr(assistant_agent, "_unattended", nobody_there)
    _remember(client, acting, name="weekly-digest-source", type="reference")

    assert [i["name"] for i in _memory(client, me)["items"]] == ["weekly-digest-source"]
    assert _history(client, "alice") == [
        (MemoryWriter.assistant.value, "weekly-digest-source")
    ]

    async def card(db):
        return await db.scalar(
            select(AssistantChange.id).where(AssistantChange.kind == "memory")
        )

    r = client.post(f"/assistant/changes/{_db(client, card)}/undo", json={}, headers=me)
    assert r.status_code == 200, r.text
    assert _memory(client, me)["items"] == []


def test_a_routine_run_cannot_write_a_credential(client, monkeypatch):
    me, acting = _auth(client, "alice"), _acting(client, "alice")

    async def nobody_there(questions, work):
        return True

    monkeypatch.setattr(assistant_agent, "_unattended", nobody_there)
    r = _call(
        client,
        acting,
        **{
            **FORMAL,
            "name": "api-key",
            "body": "部署用 Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789",
        },
    )

    assert r.status_code in (400, 422), r.text
    assert _memory(client, me)["items"] == []


def test_a_new_conversation_starts_with_what_is_remembered(client, gateway):
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)
    conversation = client.post("/assistant/conversations", headers=me).json()["data"][
        "id"
    ]
    gateway.script = [("text", "好的。")]

    r = client.post(
        f"/assistant/conversations/{conversation}/ask",
        json={"question": "帮我看看待办"},
        headers=me,
    )

    assert r.status_code == 200, r.text
    assert _events(r.text)[-1][0] == "done"
    told = json.dumps(gateway.requests[0], ensure_ascii=False)
    assert "给老师写东西用书面语" in told


def test_nothing_personal_reaches_a_project(client):
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)
    project = new_project(client, name="组会", owner="alice")

    listed = client.get(
        "/memory/files",
        params={
            "project_id": project["id"],
            "scope": "personal",
            "owner_handle": "alice",
        },
        headers=me,
    )
    assert listed.status_code in (400, 422)
    for scope, owner in (("team", None), ("private", "alice")):
        history = client.get(
            "/memory/files/history",
            params={
                "project_id": project["id"],
                "scope": scope,
                **({"owner_handle": owner} if owner else {}),
            },
            headers=me,
        )
        assert history.status_code == 200, history.text
        assert "formal-to-teachers" not in history.text

    async def indexes(db):
        pid = uuid.UUID(project["id"])
        return (await memory_index(db, pid), await private_index(db, pid, "alice"))

    shared, own = _db(client, indexes)
    told = json.dumps([shared.team, shared.notes, own], ensure_ascii=False)
    assert "书面语" not in told
    assert "formal-to-teachers" not in told


def test_a_personal_memory_is_not_pruned_through_a_project(client):
    """The project memory panel prunes by id; a person's own memory is in no
    project, and its id is answered there as one that does not exist."""
    me, acting = _auth(client, "alice"), _acting(client, "alice")
    _remember(client, acting)

    async def ids(db):
        return [
            str(i)
            for i in await db.scalars(
                select(MemoryFileRecord.id).where(
                    MemoryFileRecord.scope == MemoryFileScope.personal
                )
            )
        ]

    for row_id in _db(client, ids):
        assert client.delete(f"/memory/{row_id}", headers=me).status_code == 404
    assert [i["name"] for i in _memory(client, me)["items"]] == ["formal-to-teachers"]


def test_a_clear_waits_for_a_write_of_cheeses_already_under_way(client):
    """A write of 芝士's holds the person's rules until it commits, even for a
    person who never set any: a clear started meanwhile waits for it, rather
    than slipping in first and leaving the new memory standing after the
    person cleared everything."""
    _auth(client, "alice")
    user_id = _ledger_user(client, "alice")[0]

    async def race():
        async with client.test_factory() as writing, client.test_factory() as clearing:
            assert await gate.memory_on(writing, user_id, lock=True)
            await assistant_memory.create(
                writing,
                "alice",
                assistant_memory.made(
                    "ta-os", "在带操作系统助教课", "user", "实验课。"
                ),
                by="alice",
            )
            await clearing.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(DBAPIError):
                await assistant_memory.clear(
                    clearing, user_id, "alice", now=datetime.now(UTC)
                )
            await clearing.rollback()
            await writing.commit()

    asyncio.run(race())


def _forgotten_on_a_card(client, me: dict) -> int:
    """芝士 remembers FORMAL, then forgets it in a later answer; that card."""
    acting = _acting(client, "alice")
    _remember(client, acting)
    later = _acting(client, "alice")
    r = _call(
        client,
        later,
        action="delete",
        name="formal-to-teachers",
        expected_version=_version(client, later, "formal-to-teachers"),
    )
    assert r.status_code == 200, r.text
    return _last_card(client)


def test_a_card_is_not_undone_while_memory_is_off(client):
    """Turned off, nothing is added to memory: undoing a card that forgot a
    memory would add it back, so it is refused, and stays possible once
    memory is on again."""
    me = _auth(client, "alice")
    card = _forgotten_on_a_card(client, me)
    client.put("/assistant/memory", json={"enabled": False}, headers=me)

    r = client.post(f"/assistant/changes/{card}/undo", json={}, headers=me)

    assert r.status_code == 400, r.text
    on = client.put("/assistant/memory", json={"enabled": True}, headers=me)
    assert on.json()["data"]["items"] == []
    again = client.post(f"/assistant/changes/{card}/undo", json={}, headers=me)
    assert again.status_code == 200, again.text
    assert [i["name"] for i in _memory(client, me)["items"]] == ["formal-to-teachers"]


def test_a_card_undone_as_memory_is_cleared_puts_nothing_back(client):
    """An undo that read its card before a clear committed, and writes after,
    finds the card cleared: the memory the person just cleared does not come
    back."""
    me = _auth(client, "alice")
    card = _forgotten_on_a_card(client, me)
    user_id = _ledger_user(client, "alice")[0]

    async def race():
        async with client.test_factory() as undoing, client.test_factory() as clearing:
            row = await undoing.get(AssistantChange, card)
            same = [
                r
                for r in await changes.of_work(undoing, row.work)
                if r.kind == row.kind
            ]
            await assistant_memory.clear(
                clearing, user_id, "alice", now=datetime.now(UTC)
            )
            await clearing.commit()
            with pytest.raises(BadRequestError):
                await assistant_memory.undo_card(undoing, "alice", same, redo=False)
            await undoing.commit()

    asyncio.run(race())

    assert _memory(client, me)["items"] == []


def test_an_answer_read_after_clearing_shows_no_memory_text_and_no_undo(client):
    """An answer keeps a copy of its memory cards; read back after the person
    cleared their memory, the cards carry none of the cleared text and say
    they were cleared."""
    me = _auth(client, "alice")
    card = _forgotten_on_a_card(client, me)
    conversation = client.post("/assistant/conversations", headers=me).json()["data"][
        "id"
    ]

    async def answer(db):
        told = changes.view(await db.get(AssistantChange, card))
        for seq, (role, said) in enumerate(
            [("user", "忘掉写给老师的要求"), ("assistant", "已忘记。")], start=1
        ):
            db.add(
                AssistantMessage(
                    conversation_id=uuid.UUID(conversation),
                    seq=seq,
                    role=role,
                    text=said,
                    parts={"edits": [told]} if role == "assistant" else None,
                )
            )

    _db(client, answer)
    client.delete("/assistant/memory", headers=me)

    read = client.get(f"/assistant/conversations/{conversation}", headers=me)

    assert read.status_code == 200, read.text
    [edit] = read.json()["data"]["messages"][-1]["parts"]["edits"]
    assert edit["changed"]["memory"]["cleared"] is True
    assert FORMAL["body"] not in read.text
    assert FORMAL["description"] not in read.text


def _kept(client, conversation: str) -> str:
    """Every message's parts in a conversation as stored, as one text."""

    async def read(db):
        rows = await db.scalars(
            select(AssistantMessage.parts).where(
                AssistantMessage.conversation_id == uuid.UUID(conversation)
            )
        )
        return json.dumps(list(rows), ensure_ascii=False)

    return _db(client, read)


def test_clearing_takes_the_memory_off_the_calls_an_answer_kept(client):
    """An answer keeps each call 芝士 made with the arguments it wrote, a
    memory's name, description and text among them, its subagents' calls
    too. Cleared, none of it is kept or read back: each memory call still
    says which verb it was, and the answer's other calls are as they were."""
    me = _auth(client, "alice")
    conversation = client.post("/assistant/conversations", headers=me).json()["data"][
        "id"
    ]
    remembered = json.dumps(FORMAL, ensure_ascii=False)
    other = json.dumps({"query": "实验三"}, ensure_ascii=False)

    async def answer(db):
        db.add(
            AssistantMessage(
                conversation_id=uuid.UUID(conversation),
                seq=1,
                role="assistant",
                text="记住了。",
                parts={
                    "steps": [
                        {"call": "c1", "name": "cheese_memory", "args": remembered},
                        {"call": "c2", "name": "cheese_find", "args": other},
                    ],
                    "edits": [],
                    "published": [],
                    "subagents": [
                        {
                            "id": "b1",
                            "call": "c3",
                            "description": "整理",
                            "status": "done",
                            "steps": [{"name": "cheese_memory", "args": remembered}],
                        }
                    ],
                },
            )
        )

    _db(client, answer)
    client.delete("/assistant/memory", headers=me)

    read = client.get(f"/assistant/conversations/{conversation}", headers=me)

    assert read.status_code == 200, read.text
    kept = _kept(client, conversation)
    for words in (FORMAL["body"], FORMAL["description"], FORMAL["name"]):
        assert words not in read.text
        assert words not in kept
    parts = read.json()["data"]["messages"][-1]["parts"]
    assert [json.loads(s["args"]) for s in parts["steps"]] == [
        {"action": "create"},
        {"query": "实验三"},
    ]


def test_an_answer_kept_after_a_clear_it_spanned_keeps_no_memory(client, gateway):
    """芝士 remembers something, and before the answer is done the person
    clears their memory: the answer, kept after the clear, keeps neither the
    call's arguments nor the card's words."""
    me = _auth(client, "alice")
    conversation = client.post("/assistant/conversations", headers=me).json()["data"][
        "id"
    ]
    gateway.script = [
        ("tool", "cheese_memory", FORMAL),
        ("held", "记住了，", "以后照做。"),
    ]
    answered: list = []
    asking = threading.Thread(
        target=lambda: answered.append(
            client.post(
                f"/assistant/conversations/{conversation}/ask",
                json={"question": "给老师写东西要用书面语"},
                headers=me,
            )
        )
    )
    asking.start()
    assert gateway.holding.wait(60)

    cleared = client.delete("/assistant/memory", headers=me)
    gateway.release.set()
    asking.join(60)

    assert cleared.status_code == 200, cleared.text
    assert answered[0].status_code == 200, answered[0].text
    read = client.get(f"/assistant/conversations/{conversation}", headers=me)
    [step] = [
        s
        for s in read.json()["data"]["messages"][-1]["parts"]["steps"]
        if s["name"] == "cheese_memory"
    ]
    assert json.loads(step["args"]) == {"action": "create"}
    for words in (FORMAL["body"], FORMAL["description"]):
        assert words not in read.text
        assert words not in _kept(client, conversation)


def test_an_answer_that_only_read_a_memory_as_it_was_cleared_keeps_no_name(
    client, gateway
):
    """An answer that only read a memory leaves no card for a clear to mark;
    cleared while it was being written, it is still kept without the name it
    read."""
    me = _auth(client, "alice")
    _remember(client, _acting(client, "alice"))
    conversation = client.post("/assistant/conversations", headers=me).json()["data"][
        "id"
    ]
    gateway.script = [
        ("tool", "cheese_memory", {"action": "read", "name": FORMAL["name"]}),
        ("held", "看过了，", "照这个写。"),
    ]
    answered: list = []
    asking = threading.Thread(
        target=lambda: answered.append(
            client.post(
                f"/assistant/conversations/{conversation}/ask",
                json={"question": "写给老师要注意什么"},
                headers=me,
            )
        )
    )
    asking.start()
    assert gateway.holding.wait(60)

    client.delete("/assistant/memory", headers=me)
    gateway.release.set()
    asking.join(60)

    assert answered[0].status_code == 200, answered[0].text
    read = client.get(f"/assistant/conversations/{conversation}", headers=me)
    assert FORMAL["name"] not in read.text
    assert FORMAL["name"] not in _kept(client, conversation)


def _update(client, acting: dict, body: str) -> None:
    r = _call(
        client,
        acting,
        action="update",
        name=FORMAL["name"],
        expected_version=_version(client, acting, FORMAL["name"]),
        body=body,
    )
    assert r.status_code == 200, r.text


def _undo(client, me: dict, card: int):
    return client.post(f"/assistant/changes/{card}/undo", json={}, headers=me)


def test_an_older_card_is_not_undone_over_a_later_change_to_its_memory(client):
    """One answer remembers something and a later one changes it: undoing the
    first answer's card would throw the later change away, so it is refused
    and the memory stays as the later answer left it. Undone in order, the
    latest first, both go back."""
    me = _auth(client, "alice")
    _remember(client, _acting(client, "alice"))
    first = _last_card(client)
    _update(client, _acting(client, "alice"), "给老师写东西用书面语，称呼用「老师」。")
    later = _last_card(client)

    refused = _undo(client, me, first)

    assert refused.status_code == 409, refused.text
    [item] = _memory(client, me)["items"]
    assert item["text"] == "给老师写东西用书面语，称呼用「老师」。"
    assert _undo(client, me, later).status_code == 200
    assert _memory(client, me)["items"][0]["text"] == FORMAL["body"]
    assert _undo(client, me, first).status_code == 200
    assert _memory(client, me)["items"] == []


def test_a_card_is_not_undone_over_what_the_person_changed_in_settings(client):
    me = _auth(client, "alice")
    _remember(client, _acting(client, "alice"))
    card = _last_card(client)
    client.put(
        f"/assistant/memory/{FORMAL['name']}",
        json={"description": "给老师写东西要正式", "text": "用书面语。"},
        headers=me,
    )

    refused = _undo(client, me, card)

    assert refused.status_code == 409, refused.text
    [item] = _memory(client, me)["items"]
    assert item["text"] == "用书面语。"


def test_a_card_whose_memory_changed_since_reads_back_as_no_longer_undoable(client):
    """Read back, an answer's memory card says whether its memory was changed
    after it, which is when its undo is refused; once the later change is
    undone, it can be undone again."""
    me = _auth(client, "alice")
    _remember(client, _acting(client, "alice"))
    first = _last_card(client)
    conversation = client.post("/assistant/conversations", headers=me).json()["data"][
        "id"
    ]

    async def answer(db):
        told = changes.view(await db.get(AssistantChange, first))
        db.add(
            AssistantMessage(
                conversation_id=uuid.UUID(conversation),
                seq=1,
                role="assistant",
                text="记住了。",
                parts={"edits": [told]},
            )
        )

    _db(client, answer)

    def shown() -> dict:
        read = client.get(f"/assistant/conversations/{conversation}", headers=me)
        assert read.status_code == 200, read.text
        [edit] = read.json()["data"]["messages"][-1]["parts"]["edits"]
        return edit["changed"]["memory"]

    assert not shown().get("moved")
    _update(client, _acting(client, "alice"), "改过的。")
    assert shown()["moved"] is True
    assert _undo(client, me, _last_card(client)).status_code == 200
    assert not shown().get("moved")


def test_undoing_the_later_card_tells_the_panel_the_earlier_one_undoes_again(
    client,
):
    """The panel shows an earlier answer's card as no longer undoable while a
    later answer's change stands; undoing that later change says, in the same
    response, that the earlier card can be undone again, so the panel need
    not read the conversation again to offer it."""
    me = _auth(client, "alice")
    _remember(client, _acting(client, "alice"))
    first = _last_card(client)
    _update(client, _acting(client, "alice"), "改过的。")

    undone = _undo(client, me, _last_card(client))

    assert undone.status_code == 200, undone.text
    told = {c["id"]: c for c in undone.json()["data"]["changes"]}
    assert first in told
    assert not told[first]["changed"]["memory"].get("moved")
    assert told[first]["undone"] == []
