"""Name, on the alert channel, a gateway route changed with no admin page record.

Routes change only through the admin models page (`gateway_models`), which
writes `gateway_admin_audit` for every write it makes. The gateway's proxy
refuses management writes from anyone but the backend
(`deploy/compose/gateway-proxy.cfg`), but it cannot see a request made inside a
gateway container or through the backend's own container, nor a row written
straight into the gateway database. So a clock compares the other side: when
each database route row was created and last changed (the gateway's
`/cheese/route-rows`) against the audit rows of the same moment, and says on
the alert webhook which rows changed with no audit row beside them.

A change is judged once, after `SETTLE`: the page records its audit row only
once the gateway has answered, so a change younger than that may still be
getting its record. Where judging stopped is kept in Redis; without it the
clock looks back `FIRST_LOOKBACK`, and `alerting.send`'s key, which is the set
of rows named, keeps the same finding from being said every tick.

What it cannot see: a row deleted outright leaves no time behind; a row
written straight into the database without touching `updated_at` keeps its old
time; and a row keeps only its last change, so one changed past the page and
then saved on the page before a tick judged the first change reads as the
page's.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy import or_, select

from app.core import alerting
from app.core.config import settings
from app.core.db import SessionFactory
from app.core.redis import get_redis_client
from app.domain.agent.gateway_admin import GatewayAdmin, GatewayAdminError, RouteRow
from app.domain.agent.models import GatewayAdminAudit
from app.domain.day_windows import utc_now

logger = logging.getLogger(__name__)

# How long after a change its audit row may still arrive: the page writes it
# once the gateway has answered, after reading the result back (`_read_back`),
# which takes seconds; a reorder of many rows writes it after the last one.
SETTLE = timedelta(minutes=5)
# How far before the gateway's time an audit row may sit: both clocks are the
# box's, so only rounding separates them.
BEFORE = timedelta(seconds=10)
# Where judging starts when Redis does not say where it stopped.
FIRST_LOOKBACK = timedelta(hours=24)
# How many rows one alert names before it only counts the rest.
NAMED = 15
MARK_KEY = "cheese:gateway-route-audit:judged-until"


@dataclass(frozen=True)
class Unaudited:
    model_id: str
    model_name: str
    # "created" or "changed", and when.
    kind: str
    at: datetime


def _covers(audit: GatewayAdminAudit, row: RouteRow, at: datetime) -> bool:
    if not (at - BEFORE <= audit.created_at <= at + SETTLE):
        return False
    target = audit.target or ""
    if target == row.model_name or target.startswith(row.model_name + "/"):
        return True
    # A spend cap edit writes the same cap on every row of that upstream, under
    # any model name, and names those rows in its record (`sources.update_source`).
    also = (audit.after or {}).get("spend_cap_also_on")
    return isinstance(also, list) and row.model_id in also


async def _mark(redis: Redis | None) -> datetime | None:
    if redis is None:
        return None
    try:
        raw = await redis.get(MARK_KEY)
    except Exception:  # a broken Redis must not stop the check
        logger.warning("gateway route audit mark unavailable", exc_info=True)
        return None
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.decode() if isinstance(raw, bytes) else raw)
    except ValueError:
        return None


async def _remember(redis: Redis | None, until: datetime) -> None:
    if redis is None:
        return
    try:
        await redis.set(MARK_KEY, until.isoformat())
    except Exception:
        logger.warning("gateway route audit mark not saved", exc_info=True)


def _send(found: list[Unaudited]) -> None:
    lines = [
        f"{u.model_name}（行 {u.model_id}）{'新建' if u.kind == 'created' else '改动'}于 "
        f"{u.at:%Y-%m-%d %H:%M:%S} UTC"
        for u in found[:NAMED]
    ]
    if len(found) > NAMED:
        lines.append(f"另有 {len(found) - NAMED} 处")
    lines += [
        "管理后台「模型」页的操作记录里没有对应的一条：有人绕过管理页，直接改了网关",
        "路由只在管理后台「模型」页改；核对这些行是不是该有的样子",
    ]
    digest = hashlib.sha256(
        "|".join(f"{u.model_id}:{u.kind}:{u.at.isoformat()}" for u in found).encode()
    ).hexdigest()[:16]
    alerting.send(
        "网关路由被绕过管理页改动", lines, key=f"gateway-route-unaudited:{digest}"
    )


async def check(
    admin: GatewayAdmin,
    sessions: SessionFactory,
    redis: Redis | None,
    *,
    now: datetime,
) -> list[Unaudited]:
    """Judge the changes made between where judging stopped and `SETTLE` ago;
    say the ones with no audit row. Returns them. A gateway that does not
    answer leaves the window to the next tick."""
    until = now - SETTLE
    since = await _mark(redis) or until - FIRST_LOOKBACK
    if since >= until:
        return []
    try:
        rows = await admin.route_rows()
    except GatewayAdminError as exc:
        logger.warning("gateway route rows unreadable, audit check skipped: %s", exc)
        return []
    changes = [
        (row, kind, at)
        for row in rows
        for kind, at in (("created", row.created_at), ("changed", row.updated_at))
        if since < at <= until
    ]
    found: list[Unaudited] = []
    if changes:
        async with sessions() as session:
            audits = list(
                await session.scalars(
                    select(GatewayAdminAudit).where(
                        GatewayAdminAudit.created_at >= since - BEFORE,
                        GatewayAdminAudit.created_at <= until + SETTLE,
                        or_(
                            GatewayAdminAudit.action.like("model.%"),
                            GatewayAdminAudit.action.like("source.%"),
                        ),
                    )
                )
            )
        seen: set[str] = set()
        for row, kind, at in sorted(changes, key=lambda c: c[2]):
            if row.model_id in seen or any(_covers(a, row, at) for a in audits):
                continue
            seen.add(row.model_id)
            found.append(Unaudited(row.model_id, row.model_name, kind, at))
    if found:
        _send(found)
    await _remember(redis, until)
    return found


async def sweep(*, sessions: SessionFactory) -> list[Unaudited]:
    """The clock's tick. A deployment without gateway admin credentials has no
    routes to read (`admin_models.get_gateway_admin`)."""
    if not (settings.llm_gateway_admin_base and settings.llm_gateway_admin_key):
        return []
    admin = GatewayAdmin(
        settings.llm_gateway_admin_base, settings.llm_gateway_admin_key
    )
    return await check(admin, sessions, get_redis_client(), now=utc_now())
