"""What a turn's `cheese_memory` may read and write is decided by where the
turn runs (plan §2.2, matrix A: a session on the platform's own host):

- the team's memory is read everywhere, and written only where everyone in
  the project could hear what was said — not in a private chat, not in a
  private channel, not in a task or 支线 of a private channel;
- in a person's private chat, that person's private memory, all of it, and
  nobody else's;
- in a place with several people, only the `communication` notes of the
  people this turn answers: a new one may be written, an existing one is not
  changed or deleted there, and no other kind is touched.

A refusal names no private memory of anyone. The endpoint is new with the
memory tool, so none of these could be red against main.
"""

import pytest

from app.domain.memory.files import MemoryType
from app.domain.room_task.progress import RUN_HEADER
from tests.integration.conftest import (
    join_project_team,
    open_task,
    post_project,
    session_auth_headers,
)
from tests.support.memory_turns import open_turn, remember

BOBS = "bob-hates-meetings"
BOBS_BODY = "鲍勃不想被拉进周会"


def _project(client) -> str:
    project = post_project(client, {"name": "M"}, owner="alice").json()["data"]["id"]
    join_project_team(client, project, "bob")
    remember(client, project, name="answer-first", body="先给结论")
    remember(client, project, name=BOBS, body=BOBS_BODY, owner="bob")
    return project


def _channel(client, project, *, members_only: bool) -> str:
    made = client.post(
        "/topics",
        json={"project_id": project, "title": "频道", "members_only": members_only},
        headers=session_auth_headers("alice"),
    )
    assert made.status_code == 200, made.text
    return made.json()["data"]["id"]


def _private_chat(client, project, who: str) -> str:
    found = client.get(
        f"/projects/{project}/private-chat",
        params={"user_handle": who},
        headers=session_auth_headers(who),
    )
    assert found.status_code == 200, found.text
    return found.json()["data"]["id"]


def _team_note(turn, name="deploy-on-friday"):
    return turn.memory(
        action="create",
        scope="team",
        name=name,
        type="project",
        description="周五发布",
        body="每周五下午发布一次",
    )


def _no_private_word(response) -> None:
    assert BOBS not in response.text
    assert BOBS_BODY not in response.text


# --- team memory, by place -------------------------------------------------


def _place(client, project, place: str) -> str:
    if place == "public channel":
        return _channel(client, project, members_only=False)
    if place == "private channel":
        return _channel(client, project, members_only=True)
    if place == "task of a public channel":
        return open_task(client, _channel(client, project, members_only=False))["id"]
    if place == "task of a private channel":
        return open_task(client, _channel(client, project, members_only=True))["id"]
    assert place == "private chat"
    return _private_chat(client, project, "alice")


@pytest.mark.parametrize(
    ("place", "writes"),
    [
        ("public channel", True),
        ("task of a public channel", True),
        ("private channel", False),
        ("task of a private channel", False),
        ("private chat", False),
    ],
)
def test_the_team_memory_is_written_only_where_the_whole_project_could_hear(
    client, tmp_path, place, writes
):
    project = _project(client)
    turn = open_turn(client, tmp_path, _place(client, project, place), author="alice")
    try:
        read = turn.memory(action="read", scope="team", name="answer-first")
        written = _team_note(turn)
    finally:
        turn.finish()

    assert read.status_code == 200, read.text
    assert read.json()["data"]["body"] == "先给结论"
    if writes:
        assert written.status_code == 200, written.text
        assert written.json()["data"]["changed"] is True
    else:
        assert written.status_code == 403, written.text
        names = [e["name"] for e in _listed_team(client, tmp_path, project)]
        assert "deploy-on-friday" not in names


@pytest.mark.parametrize(
    ("place", "says", "never"),
    [
        ("private channel", "私密频道", "私聊"),
        ("task of a private channel", "私密频道", "私聊"),
        ("private chat", "私聊", "私密频道"),
    ],
)
def test_a_refused_team_write_names_the_place_it_was_refused_in(
    client, tmp_path, place, says, never
):
    """A private chat and a private channel keep the shared memory read-only for
    different reasons, and the agent is told which one it is in: a channel's
    members are not one person's private chat."""
    project = _project(client)
    turn = open_turn(client, tmp_path, _place(client, project, place), author="alice")
    try:
        written = _team_note(turn)
    finally:
        turn.finish()

    assert written.status_code == 403, written.text
    reason = written.json()["message"]
    assert says in reason and never not in reason, reason


def _listed_team(client, tmp_path, project) -> list[dict]:
    turn = open_turn(
        client,
        tmp_path / "check",
        _channel(client, project, members_only=False),
        author="alice",
    )
    try:
        listed = turn.memory(action="list", scope="team")
    finally:
        turn.finish()
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]["entries"]


