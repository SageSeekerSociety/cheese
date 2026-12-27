"""The red 「已停止」 rows at the top of a channel that a person closed.

The page draws a red row for each teammate stopped on a failure it has not
spoken since; the × on a row hides that one failure for whoever clicked it, on
every device (`block.failure_dismissals`). The same teammate failing again is a
new failure and shows as usual.

The module mounts itself: `app.main._discover_routers` includes every
module-level `APIRouter` under `app.api.routes`.
"""

import uuid

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.auth import ActorResolverDep
from app.api.request_deps import DbSession
from app.api.response import ok, typed_response
from app.api.write_access import AS_ONESELF
from app.core.errors import AuthenticationRequiredError, NotFoundError
from app.core.sentences import say
from app.domain.block import failure_dismissals
from app.domain.room_task.place import place_or_404

router = APIRouter(prefix="/topics", tags=["topics"])


class DismissIn(BaseModel):
    #: The failure record's block id (the row's ``id``).
    block_id: uuid.UUID


class DismissedOut(BaseModel):
    #: The failure blocks the caller closed in this conversation, newest first.
    block_ids: list[uuid.UUID]


@router.post(
    "/{topic_id}/failure-dismissals",
    dependencies=[AS_ONESELF],
    **typed_response(DismissedOut),
)
async def dismiss_failure(
    topic_id: uuid.UUID, body: DismissIn, db: DbSession, resolver: ActorResolverDep
) -> dict:
    """The signed-in person closed this failure's red row in a conversation (a
    room's main line, a task's, a 支线's). It stays closed for them on every
    device; nobody else's view changes. Closing it again changes nothing.

    Only a person closes for themselves, with their own sign-in. A block that
    is not a failure row of this conversation is a 404."""
    place = await place_or_404(db, topic_id, member=resolver.signed_in_handle())
    actor = await resolver.resolve(
        topic_id=place.conversation_id, project_id=place.project_id
    )
    if actor.via != "token":
        raise AuthenticationRequiredError(say("signInForRoom"))
    await resolver.authorize_topic(
        actor, project_id=place.project_id, room=place.room, enforce=True
    )
    if (
        await failure_dismissals.failure_block(db, place.conversation_id, body.block_id)
        is None
    ):
        raise NotFoundError()
    await failure_dismissals.dismiss(
        db, place.conversation_id, actor.handle, body.block_id
    )
    await db.commit()
    ids = await failure_dismissals.dismissed(db, place.conversation_id, actor.handle)
    return ok({"block_ids": ids})


@router.get("/{topic_id}/failure-dismissals", **typed_response(DismissedOut))
async def list_failure_dismissals(
    topic_id: uuid.UUID, db: DbSession, resolver: ActorResolverDep
) -> dict:
    """The failure rows the caller closed in this conversation, newest first.
    Anyone who can read the conversation may ask about their own; nobody learns
    what another person closed."""
    place = await place_or_404(db, topic_id, member=resolver.signed_in_handle())
    actor = await resolver.resolve(
        topic_id=place.conversation_id, project_id=place.project_id
    )
    await resolver.authorize_topic(
        actor, project_id=place.project_id, room=place.room, enforce=True
    )
    ids = await failure_dismissals.dismissed(db, place.conversation_id, actor.handle)
    return ok({"block_ids": ids})
