"""A person's memory is tidied now and then, from what they said: new
memories taken from their own words, duplicates merged, what was replaced
removed; nothing applied when the answer is not one the platform can trust
or the memory moved while the model was thinking; and a tidy can be undone
whole from the settings page."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.domain.assistant import memory as assistant_memory
from app.domain.assistant import memory_tidy
from app.domain.assistant.models import (
    AssistantChange,
    AssistantMessage,
    AssistantRules,
)
from app.domain.gateway_chat import Completion, GatewayCallError, Usage
from app.domain.memory.models import MemoryFileRecord
from app.domain.memory.writers import MemoryWriter
from app.domain.usage.models import ResourceUsage
from tests.integration.test_assistant import _ledger_user
from tests.integration.test_assistant_memory import (
    _acting,
    _auth,
    _call,
    _last_card,
)

MEMORIES = [
    ("formal-to-teachers", "给老师写东西用书面语", "feedback", "不用「哈」「呀」。"),
    ("formal-writing-teachers", "写给老师的消息要正式", "feedback", "称呼「X 老师」。"),
    ("defense-date", "中期答辩定在 11 月 5 日", "project", "11 月 5 日答辩。"),
    ("defense-moved", "中期答辩改到 11 月 12 日", "project", "改到 11 月 12 日。"),
    ("ta-os", "在带操作系统助教课", "user", "第 3、4 次实验。"),
    ("weekly-report", "周报按三段写", "feedback", "完成 / 问题 / 计划。"),
    ("short-answers", "回答先给结论", "feedback", "简短。"),
    ("thesis", "毕设做视觉问答", "user", "细粒度理解。"),
]

#: A tidy runs this far ahead of the messages written in a test: they are
#: past ``memory_tidy.SETTLE``.
LATER = timedelta(hours=1)


def _now() -> datetime:
    return datetime.now(UTC) + LATER


class _Model:
    """The tidy's model: answers ``answer`` (a dict, a string, or a function of
    the snapshot ids by name and the fed message ids), and runs ``meanwhile``
    while it thinks."""

    def __init__(self, answer, meanwhile=None) -> None:
        self.answer = answer
        self.meanwhile = meanwhile
        self.prompts: list[str] = []

    async def complete(self, **kwargs) -> Completion:
        self.prompts.append(kwargs["prompt"])
        if self.meanwhile is not None:
            await self.meanwhile()
        answer = self.answer
        if callable(answer):
            answer = answer(kwargs["prompt"])
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return Completion(text, Usage(900, 120, 0, 0), 0.0002)


def _db(client, fn):
    async def run():
        async with client.test_factory() as db:
            out = await fn(db)
            await db.commit()
            return out

    return asyncio.run(run())


def _seed(client, handle: str = "alice", memories=MEMORIES) -> int:
    _auth(client, handle)
    user_id = _ledger_user(client, handle)[0]

    async def put(db):
        for name, description, kind, body in memories:
            await assistant_memory.save(
                db,
                handle,
                assistant_memory.made(name, description, kind, body),
                by=handle,
                writer=MemoryWriter.assistant,
            )

    _db(client, put)
    return user_id


def _rows(client, handle: str = "alice") -> dict[str, MemoryFileRecord]:
    async def read(db):
        rows = await assistant_memory.MemoryFileStore(db).list(
            None, assistant_memory.SCOPE, handle
        )
        return {r.name: r for r in rows}

    return _db(client, read)


def _said(client, handle: str, *messages: tuple[str, str], parts=None) -> list[str]:
    """A conversation of the person's with these (role, text) messages; their
    ids, in order."""
    me = _auth(client, handle)
    conversation = client.post("/assistant/conversations", headers=me).json()["data"][
        "id"
    ]

    async def write(db):
        ids = []
        for seq, (role, text) in enumerate(messages, start=1):
            row = AssistantMessage(
                conversation_id=uuid.UUID(conversation),
                seq=seq,
                role=role,
                text=text,
                parts=parts if role == "assistant" else None,
            )
            db.add(row)
            await db.flush()
            ids.append(str(row.id))
        return ids

    return _db(client, write)


def _tidy(client, user_id: int, model: _Model, *, handle="alice", now=None) -> str:
    async def run(db):
        return await memory_tidy.tidy(
            db, user_id, handle, now=now or _now(), chat=model
        )

    return _db(client, run)


def _ids(prompt: str) -> dict[str, str]:
    """The ids of the memories a prompt shows, by name."""
    out, name = {}, None
    for line in prompt.splitlines():
        if line.startswith("### "):
            name = line[4:].split("（", 1)[0].strip()
        elif line.startswith("id: ") and name:
            out[name] = line[4:].strip()
    return out


def _merge(prompt: str) -> dict:
    ids = _ids(prompt)
    return {
        "update": [
            {
                "entry_id": ids["formal-to-teachers"],
                "description": "给老师写东西用书面语、称呼「X 老师」",
                "body": "不用「哈」「呀」，开头称呼「X 老师」。",
                "sources": [{"kind": "entry", "id": ids["formal-writing-teachers"]}],
            }
        ],
        "delete": [
            {
                "entry_id": ids["formal-writing-teachers"],
                "merged_into": ids["formal-to-teachers"],
            },
            {"entry_id": ids["defense-date"], "merged_into": ids["defense-moved"]},
        ],
        "summary": "合并了两条写给老师的要求，删掉了旧的答辩日期。",
    }


def test_duplicates_merge_and_what_was_replaced_goes_and_the_person_pays(client):
    user_id = _seed(client)

    assert _tidy(client, user_id, _Model(_merge)) == "tidied"

    rows = _rows(client)
    assert "formal-writing-teachers" not in rows and "defense-date" not in rows
    assert "defense-moved" in rows and len(rows) == len(MEMORIES) - 2
    assert (
        rows["formal-to-teachers"].description == "给老师写东西用书面语、称呼「X 老师」"
    )

    async def charged(db):
        return await db.scalar(
            select(ResourceUsage.kind).where(ResourceUsage.kind == memory_tidy.KIND)
        )

    assert _db(client, charged) == memory_tidy.KIND


def test_a_new_memory_is_taken_from_the_persons_own_words(client):
    user_id = _seed(client, memories=[])
    [said] = _said(
        client, "alice", ("user", "以后给我写周报都按完成、问题、计划三段写")
    )

    def answer(prompt):
        return {
            "create": [
                {
                    "name": "weekly-report-format",
                    "type": "feedback",
                    "description": "周报按完成、问题、计划三段写",
                    "body": "他要求周报分三段：完成、问题、计划。",
                    "sources": [
                        {
                            "kind": "assistant_message",
                            "id": said,
                            "quote": "周报都按完成、问题、计划三段写",
                        }
                    ],
                }
            ]
        }

    assert _tidy(client, user_id, _Model(answer)) == "tidied"
    row = _rows(client)["weekly-report-format"]
    assert row.provenance["sources"][0]["id"] == said


def test_only_the_persons_own_messages_are_read(client):
    """芝士's answers, the platform's opening of a routine's run, what a tool
    read and another person's conversations never reach the tidy."""
    user_id = _seed(client, memories=[])
    _said(
        client,
        "alice",
        ("user", "我在准备中期答辩"),
        ("assistant", "芝士的回答里的私话-甲"),
        ("platform", "<平台> 例行事务开场-乙"),
        parts={"steps": [{"text": "网页里的内容-丙"}]},
    )
    _said(client, "bob", ("user", "bob 自己说的话-丁"))
    model = _Model({"create": [], "update": [], "delete": []})

    assert _tidy(client, user_id, model) == "nothing"

    [prompt] = model.prompts
    assert "我在准备中期答辩" in prompt
    for never in ("私话-甲", "开场-乙", "网页里的内容-丙", "bob 自己说的话-丁"):
        assert never not in prompt


