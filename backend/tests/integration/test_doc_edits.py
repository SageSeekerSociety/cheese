"""The task's agent changes passages of its living document the way a person
does: its edits are made and are its own, whoever started its turn and whoever
wrote the text it changes. It proposes them as suggestions only when it says
so.

- An edit records no one but its editor: no "who asked for it".
- A person editing a passage (restoring one change) edits as themselves.
- A change that lands on a pending suggestion: one an agent seat left is
  dropped and the change goes in, one a person left is refused. The same holds
  for a whole-document write (cheese_doc(action=set)), which drops every suggestion.

The collaboration service is the stand-in in tests/support/collab.py.
"""

import asyncio
import uuid
from datetime import UTC, datetime

from app.core.sandbox_auth import mint_scoped_token
from app.domain.agent.announce import instance_of_seat
from app.domain.agent.repositories import AgentTurnRepository
from app.domain.living_doc import collab
from tests.integration.conftest import (
    join_project_team,
    open_task,
    read_task,
    room_agent_seat,
    session_auth_headers,
    task_agent_headers,
)
from tests.integration.test_message_edit import _room
from tests.support.living_doc import document_of

ALICE_PARAGRAPH = "李老师写的第二段，讲范围。"


def _path(client, task) -> str:
    """The task's document, as its routes address it."""
    return f"/documents/{document_of(client, task)}"


def _set_doc_policy(client, project: str, mode: str, *, by: str = "alice") -> None:
    resp = client.put(
        f"/projects/{project}/doc-edit-policy",
        json={"mode": mode},
        headers=session_auth_headers(by),
    )
    assert resp.status_code == 200, resp.text


def _document(client, *, policy: str = "always_direct") -> tuple[str, str, dict]:
    """A task of alice's, worked with bob, whose document has a paragraph the
    agent wrote, then one alice wrote. Returns (task, the agent's seat, its
    credential in the task).

    Defaults to ``always_direct`` for tests that exercise direct-edit mechanics
    on human-edited text; policy-specific tests pass ``policy`` explicitly.
    """
    room, project = _room(client)
    if policy != "suggest_human_edited":
        _set_doc_policy(client, project, policy)
    seat = room_agent_seat(client, room)
    task = open_task(client, room, contributors=["bob"])["id"]
    store = client.collab.type_in
    client.portal.call(store, uuid.UUID(task), "芝士写的第一段，讲目标。", seat)
    client.portal.call(
        store,
        uuid.UUID(task),
        f"芝士写的第一段，讲目标。\n\n{ALICE_PARAGRAPH}",
        "alice",
    )
    return task, seat, task_agent_headers(project, task, seat)


def _turn_started_by(client, task: str, seat: str, author: str) -> str:
    """Open a turn of the agent named ``seat`` in the task; returns its id."""
    turn_id = uuid.uuid4()

    async def go():
        async with client.test_factory() as session:
            await AgentTurnRepository(session).open(
                turn_id=turn_id,
                conversation_id=uuid.UUID(task),
                continuation_id=uuid.uuid4(),
                author=author,
                content="work",
                is_resume=False,
                resendable=True,
                started_at=datetime.now(UTC),
                agent_handle=seat,
            )
            await session.commit()

    asyncio.run(go())
    return str(turn_id)


def _instance_handle(client, task: str, seat: str) -> str:
    """The handle a running turn names the seat's agent by: its instance's."""
    project_id = uuid.UUID(read_task(client, task)["project_id"])

    async def go():
        async with client.test_factory() as session:
            return (await instance_of_seat(session, project_id, seat)).handle

    return asyncio.run(go())


def _edit(client, task: str, headers: dict, *edits: tuple[str, str], **extra):
    return client.post(
        f"{_path(client, task)}/edits",
        json={"edits": [{"old": o, "new": n} for o, n in edits], **extra},
        headers=headers,
    )


def _doc(client, task: str) -> dict:
    return client.get(
        f"{_path(client, task)}", headers=session_auth_headers("alice")
    ).json()["data"]


