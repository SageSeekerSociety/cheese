"""`GET /cheese/route-rows`: when each database route row was created and last changed.

Routes change only through the admin models page, which records every write in
the backend's `gateway_admin_audit`. The backend checks that promise from the
other side: it reads these times and names, on the alert channel, any row
created or changed with no audit entry beside it
(`backend/app/domain/agent/gateway_route_audit.py`). The pinned LiteLLM puts the
times on `/model/info` only for an enterprise licence
(`ProxyConfig.get_model_info_with_id`), and the backend has no way into the
gateway database, so the gateway reads them for it.

Times and names only: a row's parameters hold its credential reference and
stay where they are. Proxy admins only, which is the master key the backend
holds.
"""

from datetime import UTC, datetime

PATH = "/cheese/route-rows"


def _iso(value: object) -> str | None:
    if not isinstance(value, datetime):
        return None
    # The table's columns carry no zone; LiteLLM writes them in UTC.
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def install() -> None:
    from fastapi import Depends, HTTPException
    from litellm.proxy import proxy_server
    from litellm.proxy._types import LitellmUserRoles, UserAPIKeyAuth
    from litellm.proxy.auth.user_api_key_auth import user_api_key_auth

    app = proxy_server.app
    if any(getattr(route, "path", None) == PATH for route in app.router.routes):
        return

    async def route_rows(
        auth: UserAPIKeyAuth = Depends(user_api_key_auth),
    ) -> dict:
        if auth.user_role != LitellmUserRoles.PROXY_ADMIN:
            raise HTTPException(status_code=403, detail="proxy admins only")
        prisma = proxy_server.prisma_client
        if prisma is None:
            raise HTTPException(status_code=503, detail="no gateway database")
        rows = await prisma.db.litellm_proxymodeltable.find_many()
        return {
            "data": [
                {
                    "model_id": row.model_id,
                    "model_name": row.model_name,
                    "created_at": _iso(row.created_at),
                    "updated_at": _iso(row.updated_at),
                }
                for row in rows
            ]
        }

    app.add_api_route(PATH, route_rows, methods=["GET"], include_in_schema=False)
