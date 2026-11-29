"""Scoped tool calls to the room's recorded execution generation."""

import logging
import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.write_access import ROUTE_DECIDES
from app.core import credentials
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import (
    AuthenticationRequiredError,
    ConflictError,
    ForbiddenError,
    GatewayTimeoutError,
    NotFoundError,
    QuotaExceededError,
)
from app.core.request_limits import within_rate
from app.core.sandbox_auth import (
    held_by_a_machine,
    personal_execution_claims,
    scoped_token_claims,
)
from app.core.sentences import say
from app.domain.agent import dispatch_log, execution, private_chat
from app.domain.agent.device_hub import (
    DeviceCallError,
    DeviceNotReady,
    DeviceOffline,
    DeviceUnreachable,
)
from app.domain.agent.task_checkout import checkout_steps
from app.domain.agent_session.attachment import attachment
from app.domain.device import owner_reads
from app.domain.machine import owner_reads as machine_owner_reads
from app.domain.machine import session_work
from app.domain.machine.infra_records import keep_checked_out
from app.domain.room_task.place import session_keeps_work
from app.domain.topic.reads import execution_room

router = APIRouter(tags=["execution"])
logger = logging.getLogger(__name__)

#: 执行器拒绝受理时的原话（``remote_execution/runtime.py`` 的 ``invoke``）：这个
#: id 上已经有一行了，而输入不是这一个。它挡在 ``invoke`` 碰这次调用之前，所以这
#: 次派发确定没有被执行。这里写的是字符串而不是一个 import：这句话是从**那台机
#: 器**上回来的，而那台机器跑的可能是上一版脚本。对不上就读不出这一档，退回「不
#: 结清」—— 也就是这条记录的默认那一档。
_NOT_ACCEPTED = "Request ID already belongs to different input"


#: What a reading credential may ask of the machine (``bind_resource_token``
#: ``reading``): whether it is there, its files read, listed and searched, the
#: checkout's history (``machine_git``, git's reading commands only), and the
#: project's own checks around such a read, which can refuse it.
_READ_OPERATIONS = frozenset({"open", "read", "stat", "list", "glob", "grep"})
#: The project context a Claude Code session loads before it starts
#: (``remote_execution/client.py`` ``prepare``): its instruction files
#: (``context``) and the checkout's listing (``context_fs``). Refusing them left a
#: task its owner had not started unable to start its session at all.
_CONTEXT_READS = frozenset({"tree", "read", "statfs", "directory", "list"})


def _reads(method: str, params: dict) -> bool:
    if method in ("ping", "context"):
        return True
    if method == "context_fs":
        return params.get("operation", "tree") in _CONTEXT_READS
    if method != "control":
        return False
    if params.get("subtype") == "files":
        return params.get("operation") in _READ_OPERATIONS and not params.get("write")
    return params.get("subtype") in ("git", "tool_hooks")


def _native_read(method: str, params: dict) -> bool:
    """A Claude Code session's own Read, which the executor answers with the
    build's Read tool (`runtime.execute`): its file tools reach the machine
    this way rather than through ``files``."""
    return (
        method == "invoke"
        and params.get("tool") == "Read"
        and params.get("server", "native") == "native"
    )


def _carries_work_off(method: str, params: dict) -> bool:
    """Whether this call would take a session's work beyond its own machine:
    the checkpoint syncs it into the project (`cheese sync --all`), and the
    project's MCP servers act on systems outside the machine. Pushing from a
    command is refused where its credential is handed out (`forge_token`)."""
    if method == "mcp":
        return True
    if method == "invoke":
        return params.get("server", "native") != "native"
    return _checkpoints(method, params)


def _checkpoints(method: str, params: dict) -> bool:
    return method == "control" and params.get("subtype") == "checkpoint"


#: The calls that may start a command on the machine: a tool call, a project
#: server's, and the session's own commands, checkpoints and hooks (``control``).
_STARTS_WORK = frozenset({"invoke", "mcp", "control"})


def _with_caller(method: str, params: dict, caller: dict | None) -> dict:
    """``params`` as the machine is sent them: a call that may start work
    names whose it is (``caller``), as the credential it came with says. Set
    here, over whatever the request said, so the name a command runs under is
    always the one this route verified."""
    if method not in _STARTS_WORK:
        return params
    named = {key: value for key, value in params.items() if key != "caller"}
    return named if caller is None else {**named, "caller": caller}


