"""记忆的两个作用域各守各的门，写入带版本号。

team 是项目里所有人共看的一份；private 是「这个人 × 这个项目」——只有本人看得见、
改得动，项目管理员也不例外；别人问起答 403 而不是 404（private 的存在本身不是秘密，
里面的内容才是）。写入对号入座
的那个版本号对不上就是 409 并把当前那一版还回去：冲突是拒绝，不是把两段散文悄悄合
在一起。
"""

from app.domain.memory.files import BODY_MAX, NAME_MAX
from app.domain.memory.files_store import MemoryFileStore
from tests.integration.conftest import (
    _register,
    join_project_team,
    post_project,
    session_auth_headers,
)

_TEAM_NOTE = {
    "type": "feedback",
    "description": "回答先给结论",
    "body": "有结论就先说结论，理由跟在后面。",
}

_PRIVATE_NOTE = {
    "type": "user",
    "description": "用 tab 缩进",
    "body": "她习惯 tab。",
}


def _project(client) -> str:
    alice = session_auth_headers("alice")
    project = post_project(client, json={"name": "记忆"}, headers=alice, owner="alice")
    assert project.status_code == 200, project.text
    project_id = project.json()["data"]["id"]
    join_project_team(client, project_id, "bob")
    return project_id


def _put(
    client,
    project_id: str,
    handle: str,
    *,
    scope: str = "team",
    owner: str | None = None,
    name: str,
    note: dict,
    version: int | None = None,
):
    body: dict = {
        "project_id": project_id,
        "scope": scope,
        "name": name,
        **note,
    }
    if owner is not None:
        body["owner_handle"] = owner
    if version is not None:
        body["version"] = version
    return client.put("/memory/files", json=body, headers=session_auth_headers(handle))


def _delete(
    client,
    project_id: str,
    handle: str,
    *,
    scope: str = "team",
    owner: str | None = None,
    name: str,
    version: int | None = None,
):
    body: dict = {"project_id": project_id, "scope": scope, "name": name}
    if owner is not None:
        body["owner_handle"] = owner
    if version is not None:
        body["version"] = version
    return client.post(
        "/memory/files/delete", json=body, headers=session_auth_headers(handle)
    )


def _get(client, project_id: str, handle: str, *, scope: str = "team", owner=None):
    query = f"/memory/files?project_id={project_id}&scope={scope}"
    if owner is not None:
        query += f"&owner_handle={owner}"
    return client.get(query, headers=session_auth_headers(handle))


def test_a_team_memory_is_written_by_one_member_and_read_by_another(client):
    """team 是共看共写的一份：谁写的都一样读得到，版本号跟着写入往前走。"""
    project_id = _project(client)

    written = _put(
        client,
        project_id,
        "alice",
        name="answer-first",
        note=_TEAM_NOTE,
    )
    assert written.status_code == 200, written.text
    assert written.json()["data"]["file"]["version"] == 1

    seen = _get(client, project_id, "bob")
    assert seen.status_code == 200, seen.text
    files = {row["name"]: row for row in seen.json()["data"]["data"]}
    assert files["answer-first"]["body"] == _TEAM_NOTE["body"]

    again = _put(
        client,
        project_id,
        "bob",
        name="answer-first",
        note={**_TEAM_NOTE, "body": "改了主意：理由先说。"},
        version=1,
    )
    assert again.status_code == 200, again.text
    assert again.json()["data"]["file"]["version"] == 2


def test_a_members_private_memory_is_not_everyones(client):
    """私聊里学到的偏好不该出现在队友眼前，也不该说「这里没有」。"""
    project_id = _project(client)
    mine = _put(
        client,
        project_id,
        "alice",
        scope="private",
        owner="alice",
        name="prefers-tabs",
        note=_PRIVATE_NOTE,
    )
    assert mine.status_code == 200, mine.text

    own = _get(client, project_id, "alice", scope="private", owner="alice")
    assert own.status_code == 200, own.text
    denied = _get(client, project_id, "bob", scope="private", owner="alice")
    assert denied.status_code == 403, denied.text
    # 写别人的也是同一道门。
    assert (
        _put(
            client,
            project_id,
            "bob",
            scope="private",
            owner="alice",
            name="prefers-tabs",
            note={**_PRIVATE_NOTE, "body": "不是他写的"},
        ).status_code
        == 403
    )
    # 删别人的也是同一道门。
    assert (
        _delete(
            client,
            project_id,
            "bob",
            scope="private",
            owner="alice",
            name="prefers-tabs",
        ).status_code
        == 403
    )
    # 而 team 那一份里没有它。
    listed = _get(client, project_id, "bob")
    assert [row["name"] for row in listed.json()["data"]["data"]] == []