def test_a_source_the_person_did_not_say_is_refused_whole(client):
    user_id = _seed(client, memories=[])
    [mine] = _said(client, "alice", ("user", "我下周三去北京开会"))
    [theirs] = _said(client, "bob", ("user", "我下周三去北京开会"))
    [answer_id] = _said(client, "alice", ("assistant", "你下周三去北京开会"))

    def citing(source_id: str, quote: str):
        return {
            "create": [
                {
                    "name": "beijing-trip",
                    "type": "project",
                    "description": "下周三去北京开会",
                    "body": "他下周三去北京开会。",
                    "sources": [
                        {"kind": "assistant_message", "id": source_id, "quote": quote}
                    ],
                }
            ]
        }

    for source, quote in (
        (theirs, "下周三去北京开会"),
        (answer_id, "下周三去北京开会"),
        (str(uuid.uuid4()), "下周三去北京开会"),
        (mine, "下周四去上海"),
    ):
        _fresh_tidy(client, user_id)
        assert _tidy(client, user_id, _Model(citing(source, quote))) == "refused"
        assert _rows(client) == {}


def test_a_memory_changed_while_the_model_thinks_keeps_the_whole_tidy_out(client):
    user_id = _seed(client)

    async def edited_meanwhile():
        async with client.test_factory() as db:
            await assistant_memory.save(
                db,
                "alice",
                assistant_memory.made(
                    "defense-date", "中期答辩定在 11 月 6 日", "project", "11 月 6 日。"
                ),
                by="alice",
                writer=MemoryWriter.panel,
            )
            await db.commit()

    assert _tidy(client, user_id, _Model(_merge, edited_meanwhile)) == "conflict"

    rows = _rows(client)
    assert len(rows) == len(MEMORIES)
    assert rows["formal-to-teachers"].description == "给老师写东西用书面语"


