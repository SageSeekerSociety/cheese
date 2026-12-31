"""The new-user starters: finishing the guide makes the person a member of the
「新手题」 board, they take a starter there like any 题目, the project's tasks
run on the starter model, it opens with its first request, and the platform's
credits go out once per account."""

import uuid

from app.domain.onboarding.starters import (
    FIRST_REQUEST,
    STARTER_CREDITS,
    STARTER_MODEL,
    STARTERS,
)

_NAMES = {spec.key: spec.name for spec in STARTERS}


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _token(api_client, person) -> str:
    resp = api_client.post(
        "/users/auth/login",
        json={"username": person.username, "password": person.password},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["accessToken"]


def _to_starters(api_client, token, role: str = "student") -> dict:
    """Finish the guide the way its 「去新手题空间」 button does."""
    resp = api_client.post(
        "/users/me/onboarding",
        json={"work_role": role, "to_starters": True},
        headers=_headers(token),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _board_tasks(api_client, token, space_id: int) -> dict[str, int]:
    resp = api_client.get(
        f"/tasks?space={space_id}&pageSize=50", headers=_headers(token)
    )
    assert resp.status_code == 200, resp.text
    return {t["name"]: t["id"] for t in resp.json()["data"]["tasks"]}


def _take(api_client, token, starter: str, role: str = "student") -> dict:
    """Go to the board from the guide and take this starter on its page."""
    space_id = _to_starters(api_client, token, role)["space_id"]
    task_id = _board_tasks(api_client, token, space_id)[_NAMES[starter]]
    resp = api_client.post(
        f"/tasks/{task_id}/participations/user", json={}, headers=_headers(token)
    )
    assert resp.status_code == 200, resp.text
    project = resp.json()["data"]["project"]
    return {
        "project_id": project["id"],
        "root_topic_id": project["root_topic_id"],
        "first_request": project["first_request"],
        "space_id": space_id,
    }


def _grants(api_client, token, project_id: str) -> list[tuple[int, float]]:
    resp = api_client.get(f"/projects/{project_id}/credits", headers=_headers(token))
    assert resp.status_code == 200, resp.text
    return [
        (g["source_task_id"], g["credits_total"]) for g in resp.json()["data"]["grants"]
    ]


def _teammate(api_client, token, project_id: str) -> dict:
    """The project's default teammate, as its settings list it."""
    resp = api_client.get(f"/projects/{project_id}/agents", headers=_headers(token))
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["data"][0]


def _project(api_client, token, project_id: str) -> dict:
    resp = api_client.get(f"/projects/{project_id}", headers=_headers(token))
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_taking_a_starter_runs_its_tasks_on_the_starter_model(api_client, user_client):
    person = user_client.create_user()
    token = _token(api_client, person)
    done = _take(api_client, token, "web")

    assert done["root_topic_id"]
    # The 综合 opens with the first request, written to whoever the project's
    # default teammate is.
    assert done["first_request"] == {"teammate": "芝士", "text": FIRST_REQUEST}
    project = _project(api_client, token, done["project_id"])
    assert project["external_task_id"]
    # The pack's model is what its credits do the work on: the teammate's
    # model in tasks. The project main model stays unset (「自动」), so
    # conversation runs on the platform's pick.
    model = api_client.get(
        f"/projects/{done['project_id']}/default-model", headers=_headers(token)
    ).json()["data"]
    assert model["model"] is None
    configuration = _teammate(api_client, token, done["project_id"])["configuration"]
    assert configuration["task_model"] == STARTER_MODEL
    assert configuration["model"] is None
    assert _grants(api_client, token, done["project_id"]) == [
        (project["external_task_id"], float(STARTER_CREDITS))
    ]
    me = api_client.get("/users/me", headers=_headers(token)).json()["data"]["user"]
    assert me["onboarded_at"] and me["work_role"] == "student"


def test_taking_the_same_starter_again_opens_the_same_project(api_client, user_client):
    person = user_client.create_user()
    token = _token(api_client, person)
    first = _take(api_client, token, "slides")
    again = _take(api_client, token, "slides")
    assert again["project_id"] == first["project_id"]


def test_a_second_starter_gets_a_project_but_no_more_credits(api_client, user_client):
    person = user_client.create_user()
    token = _token(api_client, person)
    first = _take(api_client, token, "web")
    second = _take(api_client, token, "lesson")

    assert second["project_id"] != first["project_id"]
    assert len(_grants(api_client, token, first["project_id"])) == 1
    assert _grants(api_client, token, second["project_id"]) == []


def test_every_account_gets_its_own_starter_credits(api_client, user_client):
    one = user_client.create_user()
    two = user_client.create_user()
    token_one, token_two = _token(api_client, one), _token(api_client, two)
    a = _take(api_client, token_one, "web")
    b = _take(api_client, token_two, "web")

    assert a["project_id"] != b["project_id"]
    # Both on the same 题目 of the one board the first taker made.
    task_a = _project(api_client, token_one, a["project_id"])["external_task_id"]
    task_b = _project(api_client, token_two, b["project_id"])["external_task_id"]
    assert task_a == task_b
    assert len(_grants(api_client, token_two, b["project_id"])) == 1


def test_finishing_the_guide_puts_the_board_in_the_sidebar_with_four_starters(
    api_client, user_client
):
    person = user_client.create_user()
    token = _token(api_client, person)
    done = _to_starters(api_client, token)

    # No project is made: the person picks one on the board.
    assert done["project_id"] is None and done["teammate"] is None
    projects = api_client.get("/projects", headers=_headers(token)).json()["data"]
    assert projects["data"] == []
    on_board = _board_tasks(api_client, token, done["space_id"])
    assert set(on_board) == set(_NAMES.values())
    # Each starter the page draws leads to its own 题目 on the board.
    assert done["starters"] == {key: on_board[name] for key, name in _NAMES.items()}
    me = api_client.get("/users/me", headers=_headers(token)).json()["data"]["user"]
    assert me["onboarded_at"]


def test_writing_your_own_first_task_is_the_fourth_starter(api_client, user_client):
    person = user_client.create_user()
    token = _token(api_client, person)
    done = _take(api_client, token, "own")
    assert done["first_request"] == {"teammate": "芝士", "text": "我想先做成这件事："}
    project = _project(api_client, token, done["project_id"])
    assert _grants(api_client, token, done["project_id"]) == [
        (project["external_task_id"], float(STARTER_CREDITS))
    ]


def test_a_task_off_the_board_opens_with_no_first_request(
    api_client, user_client, db_session, _portal
):
    from app.domain.onboarding.starters import first_request

    assert _portal.call(first_request, db_session, 999_999_999) is None


def test_making_a_project_from_the_guide_still_joins_the_board(api_client, user_client):
    person = user_client.create_user()
    token = _token(api_client, person)
    resp = api_client.post(
        "/users/me/onboarding",
        json={
            "project_id": str(uuid.uuid4()),
            "project_name": "林小满的项目",
            "intent": "",
        },
        headers=_headers(token),
    )
    assert resp.status_code == 200, resp.text
    done = resp.json()["data"]
    assert done["project_id"] and done["teammate"] == "芝士"
    assert _board_tasks(api_client, token, done["space_id"])


def test_a_high_school_student_takes_the_lesson_starter(api_client, user_client):
    person = user_client.create_user()
    token = _token(api_client, person)
    _take(api_client, token, "lesson", role="highschool")
    me = api_client.get("/users/me", headers=_headers(token)).json()["data"]["user"]
    assert me["work_role"] == "highschool"


def _space_of(api_client, token, project_id: str, db_session, _portal):
    from app.domain.space.models import Space
    from app.domain.task.models import Task

    task_id = _project(api_client, token, project_id)["external_task_id"]

    async def read():
        task = await db_session.get(Task, task_id)
        return await db_session.get(Space, task.space_id)

    return _portal.call(read)


def test_the_starters_board_is_owned_by_the_platform_agent(
    api_client, user_client, db_session, _portal
):
    from sqlalchemy import select

    from app.domain.space.models import SpaceAdminRelation

    person = user_client.create_user()
    token = _token(api_client, person)
    space = _space_of(
        api_client,
        token,
        _take(api_client, token, "web")["project_id"],
        db_session,
        _portal,
    )

    async def admins():
        return list(
            await db_session.scalars(
                select(SpaceAdminRelation.user_id).where(
                    SpaceAdminRelation.space_id == space.id
                )
            )
        )

    assert len(_portal.call(admins)) == 1


def test_a_starter_on_a_deleted_board_is_made_again_on_a_new_one(
    api_client, user_client, db_session, _portal
):
    from datetime import UTC, datetime

    one, two = user_client.create_user(), user_client.create_user()
    token_one, token_two = _token(api_client, one), _token(api_client, two)
    old = _space_of(
        api_client,
        token_one,
        _take(api_client, token_one, "web")["project_id"],
        db_session,
        _portal,
    )

    async def delete():
        old.deleted_at = datetime.now(UTC)
        await db_session.flush()

    _portal.call(delete)
    new = _space_of(
        api_client,
        token_two,
        _take(api_client, token_two, "web")["project_id"],
        db_session,
        _portal,
    )
    assert new.id != old.id and new.deleted_at is None


def test_a_teammate_that_chose_its_task_model_keeps_it(api_client, user_client):
    person = user_client.create_user()
    token = _token(api_client, person)
    done = _take(api_client, token, "web")
    pid = done["project_id"]
    state = api_client.get(
        f"/projects/{pid}/default-model", headers=_headers(token)
    ).json()["data"]
    other = next(
        c["id"]
        for c in state["choices"]
        if c["id"] != STARTER_MODEL and c.get("allowed", True)
    )
    teammate = _teammate(api_client, token, pid)
    resp = api_client.put(
        f"/projects/{pid}/agents/{teammate['id']}",
        json={"configuration": {**teammate["configuration"], "task_model": other}},
        headers=_headers(token),
    )
    assert resp.status_code == 200, resp.text
    # Taking the same starter again goes through the pack once more.
    _take(api_client, token, "web")
    configuration = _teammate(api_client, token, pid)["configuration"]
    assert configuration["task_model"] == other


def test_after_the_board_is_deleted_every_starter_is_remade_on_one_new_board(
    api_client, user_client, db_session, _portal
):
    from datetime import UTC, datetime

    first, second, third = (user_client.create_user() for _ in range(3))
    t1, t2, t3 = (_token(api_client, p) for p in (first, second, third))
    old = _space_of(
        api_client, t1, _take(api_client, t1, "web")["project_id"], db_session, _portal
    )
    _take(api_client, t1, "slides")

    async def delete():
        old.deleted_at = datetime.now(UTC)
        await db_session.flush()

    _portal.call(delete)
    # The starter made first is remade first: its row is not the newest one.
    a = _space_of(
        api_client,
        t2,
        _take(api_client, t2, "web")["project_id"],
        db_session,
        _portal,
    )
    b = _space_of(
        api_client,
        t3,
        _take(api_client, t3, "slides")["project_id"],
        db_session,
        _portal,
    )
    assert a.id == b.id != old.id
