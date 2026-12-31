"""CheeseX backend — FastAPI application.

Phase 0 goal (spec §13): in one topic you can talk with 芝士, and 芝士 answers
with memory. Subsequent phases (collaboration, docs, topic tree, institution
layer) build on the same data model.

Routers are auto-discovered from ``app/api/routes/`` — every module that defines
a top-level ``router`` is included. This lets domains be added without editing
this file.
"""

import asyncio
import gc
import importlib
import logging
import pkgutil
import signal
import time
import uuid

# (logging is configured right after imports — see basicConfig below.)
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import URL, Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import app.api.routes as routes_pkg
from app.api import machine_relay
from app.api.admin_deps import PlatformAdminDep
from app.api.deps import (
    get_consumptions,
    get_llm_gateway,
    get_ownership,
    get_session_host,
)
from app.api.write_access import refuse_unsealed_writes, seal
from app.core import background, net_io, route_metrics
from app.core.api_generation import OutdatedClientGuard
from app.core.config import settings
from app.core.db import async_session_factory
from app.core.deleted_accounts import ClosedAccountGuard
from app.core.errors import register_exception_handlers
from app.core.forge_http import reuse_forge_connections
from app.core.gc_tuning import tune_after_startup
from app.core.health import set_domain_checks, set_periodic_health
from app.core.job_runs import JobRuns
from app.core.loop_lag import watch_loop_lag
from app.core.loop_stalls import watch_loop_stalls
from app.core.metrics import active_requests, registry
from app.core.net_io import watch_api_io, watch_net_io
from app.core.obs import (
    ResponseIntegrityAudit,
    bind_context,
    clear_context,
    configure_logging,
    get_logger,
)
from app.core.ownership import keep_holding
from app.core.policy import oversee_with
from app.core.process_role import is_api_pool
from app.core.query_watch import install as install_query_watch
from app.core.request_limits import RequestLimits
from app.core.route_index import index_routes
from app.core.route_mounting import FAILED_ROUTE_MODULES
from app.core.startup_freeze import freeze_after_startup
from app.core.storage import reuse_s3_connections
from app.core.work_context import current_work_id, parse_work_id
from app.core.ws_diagnostics import LogRefusedWebSockets
from app.core.ws_handover import EndBusinessSocketsAtHandover, business_sockets
from app.domain import backend_log  # module import: tests swap the intake singleton
from app.domain.admin.services import is_platform_admin
from app.domain.agent import gateway_catalog
from app.domain.agent.device_hub import DeviceOffline, device_hub
from app.domain.agent.device_hub import machine as machine_streams
from app.domain.agent.gateway_models import roles as model_role_store
from app.domain.agent.harness.claude_code import owner_login
from app.domain.agent.preview_owner import reuse_preview_owner_connections
from app.domain.agent.realtime.broker import get_broker
from app.domain.agent.realtime.relay import relay_into
from app.domain.agent_instance.repositories import AgentInstanceRepository
from app.domain.agent_instance.services import AgentInstanceService
from app.domain.feedback import announce as feedback_announce
from app.domain.identity.services import IdentityService
from app.domain.machine.microcloud import reuse_connections
from app.domain.machine.runner import (
    CloudPoolSweeper,
    ComputeMeterSweeper,
    SandboxSweeper,
)
from app.domain.machine.session_work import checkpoint_room
from app.domain.review.periodic import sweep_abandoned_gates
from app.domain.room_cleanup.retire import sweep_retired_storage
from app.domain.routine import builtin_triage
from app.domain.skill_market import close_market_connections
from app.domain.space import learning_live
from app.periodic_jobs import gate_nudge_factory, periodic_jobs

# Observable (可观测性军规): structlog + contextvars — every line timestamped,
# every request/turn correlated. See app/core/obs.py.
configure_logging()