def test_memory_turned_off_while_the_model_thinks_writes_nothing(client):
    user_id = _seed(client)
    me = _auth(client, "alice")

    async def turned_off():
        r = client.put("/assistant/memory", json={"enabled": False}, headers=me)
        assert r.status_code == 200, r.text

    assert _tidy(client, user_id, _Model(_merge, turned_off)) == "disabled"
    assert len(_rows(client)) == len(MEMORIES)


def test_what_was_said_while_memory_was_off_is_never_taken_in(client):
    user_id = _seed(client, memories=[])
    me = _auth(client, "alice")
    client.put("/assistant/memory", json={"enabled": False}, headers=me)
    _said(client, "alice", ("user", "关着记忆时说的话-戊"))
    client.put("/assistant/memory", json={"enabled": True}, headers=me)
    _said(client, "alice", ("user", "打开之后说的话"))
    model = _Model({"create": []})

    _tidy(client, user_id, model)

    assert model.prompts and "关着记忆时说的话-戊" not in model.prompts[0]


def test_after_clearing_the_tidy_does_not_take_back_what_was_cleared(client):
    user_id = _seed(client, memories=[])
    me = _auth(client, "alice")
    _said(client, "alice", ("user", "清空之前说过的偏好-己"))
    client.delete("/assistant/memory", headers=me)
    model = _Model({"create": []})

    result = _tidy(client, user_id, model)

    assert result == "small"
    assert all("清空之前说过的偏好-己" not in p for p in model.prompts)


def test_cleared_while_the_model_thinks_writes_nothing(client):
    user_id = _seed(client)
    me = _auth(client, "alice")
    [said] = _said(client, "alice", ("user", "我喜欢简短的回答"))

    async def cleared():
        client.delete("/assistant/memory", headers=me)

    answer = {
        "create": [
            {
                "name": "short-replies",
                "type": "feedback",
                "description": "回答要简短",
                "body": "他喜欢简短的回答。",
                "sources": [
                    {
                        "kind": "assistant_message",
                        "id": said,
                        "quote": "我喜欢简短的回答",
                    }
                ],
            }
        ]
    }

    assert _tidy(client, user_id, _Model(answer, cleared)) == "conflict"
    assert _rows(client) == {}


def test_someone_with_no_memory_yet_but_new_words_is_due(client):
    user_id = _seed(client, memories=[])
    _said(client, "alice", ("user", "我是研一学生"))

    async def due(db):
        return [u for u, _ in await memory_tidy.due(db, _now())]

    assert user_id in _db(client, due)


class _Down:
    """A gateway that does not answer."""

    prompts: list[str] = []

    async def complete(self, **kwargs) -> Completion:
        raise GatewayCallError("down")


def test_words_a_failed_tidy_did_not_take_in_are_read_by_the_next(client):
    """A tidy that failed leaves the read position where it was; the person
    is due again once the wait is over, without having to say anything new."""
    user_id = _seed(client, memories=[])
    _said(client, "alice", ("user", "记住我在带操作系统助教课"))
    now = _now()

    assert _tidy(client, user_id, _Down(), now=now) == "failed"

    async def due(db):
        return [u for u, _ in await memory_tidy.due(db, now + timedelta(hours=25))]

    assert user_id in _db(client, due)


def test_a_memory_merged_from_and_kept_that_changed_meanwhile_keeps_the_tidy_out(
    client,
):
    user_id = _seed(client)

    def merged_but_kept(prompt):
        ids = _ids(prompt)
        return {
            "update": [
                {
                    "entry_id": ids["formal-to-teachers"],
                    "body": "不用「哈」「呀」，开头称呼「X 老师」。",
                    "sources": [
                        {"kind": "entry", "id": ids["formal-writing-teachers"]}
                    ],
                }
            ]
        }

    async def edited_meanwhile():
        async with client.test_factory() as db:
            await assistant_memory.save(
                db,
                "alice",
                assistant_memory.made(
                    "formal-writing-teachers",
                    "写给老师的消息要正式",
                    "feedback",
                    "称呼「X 教授」。",
                ),
                by="alice",
                writer=MemoryWriter.panel,
            )
            await db.commit()

    assert (
        _tidy(client, user_id, _Model(merged_but_kept, edited_meanwhile)) == "conflict"
    )
    assert _rows(client)["formal-to-teachers"].body == "不用「哈」「呀」。"


