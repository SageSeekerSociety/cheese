"""The gateway tells a proxy admin when each route row was created and changed,
and tells nobody else; no database row is read but a stand-in one."""

from datetime import datetime
from types import SimpleNamespace

from fastapi.testclient import TestClient
from litellm.proxy import proxy_server
from litellm.proxy._types import LitellmUserRoles, UserAPIKeyAuth
from litellm.proxy.auth.user_api_key_auth import user_api_key_auth

import cheese_route_rows


class _Table:
    async def find_many(self):
        return [
            SimpleNamespace(
                model_id="876eacb5-3c48-4b24-8704-dc5e3f2a44ba",
                model_name="kimi-k3.1-pro",
                created_at=datetime(2026, 11, 16, 19, 6, 39, 557000),
                updated_at=datetime(2026, 11, 17, 9, 15, 42, 944000),
                litellm_params={"api_key": "os.environ/MOONSHOT_API_KEY"},
            )
        ]


def main() -> None:
    cheese_route_rows.install()
    cheese_route_rows.install()  # a second worker start adds nothing
    paths = [getattr(r, "path", None) for r in proxy_server.app.router.routes]
    assert paths.count(cheese_route_rows.PATH) == 1, paths.count(cheese_route_rows.PATH)

    proxy_server.prisma_client = SimpleNamespace(
        db=SimpleNamespace(litellm_proxymodeltable=_Table())
    )
    client = TestClient(proxy_server.app)
    role = {"value": LitellmUserRoles.PROXY_ADMIN}
    proxy_server.app.dependency_overrides[user_api_key_auth] = lambda: UserAPIKeyAuth(
        user_role=role["value"]
    )

    response = client.get(cheese_route_rows.PATH)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "data": [
            {
                "model_id": "876eacb5-3c48-4b24-8704-dc5e3f2a44ba",
                "model_name": "kimi-k3.1-pro",
                "created_at": "2026-11-16T19:06:39.557000+00:00",
                "updated_at": "2026-11-17T09:15:42.944000+00:00",
            }
        ]
    }, response.text
    assert "MOONSHOT" not in response.text

    role["value"] = LitellmUserRoles.INTERNAL_USER
    assert client.get(cheese_route_rows.PATH).status_code == 403

    proxy_server.app.dependency_overrides.clear()
    proxy_server.prisma_client = None
    print("Route rows: times for a proxy admin, refused to others", flush=True)


main()
