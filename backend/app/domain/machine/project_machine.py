"""A project's shared execution environment: bringing it up, checking its status,
and resetting it to a clean state.

Every member editing official project files or opening a project-level terminal
shares one lightweight container/workspace (`ProjectEnvironment`), while each
person gets their own isolated PTY shells inside it (`runtime_terminal.py`,
keyed by `owner`). Single-person projects naturally get an isolated environment;
multi-person projects get a Replit-style shared live workspace over the
project's official checkout (`~/.cheese/checkout`), while heavy/parallel work
continues to use isolated task sandboxes (`task_machine`).

Resetting the project environment (`reset`) detaches and releases the current
sandbox home (so the idle sweep destroys the container cleanly and any messy
dependencies or stray build outputs are wiped), clears `ProjectEnvironment`,
and optionally starts bringing up a fresh environment immediately. Saved
project files live on the project's default branch and are checked out fresh on
bring-up (`cheese checkout`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.core.sentences import say
from app.domain.agent import execution
from app.domain.agent.device_hub import device_hub
from app.domain.agent.task_checkout import CHECKOUT_TIMEOUT_MS, NO_CHECKOUT
from app.domain.environment import services as environment_rows
from app.domain.environment.models import Environment, EnvironmentAttachment
from app.domain.identity.actor import Actor
from app.domain.machine import holder as holders
from app.domain.machine import session_work
from app.domain.machine.lease_claim import still_preparing
from app.domain.machine.services import HostPool
from app.domain.machine.task_machine import (
    BRING_UP_S,
    HOLD_RENEW_S,
    HOLD_S,
    ROUND_S,
    UNAVAILABLE,
    Status,
)
from app.domain.project.services import ProjectService
from app.domain.user.services import user_by_handle

logger = logging.getLogger(__name__)

_PROJECT_BRING_UPS: set[asyncio.Task[None]] = set()

_PROJECT_CHECKOUT_CMD = (
    "out=$(mktemp); err=$(mktemp); "
    'cheese checkout >"$out" 2>"$err"; code=$?; '
    'tail -n 1 "$out"; '
    'if [ "$code" -ne 0 ]; then cat "$err" >&2; fi; '
    'rm -f "$out" "$err"; exit "$code"'
)


async def _root_topic_id(db: AsyncSession, project_id: uuid.UUID) -> uuid.UUID:
    project = await ProjectService(db).get_or_404(project_id)
    if project.root_topic_id is None:
        raise NotFoundError(say("topicNotFound"))
    return project.root_topic_id


async def attach(
    db: AsyncSession, project_id: uuid.UUID, actor: Actor
) -> tuple[session_work.Attacher, uuid.UUID, uuid.UUID]:
    """Attach ``actor`` to the project's shared environment (`ProjectEnvironment`).
    Returns ``(attacher, environment_id, root_topic_id)``. Flushes; caller commits."""
    root_topic_id = await _root_topic_id(db, project_id)
    holder = await holders.look(db, root_topic_id)
    if holder is None:
        raise NotFoundError(say("topicNotFound"))
    await holder.require_use(db, actor)
    person = actor
    if person.user_id is None:
        user = await user_by_handle(db, actor.handle)
        if user is None:
            raise NotFoundError(say("projectNotFound"))
        person = replace(actor, user_id=user.id)
    attacher = session_work.Attacher.project_person(
        person,
        project_id,
        root_topic_id,
        await session_work.person_launch_values(db, root_topic_id),
    )
    environment_id = await session_work.attach_person(db, attacher)
    return attacher, environment_id, root_topic_id


async def prepare(
    db: AsyncSession, project_id: uuid.UUID, actor: Actor, *, hub=None
) -> bool:
    """Attach ``actor`` to the project's shared environment and start bringing
    its machine up in the background, unless a bring-up is already under way.
    Answers whether this call started it."""
    attacher, environment_id, root_topic_id = await attach(db, project_id, actor)
    now = datetime.now(UTC)
    started = await db.scalar(
        update(Environment)
        .where(
            Environment.id == environment_id,
            or_(
                Environment.preparing_until.is_(None),
                Environment.preparing_until <= now,
            ),
        )
        .values(preparing_until=now + timedelta(seconds=HOLD_S), failure=None)
        .returning(Environment.id)
    )
    await db.commit()
    if started is None:
        return False
    work = asyncio.create_task(
        _bring_up(
            db.bind,
            project_id,
            root_topic_id,
            attacher,
            environment_id,
            hub=hub,
        )
    )
    _PROJECT_BRING_UPS.add(work)
    work.add_done_callback(_PROJECT_BRING_UPS.discard)
    return True


async def status(db: AsyncSession, project_id: uuid.UUID) -> Status:
    """How far bringing the project's shared environment up has got."""
    environment = await environment_rows.environment_of_project(db, project_id)
    if environment is None:
        return Status(machine=None, failed=None)
    lease = (await environment_rows.view(db, environment.id)) or {}
    if (
        environment.preparing_until is not None
        and environment.preparing_until > datetime.now(UTC)
    ) or still_preparing(lease):
        return Status(machine="preparing", failed=None)
    if lease.get("kind") == "device" and lease.get("status", "ready") == "ready":
        return Status(machine="ready", failed=None)
    return Status(machine=None, failed=environment.failure)