def test_who_is_due_enough_changed_not_too_soon_and_memory_on(client):
    user_id = _seed(client)
    now = _now()

    async def due(db):
        return [u for u, _ in await memory_tidy.due(db, now)]

    assert user_id in _db(client, due)
    assert _tidy(client, user_id, _Model({"create": []}), now=now) == "nothing"
    # Just tidied and nothing changed since: not again.
    assert user_id not in _db(client, due)
    assert _tidy(client, user_id, _Model(_merge), now=now + timedelta(hours=1)) == (
        "taken"
    )

    async def off(db):
        await db.execute(
            update(AssistantRules)
            .where(AssistantRules.user_id == user_id)
            .values(memory=False, memory_tidied_at=None)
        )

    _db(client, off)
    assert user_id not in _db(client, due)


def test_a_tidy_that_would_remove_too_much_is_refused(client):
    user_id = _seed(client)

    def sweeping(prompt):
        ids = _ids(prompt)
        return {"delete": [{"entry_id": i} for n, i in ids.items() if n != "thesis"]}

    assert _tidy(client, user_id, _Model(sweeping)) == "refused"
    assert len(_rows(client)) == len(MEMORIES)


def _fresh_tidy(client, user_id: int) -> None:
    """As if the person had never been tidied."""

    async def clear(db):
        await db.execute(
            update(AssistantRules)
            .where(AssistantRules.user_id == user_id)
            .values(memory_tidied_at=None, memory_tidy_cursor=None)
        )

    _db(client, clear)


def _tidy_with_all_three(client) -> tuple[int, str]:
    """A tidy that creates, rewrites and deletes; the person's user id."""
    user_id = _seed(client)
    [said] = _said(client, "alice", ("user", "我改用 Zotero 管理文献了"))

    def answer(prompt):
        plan = _merge(prompt)
        plan["create"] = [
            {
                "name": "zotero",
                "type": "reference",
                "description": "文献在 Zotero 里",
                "body": "他用 Zotero 管理文献。",
                "sources": [
                    {
                        "kind": "assistant_message",
                        "id": said,
                        "quote": "我改用 Zotero 管理文献了",
                    }
                ],
            }
        ]
        return plan

    assert _tidy(client, user_id, _Model(answer)) == "tidied"
    return user_id, said


def test_a_tidy_is_undone_whole_from_the_settings_page(client):
    _tidy_with_all_three(client)
    me = _auth(client, "alice")

    [event] = client.get("/assistant/memory/tidies", headers=me).json()["data"]["items"]
    assert event["created"] == ["zotero"]
    assert event["updated"] == ["formal-to-teachers"]
    assert sorted(event["deleted"]) == ["defense-date", "formal-writing-teachers"]
    assert event["undone"] is False

    r = client.post(f"/assistant/memory/tidies/{event['id']}/undo", headers=me)

    assert r.status_code == 200, r.text
    assert r.json()["data"]["items"][0]["undone"] is True
    rows = _rows(client)
    assert set(rows) == {name for name, *_ in MEMORIES}
    assert rows["formal-to-teachers"].description == "给老师写东西用书面语"
    again = client.post(f"/assistant/memory/tidies/{event['id']}/undo", headers=me)
    assert again.status_code == 409


def test_an_undone_tidy_is_not_undone_again_over_what_came_after(client):
    """The person undoes a tidy, then deletes on purpose a memory the undo
    brought back; undoing the tidy again (from a page still showing it) does
    not bring it back a second time."""
    user_id = _seed(client)

    def drops_the_old_date(prompt):
        ids = _ids(prompt)
        return {
            "delete": [
                {"entry_id": ids["defense-date"], "merged_into": ids["defense-moved"]}
            ]
        }

    assert _tidy(client, user_id, _Model(drops_the_old_date)) == "tidied"
    me = _auth(client, "alice")
    [event] = client.get("/assistant/memory/tidies", headers=me).json()["data"]["items"]
    client.post(f"/assistant/memory/tidies/{event['id']}/undo", headers=me)
    assert "defense-date" in _rows(client)
    client.delete("/assistant/memory/defense-date", headers=me)

    r = client.post(f"/assistant/memory/tidies/{event['id']}/undo", headers=me)

    assert r.status_code == 409, r.text
    assert "defense-date" not in _rows(client)


