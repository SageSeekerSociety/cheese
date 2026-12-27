"""A machine whose token stopped working loses its live link.

The connector route reads the token once, when the machine dials in, so
deleting the device it names does not reach a machine already connected: the
hub ends that link (``DeviceHub.disconnect_device``). It does so once the
deletion is committed — sooner, and a connector that dials straight back in
still finds its token in the database and is let in for good.

The hub is handed in rather than imported: it belongs to ``agent``, above this
domain, and each caller already holds the one it uses.
"""

from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import background
from app.core.db import after_own_commit


class Links(Protocol):
    async def disconnect_device(self, device_id: str) -> None: ...


def disconnect_once_committed(
    session: AsyncSession, hub: Links, device_id: str
) -> None:
    """Hang up on ``device_id`` once ``session`` commits; a rollback keeps it.

    In the background: on a deployment with a connection owner this is a call
    into another process, which waits out an owner being released, and the
    person removing the machine is not to wait with it."""

    def committed() -> None:
        background.spawn(
            hub.disconnect_device(device_id), name="disconnect a revoked machine"
        )

    after_own_commit(session, committed)