async def reset(
    db: AsyncSession,
    project_id: uuid.UUID,
    actor: Actor,
    *,
    restart: bool = True,
    hub=None,
) -> tuple[bool, bool]:
    """Reset the project's shared environment to a clean state.

    Releases the current shared environment (stopping its executor best-effort,
    detaching its sandbox home for idle destruction, and clearing all person
    attachments on it), clears the `ProjectEnvironment` pointer, and when
    ``restart`` is True immediately starts bringing up a fresh environment.
    Returns ``(had_environment, preparing_started)``.
    """
    hub = hub or device_hub
    root_topic_id = await _root_topic_id(db, project_id)
    holder = await holders.lock_for_work(db, root_topic_id)
    await holder.require_use(db, actor)

    pointer = await environment_rows.project_pointer(db, project_id)
    old_id = pointer.environment_id
    old_lease: dict | None = None
    had_environment = old_id is not None

    if old_id is not None:
        old_lease = await environment_rows.view(db, old_id)
        left_host = await HostPool(db, hub=hub).leave(old_id)
        if left_host is not None:
            pointer.left_host_id = left_host.id
        pointer.environment_id = None
        await db.execute(
            delete(EnvironmentAttachment).where(
                EnvironmentAttachment.environment_id == old_id
            )
        )
        await db.flush()
        await environment_rows.forget_if_unused(db, old_id)

    await db.commit()

    # Best-effort stop of the old executor so open terminal sockets close
    # promptly instead of lingering until the idle sweep removes the home.
    if (
        old_lease is not None
        and old_lease.get("state")
        and old_lease.get("device_id")
        and hub.is_online(old_lease["device_id"])
    ):
        with contextlib.suppress(Exception):
            await execution.call(old_lease, "shutdown", {}, hub=hub, timeout=5)

    preparing = False
    if restart:
        preparing = await prepare(db, project_id, actor, hub=hub)
    return had_environment, preparing


async def _hold(bind, environment_id: uuid.UUID) -> None:
    while True:
        await asyncio.sleep(HOLD_RENEW_S)
        try:
            async with AsyncSession(bind, expire_on_commit=False) as db:
                await db.execute(
                    update(Environment)
                    .where(
                        Environment.id == environment_id,
                        Environment.preparing_until.is_not(None),
                    )
                    .values(
                        preparing_until=datetime.now(UTC) + timedelta(seconds=HOLD_S)
                    )
                )
                await db.commit()
        except Exception:
            logger.warning("could not renew the bring-up of %s", environment_id)


async def _never_gone() -> bool:
    return False


async def _bring_up(
    bind,
    project_id: uuid.UUID,
    root_topic_id: uuid.UUID,
    attacher: session_work.Attacher,
    environment_id: uuid.UUID,
    *,
    hub=None,
) -> None:
    failure = None
    holding = asyncio.ensure_future(_hold(bind, environment_id))
    try:
        deadline = time.monotonic() + BRING_UP_S
        async with AsyncSession(bind, expire_on_commit=False) as db:
            while True:
                outcome = await session_work.ensure(
                    db,
                    topic_id=root_topic_id,
                    attacher=attacher,
                    wait_s=ROUND_S,
                    gone=_never_gone,
                    hub=hub,
                    whole_check=True,
                )
                await db.commit()
                if "target" in outcome:
                    break
                if not outcome.get("preparing") or time.monotonic() >= deadline:
                    logger.warning(
                        "bringing project %s's shared environment up: %s",
                        project_id,
                        outcome.get("unavailable"),
                    )
                    failure = UNAVAILABLE
                    return
        assert attacher.actor is not None
        answer = await execution.call(
            outcome["target"],
            "invoke",
            {
                "id": f"project-checkout-{uuid.uuid4().hex}",
                "tool": "Bash",
                "args": {
                    "command": _PROJECT_CHECKOUT_CMD,
                    "timeout": CHECKOUT_TIMEOUT_MS,
                },
                "platform": True,
                "caller": {
                    "attachment": outcome["attachment"],
                    "conversation": str(root_topic_id),
                    "author": attacher.actor.handle,
                },
            },
            hub=hub,
            timeout=CHECKOUT_TIMEOUT_MS / 1000 + 30,
        )
        value = answer.get("value") or {}
        said = value.get("stdout") or answer.get("error") or ""
        failed = (
            answer.get("error")
            or value.get("backgroundTaskId")
            or said.startswith("Exit code")
        )
        if failed and not any(key in said for key in NO_CHECKOUT):
            logger.warning(
                "project %s's shared checkout failed: %s",
                project_id,
                said[-400:],
            )
            failure = UNAVAILABLE
    except Exception:
        logger.warning(
            "bringing project %s's shared environment up failed",
            project_id,
            exc_info=True,
        )
        failure = UNAVAILABLE
    finally:
        holding.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await holding
        async with AsyncSession(bind, expire_on_commit=False) as db:
            await db.execute(
                update(Environment)
                .where(Environment.id == environment_id)
                .values(preparing_until=None, failure=failure)
            )
            await db.commit()
