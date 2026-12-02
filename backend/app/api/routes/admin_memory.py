"""记忆那两件后台活：旧表迁移（报告 → 复核 → 落笔）和「记忆正文到底被读过几次」。

两件事放在一个模块里，因为它们问的是同一张表上的两个问题，而且都是**给运营的人
看的**，不是给房间里的 agent 用的：迁移是一次性的（旧表搬进结构化记忆，搬完就完），
读数是试点的（「一周里几乎没人读记忆正文」这件事要有个数，不能靠感觉）。`main.py`
的自动发现是「一个模块一个 router」，所以两件都不大、都要一个门的东西合成一个模块
——门是共用的 `admin_deps.PlatformAdminDep`。

迁移那半边的规矩在 `domain/memory/migration.py`，这里只把它的四个动作露出来：

    POST /admin/memory/migration/projects/{project_id}/dry-run   读旧表、问模型、出报告
    GET  /admin/memory/migration/projects/{project_id}/plans     这个项目搬过几次
    GET  /admin/memory/migration/plans/{plan_id}                 一份报告（全文）
    POST /admin/memory/migration/plans/{plan_id}/approve          复核（只认复核人）
    POST /admin/memory/migration/plans/{plan_id}/apply            落笔

**dry-run 一次可能要几分钟**：它要读整个项目的旧记忆、问一遍模型。这是有意的——它
是运营动作，走脚本（`scripts/memory_migration.py`）比走 HTTP 更合适；接口留着是为了
复核与落笔能在一个页面上点，而不是为了让人拿它当高频调用。

读数那半边：`GET /admin/memory/reads`。见 `domain/memory/reads.py` 上面那一段。

记忆整理（dream）给运营的两个口子：

    GET  /admin/memory/dream/projects/{project_id}       整理账本（每个作用域读到哪、
                                                         积压、退避）和最近几场记录
    POST /admin/memory/dream/projects/{project_id}/run   现在就整理一次这个项目，不看
                                                         阈值；锁和每个作用域的退避照算

后者是给上线后人手核对整理用的：阈值（默认 1000 万输出 token）不为它改。一次整理
可能跑几分钟，所以它在后台跑，结果在前者里看。
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.api.admin_deps import PlatformAdminDep
from app.api.deps import get_chat_service
from app.api.request_deps import DbSession
from app.api.response import ok, typed_response
from app.api.write_access import PLATFORM_ADMIN
from app.core.background import spawn
from app.core.config import settings
from app.domain.agent.announce import announce
from app.domain.agent.chat import ChatService
from app.domain.agent_instance.adapters import project_team
from app.domain.memory import dream
from app.domain.memory.files import MemoryFileScope
from app.domain.memory.migration import where_of
from app.domain.memory.migration_service import MemoryMigrationService
from app.domain.memory.models import MemoryMigrationPlan
from app.domain.memory.reads import body_reads

router = APIRouter(
    prefix="/admin/memory", tags=["admin"], dependencies=[PLATFORM_ADMIN]
)


def _plan_out(row: MemoryMigrationPlan, *, with_report: bool = False) -> dict:
    payload = {
        "id": str(row.id),
        "project_id": str(row.project_id),
        "status": row.status,
        "created_by": row.created_by,
        "approved_by": row.approved_by,
        "sources": len(row.source_ids),
        "memories": len(row.files),
        "suggestions": len(row.suggestions),
        "summary": row.summary,
        "created_at": row.created_at.isoformat(),
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        "applied_at": row.applied_at.isoformat() if row.applied_at else None,
    }
    if with_report:
        # 报告是这份东西的正身（人复核的就是它），另外两样是它的明细：写哪几条记忆、
        # 只是建议的那些。分开给，是因为复核的人先读报告，再按需看明细。
        payload["report"] = row.report
        payload["memories_preview"] = [
            {
                "where": where_of(
                    MemoryFileScope(item["scope"]), item["owner"], item["name"]
                ),
                "type": item["type"],
                "description": item["description"],
                "body": item["body"],
                "is_new": item["is_new"],
                "sources": item["sources"],
            }
            for item in row.files
        ]
        payload["suggestions"] = row.suggestions
        payload["reviewer"] = settings.memory_migration_reviewer
    return payload


@router.post("/migration/projects/{project_id}/dry-run")
async def dry_run_migration(
    project_id: uuid.UUID,
    admin: PlatformAdminDep,
    db: DbSession,
):
    """读旧表、问模型、出一份报告。**这一步一个字都不写进记忆。**"""
    service = MemoryMigrationService(db, announce=announce, team=project_team)
    row = await service.dry_run(project_id, by=admin)
    await db.commit()
    return ok(_plan_out(row, with_report=True), "报告好了，等复核")


@router.get("/migration/projects/{project_id}/plans")
async def list_migration_plans(
    project_id: uuid.UUID,
    admin: PlatformAdminDep,
    db: DbSession,
):
    plans = await MemoryMigrationService(db, announce=announce).plans_of(project_id)
    return ok([_plan_out(row) for row in plans])


@router.get("/migration/plans/{plan_id}")
async def get_migration_plan(
    plan_id: uuid.UUID,
    admin: PlatformAdminDep,
    db: DbSession,
):
    row = await MemoryMigrationService(db, announce=announce).get_or_404(plan_id)
    return ok(_plan_out(row, with_report=True))


@router.post("/migration/plans/{plan_id}/approve")
async def approve_migration(
    plan_id: uuid.UUID,
    admin: PlatformAdminDep,
    db: DbSession,
):
    """复核人点头。**别人点不动**（见 `settings.memory_migration_reviewer`）。"""
    row = await MemoryMigrationService(db, announce=announce).approve(plan_id, by=admin)
    await db.commit()
    return ok(_plan_out(row, with_report=True), "复核过了，可以落笔")


@router.post("/migration/plans/{plan_id}/apply")
async def apply_migration(
    plan_id: uuid.UUID,
    admin: PlatformAdminDep,
    db: DbSession,
):
    """按复核过的那份计划写进记忆。一条冲突就整次不写。"""
    row = await MemoryMigrationService(db, announce=announce, team=project_team).apply(
        plan_id, by=admin
    )
    await db.commit()
    return ok(_plan_out(row), "搬完了")


@router.get("/reads")
async def memory_body_reads(
    admin: PlatformAdminDep,
    db: DbSession,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
    project_id: uuid.UUID | None = None,
):
    """每个项目每天有多少次**正文**读取（成功的 `cheese_memory(action="read")`，
    加上切换之前 `Read` 打到记忆目录里的文件）。

    索引每轮注入，正文要自己去读——这个数就是「正文到底有没有人读」。试点要回答的
    是「一周下来是不是接近 0」，所以默认看七天，按天给；最多看 90 天。
    """
    until = datetime.now(UTC)
    since = until - timedelta(days=days)
    rows = await body_reads(db, since=since, until=until, project_id=project_id)
    return ok(
        {
            "days": days,
            "since": since.isoformat(),
            "until": until.isoformat(),
            "projects": [row.as_dict() for row in rows],
        }
    )


class DreamRunOut(BaseModel):
    id: str
    status: str
    tokens_at_start: int
    started_at: str
    finished_at: str | None
    summary: str
    files_changed: list


class DreamOverviewOut(BaseModel):
    last_dream_at: str | None
    claimed_at: str | None
    #: team 那一份的游标（`dream.ScopeCursor.to_json()`），没整理过是 null。
    team: dict | None
    #: private 那几份只给数（`dream._cursor_overview`）。
    private: dict
    runs: list[DreamRunOut]


class DreamStartedOut(BaseModel):
    started: bool


@router.get("/dream/projects/{project_id}", **typed_response(DreamOverviewOut))
async def dream_overview(project_id: uuid.UUID, admin: PlatformAdminDep, db: DbSession):
    """这个项目的整理账本和最近十场整理的记录。"""
    return ok(await dream.overview(db, project_id))


@router.post("/dream/projects/{project_id}/run", **typed_response(DreamStartedOut))
async def run_dream_now(
    project_id: uuid.UUID,
    admin: PlatformAdminDep,
    chat: Annotated[ChatService, Depends(get_chat_service)],
):
    """现在就整理一次这个项目（不看阈值和间隔），在后台跑。"""
    started = spawn(
        chat.run_memory_dream(project_id=project_id, now_anyway=True),
        name=f"memory dream {project_id}",
    )
    return ok({"started": started})