# --- a private chat ----------------------------------------------------------


def test_a_private_chat_reaches_all_of_its_persons_private_memory(client, tmp_path):
    project = _project(client)
    remember(
        client, project, name="alice-likes-tables", body="对比用表格", owner="alice"
    )
    turn = open_turn(
        client, tmp_path, _private_chat(client, project, "alice"), author="alice"
    )
    try:
        listed = turn.memory(action="list", scope="private")
        created = turn.memory(
            action="create",
            scope="private",
            name="alice-on-call",
            type="user",
            description="她这周值班",
            body="这周值班，晚上找她要先问",
        )
        read = turn.memory(action="read", scope="private", name="alice-on-call")
        version = read.json()["data"]["version"]
        updated = turn.memory(
            action="update",
            scope="private",
            name="alice-on-call",
            expected_version=version,
            body="这周和下周都值班",
        )
        deleted = turn.memory(
            action="delete",
            scope="private",
            name="alice-likes-tables",
            expected_version=1,
        )
        after = turn.memory(action="list", scope="private")
    finally:
        turn.finish()

    assert listed.status_code == 200, listed.text
    assert [e["name"] for e in listed.json()["data"]["entries"]] == [
        "alice-likes-tables"
    ]
    assert listed.json()["data"]["resolved_owner"] == "alice"
    for answer in (created, read, updated, deleted):
        assert answer.status_code == 200, answer.text
    assert read.json()["data"]["body"] == "这周值班，晚上找她要先问"
    assert updated.json()["data"]["changed"] is True
    assert [e["name"] for e in after.json()["data"]["entries"]] == ["alice-on-call"]
    _no_private_word(listed)
    _no_private_word(after)


@pytest.mark.parametrize(
    "call",
    [
        {"action": "list", "scope": "private", "owner": "bob"},
        {"action": "read", "scope": "private", "owner": "bob", "name": BOBS},
        {
            "action": "update",
            "scope": "private",
            "owner": "bob",
            "name": BOBS,
            "expected_version": 1,
            "body": "改掉",
        },
        {
            "action": "delete",
            "scope": "private",
            "owner": "bob",
            "name": BOBS,
            "expected_version": 1,
        },
    ],
    ids=lambda c: c["action"],
)
def test_a_private_chat_reaches_nobody_elses_private_memory(client, tmp_path, call):
    project = _project(client)
    turn = open_turn(
        client, tmp_path, _private_chat(client, project, "alice"), author="alice"
    )
    try:
        refused = turn.memory(**call)
    finally:
        turn.finish()

    assert refused.status_code == 403, refused.text
    _no_private_word(refused)
    _bobs_note_is_untouched(client, tmp_path, project)


def _bobs_note_is_untouched(client, tmp_path, project) -> None:
    turn = open_turn(
        client, tmp_path / "bob", _private_chat(client, project, "bob"), author="bob"
    )
    try:
        read = turn.memory(action="read", scope="private", name=BOBS)
    finally:
        turn.finish()
    assert read.status_code == 200, read.text
    assert (read.json()["data"]["body"], read.json()["data"]["version"]) == (
        BOBS_BODY,
        1,
    )


# --- a place with several people ----------------------------------------------


def _talk(owner="alice", **extra):
    return {
        "action": "create",
        "scope": "private",
        "owner": owner,
        "name": "alice-wants-short-replies",
        "type": "communication",
        "description": "回复要短",
        "body": "回复她时先给结论，别超过三句",
        **extra,
    }


def test_a_shared_place_writes_a_new_note_on_how_to_talk_to_whom_it_answers(
    client, tmp_path
):
    project = _project(client)
    turn = open_turn(
        client, tmp_path, _channel(client, project, members_only=False), author="alice"
    )
    try:
        created = turn.memory(**_talk())
        listed = turn.memory(action="list", scope="private", owner="alice")
    finally:
        turn.finish()

    assert created.status_code == 200, created.text
    assert created.json()["data"]["resolved_owner"] == "alice"
    assert [e["name"] for e in listed.json()["data"]["entries"]] == [
        "alice-wants-short-replies"
    ]


