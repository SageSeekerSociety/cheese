"""Prepare unused machines and hand each to the host pool, with durable claim intent."""

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import SessionFactory
from app.core.errors import ValidationError
from app.core.sentences import say
from app.domain.agent.device_hub import device_hub
from app.domain.device.disconnect import disconnect_once_committed
from app.domain.device.models import DeviceRow
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.identity.services import IdentityService
from app.domain.machine import enrollment
from app.domain.machine.microcloud import MicroCloudClient, MicroCloudError
from app.domain.machine.models import (
    HOST_OWNER,
    AiStatus,
    CloudHost,
    MachineStatus,
    WarmMachine,
    sandbox_image_ready,
    warm_pool_target,
)
from app.domain.machine.repositories import CloudHostRepository
from app.domain.machine.supply import data_disk_gb, pick_offering
from app.domain.team.services import team_service

logger = logging.getLogger("cheese.machine.warm")
# A machine whose deletion failed five times may still be billed, so a pile of
# them stops replacement — but a couple of stale ones must not: counted as pool
# capacity, the two on dev in September held a size-2 pool at zero for 11 days.
# The pool replaces at most one machine per max age, so a provider whose deletes
# keep failing adds about one hidden machine an hour; this bounds that at three.
UNRESOLVED_CLEANUP_LIMIT = 3
# How long a deletion the provider accepted may go unconfirmed. A machine that
# is still there after it is not being deleted: it waits with the cleanups that
# failed, which hold no place in the pool and stop replacement once they pile up.
DELETION_CONFIRM_S = 15 * 60
# A failed cleanup whose error starts with this was set aside by a person
# (ownership unverified); the sweep never settles it on its own.
QUARANTINED_PREFIX = "Quarantined"
# How often a failed cleanup the provider still has is asked to delete again. A
# deletion can fail for a reason that passes: on 2026-10-06 MicroCloud could not
# reach Proxmox for seven hours, and two dev machines kept running for a week.
# One whose record points at another machine's guest is refused by MicroCloud.
CLEANUP_RETRY = timedelta(hours=1)
# One provider claim per reservation per process; a second claimer waits here,
# holding no database lock. One lock per machine ever claimed, so this stays small.
_claim_locks: dict[uuid.UUID, asyncio.Lock] = {}


# A provider that is down fails the same way on every sweep, one every few
# seconds, and each of those lines was an alert. The pool says when it starts
# failing and when it recovers, and in between once per this.
FAILING_REMINDER_S = 3600.0


class PoolHealth:
    """Whether this process's sweeps of the pool are failing, and since when."""

    def __init__(self) -> None:
        self.since: float | None = None
        self.said = 0.0

    def failed(self, reason: str, exc: BaseException | None = None) -> None:
        now = time.monotonic()
        if self.since is None:
            self.since = self.said = now
            logger.error("warm pool failing: %s", reason, exc_info=exc)
        elif now - self.said >= FAILING_REMINDER_S:
            self.said = now
            logger.error(
                "warm pool still failing after %ds: %s",
                now - self.since,
                reason,
                exc_info=exc,
            )

    def swept(self) -> None:
        if self.since is not None:
            logger.info("warm pool recovered after %ds", time.monotonic() - self.since)
            self.since = None


_health = PoolHealth()


async def sweep_warm_pool(
    sessions: SessionFactory, client: MicroCloudClient | None = None
) -> None:
    async with sessions() as session:
        service = WarmPoolService(session, client)
        if not service.client.configured:
            return
        try:
            swept = await service.sweep()
        except Exception as exc:  # said on change, not every sweep
            _health.failed(f"{type(exc).__name__}: {exc}", exc)
            return
        if swept:
            _health.failed(swept)
        else:
            _health.swept()


