"""A gateway route created or changed without the admin page's record is named
on the alert channel; one the page wrote is not.

The gateway is a stub answering `/cheese/route-rows` with each row's times, the
audit rows are real rows in the test database, Redis is a dict and the alert
channel is a list.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.domain.agent import gateway_route_audit
from app.domain.agent.gateway_admin import GatewayAdmin
from app.domain.agent.models import GatewayAdminAudit

NOW = datetime(2026, 11, 16, 20, 0, tzinfo=UTC)
# The three rows created on dev on 2026-11-16 with no record anywhere.
KIMI = "kimi-k3.1-pro"


class _Gateway:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.status = 200

    def add(self, model_id: str, name: str, created: datetime, updated=None) -> None:
        self.rows.append(
            {
                "model_id": model_id,
                "model_name": name,
                "created_at": created.isoformat(),
                "updated_at": (updated or created).isoformat(),
            }
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cheese/route-rows" and self.status == 200:
            return httpx.Response(200, json={"data": self.rows})
        return httpx.Response(self.status if self.status != 200 else 404)

    def admin(self) -> GatewayAdmin:
        return GatewayAdmin(
            "http://gw", "mk", transport=httpx.MockTransport(self._handle)
        )


class _Redis:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    async def get(self, key: str) -> bytes | None:
        return self.data.get(key)

    async def set(self, key: str, value: str) -> None:
        self.data[key] = value.encode()


@pytest.fixture
def sent(monkeypatch) -> list[tuple[str, list[str]]]:
    out: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(
        gateway_route_audit.alerting,
        "send",
        lambda title, lines, **_: out.append((title, lines)),
    )
    return out


def _audit(client, at: datetime, action: str, target: str, after=None) -> None:
    async def _go():
        async with client.test_factory() as session:
            row = GatewayAdminAudit(
                actor_handle="andylizf",
                action=action,
                target=target,
                result="ok",
                after=after,
            )
            row.created_at = at
            session.add(row)
            await session.commit()

    asyncio.run(_go())


def _tick(client, gw: _Gateway, redis: _Redis, now: datetime = NOW):
    return asyncio.run(
        gateway_route_audit.check(gw.admin(), client.test_factory, redis, now=now)
    )


def _named(found) -> set[tuple[str, str]]:
    return {(u.model_id, u.kind) for u in found}


def test_rows_written_past_the_page_are_named_and_the_pages_own_are_not(client, sent):
    gw, redis = _Gateway(), _Redis()
    at = NOW - timedelta(minutes=54)
    gw.add("876eacb5", KIMI, at)
    gw.add("acca06f2", KIMI, at + timedelta(milliseconds=130))
    # Added on the admin page a minute earlier: its record sits a second after.
    page = NOW - timedelta(minutes=55)
    gw.add("00ab4905", "gpt-6.2-sol", page)
    _audit(client, page + timedelta(seconds=1), "model.add", "gpt-6.2-sol")

    found = _tick(client, gw, redis)

    assert _named(found) == {("876eacb5", "created"), ("acca06f2", "created")}
    assert len(sent) == 1
    assert any("876eacb5" in line and KIMI in line for line in sent[0][1])
    assert not any("00ab4905" in line for line in sent[0][1])


def test_a_row_changed_past_the_page_is_named_though_the_page_created_it(client, sent):
    gw, redis = _Gateway(), _Redis()
    created = NOW - timedelta(hours=3)
    _audit(client, created + timedelta(seconds=1), "source.add", "deepseek-flash")
    gw.add("96945284", "deepseek-flash", created, NOW - timedelta(minutes=30))

    assert _named(_tick(client, gw, redis)) == {("96945284", "changed")}


def test_rows_a_page_write_reached_under_other_names_are_its_own(client, sent):
    """A spend cap edit writes every row on that upstream and names them."""
    gw, redis = _Gateway(), _Redis()
    old = NOW - timedelta(days=30)
    at = NOW - timedelta(minutes=20)
    gw.add("5a652001", "gpt-6.2-sol", old, at)
    gw.add("bbc9a359", "gpt-6-sol", old, at + timedelta(seconds=1))
    _audit(
        client,
        at + timedelta(seconds=2),
        "source.update",
        "gpt-6.2-sol/5a652001",
        after={"spend_cap_usd": 300, "spend_cap_also_on": ["bbc9a359"]},
    )

    assert _tick(client, gw, redis) == []
    assert sent == []


def test_a_change_is_named_once_and_only_after_its_record_had_time_to_land(
    client, sent
):
    gw, redis = _Gateway(), _Redis()
    young = NOW - timedelta(minutes=1)
    gw.add("ccbfc762", KIMI, young)

    assert _tick(client, gw, redis) == []
    later = NOW + timedelta(minutes=10)
    assert _named(_tick(client, gw, redis, later)) == {("ccbfc762", "created")}
    assert _tick(client, gw, redis, later + timedelta(minutes=5)) == []
    assert len(sent) == 1


def test_a_gateway_that_does_not_answer_leaves_the_changes_for_the_next_tick(
    client, sent
):
    gw, redis = _Gateway(), _Redis()
    gw.add("876eacb5", KIMI, NOW - timedelta(minutes=30))
    gw.status = 503

    assert _tick(client, gw, redis) == []
    gw.status = 200
    later = NOW + timedelta(minutes=5)
    assert _named(_tick(client, gw, redis, later)) == {("876eacb5", "created")}