@asynccontextmanager
async def lifespan(application: FastAPI):
    # Schema is managed by Alembic migrations.
    # Orphan sweep: resume turns the previous process left behind (see
    # AgentWorkRunner.resume_orphans) — a deploy must never silently eat a turn.
    # A screen outlives this process, which is exactly why the hook credential
    # must survive a restart: its token is baked into the environment of the
    # long-running `claude` at launch and never refreshed. An unpinned
    # SANDBOX_TOKEN used to mean a fresh random secret per PROCESS, so every
    # restart silently invalidated every live screen at once — that is fixed at
    # the root now (`Settings.sandbox_signing_secret` derives a stable secret
    # from jwt_secret), and there is nothing left to warn about here.

    # The test doubles for the chat service and the work runner are installed on
    # `app.api.deps`, so these two are read there each time they are used.
    # deferred-import: tests patch these names on app.api.deps
    from app.api.deps import get_chat_service, get_work_runner

    hub_runtime: Any = device_hub
    if hasattr(hub_runtime, "start"):
        # `_discover_routers` tolerates a route module that fails to import. At
        # module scope this import would instead stop the whole process starting.
        # deferred-import: startup - a route module must stay skippable
        from app.api.routes.connector.devices import recover_business_state

        await hub_runtime.start()
        hub_runtime.set_online_callback(recover_business_state)
    # A pool process (`core/process_role`) answers reads beside the realtime
    # process: it does not run the work, and it leaves the seeds below — writes
    # every start repeats — to that process rather than race N copies of them.
    pool = is_api_pool()
    if not pool:
        # agent-as-user (fusion-design §2): guarantee 芝士 exists as a real user with
        # its platform agent-binding. Idempotent — the migration seeds it too; this is
        # the belt-and-suspenders path for a fresh DB or a redeploy. Never blocks boot.
        try:
            async with async_session_factory() as session:
                await IdentityService(session).ensure_agent_user()
                await session.commit()
        except Exception as exc:  # a missing table (pre-migration) must not crash boot
            get_logger("cheesex.runtime").warning(
                "agent-user seed skipped", reason=str(exc)[:120]
            )

    # Which gateway model each platform model role runs on, as an administrator
    # pointed it (`app.core.model_roles`), read before this process serves: a
    # role read from its Settings field after an administrator moved it (and
    # its key) would be refused at the gateway. The periodic job "platform
    # model roles refresh" keeps it current. Never blocks boot either.
    try:
        async with async_session_factory() as session:
            await model_role_store.refresh(session)
    except Exception as exc:  # same rule as the seed above
        get_logger("cheesex.runtime").warning(
            "platform model roles read skipped", reason=str(exc)[:120]
        )

    if not pool:
        # Every project agent is a collaborator with an identity of its own — a user
        # row under `agent_instance_handle(id)`, which is what its roster seats name.
        # `ensure_identity` runs on create, so this only reaches agents created before
        # it existed; and the migration that seated each room's former agent wrote
        # the seat's handle without the user row behind it, which this supplies.
        # Idempotent, and never blocks boot for the same reason as the seed above.
        try:
            async with async_session_factory() as session:
                service = AgentInstanceService(session)
                for instance in await AgentInstanceRepository(session).list_all():
                    await service.ensure_identity(instance)
                await session.commit()
        except Exception as exc:  # same rule as the seed above
            get_logger("cheesex.runtime").warning(
                "agent identity backfill skipped", reason=str(exc)[:120]
            )

        # Feedback triage ships with the product: its rule is installed here, on
        # every start, in the room the deployment names (`builtin_triage`).
        # Idempotent; a pause somebody set is kept. Never blocks boot: what kept it
        # from installing is the `feedback_triage` entry of the health report.
        try:
            async with async_session_factory() as session:
                await builtin_triage.install(session)
                await session.commit()
        except Exception as exc:  # same rule as the seed above
            get_logger("cheesex.runtime").warning(
                "feedback triage install skipped", reason=str(exc)[:120]
            )

    set_domain_checks(
        {
            "feedback_announce": feedback_announce.health,
            "feedback_triage": lambda: builtin_triage.health(async_session_factory),
        }
    )

    # The `cheese` CLI is now staged into each topic's session dir from THIS
    # build (ws.session_dir) instead of an operator-maintained host checkout. A
    # box still setting the retired var is the exact configuration that served a
    # months-old CLI to every agent, so say so instead of ignoring it silently.
    if settings.sandbox_shim_host_dir.strip():
        get_logger("cheesex.runtime").warning(
            "sandbox_shim_host_dir_retired",
            value=settings.sandbox_shim_host_dir.strip(),
            detail=(
                "SANDBOX_SHIM_HOST_DIR is no longer used to mount the cheese CLI "
                "(it is staged per-topic from this backend build). Remove it from "
                "the box .env — a checkout there is no longer kept in sync."
            ),
        )

    # #370 step 2 flattened the platform routes, so the in-container `cheese`
    # CLI's base is now the app root. A box still carrying the old `…/api` value
    # keeps working — `settings.agent_api_base()` strips it — but say so, because
    # the failure it would otherwise cause is invisible: every platform action
    # 404s and the turn just looks like an agent that chose not to use its tools.
    if settings.sandbox_api_base.rstrip("/").endswith("/api"):
        get_logger("cheesex.runtime").warning(
            "sandbox_api_base_has_stale_api_suffix",
            value=settings.sandbox_api_base,
            detail=(
                "SANDBOX_API_BASE still ends in /api. The platform routes no "
                "longer carry that prefix, so the value is being normalised to "
                "the app root. Drop the /api from the box .env."
            ),
        )

    # The running work — sessions to listen to, turns to watch, sweeps on a
    # clock — belongs to one backend process at a time (`app.core.ownership`).
    # During a rollout this one starts while the previous one still has it, so
    # it serves requests at once but takes the work over only when the lock is
    # released to it; a turn asked for in the meantime waits for that.
    jobs: list[background.PeriodicRunner] = []
    forge_events: list[asyncio.Task] = []
    # Once this process has held the lock, it has sessions to hand back on the
    # way out — even if it has since lost the lock (`keep_holding`).
    held_the_work: list[asyncio.Task] = []
    ownership = get_ownership()
    get_work_runner().hold_turns()
    get_work_runner().own_sessions(False)

    # The jobs are built once per process and started in two places: the ones the
    # ownership lock still guards start with the lock, below (`taken_over`), and
    # the ones that have left it start at boot, beside it. A job leaving the lock
    # is one flag per PR (迁移顺序 3e) — `core/job_runs.py` holds the tick lease
    # that then keeps a job scheduled on every process from running a tick twice.
    jobs[:] = periodic_jobs(
        chat=get_chat_service(),
        machines=CloudPoolSweeper(async_session_factory).sweep,
        sandboxes=SandboxSweeper(
            async_session_factory,
            recovering=lambda conversation: (
                get_chat_service().replaying(conversation) is not None
            ),
        ).sweep,
        compute=ComputeMeterSweeper(async_session_factory).sweep,
        sessions=async_session_factory,
        get_runner=get_work_runner,
        assistants=lambda: (get_session_host(), get_consumptions()),
    )
    runs = JobRuns(async_session_factory)

    def job_health() -> dict:
        return background.periodic_health(jobs, owns_work=ownership.held)

    set_periodic_health(job_health)
    watching_jobs = asyncio.create_task(
        background.watch_periodic_jobs(job_health), name="periodic job health"
    )

    async def start_jobs(
        *, owner_only: bool, include_orphan_sweep: bool = True
    ) -> None:
        """Start this process's share of the jobs, each with the time it last ran
        so one that is already overdue runs at once (`PeriodicRunner.start`)."""
        mine = [
            job
            for job in jobs
            if job.owner_only is owner_only
            and (include_orphan_sweep or job.name != "orphan sweep")
        ]
        try:
            last_runs = await runs.load(
                [job.name for job in mine if job.interval_seconds > 0],
                datetime.now(UTC),
            )
        except Exception:  # never block startup; jobs wait one interval
            get_logger("cheesex.runtime").exception("periodic job runs unreadable")
            last_runs = {}
        for job in mine:
            job.start(runs, last_runs.get(job.name))

    async def flush_held_errors() -> None:
        """Keep the summaries this process's `intake` is still holding, full
        window or not (迁移顺序 2e).

        The `backend error flush` job closes a burst window on a clock, and only
        once it has filled 300 s. Whatever this process collected in its last
        minutes is nobody else's: the next process holds its own windows, never
        this one's. So it is flushed on the way out — at the handover, and again
        at the last moment of this process's life, because the drain in between
        keeps serving requests.
        """
        try:
            await backend_log.flush_all()
        except Exception:  # never block handing over
            get_logger("cheesex.runtime").exception("backend error flush failed")

    async def take_over() -> None:
        await ownership.acquire()
        held_the_work.append(
            asyncio.create_task(keep_holding(ownership), name="owner lock watch")
        )
        get_work_runner().own_sessions(True)
        try:
            await taken_over()
        finally:
            # Turns start even if some step of the takeover failed, which it
            # logged.
            get_work_runner().start_turns()

    async def taken_over() -> None:
        try:
            recovered = await get_chat_service().recover_sessions()
            if recovered:
                get_logger("cheesex.runtime").info(
                    "hook_subscriptions_recovered", sessions=recovered
                )
        except DeviceOffline as exc:
            # Nothing to recover on a machine that is not there, and nothing to fix
            # either: it comes back and reconnects, and `recover_business_state`
            # runs this again for it. Reported as an error it was 9 alerts on the
            # channel's first day, every one of them a laptop that was closed.
            get_logger("cheesex.runtime").warning(
                "hook subscriptions not recovered: device offline", device=exc.device_id
            )
        except Exception:  # never block startup
            get_logger("cheesex.runtime").exception("hook subscription recovery failed")

        # A turn asked for while this process was waiting starts now, against
        # the sessions and turns it has just taken over. Each room's replay of
        # its backlog goes on meanwhile, and only that room's next turn waits
        # for it (`AgentWorkRunner._wait_for_replay`).
        get_work_runner().start_turns()
        # Recovery protects only the conversations still replaying. Maintenance
        # starts even when one runner cannot be reached; the orphan and idle
        # sweeps leave that conversation alone until its history is read.
        await start_jobs(owner_only=True, include_orphan_sweep=False)

        try:
            n = await get_work_runner().resume_orphans(get_chat_service())
            if n:
                get_logger("cheesex.runtime").info("orphan_sweep", resumed=n)
        except Exception:  # never block startup
            get_logger("cheesex.runtime").exception("orphan sweep failed")

        # Startup coalesces every age for a seat; the periodic pass only sees
        # older turns. It starts after that first pass so it cannot split the
        # seat's recovery into two prompts. Other maintenance is already up.
        await start_jobs(owner_only=True)

        try:
            n = await get_work_runner().resume_lost_messages(
                get_chat_service(), source="startup"
            )
            if n:
                get_logger("cheesex.runtime").info("lost_messages_resumed", turns=n)
        except Exception:  # never block startup
            get_logger("cheesex.runtime").exception("lost message sweep failed")

        # Check past-deadline gates at takeover as well as on the periodic
        # clock: a redeploy loses the in-memory runner, and a pending card
        # otherwise keeps its topic from filing another card.
        try:
            chat = get_chat_service()
            swept = await sweep_abandoned_gates(
                chat.session_factory,
                nudge_factory=gate_nudge_factory(
                    chat=chat,
                    sessions=chat.session_factory,
                    get_runner=get_work_runner,
                ),
            )
            if swept["condemned"] or swept["errors"]:
                get_logger("cheesex.runtime").info(
                    "gate_sweep_startup",
                    condemned=len(swept["condemned"]),
                    errors=swept["errors"],
                )
        except Exception:  # never block startup
            get_logger("cheesex.runtime").exception("startup gate sweep failed")

        # 卡片是在补记「谁在 GitHub 上合的」这项之前合并的：上线时补一次项目
        # 总览还显示的那 14 天，之后正常轮询看到合并就记。一次，不是定时任务。
        try:
            # deferred-import: startup cost
            from app.domain.review import pr_poll

            background.spawn(
                pr_poll.backfill_missing_merge_actors(get_chat_service()),
                name="merge actor backfill",
            )
        except Exception:  # never block startup
            get_logger("cheesex.runtime").exception("merge actor backfill failed")

        background.spawn(
            sweep_retired_storage(async_session_factory, checkpoint=checkpoint_room),
            name="cleanup startup recovery",
        )
        if settings.forge_event_relay_url:
            # The relay's collaborators: wired here, not at module level, so a
            # deployment that runs no relay pays nothing for them.
            from app.domain.agent.announce import (  # deferred-import: startup cost
                announce,
            )

            # deferred-import: startup cost
            from app.domain.agent_instance.adapters import task_teammate
            from app.domain.delivery.agent import (  # deferred-import: startup cost
                dispatch_pending,
                record_seat_instruction,
                record_task_instruction,
            )
            from app.domain.delivery.ledger import (  # deferred-import: startup cost
                settle_card,
            )
            from app.domain.machine import (  # deferred-import: startup cost
                hand_in,
            )
            from app.domain.review.events import (  # deferred-import: startup cost
                listen,
            )

            chat = get_chat_service()

            async def pump_pending() -> object:
                return await dispatch_pending(
                    chat.session_factory, chat=chat, runner=chat.work_runner
                )

            forge_events.append(
                asyncio.create_task(
                    listen(
                        chat,
                        async_session_factory,
                        announce,
                        settle_card=settle_card,
                        record_instruction=record_task_instruction,
                        record_seat=record_seat_instruction,
                        dispatch_pending=pump_pending,
                        task_teammate=task_teammate,
                        uncommitted=hand_in.uncommitted,
                    ),
                    name="forge events",
                )
            )

    # A pool process never runs the work: it does not queue for the lock, and
    # nothing it holds is anyone's to take over.
    taking_over = asyncio.create_task(
        take_over() if not pool else asyncio.sleep(0),
        name="take over running work",
    )

    # The jobs no longer behind the ownership lock run on every process, so they
    # start at boot rather than when the lock arrives: that, and not the lock, is
    # what leaves no gap in them across a handover. None today — 迁移顺序 3e
    # flips them one at a time — so this is still the empty case.
    background.spawn(
        start_jobs(owner_only=False), name="scheduled jobs beside the lock"
    )

    # Questions asked of sessions are read by whichever process holds each
    # one's lease, not by the one that owns the running work: this process
    # takes up the ones nobody reads from its start, and on its way out gives
    # its own up first, for the next process to take at once.
    reading_questions = asyncio.create_task(
        get_consumptions().run() if not pool else asyncio.sleep(0),
        name="questions nobody reads",
    )
    # 学情分析那两页的推送口（`space/learning_live.py`）：domain 不认识 broker，
    # 这里把本进程的 `publish` 装给它。pool 进程装的是转发版（RelayBroker），帧经
    # Valkey 到实时进程的 broker，再发给页面。
    learning_live.install(get_broker().publish)
    # A computer kept connected only for an environment placed on it is let
    # go once a commit lets that environment go (`environment/released.py`):
    # the domains that release environments cannot reach the device hub.
    owner_login.let_go_when_environments_released(device_hub)
    # What pool processes publish reaches the room sockets through this
    # process's broker (`realtime/relay.py`).
    relaying = asyncio.create_task(
        relay_into(get_broker()) if not pool else asyncio.sleep(0),
        name="broker relay from the api pool",
    )

    # FastAPI builds the OpenAPI document, and with it every included route's
    # dependencies and validators, the first time a request needs them, then
    # keeps them. That is ~1.3 s of pure Python, and a new process used to pay
    # it on the event loop inside its first requests: each blue-green switch on
    # dev logged an `event loop stalled` there. It is done here, before this
    # process takes a request. A thread would not help, since the work holds the
    # GIL; and it runs before the lag watchdog starts, so startup work is not
    # reported as a stall of the requests it never delayed.
    application.openapi()

    background.spawn(watch_loop_lag(), name="event loop lag")
    # Where the loop was each time it stalled for more than a tenth of a
    # second, for the performance page (`core/loop_stalls.py`).
    background.spawn(watch_loop_stalls(), name="event loop stalls")
    # 网卡吞吐与本进程 HTTP 字节数。两者都是**进程内存**里的速率环（见
    # `core/net_io.py` 的模块 docstring：上行含计量代理到 LLM 的出向流量，
    # 不只是「我们用户的流量」），重启即清零。
    background.spawn(watch_net_io(), name="net io")
    background.spawn(watch_api_io(), name="api io")

    # What the platform pool offers is the gateway's answer, kept warm here so
    # that asking for it never becomes a network call on the path that starts a
    # turn. Until the first pass lands the catalogue serves its floor.
    background.spawn(
        gateway_catalog.keep_fresh(get_llm_gateway()),
        name="gateway model catalogue",
    )

    async def hand_over() -> None:
        # Hand the running work to the next process, in the order that lets
        # it pick every turn up where it stands: no new turn starts here;
        # the prompts on their way out arrive; the sessions stop being read
        # here before anyone else reads them; only then is the lock let go.
        get_work_runner().hold_turns()
        get_work_runner().own_sessions(False)
        # Browsers watching rooms through this process go to the next one now,
        # rather than when app-router lets them go (`core/ws_handover.py`).
        await business_sockets.end_all()
        taking_over.cancel()
        await asyncio.gather(taking_over, return_exceptions=True)
        for watch in held_the_work:
            watch.cancel()
        await asyncio.gather(*held_the_work, return_exceptions=True)
        if held_the_work:
            handover_started = time.monotonic()
            undelivered = await get_work_runner().settle_deliveries(
                settings.handover_timeout_s
            )
            if undelivered:
                get_logger("cheesex.runtime").warning(
                    "handing over turns whose prompt never arrived",
                    turns=sorted(undelivered),
                )
            await get_chat_service().stop_listening(
                max(
                    0.0,
                    settings.handover_timeout_s - (time.monotonic() - handover_started),
                )
            )
            await get_work_runner().let_go()
        for task in forge_events:
            task.cancel()
        await asyncio.gather(*forge_events, return_exceptions=True)
        # Before the jobs stop, because `backend error flush` is the only thing
        # that would have closed this process's windows, and it is going away.
        await flush_held_errors()
        # Only the lock's share of them: a job that has left the lock is not the
        # lock's to give away, and it keeps ticking here until the process goes
        # (`start_jobs`).
        for job in reversed([job for job in jobs if job.owner_only]):
            await job.stop()
        await ownership.release()

    handing_over: list[asyncio.Task] = []

    def hand_over_once() -> asyncio.Task:
        if not handing_over:
            handing_over.append(
                asyncio.create_task(hand_over(), name="hand over running work")
            )
        return handing_over[0]

    # A rollout moves traffic to the next backend about 30 s before it stops
    # this one, so the requests already here can finish. The running work does
    # not wait for that: at the switch `deploy-docker.sh` sends SIGUSR1, and
    # this process hands the work over while it goes on answering what it
    # still has. Moved only at stop, every new turn on the next backend waited
    # out the drain — on dev on 2026-10-04, a message sent in that window
    # waited 40 s (median) for its turn to start, against 0.2 s outside it.
    def on_handover_signal() -> None:
        get_logger("cheesex.runtime").info(
            "asked to hand the running work over; still serving requests"
        )
        hand_over_once()

    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGUSR1, on_handover_signal)
        listening_for_handover = True
    except (RuntimeError, ValueError):
        # Off the main thread — the test client runs the app there, and only a
        # process's main thread can take a signal. The work still moves at stop.
        # asyncio says so with RuntimeError, uvloop with ValueError.
        listening_for_handover = False

    async with (
        reuse_preview_owner_connections(),
        reuse_connections(),
        reuse_s3_connections(),
        reuse_forge_connections(),
    ):
        # The warm-ups above loaded the object store's SDK models after the
        # import-time freeze; freeze them too, once, before serving
        # (`core/startup_freeze.py`).
        freeze_after_startup()
        # And let the middle generation fill before it is promoted, so full
        # collections — which walk the whole live heap with the loop held — run
        # less often (`core/gc_tuning.py` says how much, and why).
        tune_after_startup()
        try:
            yield
        finally:
            await close_market_connections()
            watching_jobs.cancel()
            await asyncio.gather(watching_jobs, return_exceptions=True)
            set_periodic_health(None)
            set_domain_checks({})
            reading_questions.cancel()
            relaying.cancel()
            await asyncio.gather(reading_questions, relaying, return_exceptions=True)
            await get_consumptions().let_go()
            await hand_over_once()
            # The backend serves through its drain, so requests since the
            # handover can have opened windows nobody else can flush: this is
            # the last moment they exist.
            await flush_held_errors()
            if listening_for_handover:
                loop.remove_signal_handler(signal.SIGUSR1)
            if hasattr(hub_runtime, "close"):
                await hub_runtime.close()


