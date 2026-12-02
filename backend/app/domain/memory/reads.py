"""数记忆正文被读过几次：从会话记录里的原始工具调用数，封存了的也读。

正文现在由 `cheese_memory(action="read")` 读：索引每轮注入，正文要芝士自己去读，
这个数就是「正文到底有没有人读」。只数**成功的**那一次——被拒（403）、不存在
（404）的那一次没有读到正文。

切换之前，正文是会话目录里的文件，芝士用 `Read` 读 `~/.cheese/memory/` 下的那一个；
那几个月的会话记录还在报表窗口（最多 90 天）里，所以那种读法照样认，不然切换那天
起报表会断崖式掉到零，读起来像是「没人读了」。
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversation.models import Conversation
from app.domain.session_record import service
from app.domain.session_record.views import parts

#: 读记忆正文的平台工具。
MEMORY_TOOL = "cheese_memory"

#: 切换之前：`Read` 打到会话目录里这棵树下的文件。
MEMORY_DIR_MARKER = ".cheese/memory/"
#: 切换之前那棵树里的索引文件，它不算正文。
INDEX_NAME = "MEMORY.md"
READ_TOOL = "Read"


def is_body_read(tool: object, args: object) -> bool:
    """这一次工具调用是不是在读一条记忆的正文（成没成另说）。

    ``args`` 是这次调用的完整参数。`cheese_memory` 要 ``action == "read"``；`Read`
    要读的是记忆目录下的一个文件，索引不算。
    """
    if not isinstance(tool, str) or not isinstance(args, dict):
        return False
    if tool == MEMORY_TOOL:
        return args.get("action") == "read"
    if tool != READ_TOOL:
        return False
    detail = args.get("file_path") or args.get("path")
    if not isinstance(detail, str):
        return False
    normalized = detail.replace("\\", "/")
    marker = normalized.find(MEMORY_DIR_MARKER)
    if marker < 0:
        return False
    relative = normalized[marker + len(MEMORY_DIR_MARKER) :]
    return relative != INDEX_NAME and not relative.endswith(f"/{INDEX_NAME}")


@dataclass(frozen=True)
class DayReads:
    day: str
    reads: int


@dataclass(frozen=True)
class ProjectReads:
    """一个项目在这个窗口里，每天读了多少次正文。"""

    project_id: str
    total: int
    days: list[DayReads]

    def as_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "total": self.total,
            "days": [{"day": day.day, "reads": day.reads} for day in self.days],
        }


async def body_reads(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    project_id: uuid.UUID | None = None,
) -> list[ProjectReads]:
    query = select(Conversation.id, Conversation.project_id)
    if project_id is not None:
        query = query.where(Conversation.project_id == project_id)
    counts: dict[str, dict[str, int]] = {}
    for conversation, project in (await session.execute(query)).all():
        days = counts.setdefault(str(project), {})
        # 读正文的那一次调用在等它的结果：调用 id → 调用那天。结果没失败才算一次。
        waiting: dict[str, str] = {}
        cursor = (since, "", "", -1)
        while True:
            page = await service.read(
                session,
                conversation,
                after=cursor,
                before=(until, "", "", -1),
                reader=None,
            )
            for item in page.items:
                day = datetime.fromisoformat(item["at"]).astimezone(UTC).date()
                for part in parts(item["record"]):
                    if part["kind"] == "tool" and is_body_read(
                        part["name"], part.get("input") or {}
                    ):
                        waiting[part["call_id"]] = day.isoformat()
                    elif part["kind"] == "output" and part["call_id"] in waiting:
                        called = waiting.pop(part["call_id"])
                        if not part["failed"]:
                            days[called] = days.get(called, 0) + 1
            if page.next is None:
                break
            cursor = service.decode_cursor(page.next)
        if not days:
            del counts[str(project)]
    return [
        ProjectReads(
            project_id=project,
            total=sum(days.values()),
            days=[
                DayReads(day=day, reads=count) for day, count in sorted(days.items())
            ],
        )
        for project, days in sorted(counts.items())
    ]