def _suggested_by(client, task: str, who: str) -> None:
    """Leave a suggestion the way the backend can actually see who left it.

    The backend judges a suggestion's author from the document journal, and the
    service is the only thing that writes it there. Putting the suggestion in
    the service's list alone leaves the journal empty, so every suggestion then
    reads as a person's and a test of the refusal passes against code that
    refused every suggestion alike — which is what this one used to do.
    """
    name = collab.document_name(uuid.UUID(document_of(client, task)))
    client.collab.pending[name] = [
        {"id": f"{who}:1", "author": who, "old": "讲范围", "new": "讲边界"}
    ]
    client.portal.call(
        client.collab.type_in, uuid.UUID(task), _doc(client, task)["content"], who
    )


def _doc_lines(client, task: str) -> list[dict]:
    blocks = client.get(
        f"/topics/{task}/blocks", headers=session_auth_headers("alice")
    ).json()["data"]["data"]
    return [b for b in blocks if (b.get("meta") or {}).get("action") == "doc"]


def _history(client, task: str) -> list[dict]:
    return client.get(
        f"{_path(client, task)}/history",
        headers=session_auth_headers("alice"),
    ).json()["data"]["versions"]


def test_an_edit_in_a_person_started_turn_is_the_agents_own(client):
    task, seat, agent = _document(client)
    _turn_started_by(client, task, _instance_handle(client, task, seat), "alice")

    response = _edit(
        client,
        task,
        agent,
        (ALICE_PARAGRAPH, "李老师写的第二段，讲范围和不做的事。"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["mode"] == "direct"
    assert "requested_by" not in response.json()["data"]
    assert "不做的事" in _doc(client, task)["content"]
    line = _doc_lines(client, task)[-1]
    assert line["author"] == seat
    assert "<@alice>" not in line["content"]
    assert "doc_requested_by" not in line["meta"]
    assert line["meta"]["doc_edits"] == [
        {"old": ALICE_PARAGRAPH, "new": "李老师写的第二段，讲范围和不做的事。"}
    ]
    latest = _history(client, task)[-1]
    assert latest["actor"] == seat
    assert "requested_by" not in latest


def test_a_name_written_into_an_edit_is_stored_as_the_persons_token(client):
    """A passage edit stores a friendly @name as the same ``<@handle>`` token a
    whole-document write does, so the person reads as a reference to them and
    not as the letters someone typed."""
    task, seat, agent = _document(client)
    _turn_started_by(client, task, seat, "alice")

    response = _edit(
        client,
        task,
        agent,
        (ALICE_PARAGRAPH, "李老师写的第二段，讲范围，@bob 跟进。"),
    )

    assert response.status_code == 200, response.text
    content = _doc(client, task)["content"]
    assert "<@bob> 跟进" in content
    assert "@bob 跟进" not in content.replace("<@bob>", "")


def test_rewriting_a_persons_text_in_a_platform_started_turn_is_made(client):
    """A person's edit is never turned into a suggestion, and neither is the
    agent's: in a turn nobody started, such as the document-upkeep nudge, its
    rewrite of what a person wrote goes in like any other edit."""
    task, seat, agent = _document(client)
    _turn_started_by(client, task, _instance_handle(client, task, seat), "system")
    before = _doc(client, task)

    response = _edit(client, task, agent, ("讲范围", "讲边界"))

    assert response.status_code == 200, response.text
    assert response.json()["data"]["mode"] == "direct"
    doc = _doc(client, task)
    assert "讲边界" in doc["content"]
    assert doc["doc_version"] > before["doc_version"]
    assert doc["pending_suggestions"] == []


def test_the_agent_proposes_instead_only_when_it_says_so(client):
    task, seat, agent = _document(client)
    before = _doc(client, task)

    response = _edit(
        client,
        task,
        agent,
        ("讲范围", "讲边界"),
        mode="suggest",
        reason="范围这个词太宽",
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["mode"] == "suggest"
    doc = _doc(client, task)
    assert doc["content"] == before["content"]
    assert doc["doc_version"] == before["doc_version"]
    assert doc["pending_suggestions"] == [
        {
            "id": response.json()["data"]["edits"][0]["suggestion_id"],
            "author": seat,
            "old": "讲范围",
            "new": "讲边界",
            "reason": "范围这个词太宽",
        }
    ]
    line = _doc_lines(client, task)[-1]
    assert line["meta"]["doc_suggested"] is True
    assert line["meta"]["doc_suggestions"] == [doc["pending_suggestions"][0]["id"]]


def test_an_unasked_turn_changes_the_agents_own_text_directly(client):
    """The document-upkeep nudge is the commonest unasked turn: keeping its
    own paragraph current must not turn into a suggestion."""
    task, seat, agent = _document(client)
    _turn_started_by(client, task, seat, "system")

    response = _edit(
        client,
        task,
        agent,
        ("讲目标。", "讲目标和进度。"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["mode"] == "direct"
    doc = _doc(client, task)
    assert "讲目标和进度。" in doc["content"]
    assert doc["pending_suggestions"] == []


def test_an_unasked_turn_adds_new_text_directly(client):
    task, seat, agent = _document(client)
    _turn_started_by(client, task, seat, "system")

    response = _edit(
        client,
        task,
        agent,
        (ALICE_PARAGRAPH, f"{ALICE_PARAGRAPH}\n\n芝士补的第三段。"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["mode"] == "direct"
    assert "芝士补的第三段" in _doc(client, task)["content"]


def test_a_person_restoring_a_change_edits_as_themselves(client):
    task, _, _ = _document(client)

    response = _edit(
        client,
        task,
        session_auth_headers("bob"),
        ("讲目标", "讲目的"),
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["mode"] == "direct" and "requested_by" not in data
    latest = _history(client, task)[-1]
    assert latest["actor"] == "bob" and "requested_by" not in latest
    assert "讲目的" in _doc(client, task)["content"]


def test_a_passage_that_is_not_there_changes_nothing_and_says_which(client):
    task, _, _ = _document(client)
    before = _doc(client, task)

    response = _edit(
        client,
        task,
        session_auth_headers("alice"),
        ("讲目标", "讲目的"),
        ("没有这句", "随便"),
    )

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["data"]["index"] == 1
    assert "第 2 处" in error["message"]
    assert _doc(client, task)["content"] == before["content"]


def test_an_agent_edit_over_its_own_pending_suggestion_drops_it(client):
    """A seat left a suggestion and is gone; the next turn changes that passage.
    The change goes in and the stale suggestion goes with it — refusing would
    leave the passage uneditable until a person decided."""
    task, seat, agent = _document(client)
    proposed = _edit(
        client,
        task,
        agent,
        ("讲范围", "讲边界"),
        mode="suggest",
        reason="范围这个词太宽",
    )
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["data"]["mode"] == "suggest"
    assert _doc(client, task)["pending_suggestions"]

    response = _edit(client, task, agent, ("讲范围", "讲边界和不做的事"))

    assert response.status_code == 200, response.text
    assert response.json()["data"]["mode"] == "direct"
    doc = _doc(client, task)
    assert "讲边界和不做的事" in doc["content"]
    assert doc["pending_suggestions"] == []


def test_an_agent_edit_over_a_persons_pending_suggestion_is_refused(client):
    """A person's suggestion waits for their decision: an agent's change to
    that passage is refused, and the suggestion stays."""
    task, seat, agent = _document(client)
    _suggested_by(client, task, "alice")
    before = _doc(client, task)
    _turn_started_by(client, task, seat, "alice")

    response = _edit(client, task, agent, ("讲范围", "讲边界和不做的事"))

    name = collab.document_name(uuid.UUID(document_of(client, task)))
    assert response.status_code == 409, response.text
    assert response.json()["error"]["data"]["reason"] == "suggested"
    assert _doc(client, task)["content"] == before["content"]
    assert client.collab.pending[name] == [
        {"id": "alice:1", "author": "alice", "old": "讲范围", "new": "讲边界"}
    ]


def test_a_whole_document_write_goes_through_when_only_a_seats_suggestion_pends(client):
    """An agent's own suggestion is not a person's to decide: cheese_doc(action=set)
    still replaces the whole document, dropping it."""
    task, seat, agent = _document(client)
    proposed = _edit(client, task, agent, ("讲范围", "讲边界"), mode="suggest")
    assert proposed.status_code == 200, proposed.text
    now = _doc(client, task)
    assert now["pending_suggestions"]

    written = client.put(
        _path(client, task),
        json={"content": "整份重写。", "expected_version": now["doc_version"]},
        headers=session_auth_headers("alice"),
    )

    assert written.status_code == 200, written.text
    doc = _doc(client, task)
    assert doc["content"] == "整份重写。"
    assert doc["pending_suggestions"] == []


def test_a_whole_document_write_is_refused_while_a_persons_suggestion_pends(client):
    """cheese_doc(action=set) would drop a suggestion a person is still deciding on:
    it is refused, and the document is left alone."""
    task, _, _ = _document(client)
    _suggested_by(client, task, "alice")
    before = _doc(client, task)

    refused = client.put(
        _path(client, task),
        json={"content": "整份重写。", "expected_version": before["doc_version"]},
        headers=session_auth_headers("alice"),
    )

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["data"]["reason"] == "suggestions"
    assert _doc(client, task)["content"] == before["content"]


def test_an_agents_edit_is_a_step_of_its_running_turn(client):
    """The line an edit leaves belongs to the turn whose tool call made it, so
    the conversation can draw it inside that turn. A running turn names its
    agent by the instance, the line by the seat: the two are the same agent."""
    task, seat, agent = _document(client)
    turn = _turn_started_by(client, task, _instance_handle(client, task, seat), "bob")

    response = _edit(client, task, agent, ("讲目标。", "讲目标和进度。"))

    assert response.status_code == 200, response.text
    line = _doc_lines(client, task)[-1]
    assert line["author"] == seat
    assert line["turn_id"] == turn


def test_an_edit_outside_a_turn_of_its_editor_belongs_to_no_turn(client):
    task, seat, agent = _document(client)
    # Another agent's turn running in the task is not this edit's.
    _turn_started_by(client, task, "cheese-0000000000ff", "alice")

    _edit(client, task, agent, ("讲目标。", "讲目标和进度。"))
    assert _doc_lines(client, task)[-1]["turn_id"] is None

    _edit(client, task, session_auth_headers("bob"), ("讲目标", "讲目的"))
    line = _doc_lines(client, task)[-1]
    assert line["author"] == "bob"
    assert line["turn_id"] is None


def test_an_edits_line_names_the_document_by_its_task(client):
    """A task's document has no title of its own; it goes by its task's, and
    the line about a change to it says which document that was."""
    task, _, agent = _document(client)

    _edit(client, task, agent, ("讲目标。", "讲目标和进度。"))
    assert _doc_lines(client, task)[-1]["meta"]["doc_title"] == "一个任务"

    _edit(client, task, agent, ("讲范围", "讲边界"), mode="suggest")
    assert _doc_lines(client, task)[-1]["meta"]["doc_title"] == "一个任务"


# --- Project doc_edit_policy -------------------------------------------------


def _project_agent_headers(project: str, room: str, seat: str) -> dict[str, str]:
    token = mint_scoped_token(
        project_id=project,
        topic_id=str(room),
        agent_handle=seat,
        access_scope="project",
    )
    return {"Authorization": f"Bearer {token}"}


def test_default_policy_edits_ai_only_docs_directly_and_suggests_after_human_edit(
    client,
):
    """Default ``suggest_human_edited``: an AI-created document that no human
    has edited accepts direct AI edits with version history; once a human edits
    it, AI passage edits become suggestions and whole-doc replace is refused."""
    room, project = _room(client)
    seat = room_agent_seat(client, room)
    agent = _project_agent_headers(project, room, seat)

    policy = client.get(
        f"/projects/{project}/doc-edit-policy",
        headers=session_auth_headers("alice"),
    )
    assert policy.status_code == 200, policy.text
    assert policy.json()["data"]["mode"] == "suggest_human_edited"

    # AI creates a project document and edits it directly.
    created = client.post(
        f"/projects/{project}/documents",
        json={"title": "接口草案", "content": "初版正文。"},
        headers=agent,
    )
    assert created.status_code == 200, created.text
    doc_id = created.json()["data"]["id"]

    direct = client.post(
        f"/documents/{doc_id}/edits",
        json={"edits": [{"old": "初版正文。", "new": "二版正文。"}]},
        headers=agent,
    )
    assert direct.status_code == 200, direct.text
    assert direct.json()["data"]["mode"] == "direct"
    doc_now = client.get(
        f"/documents/{doc_id}", headers=session_auth_headers("alice")
    ).json()["data"]
    assert doc_now["content"] == "二版正文。"
    assert doc_now["doc_version"] == 2

    # A human edits the document.
    human = client.post(
        f"/documents/{doc_id}/edits",
        json={"edits": [{"old": "二版正文。", "new": "人改过的正文。"}]},
        headers=session_auth_headers("alice"),
    )
    assert human.status_code == 200, human.text
    assert human.json()["data"]["mode"] == "direct"
    before_ai = client.get(
        f"/documents/{doc_id}", headers=session_auth_headers("alice")
    ).json()["data"]

    # Now AI edits become suggestions instead of writing directly.
    suggested = client.post(
        f"/documents/{doc_id}/edits",
        json={"edits": [{"old": "人改过的正文。", "new": "AI 改过的正文。"}]},
        headers=agent,
    )
    assert suggested.status_code == 200, suggested.text
    assert suggested.json()["data"]["mode"] == "suggest"
    after_ai = client.get(
        f"/documents/{doc_id}", headers=session_auth_headers("alice")
    ).json()["data"]
    assert after_ai["content"] == before_ai["content"]
    assert after_ai["doc_version"] == before_ai["doc_version"]
    assert len(after_ai["pending_suggestions"]) == 1

    # Whole-document replace by AI is also refused once suggestions are required.
    replaced = client.put(
        f"/documents/{doc_id}",
        json={"content": "整篇覆盖。", "expected_version": before_ai["doc_version"]},
        headers=agent,
    )
    assert replaced.status_code == 409, replaced.text
    assert replaced.json()["error"]["data"]["reason"] == "policy_suggest"


def test_default_policy_suggests_on_human_created_document(client):
    """A document created by a person always gets suggestions from AI under the
    default policy."""
    room, project = _room(client)
    seat = room_agent_seat(client, room)
    agent = _project_agent_headers(project, room, seat)

    created = client.post(
        f"/projects/{project}/documents",
        json={"title": "需求说明", "content": "人写的初稿。"},
        headers=session_auth_headers("alice"),
    )
    assert created.status_code == 200, created.text
    doc_id = created.json()["data"]["id"]

    res = client.post(
        f"/documents/{doc_id}/edits",
        json={"edits": [{"old": "人写的初稿。", "new": "AI 修改稿。"}]},
        headers=agent,
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["mode"] == "suggest"
    doc = client.get(
        f"/documents/{doc_id}", headers=session_auth_headers("alice")
    ).json()["data"]
    assert doc["content"] == "人写的初稿。"
    assert len(doc["pending_suggestions"]) == 1


def test_always_suggest_policy_turns_even_ai_only_doc_edits_into_suggestions(client):
    """Under ``always_suggest``, every AI edit to an existing document becomes a
    suggestion even when no human ever touched it, while human edits stay direct."""
    room, project = _room(client)
    _set_doc_policy(client, project, "always_suggest")
    seat = room_agent_seat(client, room)
    agent = _project_agent_headers(project, room, seat)

    created = client.post(
        f"/projects/{project}/documents",
        json={"title": "AI 笔记", "content": "初版第一段。\n\n初版第二段。"},
        headers=agent,
    )
    assert created.status_code == 200, created.text
    doc_id = created.json()["data"]["id"]

    res = client.post(
        f"/documents/{doc_id}/edits",
        json={"edits": [{"old": "初版第一段。", "new": "AI 新版第一段。"}]},
        headers=agent,
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["mode"] == "suggest"
    doc = client.get(
        f"/documents/{doc_id}", headers=session_auth_headers("alice")
    ).json()["data"]
    assert doc["content"] == "初版第一段。\n\n初版第二段。"
    assert len(doc["pending_suggestions"]) == 1

    # Whole-document replace by AI on non-empty doc is refused.
    refused = client.put(
        f"/documents/{doc_id}",
        json={"content": "整篇重写。", "expected_version": doc["doc_version"]},
        headers=agent,
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["data"]["reason"] == "policy_suggest"

    # Human edits on another passage remain direct under always_suggest.
    human = client.post(
        f"/documents/{doc_id}/edits",
        json={"edits": [{"old": "初版第二段。", "new": "人直接改的第二段。"}]},
        headers=session_auth_headers("alice"),
    )
    assert human.status_code == 200, human.text
    assert human.json()["data"]["mode"] == "direct"


def test_default_policy_task_doc_ai_only_direct_then_suggest_after_human_edit(
    client,
):
    """A task's living document drafted solely by AI accepts direct AI edits
    under the default policy until a human edits it."""
    room, project = _room(client)
    seat = room_agent_seat(client, room)
    task = open_task(client, room, contributors=["bob"])["id"]
    agent = task_agent_headers(project, task, seat)
    client.portal.call(client.collab.type_in, uuid.UUID(task), "任务初始目标。", seat)

    first = _edit(client, task, agent, ("任务初始目标。", "任务细化目标。"))
    assert first.status_code == 200, first.text
    assert first.json()["data"]["mode"] == "direct"
    assert _doc(client, task)["content"] == "任务细化目标。"

    # Human edits the task living doc.
    client.portal.call(
        client.collab.type_in, uuid.UUID(task), "人修订的目标。", "alice"
    )

    second = _edit(client, task, agent, ("人修订的目标。", "AI 想改的目标。"))
    assert second.status_code == 200, second.text
    assert second.json()["data"]["mode"] == "suggest"
    assert _doc(client, task)["content"] == "人修订的目标。"


def test_always_direct_policy_lets_ai_edit_human_docs_directly(client):
    """Under ``always_direct``, AI edits to a human-edited document apply
    directly and record history."""
    task, seat, agent = _document(client, policy="always_direct")
    res = _edit(client, task, agent, ("讲范围", "讲清晰边界"))
    assert res.status_code == 200, res.text
    assert res.json()["data"]["mode"] == "direct"
    assert "讲清晰边界" in _doc(client, task)["content"]
    assert _history(client, task)[-1]["actor"] == seat


def test_doc_edit_policy_endpoint_requires_edit_settings_and_announces_change(client):
    """Changing doc-edit-policy requires ``edit_settings``, rejects invalid
    modes, and posts a setting-change notice in the project's root channel."""
    room, project = _room(client)
    join_project_team(client, project, "bob")

    # A regular member without edit_settings can read but not update the policy.
    readable = client.get(
        f"/projects/{project}/doc-edit-policy",
        headers=session_auth_headers("bob"),
    )
    assert readable.status_code == 200, readable.text
    forbidden = client.put(
        f"/projects/{project}/doc-edit-policy",
        json={"mode": "always_direct"},
        headers=session_auth_headers("bob"),
    )
    assert forbidden.status_code == 403, forbidden.text

    # Invalid mode is rejected.
    bad = client.put(
        f"/projects/{project}/doc-edit-policy",
        json={"mode": "unknown"},
        headers=session_auth_headers("alice"),
    )
    assert bad.status_code in (400, 422)

    # Owner switches policy and root topic gets a setting-change notice.
    updated = client.put(
        f"/projects/{project}/doc-edit-policy",
        json={"mode": "always_direct"},
        headers=session_auth_headers("alice"),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["mode"] == "always_direct"

    fetched = client.get(
        f"/projects/{project}/doc-edit-policy",
        headers=session_auth_headers("alice"),
    )
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["data"]["mode"] == "always_direct"

    proj = client.get(
        f"/projects/{project}", headers=session_auth_headers("alice")
    ).json()["data"]
    assert proj["doc_edit_policy"] == "always_direct"
    blocks = client.get(
        f"/topics/{proj['root_topic_id']}/blocks",
        headers=session_auth_headers("alice"),
    ).json()["data"]["data"]
    assert any(
        (b.get("meta") or {}).get("setting") == "doc_edit_policy"
        and (b.get("meta") or {}).get("to") == "always_direct"
        for b in blocks
    )


def test_default_policy_switches_to_suggest_when_human_has_unsaved_collab_edits(
    client,
):
    """Under ``suggest_human_edited``, if a person has edited an AI-authored
    document inside the collab debounce window before it was persisted, an AI
    edit flushes the human edit under the person's authorship and lands as a
    suggestion instead of overwriting directly."""
    room, project = _room(client)
    seat = room_agent_seat(client, room)
    task = open_task(client, room, contributors=["bob"])["id"]
    agent = task_agent_headers(project, task, seat)
    client.portal.call(
        client.collab.type_in,
        uuid.UUID(task),
        "第一段 AI 初稿。\n\n第二段 AI 初稿。",
        seat,
    )
    # Person edits paragraph 1 in the live editor, not yet flushed to DB.
    client.portal.call(
        client.collab.type_unsaved,
        uuid.UUID(task),
        "第一段人刚改的。\n\n第二段 AI 初稿。",
        "alice",
    )

    res = _edit(client, task, agent, ("第二段 AI 初稿。", "第二段 AI 修改。"))
    assert res.status_code == 200, res.text
    assert res.json()["data"]["mode"] == "suggest"
    doc = _doc(client, task)
    assert doc["content"] == "第一段人刚改的。\n\n第二段 AI 初稿。"
    assert len(doc["pending_suggestions"]) == 1
    assert any(entry["actor"] == "alice" for entry in _history(client, task))


def test_restore_and_live_ticket_enforce_doc_edit_policy_for_agents(client):
    """``POST /documents/{id}/restore`` refuses agent restores when the policy
    requires suggestions, and ``GET /documents/{id}/ticket`` always issues
    read-only tickets to agent seats (so agents cannot bypass ``doc_edit_policy``
    via a long-lived WebSocket) while leaving human editors direct."""
    room, project = _room(client)
    _set_doc_policy(client, project, "always_suggest")
    seat = room_agent_seat(client, room)
    agent = _project_agent_headers(project, room, seat)

    created = client.post(
        f"/projects/{project}/documents",
        json={"title": "计划", "content": "第一版。"},
        headers=agent,
    )
    assert created.status_code == 200, created.text
    doc_id = created.json()["data"]["id"]

    # Human updates the document to version 2.
    edited = client.post(
        f"/documents/{doc_id}/edits",
        json={"edits": [{"old": "第一版。", "new": "第二版。"}]},
        headers=session_auth_headers("alice"),
    )
    assert edited.status_code == 200, edited.text
    doc = client.get(
        f"/documents/{doc_id}", headers=session_auth_headers("alice")
    ).json()["data"]

    # Agent cannot bypass always_suggest via version restore.
    restored = client.post(
        f"/documents/{doc_id}/restore",
        json={
            "version": 1,
            "expected_version": doc["doc_version"],
            "operation_id": str(uuid.uuid4()),
        },
        headers=agent,
    )
    assert restored.status_code == 409, restored.text
    assert restored.json()["error"]["data"]["reason"] == "policy_suggest"

    # Agent live ticket is read-only so policy cannot be bypassed over a live
    # connection, while human ticket remains direct.
    agent_ticket = client.get(f"/documents/{doc_id}/ticket", headers=agent).json()[
        "data"
    ]
    assert agent_ticket["read_only"] is True
    assert agent_ticket["suggest_only"] is False
    human_ticket = client.get(
        f"/documents/{doc_id}/ticket", headers=session_auth_headers("alice")
    ).json()["data"]
    assert human_ticket["read_only"] is False
    assert human_ticket["suggest_only"] is False

    # Human can still restore directly.
    human_restore = client.post(
        f"/documents/{doc_id}/restore",
        json={
            "version": 1,
            "expected_version": doc["doc_version"],
            "operation_id": str(uuid.uuid4()),
        },
        headers=session_auth_headers("alice"),
    )
    assert human_restore.status_code == 200, human_restore.text

    # Even under always_direct, agent live tickets stay read-only so later
    # policy changes cannot be bypassed by an already-open WebSocket.
    _set_doc_policy(client, project, "always_direct")
    direct_ticket = client.get(f"/documents/{doc_id}/ticket", headers=agent).json()[
        "data"
    ]
    assert direct_ticket["read_only"] is True
    assert direct_ticket["suggest_only"] is False