# Route modules that failed to import this boot. Owned by app/core/route_mounting
# and re-exported on this module for callers that already read it off here. Read
# by the `routes` check in app/core/health.py, which makes /readyz answer
# 503 — so a partially mounted build fails the rollout gate instead of taking
# traffic quietly.


def _discover_routers(application: FastAPI) -> list[str]:
    """Include every ``APIRouter`` defined at module level in any route module.
    Resilient: a module that fails to import is skipped rather than breaking the
    whole app. A module may export more than one router."""
    loaded: list[str] = []
    seen: set[int] = set()
    FAILED_ROUTE_MODULES.clear()
    for module_info in pkgutil.iter_modules(routes_pkg.__path__):
        if (
            module_info.name == "app_preview"
            and settings.preview_connection_mode == "owner"
        ):
            continue
        name = f"{routes_pkg.__name__}.{module_info.name}"
        try:
            module = importlib.import_module(name)
        except Exception:  # pragma: no cover - guards parallel/dev breakage
            # LOUD on purpose: a silently skipped module drops its whole router,
            # which once removed /sandbox/hooks (every agent event 404'd) because
            # an unrelated module-level file read failed in the image.
            logging.getLogger("app.startup").exception(
                "route module %s failed to import — its routes are NOT mounted", name
            )
            FAILED_ROUTE_MODULES.append(name)
            # Outside production, refuse to start. A skipped module leaves the
            # service reporting healthy while a whole group of endpoints answers
            # 404, and the only symptom reaches the CALLER — so a typo can ship.
            # Production keeps the resilience (one bad module must not take the
            # whole app down) and surfaces the damage through /readyz instead:
            # a release with a dead module never takes traffic, and one already
            # serving stays up but reads unready.
            if settings.environment != "production":
                raise
            continue
        for attr, value in vars(module).items():
            if isinstance(value, APIRouter) and id(value) not in seen:
                application.include_router(value)
                seen.add(id(value))
                loaded.append(f"{module_info.name}.{attr}")
    return loaded