class ExecutionRequest(BaseModel):
    method: str
    params: dict = {}
    timeout: float = Field(default=660, gt=0, le=660)


#: What a session may ask of its private chat's scratch through the platform:
#: what a session asks of its executor. Never ``configure_private``, which
#: sets the container's environment and is the platform's to send
#: (`private.ensure`).
_SCRATCH_METHODS = frozenset(
    {"ping", "context", "context_fs", "invoke", "mcp", "control"}
)


# Before the routes below, whose ``{resource_id}`` would take this path too.
@router.post(
    "/topics/{topic_id}/execution/scratch-{session_id}",
    include_in_schema=False,
    dependencies=[ROUTE_DECIDES],
)
async def execute_in_scratch(
    topic_id: uuid.UUID,
    session_id: uuid.UUID,
    request: Request,
    payload: ExecutionRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """One call of a member's own Claude Code, on its computer, to its private
    chat's scratch: the container on the platform's session host
    (`private_chat.relay_targets`), run there with `docker exec`.

    Which container is read from where the session runs
    (``runtime_location["scratch"]``), which the platform wrote when it
    placed the session; nothing in the call names one. The credential is the
    session's own, for this conversation and this generation of its room.
    A session calls at most ``private_relay_rate_per_s`` a second, with
    ``private_relay_rate_burst`` on top: each call is a process on the
    session host every other session shares.

    A container that is not there — taken to make room for another of its
    member's chats (`private.make_room`), or gone with its host's restart —
    is started again, empty, and the call made in it: the scratch is
    disposable and always the session's to have."""
    token = credentials.presented(request.headers)
    claims = scoped_token_claims(token)
    if (
        not claims
        or held_by_a_machine(claims)
        or claims.get("t") != str(topic_id)
        or claims.get("session") != str(session_id)
    ):
        # i18n-exempt: read by the executor client on a member's computer, never shown in a room
        raise AuthenticationRequiredError("A credential for this session is required")
    room = await execution_room(db, await owner_reads.room_of(db, topic_id))
    if room is None:
        raise NotFoundError(say("topicNotFound"))
    if claims.get("p") != str(room.project_id):
        # i18n-exempt: read by the executor client on a member's computer, never shown in a room
        raise ForbiddenError("Execution belongs to another project")
    seat = claims.get("a")
    if seat and not await owner_reads.topic_member(db, room.id, seat):
        raise ForbiddenError(say("topicMemberOnly"))
    owned = await owner_reads.session_execution(db, session_id)
    if owned is None or owned.conversation_id != topic_id:
        # i18n-exempt: read by the executor client on a member's computer, never shown in a room
        raise ForbiddenError("This credential works another conversation")
    location = owned.runtime_location or {}
    scratch = location.get("scratch") or {}
    resource = str(room.resource_id or room.id)
    # The session is still placed where this scratch was made for it: the same
    # generation of a room that is not archived, on the computer the scratch is
    # relayed to. A credential outlives all three (it is the launch's), and a
    # call after any of them would start a container nobody releases.
    if (
        room.archived
        or not scratch.get("relayed_to")
        or scratch.get("topic") != resource
        or location.get("resource_id") != resource
        or location.get("session_id") != str(session_id)
        or location.get("device_id") != scratch["relayed_to"]
        or claims.get("r") != resource
    ):
        # i18n-exempt: read by the executor client on a member's computer, never shown in a room
        raise ConflictError("Execution generation is no longer current")
    if payload.method not in _SCRATCH_METHODS:
        # i18n-exempt: read by the executor client on a member's computer, never shown in a room
        raise ForbiddenError("This executor operation is not available to the session")
    await db.commit()
    if not await within_rate(
        f"private-relay:{session_id}",
        settings.private_relay_rate_per_s,
        settings.private_relay_rate_burst,
    ):
        raise QuotaExceededError()
    deadline = time.monotonic() + payload.timeout
    trace_id = "execution-" + uuid.uuid4().hex
    try:
        return await private_chat.relay(
            scratch,
            payload.method,
            payload.params,
            timeout=payload.timeout,
            trace_id=trace_id,
        )
    except DeviceCallError as error:
        if not private_chat.scratch_gone(error):
            raise
    await private_chat.ensure_relay(
        scratch,
        {
            "CHEESE_API": scratch["api"],
            "CHEESE_TOKEN": token,
            "CHEESE_PROJECT": str(room.project_id),
            "CHEESE_TOPIC": str(topic_id),
            **({"CHEESE_AUTHOR": seat} if seat else {}),
        },
    )
    return await private_chat.relay(
        scratch,
        payload.method,
        payload.params,
        timeout=max(0.001, deadline - time.monotonic()),
        trace_id=trace_id + "-again",
    )


@router.post(
    "/topics/{topic_id}/execution/{resource_id}",
    include_in_schema=False,
    dependencies=[ROUTE_DECIDES],
)
@router.post(
    "/topics/{topic_id}/execution/session-{resource_id}",
    include_in_schema=False,
    dependencies=[ROUTE_DECIDES],
)
async def execute(
    topic_id: uuid.UUID,
    resource_id: uuid.UUID,
    request: Request,
    payload: ExecutionRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    deadline = time.monotonic() + payload.timeout
    trace_id = "execution-" + uuid.uuid4().hex
    logger.debug(
        "execution_timing stage=handler_start trace=%s mono_ns=%d method=%s tool_id=%s",
        trace_id,
        time.monotonic_ns(),
        payload.method,
        payload.params.get("id", ""),
    )
    token = credentials.presented(request.headers)
    claims = scoped_token_claims(token)
    if claims and held_by_a_machine(claims):
        claims = None
    # A person's own 芝士 works its sandbox with a credential of its own kind
    # (``machine.holder.Personal``): the conversation is theirs, in no project
    # and no room.
    personal = claims is None and (claims := personal_execution_claims(token))
    if not claims or claims.get("t") != str(topic_id):
        raise AuthenticationRequiredError("A credential for this room is required")
    if personal:
        if await owner_reads.personal_owner(db, topic_id) != claims["u"]:
            raise NotFoundError.for_resource("conversation", str(topic_id))
        room_id, place_resource, project_id = topic_id, topic_id, None
    else:
        # `topic_id` is the conversation the credential works — a room or a
        # task; the machine, roster and dispatch log are its room's.
        room_id = await owner_reads.room_of(db, topic_id)
        # The room facts are read through its own domain, which names the
        # columns it answers with: the connection owner survives app releases,
        # and a full Topic row would make an unrelated column removal break
        # every tool call on it.
        room = await execution_room(db, room_id)
        if room is None:
            raise NotFoundError(say("topicNotFound"))
        if claims.get("p") != str(room.project_id):
            raise ForbiddenError("Execution belongs to another project")
        # The credential outlives the agent's seat: an agent taken off the room
        # keeps a signature that still verifies. An agent's only standing in a
        # room is its row on the roster, asked through `owner_reads` because
        # this route is served by the connection owner (see there).
        seat = claims.get("a")
        if seat and not await owner_reads.topic_member(db, room_id, seat):
            raise ForbiddenError(say("topicMemberOnly"))
        place_resource, project_id = room.resource_id or room.id, room.project_id
    # A credential that names a conversation and no session acts for nobody
    # in it: nothing says which session's work it may touch, so it is
    # refused as one whose session is gone.
    owned = session_id = lease_generation = None
    if "session" in claims:
        try:
            session_id = uuid.UUID(claims["session"])
            lease_generation = uuid.UUID(claims["lease"])
        except (KeyError, TypeError, ValueError):
            raise AuthenticationRequiredError(
                "An execution session is required"
            ) from None
        owned = await owner_reads.session_execution(db, session_id)
        # A credential reaches only a session of its own conversation.
        if owned is not None and owned.conversation_id != topic_id:
            raise ForbiddenError("This credential works another conversation")
    held = attachment(owned) if owned is not None else None
    lease = held.environment if held is not None else None
    # Its sandbox was destroyed or parked since: the environment is still
    # this session's, and nothing on it answers.
    released = held is not None and held.released
    current = not (
        owned is None
        or not lease
        or lease.get("kind") != "device"
        or (lease.get("status", "ready") != "ready" and not released)
        or lease_generation is None
        or lease.get("generation") != str(lease_generation)
        or not owned.runtime_location
        or owned.runtime_location.get("resource_id") != str(resource_id)
        or claims.get("r") != str(resource_id)
        or place_resource != resource_id
    )
    if current and released and _checkpoints(payload.method, payload.params):
        # The turn ended after its sandbox went while idle: there is nothing on
        # a machine to push, and what it held was pushed by the checkpoint of
        # the turn that last used it, or kept.
        return {}
    if owned is None or lease is None or not current or released:
        raise ConflictError("Execution generation is no longer current")
    if payload.method not in {
        "ping",
        "context",
        "context_fs",
        "invoke",
        "mcp",
        "control",
    }:
        raise ForbiddenError("This executor operation is not available to the session")
    # A session whose work is not kept (a 支线) does
    # anything on a machine that is its own (`session_work`, ``own``) except
    # carry the work off it. On one it shares — a person's whole machine, a
    # Windows machine, a whole cloud VM — what it changed would stay among
    # other work, so there it only reads. Its ``ro`` is for an owner that
    # predates this (`bind_resource_token`).
    #
    # ``scratch`` is what the place said when the credential was signed, and a
    # session that is working keeps that credential until it goes quiet
    # (`screen_identity`, ``CHEESE_KEEPS_NOTHING``): a 支线 that becomes a task
    # mid-turn goes on presenting one that says its work is not kept, and on a
    # machine it shares it would only be allowed to read. So ask the place now,
    # the question the forge token already asks (`session_keeps_work`) — which
    # is also what frees it: ``scratch`` sets ``ro`` too
    # (`bind_resource_token`), and one that is no longer scratch is no longer
    # read-only either.
    scratch = bool(claims.get("scratch"))
    if scratch and not await session_keeps_work(db, session_id):
        if lease.get("own"):
            if _carries_work_off(payload.method, payload.params):
                raise ForbiddenError("This credential's work stays on its machine")
        elif not (
            _reads(payload.method, payload.params)
            or _native_read(payload.method, payload.params)
        ):
            raise ForbiddenError("This credential only reads a shared machine")
    elif (
        not scratch and claims.get("ro") and not _reads(payload.method, payload.params)
    ):
        raise ForbiddenError("This credential only reads the machine's files")
    target = lease
    # Who the call is from: the session attached to the machine (its
    # attachment), the conversation it works and the seat it acts under. A
    # credential no session holds names nobody: the call is the machine's own.
    caller = (
        {
            "attachment": str(session_id),
            "conversation": str(topic_id),
            **({"author": claims["a"]} if claims.get("a") else {}),
        }
        if session_id is not None
        else None
    )
    if _checkpoints(payload.method, payload.params) and (
        await machine_owner_reads.sandbox_destroyed(
            db, target["device_id"], target.get("resource_id")
        )
    ):
        # The turn ended after its sandbox was destroyed while idle: there is
        # nothing on a machine to push, and what the sandbox held was pushed
        # by the checkpoint of the turn that last used it, or is gone. The
        # host may be gone too, so asking it would only fail.
        return {}
    # A person's 芝士 works only on the platform's own machines: a person's
    # computer serves a project, and it is in none.
    if not (
        await machine_owner_reads.active_cloud_host(db, target["device_id"])
        or (
            project_id is not None
            and await owner_reads.execution_device_authorized(
                db, target["device_id"], project_id
            )
        )
    ):
        raise ForbiddenError("Device no longer serves this project")
    # 发出**之前**写下这次派发，和上面那次 commit 一起落库（结论 57，6.5）。带 id
    # 的调用才记：那个 id 是执行器自己给这次副作用起的名字（``remote_execution/
    # runtime.py`` 的 ``invoke`` 按它判重），而不带 id 的调用按它自己的协议问两遍
    # 和问一遍一样 —— 为一次探活留一行悬着的记录，只会让它变成一件要人确认的事。
    #
    # 这条路由由**设备连接属主**服务，而一次 app 发布会刻意把属主留在旧镜像上
    # （见 `domain/device/owner_reads.py`）。这里加载一个 ORM 模型仍然是安全的，
    # 因为这张表是随这次改动一起建的：认识这个模型的镜像和建表的那次迁移是同一次
    # 发布，而 `deploy-docker.sh` 先跑 `alembic upgrade head` 再换容器。旧属主只是
    # 一行都不记 —— 记不下的那些读出来是「没有派发过」，和今天一模一样。
    #
    # 记的是**哪一个工具**，不是哪一种调用方法：带 id 的只有 ``invoke`` 一种（其余六
    # 种的载荷里都没有 ``id``，见 ``remote_execution/client.py`` 的各调用点），记方法
    # 名那一栏于是每次都长成同一个常量，而这一栏是人在通知里唯一读得到的一句。没有
    # ``tool`` 的（将来某个带 id 的新方法）退回方法名，总比空着强。
    key = payload.params.get("id")
    tool = payload.params.get("tool")
    dispatch = (
        dispatch_log.record(
            db,
            place_id=room_id,
            key=str(key),
            tool=str(tool) if tool else payload.method,
            session_id=session_id,
            lease_generation=lease_generation,
        )
        # The log is a room's: what it says a call may have done is told to
        # the people there. A person's 芝士 tells its person itself.
        if key and not personal
        else None
    )
    await db.commit()
    logger.debug(
        "execution_timing stage=admitted trace=%s mono_ns=%d",
        trace_id,
        time.monotonic_ns(),
    )
    # The scope check above is the only database work this request needs.  Do
    # not acquire a transaction-scoped advisory lock here: the remote executor
    # call can legitimately stay open for minutes, and holding the request's
    # AsyncSession across it consumes one QueuePool slot per active tool.  Once
    # enough tools are in flight, ordinary page reads wait for
    # db_pool_timeout_s and the whole site appears dead.  The device connection
    # owner already counts active RPCs and gates executor release, so the
    # business route must release its database connection before crossing that
    # boundary.
    #
    # 下面这几个出口就是这条记录的全部分类，**默认那一档是「不写」**：结清成
    # ``failed`` 是在说「这件事确定没发生，重派它安全」，说错了的代价是同一次写做两
    # 遍；而留着不结清读出来是 ``unknown``，代价只是有人被问一句。所以只有确实能说
    # 出「那次调用没有被执行」的才结清。
    try:
        answer = await execution.call(
            target,
            payload.method,
            _with_caller(payload.method, payload.params, caller),
            trace_id=trace_id,
            timeout=max(0.001, deadline - time.monotonic()),
        )
    except (DeviceUnreachable, DeviceNotReady):
        # 帧一个字节都没写出去：链路不在（``DeviceUnreachable``），或者链路在而这台
        # 机器的连接器还在自更新（``DeviceNotReady``，同样挡在发出之前）。那台机器
        # 没见过这次调用，所以重派它是安全的。
        #
        # 等结果时链路才断掉的那一档不在这里：它是 ``DeviceOffline`` 本身
        # （``drop_transport`` 把在飞的 future 全置成它），而那时候帧已经出去了。
        await _settle(db, dispatch, dispatch_log.Outcome.failed)
        await _distrust(db, session_id, target)
        raise
    except DeviceOffline:
        # The link went down under the call (``LinkInterrupted``): the frame
        # was out, so nothing is settled, but these hands are not to be handed
        # out again unchecked.
        await _distrust(db, session_id, target)
        raise
    except DeviceCallError as exc:
        # 机器回话了，说的是它自己的失败。只有一句话能撑起「确定没发生」：这个 id 上
        # 已经有一行而输入对不上，``invoke`` 在碰这次调用之前就把它挡了回来。
        #
        # 另一句是执行器的「Request accepted; outcome is pending or unknown. Do not
        # replay with a new ID」，它字面上就在说结果未知，不结清正是它要的。工具自己
        # 抛的异常一句都走不到这里：``invoke`` 把它们包成 ``{"error": …}`` 当结果送回
        # 来，那是一次答复，这条路由收到的是 200。
        if _NOT_ACCEPTED in str(exc):
            await _settle(db, dispatch, dispatch_log.Outcome.failed)
        await _distrust(db, session_id, target)
        raise
    except TimeoutError as exc:
        # The machine holds its link and does not answer. That is a fault of the
        # far end, and answering 500「服务器内部错误」 blames the one process it
        # cannot be — the same reasoning, and the same status, as the connection
        # owner's own RPC path in `device_connection_app.call`.
        #
        # 这一行**不写回**：超时之后这次调用做没做过，这一侧不知道，而写下一个猜出
        # 来的结果，就是把「不知道」变成一句下一次重派会当真的话。留着不结清，它读
        # 出来就是 ``unknown``。这一轮后来要是被打断、要重派，重派路径先看见的就是
        # 它，那件事于是交到人手上（结论 57）；这一轮要是自己跑完了 —— 沙箱把 504 当
        # 一次工具报错交给模型，这一轮照样跑下去 —— 就没有重派，也没有谁需要读它。
        # 它不会顶掉别的轮次的重发：``unsettled()`` 只回答「这几轮里有什么悬着」，见
        # 那里的 ``since``。
        await _distrust(db, session_id, target)
        raise GatewayTimeoutError(say("executionTimedOut")) from exc
    else:
        await _settle(db, dispatch, dispatch_log.Outcome.done)
        await _time_checkout(
            db,
            payload,
            target,
            answer,
            topic_id=topic_id,
            session_id=session_id,
            took_s=time.monotonic() - (deadline - payload.timeout),
        )
        return answer
    finally:
        await db.rollback()
        logger.debug(
            "execution_timing stage=handler_end trace=%s mono_ns=%d",
            trace_id,
            time.monotonic_ns(),
        )


async def _time_checkout(
    db: AsyncSession,
    payload: "ExecutionRequest",
    lease: dict,
    answer,
    *,
    topic_id: uuid.UUID,
    session_id: uuid.UUID | None,
    took_s: float,
) -> None:
    """Keep how long opening a task's checkout took on a platform sandbox
    (``task_checkout`` names its call ``task-checkout-…``), for the admin
    machines page. Never changes how the call ends."""
    tool_id = str(payload.params.get("id") or "")
    if (
        payload.method != "invoke"
        or not tool_id.startswith("task-checkout-")
        or not lease.get("platform")
    ):
        return
    try:
        value = (answer.get("value") if isinstance(answer, dict) else None) or {}
        await keep_checked_out(
            db,
            conversation_id=topic_id,
            session_id=session_id,
            total_s=took_s,
            steps=checkout_steps(str(value.get("stdout") or "")),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        logger.warning("could not keep how long a checkout took", exc_info=True)


async def _distrust(
    db: AsyncSession, session_id: uuid.UUID | None, lease: dict
) -> None:
    """The machine failed this call: the session's next request for hands
    checks them whole instead of being handed these again
    (``session_work.distrust``). Like ``_settle``, a failure here never
    changes how the call ends; the check then simply waits out its window."""
    if session_id is None:
        return
    try:
        await session_work.distrust(db, session_id, lease.get("generation"))
    except Exception:  # See `_settle`: the call's outcome stands.
        logger.exception("hands of session %s not marked for a check", session_id)


async def _settle(
    db: AsyncSession, dispatch: uuid.UUID | None, outcome: dispatch_log.Outcome
) -> None:
    """把结果写回那一行，并在这里就提交。**结不上账不许改变这次调用的结局。**

    在执行调用**之后**才重新向池子要连接，是上面那段注释的另一半：整个远端调用期间
    这个请求手上不能有连接，而这一次结清只占它几毫秒。而那一次「再要一次连接」正是
    这里非吞不可的原因：池子被占满的样子，上面那段注释记的就是那次事故，而现在每一
    次工具调用在远端调用结束之后都要再向池子要一次。

    让它抛出去，代价是这个函数的两种调用位置各毁一样东西：``done`` 那一档排在
    ``return answer`` 前面，一次已经 200 回来的结果会变成 500 交给沙箱；两个 except
    分支里它排在 ``raise`` 前面，于是 409 / 502 连同 ``DeviceCallError`` 要带进房间的
    机器原话一起退化成一个未处理的 500。

    吞掉它，代价只是这一行留着不结清 —— 那本来就是这份记录的默认那一档，读出来是
    ``unknown``，最坏是有人被问一句。
    """
    if dispatch is None:
        return
    try:
        await dispatch_log.settle(db, dispatch, outcome)
        await db.commit()
    except Exception:  # 见上：结不上账比毁掉这次调用的结局便宜
        logger.exception("dispatch %s not settled as %s", dispatch, outcome.value)