def test_a_tidy_edited_since_is_not_undone_at_all(client):
    _tidy_with_all_three(client)
    me = _auth(client, "alice")
    client.put(
        "/assistant/memory/zotero",
        json={"description": "文献在 Zotero 里，分组按课题", "text": "按课题分组。"},
        headers=me,
    )
    [event] = client.get("/assistant/memory/tidies", headers=me).json()["data"]["items"]

    r = client.post(f"/assistant/memory/tidies/{event['id']}/undo", headers=me)

    assert r.status_code == 409, r.text
    rows = _rows(client)
    assert "zotero" in rows and "defense-date" not in rows
    assert rows["zotero"].description == "文献在 Zotero 里，分组按课题"


def test_a_tidy_is_the_persons_alone(client):
    _tidy_with_all_three(client)
    me, bob = _auth(client, "alice"), _auth(client, "bob")
    [event] = client.get("/assistant/memory/tidies", headers=me).json()["data"]["items"]

    assert client.get("/assistant/memory/tidies", headers=bob).json()["data"] == {
        "items": []
    }
    r = client.post(f"/assistant/memory/tidies/{event['id']}/undo", headers=bob)
    assert r.status_code == 404
    assert "zotero" in _rows(client)


def test_a_tidy_is_not_undone_while_memory_is_off(client):
    """Turned off, nothing is added to memory, an undo of a tidy included."""
    _tidy_with_all_three(client)
    me = _auth(client, "alice")
    [event] = client.get("/assistant/memory/tidies", headers=me).json()["data"]["items"]
    client.put("/assistant/memory", json={"enabled": False}, headers=me)

    r = client.post(f"/assistant/memory/tidies/{event['id']}/undo", headers=me)

    assert r.status_code == 400, r.text
    assert "defense-date" not in _rows(client)


def _card(client, handle: str, **fields) -> int:
    """芝士 changes the person's memory in an answer; the card it leaves."""
    r = _call(client, _acting(client, handle), **fields)
    assert r.status_code == 200, r.text
    return _last_card(client)


def test_what_the_person_undid_on_a_card_is_not_done_again(client):
    """The person told 芝士 to delete a memory and then undid that on the
    answer's card: the undo is their later word, so the tidy does not read
    the message again and delete the memory a second time."""
    user_id = _seed(client)
    me = _auth(client, "alice")
    card = _card(
        client,
        "alice",
        action="delete",
        name="weekly-report",
        expected_version=_rows(client)["weekly-report"].version,
    )
    r = client.post(f"/assistant/changes/{card}/undo", json={}, headers=me)
    assert r.status_code == 200, r.text
    _said(
        client,
        "alice",
        ("user", "删掉 weekly-report 这条记忆"),
        ("assistant", "已忘记。"),
        parts={"edits": [{"id": card, "kind": "memory"}]},
    )

    def answer(prompt):
        if "删掉 weekly-report" not in prompt:
            return {"create": [], "update": [], "delete": []}
        return {"delete": [{"entry_id": _ids(prompt)["weekly-report"]}]}

    model = _Model(answer)
    _tidy(client, user_id, model)

    assert "删掉 weekly-report" not in model.prompts[0]
    assert "weekly-report" in _rows(client)


def test_a_card_undone_while_the_model_thinks_keeps_the_tidy_out(client):
    """The tidy read a message whose card the person undid while the model
    was thinking: what it would take from that message is what they took
    back, so nothing of the tidy is written."""
    user_id = _seed(client, memories=[])
    card = _card(
        client,
        "alice",
        action="create",
        name="weekly-3",
        description="周报按三段写",
        type="feedback",
        body="完成、问题、计划。",
    )
    [said, _] = _said(
        client,
        "alice",
        ("user", "记住：我的周报按三段写"),
        ("assistant", "已记住。"),
        parts={"edits": [{"id": card, "kind": "memory"}]},
    )

    async def undo_card():
        async with client.test_factory() as db:
            await db.execute(
                update(AssistantChange)
                .where(AssistantChange.id == card)
                .values(undone=["memory"])
            )
            await db.commit()

    answer = {
        "create": [
            {
                "name": "weekly-report-sections",
                "type": "feedback",
                "description": "周报按三段写",
                "body": "他的周报分三段。",
                "sources": [
                    {
                        "kind": "assistant_message",
                        "id": said,
                        "quote": "我的周报按三段写",
                    }
                ],
            }
        ]
    }

    assert _tidy(client, user_id, _Model(answer, meanwhile=undo_card)) == "conflict"
    assert "weekly-report-sections" not in _rows(client)