# Where this app hangs off the origin a caller can actually reach. The frontend
# image's nginx owns the public origin and forwards the API with
# `location /api/ { proxy_pass http://backend:8081/; }` — the trailing slash makes
# it strip exactly this one segment — so a route's own path is never a URL anybody
# can send. Publishing it as an OpenAPI server is what makes the schema
# self-addressing: server + path is the URL, and since #370 retired the 2.0
# routers' own prefix that composition is the same one shape for every route.
#
# Left unset, the schema advertised bare backend paths, and a caller who followed
# them got no error worth the name: measured 2026-08-12, of the 135 paths under
# the 2.0 prefix, 128 answered 404 and 7 reached a DIFFERENT 1.0 route that
# answered as if the call were its own — 10 endpoints at method+path granularity.
# The exact collision set is recomputed and pinned by
# tests/contract/test_api_addressing_contract.py, so read the failure there, not
# these numbers, when the surface moves. Same convention as
# `settings.connector_public_base`, which already has to end in `/api` for the
# same reason. See docs/api-conventions.md.
API_GATEWAY_MOUNT = "/api"

app = FastAPI(
    title="CheeseX",
    # Before any route's own dependencies: a write whose route `seal` (end of
    # this module) did not admit is refused. See app/api/write_access.py.
    dependencies=[Depends(refuse_unsealed_writes)],
    version="0.1.0",
    lifespan=lifespan,
    # FastAPI's own /openapi.json, /docs and /redoc answer anyone. The document
    # is served again, to signed-in callers only, by
    # app/api/routes/openapi_document.py; the two HTML pages stay off.
    openapi_url=None,
    docs_url=None,
    redoc_url=None,
    # A trailing slash is a 404, never a redirect — because behind this gateway a
    # slash-redirect cannot be made correct. Starlette answers an unmatched
    # `/topics/42/` with a 307 whose `Location` is ORIGIN-ABSOLUTE and built from
    # the path IT was handed — the stripped one — so the browser is sent to
    # `<origin>/topics/42`, which carries no `/api` and which the gateway does
    # not route here at all.
    #
    # Setting `root_path` does not repair it: Starlette stopped putting root_path
    # back on slash redirects in 0.35.0 (starlette#2514, still open). Measured on
    # the version we run — 1.3.1, with root_path="/api" explicitly set — the
    # Location is still `http://testserver/topics/42`. So turning the behaviour
    # off is the fix and not a workaround. No route declares a trailing slash, so
    # nothing canonical changes; only the extra-slash spelling stops being
    # silently accepted.
    redirect_slashes=False,
    servers=[
        {
            "url": API_GATEWAY_MOUNT,
            "description": "Through the app origin — browsers and external callers",
        },
        {
            "url": "/",
            "description": "Straight at the backend port, with no gateway in front",
        },
    ],
)

