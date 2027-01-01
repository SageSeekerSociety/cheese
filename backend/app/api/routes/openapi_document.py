"""``GET /openapi.json`` — the API description, for signed-in callers only.

FastAPI serves ``/openapi.json``, ``/docs`` (Swagger UI) and ``/redoc`` to
anyone unless told otherwise. A security scan reported the open
``/api/openapi.json`` as an unauthorised disclosure of the interface, so
``app/main.py`` turns all three off and this route serves the document again
behind a credential.

Who reads it decides who may: the platform tool that lets an AI teammate look
up an endpoint (``platform_request`` with ``find``, ``backend/sandbox/cheese``)
and ``cheese api`` (``cli/internal/apicli``) both fetch it live with the
session's credential. So any verified caller — a person's sign-in or an
agent's credential — reads it; restricting it to platform admins would take
endpoint discovery away from every teammate. The global sandbox token (the
dev / single-host override) opens it as it opens other gated surfaces.

No credential is a 401; a credential that does not verify is a 401 telling the
caller to sign in again. The two HTML pages stay off: nothing reads them, and
behind the gateway Swagger UI would fetch ``/openapi.json`` without the
``/api`` mount anyway.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.api.auth import ActorResolverDep
from app.core import credentials
from app.core.errors import AuthenticationRequiredError
from app.core.sandbox_auth import is_global_sandbox_token
from app.core.sentences import say

router = APIRouter(tags=["meta"])


@router.get("/openapi.json", include_in_schema=False)
async def openapi_document(
    request: Request, resolver: ActorResolverDep
) -> JSONResponse:
    # An agent's session credential is scoped to the room (or task) and project
    # it was minted in and is refused on a route that names neither; the
    # document belongs to no room, so it is judged where the credential lives.
    actor = await resolver.resolve(
        topic_id=resolver.credential_conversation(),
        project_id=resolver.credential_project(),
        read_only=True,
    )
    if not actor.authenticated:
        resolver.reject_failed_credential(actor)
        if not is_global_sandbox_token(credentials.presented(request.headers)):
            raise AuthenticationRequiredError(say("signInRequired"))
    return JSONResponse(request.app.openapi())