def test_a_project_admin_may_not_read_a_members_private_memory(client):
    """private 多半是芝士从这个人的私聊里记下的；私聊管理员进不去，它也不能是后门。"""
    project_id = _project(client)
    _put(
        client,
        project_id,
        "alice",
        scope="private",
        owner="alice",
        name="prefers-tabs",
        note=_PRIVATE_NOTE,
    )
    join_project_team(client, project_id, "carol", admin=True)

    assert (
        _get(client, project_id, "carol", scope="private", owner="alice").status_code
        == 403
    )


def test_a_project_admin_may_not_write_a_members_private_memory(client):
    """给他一支笔，这一条记忆就同时有了两个主人，而「这是谁的判断」正是 private
    这一层唯一要保住的东西。"""
    project_id = _project(client)
    _put(
        client,
        project_id,
        "alice",
        scope="private",
        owner="alice",
        name="prefers-tabs",
        note=_PRIVATE_NOTE,
    )
    join_project_team(client, project_id, "carol", admin=True)

    # 覆盖：版本号读对了也不行。
    overwrite = _put(
        client,
        project_id,
        "carol",
        scope="private",
        owner="alice",
        name="prefers-tabs",
        note=_PRIVATE_NOTE,
        version=1,
    )
    assert overwrite.status_code == 403, overwrite.text
    # 新建一条挂在她名下：同一个道理，那不是他的判断。
    added = _put(
        client,
        project_id,
        "carol",
        scope="private",
        owner="alice",
        name="answered-late",
        note=_PRIVATE_NOTE,
    )
    assert added.status_code == 403, added.text
    deleted = _delete(
        client,
        project_id,
        "carol",
        scope="private",
        owner="alice",
        name="prefers-tabs",
        version=1,
    )
    assert deleted.status_code == 403, deleted.text

    # 被拒的那三次一个字都没落下来：本人读到的还是原来那一版。
    theirs = _get(client, project_id, "alice", scope="private", owner="alice")
    rows = {row["name"]: row for row in theirs.json()["data"]["data"]}
    assert set(rows) == {"prefers-tabs"}
    assert rows["prefers-tabs"]["version"] == 1
    assert rows["prefers-tabs"]["body"] == _PRIVATE_NOTE["body"]


def test_a_name_longer_than_allowed_is_a_422_not_a_500(client):
    """`memory_files.name` 是 ``String(200)``，新建的名字上限更短（`NAME_MAX`）。

    比它长的一句在数据库那一侧是「服务器内部错误」，而写它的 agent 要的是「哪一条
    不对、怎么改」——照着拒绝它改得动，照着 500 它改不动。
    """
    project_id = _project(client)
    at_the_limit = "a" * NAME_MAX

    written = _put(client, project_id, "alice", name=at_the_limit, note=_TEAM_NOTE)
    assert written.status_code == 200, written.text

    over = _put(client, project_id, "alice", name="a" * (NAME_MAX + 1), note=_TEAM_NOTE)
    assert over.status_code == 422, over.text
    assert str(NAME_MAX) in over.json()["error"]["message"]

    wider_than_the_column = _put(
        client, project_id, "alice", name="a" * 201, note=_TEAM_NOTE
    )
    assert wider_than_the_column.status_code == 422, wider_than_the_column.text


def test_two_writers_of_the_same_new_name_end_in_a_409_not_a_500(client, monkeypatch):
    """「先查重，再新建」之间有一道缝：两个写入方同时起手，后到的那一个会在 flush
    的时候撞上唯一约束。

    那不是故障，是这条规矩本身的结果——接住它，把当前那一版还回去，让写的人重读一
    次。这里让下一个写入方那一次「查」看不到刚写下的那一行，就是那道缝。
    """
    project_id = _project(client)
    first = _put(client, project_id, "alice", name="answer-first", note=_TEAM_NOTE)
    assert first.status_code == 200, first.text

    real_get = MemoryFileStore.get
    looked: list[str] = []

    async def blind_once(*args, **kwargs):
        if not looked:
            looked.append("第一次查没看到那一条")
            return None
        return await real_get(*args, **kwargs)

    monkeypatch.setattr(MemoryFileStore, "get", blind_once)

    raced = _put(client, project_id, "alice", name="answer-first", note=_TEAM_NOTE)
    assert raced.status_code == 409, raced.text
    data = raced.json()["error"]["data"]
    assert (data["name"], data["expected"], data["current"]) == (
        "answer-first",
        None,
        1,
    )