app.add_middleware(LogRefusedWebSockets)
app.add_middleware(EndBusinessSocketsAtHandover)

# One N+1 watch per request, across every session that request opens; logs only,
# never raises (app/core/query_watch.py).
install_query_watch(app)

# Inside CORS, so a refusal still carries the headers a cross-origin page needs
# to read it; inside `request_context`, so a 429 is in the access log like any
# other answer. Pure ASGI: see `app/core/request_limits.py`.
app.add_middleware(RequestLimits)

# Inside CORS for the same reason: a closed account's refusal must be readable.
app.add_middleware(ClosedAccountGuard)

# Inside CORS for the same reason: an open page built for an older API must be
# able to read that it is out of date (app/core/api_generation.py).
app.add_middleware(OutdatedClientGuard)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_exception_handlers(app)


_http_log = get_logger("http")

#: 没进路由表的那一类请求（404、扫描器、拼错的地址）共用的标签。
_UNMATCHED_ROUTE = "(unmatched)"


def _route_label(request: Request) -> str:
    """这一条请求算在**哪一条路由**上 —— 路径的模板，不是原始路径。

    这是这套指标里唯一容易做错的地方，而且错起来很安静：原始路径里带 UUID，拿它当
    标签，等于给每一条反馈、每一个项目各建一条时间序列 —— 基数随数据长，而直方图是
    **永久**留在进程内存里的。`/metrics` 会变成一份读不完、也画不出来的东西。

    Starlette 把匹配到的路由挂在 `scope["route"]` 上，中间件在 `call_next` 之后能读到
    （路由匹配发生在它里面）。路由模板来自路由表，所以这一支**天然有界**。

    读不到时**不许退回原始路径**：404 那一支看着也能折，其实折不住 —— 只有 UUID 和
    纯数字的段会被折成 `{id}`，`/random-word/inspect.php` 这种原样留着。而 404 的路
    径**是请求方随手写的**（扫描器、爬虫、别人拼错的链接），于是标签空间由外部输入
    决定，还是那条老路：内存里的时间序列随外面的请求长。退回一个常量，这一支就只剩
    一条序列，它出现在「最慢的路由」里也照样说明问题（404 慢是真慢）。
    """
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str) and path:
        return path
    return _UNMATCHED_ROUTE


