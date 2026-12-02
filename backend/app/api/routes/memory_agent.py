"""项目记忆的平台工具 `cheese_memory` 打的那一个接口（`app.domain.memory.agent_tool`）。

只收一种凭证：会话启动时平台签给这个座位的那一张（`harness.channel.mint_session_token`，
会话主机上它绑过执行之后的那一张也是它）。执行机手里的副本（`held`）、环境的
凭证（`env`）、文档问答的凭证（`d`）、不署 agent 的凭证一概 403：记忆是这一轮
这位 agent 的，不是哪台机器、哪个环境的。

能做什么不看请求里写了什么，看这一轮的授权（`turn_memory_grants`）：这个座位此刻
开着的那一轮、调用来自签发时的那一次启动（``X-Cheese-Run``）、会话还在签发时的
那台主机上（`agent.queries.memory_grant_for_call`）。判在查任何一条记忆之前。

改下了一条，就在同一个事务里记一条运行记录（`agent.queries.say_memory_change`），
提交之后再推给开着那段对话的人；回滚了就什么都不推。
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field

from app.api.request_deps import DbSession
from app.api.response import ok
from app.api.write_access import Can, InChannel
from app.core import credentials
from app.core.errors import ForbiddenError
from app.core.sandbox_auth import held_by_a_machine, scoped_token_claims
from app.domain.agent.queries import memory_grant_for_call, say_memory_change
from app.domain.agent.run_records import publish, to_publish
from app.domain.agent_instance.adapters import project_team
from app.domain.membership.roster import roster_rows
from app.domain.memory.agent_tool import MemoryAgentTool, MemoryCall
from app.domain.memory.files_store import read_only_note_in
from app.domain.project_permissions import Permission
from app.domain.room_task.progress import RUN_HEADER

router = APIRouter(prefix="/topics", tags=["memory"])

#: 签给执行或环境、而不是签给会话本身的凭证带的声明：带着它们来的不是这一轮
#: 的会话。会话主机自己绑过执行的那一张（``r`` / ``lease``）仍是会话的，照收。
_NOT_THE_SESSION = ("env", "d")


class MemoryAgentIn(BaseModel):
    """一次 `cheese_memory` 调用的参数，按工具上的名字。"""

    action: str = Field(max_length=16)
    scope: str = Field("", max_length=16)
    owner: str | None = Field(None, max_length=64)
    name: str | None = Field(None, max_length=200)
    type: str | None = Field(None, max_length=16)
    description: str | None = Field(None, max_length=2000)
    body: str | None = Field(None, max_length=20000)
    expected_version: int | None = None
    entry_id: uuid.UUID | None = None
    source_ref: uuid.UUID | None = None
    quote: str | None = Field(None, max_length=2000)
    cursor: str | None = Field(None, max_length=200)
    limit: int | None = Field(None, ge=1, le=100)
    call_id: str | None = Field(None, max_length=128)


def _session_agent(request: Request, topic_id: uuid.UUID) -> tuple[str, int | None]:
    """这张凭证是这段对话里一个会话的，返回它署的 agent 和它签发的时刻；不是就
    403。"""
    claims = scoped_token_claims(credentials.presented(request.headers))
    if (
        claims is None
        or held_by_a_machine(claims)
        or any(claims.get(key) for key in _NOT_THE_SESSION)
        or claims.get("s") != "project"
        or claims.get("t") != str(topic_id)
        or not isinstance(claims.get("a"), str)
        or not claims["a"]
    ):
        # i18n-exempt: returned to the agent's tool call as the reason
        raise ForbiddenError("记忆工具只收这段对话里会话自己的凭证")
    issued = claims.get("iat")
    return claims["a"], issued if isinstance(issued, int) else None


@router.post("/{topic_id}/memory/agent", include_in_schema=False)
async def memory_agent(
    topic_id: uuid.UUID,
    body: MemoryAgentIn,
    request: Request,
    db: DbSession,
    at: Annotated[InChannel, Can(Permission.edit_content, at="topic_id")],
    run: str | None = Header(default=None, alias=RUN_HEADER),
) -> dict:
    """`cheese_memory` 的五个动词。回答里总带 ``resolved_scope`` 和
    ``resolved_owner``（team 是 null）：平台解析出的这次调用实际落在谁的记忆上。"""
    agent, issued_at = _session_agent(request, topic_id)
    grant = await memory_grant_for_call(
        db,
        conversation_id=at.place.conversation_id,
        agent_handle=agent,
        run=run,
        credential_issued_at=issued_at,
    )

    async def people() -> dict[str, str]:
        # 项目里的人：一条 communication 点了本人以外哪一位的名，平台不收。
        return {
            row["handle"]: row.get("name") or ""
            for row in await roster_rows(db, grant.project_id, team=project_team)
            if not row.get("agent")
        }

    answer = await MemoryAgentTool(
        db,
        grant,
        people=people,
        read_only_note=await read_only_note_in(db, at.place.room_id),
    ).call(MemoryCall(**body.model_dump()))
    told = None
    if answer.change is not None:
        kept = await say_memory_change(db, grant, answer.change)
        if kept is not None:
            told = await to_publish(db, kept)
    await db.commit()
    if told is not None:
        payload, thread_room = told
        await publish(payload, None, thread_room)
    return ok(answer.data)