class WarmPoolService:
    def __init__(self, session: AsyncSession, client: MicroCloudClient | None = None):
        self.session = session
        self.client = client or MicroCloudClient()
        self.devices = sql_device_service(session)

    async def reserve(self, *, body: dict, home: dict | None) -> CloudHost | None:
        """Turn a ready warm machine into a host of the pool, with ``home`` on
        it if given. Called holding the pool lock; the claim at the provider
        runs after this commits."""
        candidates = (
            await self.session.scalars(
                select(WarmMachine)
                .where(WarmMachine.state == "ready")
                .order_by(WarmMachine.created_at)
            )
        ).all()
        for warm in candidates:
            assert warm.machine_id is not None  # Ready rows have a provider identity.
            if (
                not warm.device_id
                or warm.sandbox_disk_gb is None
                or not sandbox_image_ready(warm)
                or not device_hub.is_online(warm.device_id)
            ):
                continue
            if any(
                warm.create_request.get(key) != body.get(key)
                for key in (
                    "offeringId",
                    "cores",
                    "memoryMb",
                    "diskGb",
                    "user",
                    "aiMode",
                )
            ):
                continue
            if warm.created_at < datetime.now(UTC) - timedelta(
                seconds=settings.microcloud_warm_max_age_seconds
            ):
                continue
            warm = await self.session.scalar(
                select(WarmMachine)
                .where(WarmMachine.id == warm.id, WarmMachine.state == "ready")
                .with_for_update(skip_locked=True)
            )
            if warm is None:
                continue
            assert warm.machine_id is not None
            repo = CloudHostRepository(self.session)
            host = await repo.add(
                machine_id=warm.machine_id,
                customer_id=body["customerId"],
                account_id=body["accountId"],
                offering_id=body["offeringId"],
                hostname=warm.create_request["hostname"],
                login_user=body["user"],
                cores=body["cores"],
                memory_mb=body["memoryMb"],
                disk_gb=body["diskGb"],
                sandbox_disk_gb=warm.sandbox_disk_gb,
                sandbox_image=warm.sandbox_image,
                status=MachineStatus.starting,
                ip=warm.ip,
                ai_mode=body.get("aiMode", "none"),
                ai_status=AiStatus.provisioning,
                warm_claim_pending=True,
            )
            if home is not None:
                await repo.put_home(host.id, home)
            warm.state = "reserved"
            warm.attempts = 0
            warm.claimed_host_id = host.id
            await self.session.commit()
            await self.finish_claim(host)
            return host
        logger.info("warm pool miss")
        return None

    async def _claimable(self, host: CloudHost) -> WarmMachine | None:
        """The reservation this host still has to finish, locked."""
        return await self.session.scalar(
            select(WarmMachine)
            .where(
                WarmMachine.claimed_host_id == host.id,
                WarmMachine.state.in_(["reserved", "claim_failed"]),
            )
            .with_for_update()
            # The session keeps objects across commit; a locked read must
            # load the row again rather than hand back an earlier copy.
            .execution_options(populate_existing=True)
        )

    async def finish_claim(self, host: CloudHost) -> bool:
        """Claim the reserved machine at the provider for the platform's pool.

        The reservation row is the durable intent, so the provider call runs
        with no transaction open: this commits the session before the call and
        locks the pool again to record the answer. A lock held across the call
        would queue every other admission behind it with a pool connection
        each (dev outage of 2026-09-18). Callers that held locks take them
        again after this returns. A second claimer of the same machine in this
        process waits for the first; the provider's claim is idempotent by
        claimKey, so one in another process gets the same answer and the
        locked re-read records it once.
        """
        if not host.warm_claim_pending:
            return False
        # Let go of the caller's locks before waiting for another claimer: it
        # needs the pool lock to record its result.
        await self.session.commit()
        async with _claim_locks.setdefault(host.id, asyncio.Lock()):
            return await self._finish_claim(host)

    async def _finish_claim(self, host: CloudHost) -> bool:
        repo = CloudHostRepository(self.session)
        await repo.lock_pool()
        await self.session.refresh(host)
        warm = await self._claimable(host)
        if warm is None:
            await self.session.commit()
            return False
        assert warm.machine_id is not None
        if host.released_at is not None or host.status in {
            MachineStatus.deleted,
            MachineStatus.deleting,
        }:
            warm.state = "deleting"
            warm.attempts = 0
            await self.session.commit()
            return False
        if warm.state == "claim_failed":
            warm.state = "reserved"
            warm.attempts = 0
        warm_machine_id = warm.machine_id
        claim = {
            "claimKey": str(host.id),
            "customerId": host.customer_id,
            "accountId": host.account_id,
        }
        await self.session.commit()
        started = time.monotonic()
        # The host already counts in the pool. Keep it reserved on timeout and
        # retry this exact claim; claiming a second machine would leak the first.
        try:
            upstream = await self.client.claim_warm_machine(warm_machine_id, claim)
        except MicroCloudError as exc:
            await repo.lock_pool()
            await self.session.refresh(host)
            warm = await self._claimable(host)
            if warm is None:
                await self.session.commit()
                return False
            warm.attempts += 1
            warm.error = f"claim HTTP {exc.status}" if exc.status else "claim timeout"
            if warm.attempts >= 5 or exc.status in {400, 401, 403, 404}:
                # The host is then failed before enrollment, which the pool
                # gives up on and places its sessions again.
                warm.state = "claim_failed"
                host.status = MachineStatus.error
                host.enroll_error = warm.error
            await self.session.commit()
            logger.warning("warm claim pending host=%s status=%s", host.id, exc.status)
            return False
        await repo.lock_pool()
        await self.session.refresh(host)
        warm = await self._claimable(host)
        if warm is None:
            # Recorded by another claimer, or retired meanwhile.
            await self.session.commit()
            return False
        if host.released_at is not None or host.status in {
            MachineStatus.deleted,
            MachineStatus.deleting,
        }:
            # Released during the call: the sweep deletes it like any other.
            warm.state = "deleting"
            warm.attempts = 0
            await self.session.commit()
            return False
        device = await self.session.get(DeviceRow, warm.device_id)
        if device is None or device.supply != Supply.cloud:
            raise ValidationError(say("warmMachineLinkExpired"))
        owner = await IdentityService(self.session).ensure_agent_user(handle=HOST_OWNER)
        device.owner_user_id = owner.id
        host.device_id = warm.device_id
        host.warm_claim_pending = False
        host.enroll_error = None
        host.enrolled_at = warm.enrolled_at
        host.status = MachineStatus(upstream["status"])
        host.ai_status = AiStatus(upstream["aiStatus"])
        host.last_seen_at = datetime.now(UTC)
        warm.state = "claimed"
        warm.error = None
        await self.session.commit()
        logger.info(
            "warm claim complete host=%s duration_ms=%d",
            host.id,
            (time.monotonic() - started) * 1000,
        )
        return True

    async def sweep(self) -> str:
        """What keeps the pool from being replenished, or "" when nothing does.

        One sweep at a time is the ownership lock's doing: this runs as a
        periodic job of the process that owns the running work
        (`app.core.ownership`), which stops it before handing the work over. It
        takes no lock of its own because a lock held for the whole sweep is a
        database connection held through each machine's bootstrap, about a
        minute of SSH during which every request has one connection fewer;
        `_prepare` commits before the bootstrap starts.

        None of this runs with a fixed pool size (``models.warm_pool_target``):
        then the target is 0, so no machine is prepared, and the unused ones
        already there are deleted — a target of 0 has always meant that.
        """
        target = warm_pool_target()
        abandoned = (
            await self.session.scalars(
                select(WarmMachine)
                .where(
                    WarmMachine.state.in_(["reserved", "claim_failed"]),
                    WarmMachine.claimed_host_id.is_(None),
                )
                .with_for_update()
            )
        ).all()
        for row in abandoned:
            row.state = "deleting"
            row.attempts = 0
        await self.session.commit()
        pending = (
            await self.session.scalars(
                select(CloudHost)
                .join(WarmMachine, WarmMachine.claimed_host_id == CloudHost.id)
                .where(
                    or_(
                        WarmMachine.state == "reserved",
                        and_(
                            WarmMachine.state == "claim_failed",
                            CloudHost.released_at.is_not(None),
                        ),
                    )
                )
            )
        ).all()
        for host in pending:
            await self.finish_claim(host)
        rows = (
            await self.session.scalars(
                select(WarmMachine)
                .where(WarmMachine.state.in_(["preparing", "ready", "deleting"]))
                .order_by(WarmMachine.created_at)
            )
        ).all()
        for row in rows:
            # Reserve takes the same row lock; refresh after waiting for it.
            await self.session.refresh(row, with_for_update=True)
            if row.state not in {"preparing", "ready", "deleting"}:
                continue
            expired = row.created_at < datetime.now(UTC) - timedelta(
                seconds=settings.microcloud_warm_max_age_seconds
            )
            if expired or row.attempts >= 5 or row.state == "deleting" or not target:
                if row.state != "deleting":
                    row.attempts = 0
                    row.state = "deleting"
                await self.session.commit()
                try:
                    await self._delete(row)
                except MicroCloudError as exc:
                    row.attempts += 1
                    row.error = f"delete HTTP {exc.status}"
                    if row.attempts >= 5:
                        row.state = "cleanup_failed"
                    await self.session.commit()
                    logger.error(
                        "warm cleanup failed id=%s attempt=%s", row.id, row.attempts
                    )
                continue
            try:
                await self._prepare(row)
            except (MicroCloudError, enrollment.EnrollmentError) as exc:
                row.attempts += 1
                # SSH failures may contain bootstrap output. Do not persist it.
                row.error = type(exc).__name__
                logger.warning(
                    "warm preparation failed id=%s attempt=%d type=%s",
                    row.id,
                    row.attempts,
                    type(exc).__name__,
                )
            await self.session.commit()
        active = (
            await self.session.scalars(
                select(WarmMachine).where(
                    WarmMachine.state.in_(
                        [
                            "preparing",
                            "ready",
                            "deleting",
                            "reserved",
                            "claim_failed",
                        ]
                    )
                )
            )
        ).all()
        # Every sweep, not only one that would add a machine: a failed cleanup
        # may be a machine still running, and a full pool would never get here.
        unresolved = await self._settle_vanished_cleanups()
        if len(active) >= target:
            return ""
        if unresolved >= UNRESOLVED_CLEANUP_LIMIT:
            return (
                f"not replenished: {unresolved} machines failed cleanup and may "
                "still be billed; resolve them at the provider first"
            )
        await self._new()
        return ""

    async def _new(self) -> None:
        origin = settings.connector_public_base.rstrip("/")
        if not origin or "localhost" in origin or "127.0.0.1" in origin:
            raise ValidationError(
                "warm pool requires a reachable connector_public_base"
            )
        offering = await pick_offering(self.client)
        data_disk = data_disk_gb(offering)
        ref = "cheese-platform-warm-pool"
        customer = await self.client.find_customer(
            ref
        ) or await self.client.create_customer(ref)
        account = await self.client.find_account(customer["id"], "warm-pool")
        if account is None:
            account = await self.client.create_account(customer["id"], "warm-pool")
            if settings.microcloud_initial_funds > 0:
                await self.client.topup(
                    account["id"], settings.microcloud_initial_funds, remark=ref
                )
        key = uuid.uuid4()
        private, public = await enrollment.generate_keypair()
        body = {
            "customerId": customer["id"],
            "accountId": account["id"],
            "hostname": f"warm-{key.hex[:16]}",
            "warmPoolKey": str(key),
            "offeringId": int(offering["id"]),
            "user": settings.microcloud_login_user,
            "aiMode": "none",
            "sshPubkey": enrollment.combine_authorized_keys(
                public, settings.microcloud_operator_ssh_pubkey
            ),
        }
        for name, value in (
            ("cores", settings.microcloud_default_cores),
            ("memoryMb", settings.microcloud_default_memory_mb),
            ("diskGb", settings.microcloud_default_disk_gb),
        ):
            body[name] = max(
                int(offering[f"{name}Min"]), min(int(offering[f"{name}Max"]), value)
            )
        row = WarmMachine(
            id=key,
            create_request=body,
            bootstrap_key=private,
            sandbox_disk_gb=data_disk,
        )
        self.session.add(row)
        await self.session.commit()
        logger.info(
            "warm preparation scheduled id=%s offering=%s", key, body["offeringId"]
        )

    async def _prepare(self, row: WarmMachine) -> None:
        if row.machine_id is None:
            machine = await self.client.create_machine(row.create_request)
            row.machine_id = int(machine["id"])
            await self.session.commit()
        else:
            machine = await self.client.get_machine(row.machine_id)
        if machine is None:
            row.state = "deleting"
            return
        if machine.get("status") == "error":
            row.state = "deleting"
            return
        if machine.get("status") != "running":
            return
        ip = machine.get("ip")
        row.ip = ip
        if not ip:
            return
        if not row.enrolled_at:
            if not row.device_id:
                owner = await IdentityService(self.session).ensure_agent_user(
                    handle="cheese-warm-pool"
                )
                code = await self.devices.start(row.create_request["hostname"])
                device = await self.devices.approve(
                    code,
                    owner_user_id=owner.id,
                    team_id=(
                        await team_service(self.session).ensure_personal_team(owner.id)
                    ).id,
                    supply=Supply.cloud,
                    name=row.create_request["hostname"],
                )
                row.device_id = device.device_id
                await self.session.commit()
            device = await self.session.get(DeviceRow, row.device_id)
            assert device is not None
            assert row.bootstrap_key is not None
            device.cloud_control_private = settings.microcloud_direct_control
            token = await self.devices.bootstrap_token(device.device_id)
            await self.session.commit()
            script = enrollment.bootstrap_script(
                origin=settings.connector_public_base,
                token=token,
                device_id=device.device_id,
                sandbox_disk=True,
            )
            output = await enrollment.run_bootstrap(
                ip=ip,
                login_user=row.create_request["user"],
                private_key=row.bootstrap_key,
                script=script,
                sandboxes=True,
            )
            row.sandbox_disk_gb = enrollment.sandbox_disk_gb(output)
            row.sandbox_image = enrollment.sandbox_image.default_image()["reference"]
            row.enrolled_at = datetime.now(UTC)
            row.bootstrap_key = None
        if row.device_id and device_hub.is_online(row.device_id):
            row.state = "ready"
            row.error = None

    async def _delete(self, row: WarmMachine) -> None:
        # Recover an uncertain creation's ID before deleting its billed resource.
        if row.machine_id is None:
            created = await self.client.create_machine(row.create_request)
            row.machine_id = int(created["id"])
            await self.session.commit()
        try:
            await self.client.delete_machine(row.machine_id)
        except MicroCloudError as exc:
            if exc.status != 404:
                raise
        if await self.client.get_machine(row.machine_id) is not None:
            # Count accepted deletion until the provider confirms the machine gone.
            if row.updated_at < datetime.now(UTC) - timedelta(
                seconds=DELETION_CONFIRM_S
            ):
                row.state = "cleanup_failed"
                row.error = "provider kept the machine after deletion"
                logger.error(
                    "warm cleanup unconfirmed id=%s machine=%s",
                    row.id,
                    row.machine_id,
                )
            await self.session.commit()
            return
        await self._forget(row)

    async def _forget(self, row: WarmMachine) -> None:
        if row.device_id:
            device = await self.session.get(DeviceRow, row.device_id)
            if device is not None:
                await self.devices.delete_platform_provisioned(
                    row.device_id, actor_user_id=device.owner_user_id
                )
                disconnect_once_committed(self.session, device_hub, row.device_id)
        row.state = "deleted"
        row.bootstrap_key = None
        await self.session.commit()

    async def _settle_vanished_cleanups(self) -> int:
        """Close the failed cleanups the provider has since dropped; count the rest.

        A failed cleanup is kept because the machine may still be billed. Once
        MicroCloud no longer knows the machine there is nothing left to bill, and
        keeping the row would stop the pool for good, because nothing else ever
        looks at it again. One the provider still has is asked to delete it
        again once per ``CLEANUP_RETRY``, and a later sweep closes the row when
        the deletion has landed. A row a person set aside is left exactly as it
        is.
        """
        rows = (
            await self.session.scalars(
                select(WarmMachine).where(WarmMachine.state == "cleanup_failed")
            )
        ).all()
        unresolved = 0
        for row in rows:
            if row.machine_id is None or (row.error or "").startswith(
                QUARANTINED_PREFIX
            ):
                unresolved += 1
                continue
            try:
                vanished = await self.client.get_machine(row.machine_id) is None
            except MicroCloudError:
                unresolved += 1
                continue
            if vanished:
                logger.info(
                    "warm cleanup settled: provider no longer has machine=%s",
                    row.machine_id,
                )
                await self._forget(row)
                continue
            unresolved += 1
            if row.updated_at < datetime.now(UTC) - CLEANUP_RETRY:
                await self._delete_again(row)
        return unresolved

    async def _delete_again(self, row: WarmMachine) -> None:
        """Ask the provider once more to delete a failed cleanup's machine."""
        assert row.machine_id is not None
        try:
            await self.client.delete_machine(row.machine_id)
        except MicroCloudError as exc:
            row.error = f"delete retry HTTP {exc.status}"
            logger.warning(
                "warm cleanup retry refused machine=%s status=%s",
                row.machine_id,
                exc.status,
            )
        else:
            logger.info("warm cleanup retried machine=%s", row.machine_id)
        row.updated_at = datetime.now(UTC)
        await self.session.commit()