@app.middleware("http")
async def request_context(request: Request, call_next: Callable):  # type: ignore[type-arg]
    """Correlation + timing for every request: bind request_id (respecting an
    incoming X-Request-ID) to the async context, echo it back, log the duration.
    contextvars are task-local, so concurrent requests never bleed ids."""
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    bind_context(req=rid)
    # 也在 scope 上留一份：报错上报那一层在这个中间件**外面**，轮到它时这里的
    # `clear_context("req")` 已经跑过了，contextvar 读不到；scope 上的 state 活得比
    # 那次清理久（下面读 `auth_user_id` 用的是同一条路）。
    request.state.request_id = rid
    t0 = time.perf_counter()
    # **探针不算**。`/health`、`/metrics`、`/readyz`、`/healthz` 是基础设施在按固定
    # 间隔敲的门，不是用户流量：把它们算进来，`/metrics` 会稳坐调用次数第一名、把真正
    # 的路由挤下去，「当前正在处理的请求数」也会恒 ≥1（读它的那一次自己就在里面），
    # 而容器的 healthcheck 每 15 秒一次的 `/readyz` 会稳坐榜首——真实端点一秒也没被叫
    # 过，看板上却看着比谁都忙。这一条和下面日志里的探针例外是同一个判断。
    path_now = request.url.path
    probe = (
        path_now == "/metrics"
        or path_now == "/health"
        or path_now.startswith("/health/")
        or path_now == "/readyz"
        or path_now == "/healthz"
    )
    if not probe:
        # 正在处理的请求数。**必须在 `call_next` 外面一进一出**，而且走 `finally`
        # —— 异常路径上不 `dec` 的话，这个数会随每一次失败往上爬，最后变成一个只增
        # 不减的假数（而它正是「现在平台忙不忙」那一格）。
        active_requests.inc()
    try:
        response = await call_next(request)
    except Exception:
        _http_log.exception(
            "request failed", method=request.method, path=request.url.path
        )
        # 异常路径也要入账：一个抛出去的处理器就是一次 5xx。不记的话，恰好是
        # 最该被看见的那一类请求在看板上留不下痕迹。**不吞异常** ——
        # `report_unhandled_to_room` 依赖原始异常。
        if not probe:
            route_metrics.record(
                request.method,
                _route_label(request),
                None,
                round((time.perf_counter() - t0) * 1000, 1),
                minute=int(time.time() // 60),
            )
        raise
    finally:
        if not probe:
            active_requests.dec()
        clear_context("req")
    elapsed = time.perf_counter() - t0
    ms = round(elapsed * 1000, 1)
    # 按路由记一笔。**标签只取 method / 路由模板 / 状态码**，理由见 `_route_label`。
    # 这两个指标在 `core/metrics.py` 里定义了很久、却一处调用都没有 —— `/metrics`
    # 一直返回一份恒为 0 的表。接上它们就是这一行。
    if not probe:
        route_label = _route_label(request)
        labels = {
            "method": request.method,
            "route": route_label,
            "status": str(response.status_code),
        }
        registry.counter("http_requests_total", labels).inc()
        registry.histogram(
            "http_request_duration_seconds",
            labels,
            buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0],
        ).observe(elapsed)
        # 看板的路由表读的是这一份（按 (method, 路由模板) 一行，状态码是属性
        # 不是身份）；上面那个直方图按状态码裂成三行，看板没法把它当端点读。
        route_metrics.record(
            request.method,
            route_label,
            response.status_code,
            ms,
            minute=int(time.time() // 60),
        )
        # 本进程的 HTTP 载荷字节数（上/下行的「api」那一面）。
        cl = request.headers.get("content-length")
        if cl and cl.isdigit():
            net_io.note_http_bytes(request_body=int(cl))
        cl_out = response.headers.get("content-length")
        if cl_out and cl_out.isdigit():
            net_io.note_http_bytes(response_body=int(cl_out))
    # WS upgrades and health probes are logged by their own layers; skip noise.
    # `/readyz` and `/healthz` are the same knock as `/health`, one healthcheck
    # interval apart — a line every 15 seconds is the loudest thing in the log.
    if request.url.path not in ("/health", "/readyz", "/healthz"):
        # Who and from where, when known. `auth_user_id` is set by
        # get_auth_user (request.state rides scope, so it survives the
        # middleware task boundary). `client` is the address uvicorn resolved
        # through the proxies FORWARDED_ALLOW_IPS trusts — the one sessions and
        # audits record. The raw X-Forwarded-For rides along as `xff`: its
        # left part is whatever the client wrote, kept for forensics only.
        # `host` tells apart the domains that share this backend.
        who: dict[str, object] = {}
        user_id = request.scope.get("state", {}).get("auth_user_id")
        if user_id is not None:
            who["user"] = user_id
        if request.client:
            who["client"] = request.client.host
        xff = request.headers.get("x-forwarded-for")
        if xff:
            who["xff"] = xff
        host = request.headers.get("host")
        if host:
            who["host"] = host
        ua = request.headers.get("user-agent")
        if ua:
            who["ua"] = ua
        # `bytes` = what we DECLARED (Content-Length), not what reached the
        # client — this line is emitted before the body hits the wire. Pair it
        # with ResponseIntegrityAudit's warnings to tell "we promised 269KB and
        # sent 269KB" apart from "we promised 269KB and the connection died at
        # 40KB", which is what an intermittent ERR_CONTENT_LENGTH_MISMATCH
        # needs answered.
        declared = response.headers.get("content-length")
        _http_log.info(
            "req",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            ms=ms,
            req=rid,
            **({"bytes": int(declared)} if declared and declared.isdigit() else {}),
            **who,
        )
    response.headers["X-Request-ID"] = rid
    # 服务器自己花了多久：从进这个中间件到处理器交回响应（流式响应的正文不在内）。
    # 浏览器开发者工具的 Timing 页会显示它，一个慢请求才分得清是慢在服务器还是
    # 慢在路上；只有总耗时的话，两者看起来一模一样。
    # Appended, not set: the query watch inside has put the database's share
    # (``db``) on the same response, and setting would drop it.
    response.headers.append("Server-Timing", f"app;dur={ms}")
    return response


# The two layers below are plain ASGI, not ``@app.middleware("http")``: a
# Starlette ``BaseHTTPMiddleware`` runs the route in a task of its own and relays
# its response through a memory stream, about half a millisecond on every
# request, and neither of these needs a ``Request`` or a ``Response`` to do its
# job. They sit exactly where the decorators put them (each one outside the
# layers added before it) and, like the decorators, touch only HTTP.
class CheeseTurnContext:
    """Stash the cheese turn id so blocks written by this request inherit it (R4)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        turn = Headers(scope=scope).get("x-cheese-turn")
        ctx = current_work_id.set(parse_work_id(turn))
        try:
            await self.app(scope, receive, send)
        finally:
            current_work_id.reset(ctx)


app.add_middleware(CheeseTurnContext)


class ReportUnhandledToRoom:
    """The push half of the backend-error channel (app.domain.backend_log).

    Registered last among the user middleware, so it sees anything that escapes:
    everything a route handles deliberately — BaseError, AppError, HTTPException,
    validation — has already become a response further in, which is exactly the
    cut we want. An expected 4xx is normal flow and is not an incident; only a
    genuine unhandled exception reaches this except.

    One layer does sit outside it — ResponseIntegrityAudit, added below — and
    that changes nothing here: the audit only counts bytes and re-raises what it
    catches untouched, so every unhandled exception still arrives.

    Only an exception raised before the response started is reported: that is
    all the ``@app.middleware("http")`` this replaces could see, since its
    ``call_next`` returned at the response's first frame and a body that failed
    later failed outside it.

    The exception is re-raised untouched: this reports, it does not swallow.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def watched(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, watched)
        except Exception as exc:
            path = URL(scope=scope).path
            # A failure inside the intake endpoint itself must not report into
            # the same channel (a broken intake would amplify every other error).
            #
            # The path compared here is the one THIS app was handed, not the one
            # a caller typed: the gateway forwards the public origin's `/api/`
            # with a trailing slash in nginx's `proxy_pass`, so
            # `/api/backend-errors` arrives as `/backend-errors` — the stripping
            # API_GATEWAY_MOUNT describes. Compared against the public spelling,
            # this guard never matched a request at all, so an exception raised
            # by the intake itself was reported straight back into the intake.
            if not started and path != "/backend-errors":
                await backend_log.report_request_failure(
                    exc,
                    method=scope["method"],
                    path=path,
                    # 这个请求自己在 `request_context` 里认下的 id（那层把它放在
                    # scope 上）。读入站头读到的是没人发过的值：浏览器不带
                    # X-Request-ID，于是每一条 5xx 都存成空 id —— 而这张表正是拿
                    # 来对人的。
                    request_id=scope.get("state", {}).get("request_id"),
                )
            raise


app.add_middleware(ReportUnhandledToRoom)


# Added LAST on purpose: Starlette builds the stack so the most recently added
# middleware is the OUTERMOST one, and this has to sit closest to the transport
# to count the bytes that actually leave the process. Inside a BaseHTTPMiddleware
# (which is what @app.middleware("http") builds) it would count the inner app's
# messages instead — which is exactly the number that already looks healthy when
# a response is truncated. It logs nothing on a healthy response — only when the
# body we declared and the body we sent differ.
app.add_middleware(ResponseIntegrityAudit)

# Content hosts must never reach platform APIs, including authentication routes.
from app.domain.site.hosting import SiteHostMiddleware  # noqa: E402

app.add_middleware(SiteHostMiddleware, platform=app)

# Outside the site host, which refuses every label of the domain but a project's.
from app.api.app_shell_host import AppShellHostMiddleware  # noqa: E402

app.add_middleware(AppShellHostMiddleware, platform=app)

from app.api.preview_host import PreviewHostMiddleware  # noqa: E402
from app.api.response import ok  # noqa: E402

app.add_middleware(PreviewHostMiddleware, platform=app)


loaded_routers = _discover_routers(app)


@app.get("/debug/turns")
async def debug_turns(_admin: PlatformAdminDep) -> dict:
    """可 debug: the last ~100 turns' lifecycle summaries (status, timings,
    tool counts, failure reasons) — read the state of the world without
    grepping logs.

    Platform admins only: a summary names the room, the person who started the
    turn and why it failed. The evals harness reads it too, signed in as an
    admin of its own throwaway backend."""
    # deferred-import: tests patch this name on app.api.deps
    from app.api.deps import get_work_runner

    return ok(get_work_runner().recent_work())


@app.get("/health")
async def health() -> dict:
    # deferred-import: tests patch this name on app.api.deps
    from app.api.deps import get_work_runner

    # active_turns lets a redeploy drain: wait until no agent turn is in flight
    # before restarting, so a deploy never kills 芝士 mid-work. version rides
    # along so a deploy check can confirm the running build in one call.
    return ok(
        {
            "status": "healthy",
            "active_turns": get_work_runner().active_work_count(),
            "version": settings.app_version,
        }
    )


@app.get("/version")
async def app_version() -> dict:
    """The running release, for the UI's 内测 version badge and for anything
    asking whether a commit is live. Public, unauthenticated — it exposes only
    commit shas. `badge` is the flag the frontend honours; the sha is always
    returned so a curl can check a deploy regardless of the badge. `build` is
    the commit the image was built from, older than `sha` when the release
    reused an unchanged image."""
    sha = settings.released_commit
    return ok(
        {
            "sha": sha,
            "short": sha[:7] if sha and sha != "dev" else sha,
            "build": settings.app_version,
            "badge": settings.show_version_badge,
        }
    )


# A backend that owns its device links answers its sandboxes' platform sockets
# itself; with a connection owner, the owner relays them here over HTTP.
if not settings.device_connection_url:
    machine_streams.serve(machine_relay.in_process(app))

# The platform's admins manage every space and team (app/core/policy.py): the
# policies cannot import the admin domain that knows who they are, so it is
# named to them here, at import, before any request is judged.
oversee_with(is_platform_admin)

# Last, once every route is mounted: refuse to start with a write route that
# does not say who may call it (app/api/write_access.py).
seal(app)

# Once every route is mounted: a request is matched against the routers that
# hold a route under its first path segment, not all of them in turn
# (app/core/route_index.py).
index_routes(app.router)

# Move the startup heap (modules, routers, settings, the pool) out of the
# collector's scan set, so every later gen-0/1 pass stops re-walking it.
# `scripts/perf-awaiting-me/probe_concurrency.py` measures the effect on the
# 20-concurrency burst. A frozen object is never collected, so this runs once
# per process, here at import, and not in `lifespan`: a process that starts the
# app more than once (the test suite enters it for every `client` test) froze
# whatever was alive at each start — that test's engines, pools and connections
# among them — and every such connection stayed open to Postgres until the
# process exited. Collecting first leaves only what is reachable to freeze.
gc.collect()
gc.freeze()
