"""The API description is for signed-in callers; the docs pages are gone.

A security scan reported ``/api/openapi.json`` as readable by anyone. Here an
anonymous caller and one with a credential that does not verify are refused,
FastAPI's ``/docs`` and ``/redoc`` pages answer 404, and the two callers that
read the document live — a person's sign-in (``cheese api``) and an AI
teammate's session credential (``platform_request`` with ``find``) — still get
it whole. The ``client`` fixture carries the global sandbox token by default,
so every request below either sets its own ``Authorization`` (which wins over
the default) or runs on ``bare``, which strips it.
"""

import pytest

from app.domain.agent.harness.channel import mint_session_token
from tests.integration.conftest import (
    _register,
    post_project,
    room_agent_seat,
    session_auth_headers,
)


@pytest.fixture
def bare(client):
    """``client`` with its default sandbox credential taken off."""
    kept = client.headers.pop("Authorization", None)
    try:
        yield client
    finally:
        if kept is not None:
            client.headers["Authorization"] = kept


def _is_the_document(response) -> bool:
    body = response.json()
    return response.status_code == 200 and "/topics" in body.get("paths", {})


def test_an_anonymous_caller_is_refused(bare):
    response = bare.get("/openapi.json")
    assert response.status_code == 401
    assert "paths" not in response.text


def test_a_credential_that_does_not_verify_is_refused(bare):
    response = bare.get(
        "/openapi.json", headers={"Authorization": "Bearer not-a-real-token"}
    )
    assert response.status_code == 401
    assert "paths" not in response.text


@pytest.mark.parametrize("page", ["/docs", "/redoc", "/docs/oauth2-redirect"])
def test_the_docs_pages_are_not_served(bare, page):
    response = bare.get(page)
    assert response.status_code == 404
    assert "swagger" not in response.text.lower()
    assert "redoc" not in response.text.lower()


def test_a_signed_in_person_reads_it(client):
    _register(client, "alice")
    response = client.get("/openapi.json", headers=session_auth_headers("alice"))
    assert _is_the_document(response)
    # Self-addressing survives the move: the first server is the gateway mount.
    assert response.json()["servers"][0]["url"] == "/api"


def test_an_agent_session_credential_reads_it(client):
    project = post_project(client, json={"name": "P"}, owner="alice").json()["data"][
        "id"
    ]
    topic = client.post(
        "/topics",
        json={"project_id": project, "title": "T"},
        headers=session_auth_headers("alice"),
    ).json()["data"]["id"]
    token = mint_session_token(project, topic, room_agent_seat(client, topic))
    response = client.get("/openapi.json", headers={"Authorization": f"Bearer {token}"})
    assert _is_the_document(response)


def test_the_document_does_not_list_itself(client):
    _register(client, "alice")
    paths = client.get("/openapi.json", headers=session_auth_headers("alice")).json()[
        "paths"
    ]
    assert "/openapi.json" not in paths