@pytest.mark.parametrize(
    "call",
    [
        {
            "action": "update",
            "scope": "private",
            "owner": "alice",
            "name": "alice-talk",
            "expected_version": 1,
            "body": "改成长回复",
        },
        {
            "action": "delete",
            "scope": "private",
            "owner": "alice",
            "name": "alice-talk",
            "expected_version": 1,
        },
        _talk(type="feedback", name="alice-feedback"),
        {"action": "list", "scope": "private", "owner": "alice", "type": "feedback"},
        _talk(owner="bob", name="bob-talk"),
        {"action": "list", "scope": "private", "owner": "bob"},
        {"action": "read", "scope": "private", "owner": "bob", "name": BOBS},
    ],
    ids=[
        "update-communication",
        "delete-communication",
        "create-another-kind",
        "list-another-kind",
        "create-for-someone-not-answered",
        "list-someone-not-answered",
        "read-someone-not-answered",
    ],
)
def test_a_shared_place_touches_nothing_else_of_anyones_private_memory(
    client, tmp_path, call
):
    project = _project(client)
    remember(
        client,
        project,
        name="alice-talk",
        body="先给结论",
        owner="alice",
        type=MemoryType.communication,
    )
    turn = open_turn(
        client, tmp_path, _channel(client, project, members_only=False), author="alice"
    )
    try:
        refused = turn.memory(**call)
    finally:
        turn.finish()

    assert refused.status_code == 403, refused.text
    _no_private_word(refused)
    assert "先给结论" not in refused.text


@pytest.mark.parametrize("place", ["private channel", "task of a private channel"])
def test_what_is_said_in_a_private_channel_is_not_kept_for_other_channels(
    client, tmp_path, place
):
    """A member's communication notes are handed to every channel that answers
    him, public ones included. A note kept in a private channel would carry
    what its members said there to people outside it, so a private channel
    keeps no new one; the notes he already has are still read there."""
    project = _project(client)
    remember(
        client,
        project,
        name="alice-talk",
        body="先给结论",
        owner="alice",
        type=MemoryType.communication,
    )
    turn = open_turn(client, tmp_path, _place(client, project, place), author="alice")
    try:
        written = turn.memory(
            **_talk(
                name="release-freeze",
                description="发版前冻结一天",
                body="和她商量好：发版前冻结一天",
            )
        )
        read = turn.memory(
            action="read", scope="private", owner="alice", name="alice-talk"
        )
    finally:
        turn.finish()

    assert written.status_code == 403, written.text
    assert "私密频道" in written.json()["message"]
    assert read.status_code == 200, read.text
    public = open_turn(
        client,
        tmp_path / "public",
        _channel(client, project, members_only=False),
        author="alice",
    )
    try:
        listed = public.memory(action="list", scope="private", owner="alice")
    finally:
        public.finish()
    assert listed.status_code == 200, listed.text
    assert [e["name"] for e in listed.json()["data"]["entries"]] == ["alice-talk"]
    assert "冻结" not in listed.text


def test_a_channel_made_private_during_a_turn_keeps_nothing_new_from_then_on(
    client, tmp_path
):
    """What is said after a channel turns private is said to its members only,
    even to a turn that began while it was public."""
    project = _project(client)
    room = _channel(client, project, members_only=False)
    turn = open_turn(client, tmp_path, room, author="alice")
    try:
        made = client.put(
            f"/topics/{room}/members-only",
            json={"members_only": True},
            headers=session_auth_headers("alice"),
        )
        assert made.status_code == 200, made.text
        team = _team_note(turn)
        talk = turn.memory(**_talk())
    finally:
        turn.finish()

    assert team.status_code == 403, team.text
    assert talk.status_code == 403, talk.text
    names = [e["name"] for e in _listed_team(client, tmp_path, project)]
    assert "deploy-on-friday" not in names


def test_a_shared_place_does_not_show_a_persons_other_kinds_of_private_memory(
    client, tmp_path
):
    project = _project(client)
    remember(
        client, project, name="alice-salary", body="她的薪资是保密的", owner="alice"
    )
    turn = open_turn(
        client, tmp_path, _channel(client, project, members_only=False), author="alice"
    )
    try:
        listed = turn.memory(action="list", scope="private", owner="alice")
        read = turn.memory(
            action="read", scope="private", owner="alice", name="alice-salary"
        )
    finally:
        turn.finish()

    assert listed.status_code == 200, listed.text
    assert listed.json()["data"]["entries"] == []
    assert read.status_code in (403, 404), read.text
    assert "薪资" not in read.text


# --- a harness that keeps no memory -----------------------------------------------


def test_a_harness_that_keeps_no_memory_has_no_memory_turn(client, tmp_path):
    """Only Claude Code's sessions keep the project's memory; a call naming a
    run of another harness, with this seat's own credential, is refused."""
    project = _project(client)
    turn = open_turn(
        client, tmp_path, _channel(client, project, members_only=False), author="alice"
    )
    try:
        refused = turn.memory(
            {**turn.headers(), RUN_HEADER: f"codex/{turn.epoch}/1"},
            action="read",
            scope="team",
            name="answer-first",
        )
    finally:
        turn.finish()

    assert refused.status_code == 403, refused.text