def test_a_stale_version_is_refused_with_the_current_one(client):
    project_id = _project(client)
    _put(client, project_id, "alice", name="answer-first", note=_TEAM_NOTE)

    stale = _put(
        client,
        project_id,
        "alice",
        name="answer-first",
        note={**_TEAM_NOTE, "body": "半路改的。"},
        version=7,
    )
    assert stale.status_code == 409, stale.text
    # 带着两个版本号回来：重读这件事要动手，动手的人得知道自己在重读第几版。
    data = stale.json()["error"]["data"]
    assert (data["name"], data["expected"], data["current"]) == (
        "answer-first",
        7,
        1,
    )


def test_a_new_memory_under_an_existing_name_is_a_conflict(client):
    """「先查重，再新建」是写记忆的规矩，而一个重名的空文件正是它最容易被绕过的地方。"""
    project_id = _project(client)
    _put(client, project_id, "alice", name="answer-first", note=_TEAM_NOTE)

    assert (
        _put(
            client, project_id, "alice", name="answer-first", note=_TEAM_NOTE
        ).status_code
        == 409
    )


def test_a_name_that_is_not_a_slug_is_refused(client):
    """名字是一条记忆在索引里、在 agent 嘴里的那个称呼，只收 kebab-case：
    一个带路径的名字不成形。

    422 是这个仓库里「你写的东西不成形」的那个码（`ValidationError`），别的写
    接口也一样；要紧的是它不能读成服务器内部错误。
    """
    project_id = _project(client)

    walked = _put(
        client,
        project_id,
        "alice",
        name="../../etc/passwd",
        note=_TEAM_NOTE,
    )
    assert walked.status_code == 422, walked.text


def test_a_bad_scope_is_a_422_not_a_500(client):
    project_id = _project(client)
    bad = _put(
        client,
        project_id,
        "alice",
        scope="team; private",
        name="a",
        note=_TEAM_NOTE,
    )
    assert bad.status_code == 422, bad.text


def _long_note() -> dict:
    return {**_TEAM_NOTE, "body": "字" * (BODY_MAX + 1)}


def test_a_memory_over_the_length_limit_is_refused_and_nothing_is_written(client):
    """超了单条上限就一个字都不写：新建的不存在，改写的还是原来那一版。"""
    project_id = _project(client)

    created = _put(client, project_id, "alice", name="too-long", note=_long_note())
    assert created.status_code == 422, created.text

    kept = _put(client, project_id, "alice", name="answer-first", note=_TEAM_NOTE)
    assert kept.status_code == 200, kept.text
    longer = _put(
        client,
        project_id,
        "alice",
        name="answer-first",
        note=_long_note(),
        version=1,
    )
    assert longer.status_code == 422, longer.text

    files = {
        row["name"]: row
        for row in _get(client, project_id, "alice").json()["data"]["data"]
    }
    assert "too-long" not in files
    assert files["answer-first"]["body"] == _TEAM_NOTE["body"]
    assert files["answer-first"]["version"] == 1


def test_a_mentor_reads_the_shared_memory_but_does_not_change_it(client):
    """Everyone in the project reads what its AI teammates remember; changing
    it is configuring them, which a mentor does not do (#3830)."""
    project_id = _project(client)
    assert (
        _put(client, project_id, "alice", name="answer-first", note=_TEAM_NOTE)
    ).status_code == 200
    _register(client, "teacher")
    invited = client.post(
        f"/projects/{project_id}/invitations",
        json={"user_handle": "teacher", "role": "mentor"},
        headers=session_auth_headers("alice"),
    )
    assert invited.status_code == 200, invited.text
    accepted = client.post(
        f"/invitations/{invited.json()['data']['id']}/respond",
        json={"accept": True},
        headers=session_auth_headers("teacher"),
    )
    assert accepted.status_code == 200, accepted.text

    seen = _get(client, project_id, "teacher")
    assert seen.status_code == 200, seen.text
    assert "answer-first" in {row["name"] for row in seen.json()["data"]["data"]}
    refused = _put(client, project_id, "teacher", name="mentor", note=_TEAM_NOTE)
    assert refused.status_code == 403, refused.text
