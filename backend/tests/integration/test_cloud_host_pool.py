"""The platform's cloud host pool: where sessions' sandboxes land, and when
hosts come and go.

A host belongs to the platform. Sessions from any project are placed on any
host with a free slot; a warm machine is taken only when none has room, and a
host is created only when the warm pool is empty too. A host that carries no
session home is released after the idle hold, never while a session left work
on it that it did not push.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, event, select

from app.core.config import Settings, settings
from app.core.sentences import say
from app.domain.agent.device_hub import device_hub
from app.domain.agent_session.models import AgentSession
from app.domain.block.models import Block, BlockKind
from app.domain.device.models import DeviceRow
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.environment.models import Environment
from app.domain.identity.actor import Actor
from app.domain.identity.services import IdentityService
from app.domain.machine import enrollment, owner_reads, reaper, sandbox_images, services
from app.domain.machine.models import (
    HOST_OWNER,
    AiStatus,
    CloudHost,
    HostReading,
    MachineStatus,
    SandboxHome,
    WarmMachine,
)
from app.domain.machine.sandbox_images import image_for_session
from app.domain.machine.services import (
    CUSTOMER_REF,
    CloudKeepsFailing,
    CloudPoolFull,
    HostPool,
)
from app.domain.run_record.models import RunRecord
from app.domain.user.repositories import UserRepository
from tests.integration.conftest import post_project, session_auth_headers
from tests.microcloud import FakeMicroCloud
from tests.support.devices import enrollment_team
from tests.support.environments import change_environment, unplaced_environment
from tests.support.held_locks import MACHINE_TABLES, parked_on


class Case:
    def __init__(self, client, cloud, online):
        self.client = client
        self.cloud = cloud
        self.online = online
        self.projects: dict[str, dict] = {}
        #: The environment each seeded session works in: what the pool places.
        self.environments: dict[uuid.UUID, uuid.UUID] = {}

    def run(self, coroutine_fn):
        return self.client.portal.call(coroutine_fn)

    def room(
        self, owner: str, sessions: int, *, in_task: bool = False
    ) -> list[uuid.UUID]:
        """A project of ``owner``'s with one room, and that many agent sessions
        in it; returns the sessions. ``in_task``: the sessions work a task of
        the room, in the task's own conversation."""
        project = post_project(
            self.client, json={"name": f"{owner} project"}, owner=owner
        ).json()["data"]
        room = self.client.post(
            "/topics",
            json={"project_id": project["id"], "title": "Room"},
            headers=session_auth_headers(owner),
        ).json()["data"]["id"]
        conversation = room
        if in_task:
            conversation = self.client.post(
                f"/topics/{room}/tasks",
                json={"title": "Task"},
                headers=session_auth_headers(owner),
            ).json()["data"]["id"]

        async def seed():
            async with self.client.test_request_factory() as db:
                user = await UserRepository(db).get_by_handle(owner)
                rows = [
                    AgentSession(
                        conversation_id=uuid.UUID(conversation),
                        agent_handle=f"agent-{n}",
                        harness="claude-code",
                    )
                    for n in range(sessions)
                ]
                db.add_all(rows)
                await db.flush()
                for row in rows:
                    self.environments[row.id] = await unplaced_environment(db, row)
                await db.commit()
                self.projects[owner] = {
                    "id": uuid.UUID(project["id"]),
                    "room": uuid.UUID(room),
                    "conversation": uuid.UUID(conversation),
                    "actor": Actor(owner, user.id, "token"),
                }
                return [row.id for row in rows]

        return self.run(seed)

    def place(self, owner: str, session_id: uuid.UUID) -> uuid.UUID:
        async def go():
            async with self.client.test_request_factory() as db:
                host = await HostPool(db, self.cloud).place(
                    self.environments[session_id],
                    actor=self.projects[owner]["actor"],
                    resource_id=str(uuid.uuid4()),
                )
                await db.commit()
                return host.id

        return self.run(go)

    def up(self, host_id: uuid.UUID, device_id: str | None = None) -> str:
        """What the pool sweep finds once the host is running and its connector
        has dialled in."""
        device_id = device_id or f"dev-{host_id.hex[:8]}"

        async def go():
            async with self.client.test_request_factory() as db:
                host = await db.get(CloudHost, host_id)
                self.cloud.machines[host.machine_id].update(
                    status="running", aiStatus="disabled"
                )
                host.status = MachineStatus.running
                host.ai_status = AiStatus.disabled
                host.device_id = device_id
                host.enrolled_at = datetime.now(UTC)
                host.sandbox_image = enrollment.sandbox_image.default_image()[
                    "reference"
                ]
                host.last_seen_at = datetime.now(UTC)
                await db.commit()

        self.run(go)
        self.online.add(device_id)
        return device_id

    def works_on(self, session_id: uuid.UUID, device_id: str) -> None:
        """The session's tool calls run in its sandbox on that host."""

        async def go():
            async with self.client.test_request_factory() as db:
                placed = await db.get(Environment, self.environments[session_id])
                await change_environment(
                    db,
                    session_id,
                    {
                        "kind": "device",
                        "session_id": str(session_id),
                        "device_id": device_id,
                        "resource_id": placed.resource_id,
                        "room_resource_id": placed.room_resource_id,
                        "status": "ready",
                    },
                )
                await db.commit()

        self.run(go)

    def host(self, host_id: uuid.UUID) -> CloudHost:
        async def go():
            async with self.client.test_request_factory() as db:
                return await db.get(CloudHost, host_id)

        return self.run(go)

    def pool(self, method: str, *args, **kwargs):
        async def go():
            async with self.client.test_request_factory() as db:
                result = await getattr(HostPool(db, self.cloud), method)(
                    *args, **kwargs
                )
                await db.commit()
                return result

        return self.run(go)

    def room_lines(self, owner: str, where: str = "room") -> list[str]:
        async def go():
            async with self.client.test_request_factory() as db:
                rows = await db.scalars(
                    select(RunRecord.content)
                    .where(
                        RunRecord.conversation_id == self.projects[owner][where],
                        RunRecord.kind.in_(["cloud_startup", "cloud_provisioning"]),
                    )
                    .order_by(RunRecord.created_at)
                )
                return list(rows)

        return self.run(go)

    def said(self, owner: str) -> list[str]:
        """What the platform said in the room's conversation about its
        sandboxes: what a person there has to know."""

        async def go():
            async with self.client.test_request_factory() as db:
                rows = await db.scalars(
                    select(Block.content)
                    .where(
                        Block.conversation_id == self.projects[owner]["room"],
                        Block.kind == BlockKind.event,
                        Block.meta["event_type"].as_string() == "cloud_startup",
                    )
                    .order_by(Block.created_at)
                )
                return list(rows)

        return self.run(go)


@pytest.fixture
def pool(client, monkeypatch):
    monkeypatch.setattr(settings, "microcloud_base_url", "https://example.invalid")
    monkeypatch.setattr(settings, "microcloud_tenant_secret", "test-only")
    # Two slots a host: two cores, one sandbox each, and memory for both.
    monkeypatch.setattr(settings, "microcloud_default_cores", 2)
    monkeypatch.setattr(settings, "cloud_host_slots_per_core", 1)
    monkeypatch.setattr(settings, "microcloud_default_memory_mb", 4096)
    monkeypatch.setattr(settings, "cloud_sandbox_memory_mb", 1536)
    monkeypatch.setattr(settings, "cloud_pool_min_free_slots", 0)
    monkeypatch.setattr(settings, "cloud_host_idle_hold_s", 600)
    monkeypatch.setattr(settings, "cloud_pool_max_hosts", 20)
    # These tests are about the pool sized by demand: no fixed floor of hosts.
    monkeypatch.setattr(settings, "cloud_pool_fixed_hosts", 0)
    online: set[str] = set()
    monkeypatch.setattr(device_hub, "is_online", lambda device: device in online)
    return Case(client, FakeMicroCloud(), online)


def _later(monkeypatch, by: timedelta) -> None:
    """The pool's clock reads ``by`` later than now from here on. Its sweep
    reads the clock from ``reaper`` and the rest of the pool from ``services``,
    so both modules have to be moved forward."""

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + by

    monkeypatch.setattr(services, "datetime", Later)
    monkeypatch.setattr(reaper, "datetime", Later)


def _two_hosts_at_work(pool) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str, str]:
    """Alice's session works on one host, which her second session fills, and
    Bob's on another. Returns Alice's working session, her host, Bob's host
    and the two hosts' devices."""
    alice = pool.room("alice", 2)
    [bob] = pool.room("bob", 1)
    hers = pool.place("alice", alice[0])
    her_device = pool.up(hers)
    assert pool.place("alice", alice[1]) == hers
    his = pool.place("bob", bob)
    assert his != hers
    his_device = pool.up(his)
    pool.works_on(alice[0], her_device)
    pool.works_on(bob, his_device)
    return alice[0], hers, his, her_device, his_device


LOST_LINE = str(say("sandboxLostKept"))


def _warm_machine_ready(case: Case) -> str:
    """One warm machine prepared ahead of demand, with its connector up."""

    async def seed():
        async with case.client.test_request_factory() as db:
            owner = await IdentityService(db).ensure_agent_user(
                handle="cheese-warm-pool"
            )
            db.add(
                DeviceRow(
                    team_id=await enrollment_team(sql_device_service(db), owner.id),
                    device_id="warm-1",
                    name="warm-1",
                    owner_user_id=owner.id,
                    supply=Supply.cloud,
                    created_at=datetime.now(UTC),
                )
            )
            db.add(
                WarmMachine(
                    state="ready",
                    machine_id=500,
                    device_id="warm-1",
                    enrolled_at=datetime.now(UTC),
                    ip="192.0.2.50",
                    sandbox_disk_gb=64,
                    sandbox_image=enrollment.sandbox_image.default_image()["reference"],
                    create_request={
                        "hostname": "warm-1",
                        "offeringId": 1,
                        "cores": 2,
                        "memoryMb": settings.microcloud_default_memory_mb,
                        "diskGb": settings.microcloud_default_disk_gb,
                        "user": settings.microcloud_login_user,
                        "aiMode": "none",
                    },
                )
            )
            await db.commit()

    case.run(seed)
    case.online.add("warm-1")
    return "warm-1"


def test_sessions_of_two_projects_share_a_host_with_room(pool):
    [alice] = pool.room("alice", 1)
    [bob] = pool.room("bob", 1)

    first = pool.place("alice", alice)
    pool.up(first)
    second = pool.place("bob", bob)

    assert second == first
    assert len(pool.cloud.created) == 1
    # Created under the platform's own MicroCloud customer, not a project's.
    assert list(pool.cloud.customers) == [CUSTOMER_REF]
    assert pool.cloud.created[0]["hostname"].startswith("host-")
    # Placing again answers the same host and asks the provider for nothing.
    assert pool.place("alice", alice) == first
    assert len(pool.cloud.created) == 1


def _empty_host(pool, host_id: uuid.UUID, *, draining: bool = False) -> None:
    """Destroy every sandbox on a host, as the idle sweep does, and optionally
    make it one the pool is rebuilding. Its project stores stay: they are
    what outlive a sandbox."""

    async def go():
        async with pool.client.test_request_factory() as db:
            await db.execute(delete(SandboxHome).where(SandboxHome.host_id == host_id))
            if draining:
                host = await db.get(CloudHost, host_id)
                host.draining_since = datetime.now(UTC)
            await db.commit()

    pool.run(go)


def test_a_host_that_has_this_projects_store_beats_the_one_packing_would_choose(pool):
    """Packing puts the next sandbox on the host with the fewest free slots.
    A host that has placed this project before is chosen first instead: its
    store — dependencies, build cache — is there, and a sandbox started on it
    does not fetch and build them again."""
    alice = pool.room("alice", 2)
    [bob] = pool.room("bob", 1)
    [carol] = pool.room("carol", 1)

    first = pool.place("alice", alice[0])
    pool.up(first)
    # Bob fills the host, so Carol's sandbox makes a second one.
    assert pool.place("bob", bob) == first
    second = pool.place("carol", carol)
    assert second != first
    pool.up(second)

    # Alice's sandbox and Bob's are gone; Alice's project store is not, and
    # the first host is now the emptier of the two.
    _empty_host(pool, first)

    assert pool.place("alice", alice[1]) == first


def test_a_draining_host_is_not_chosen_for_its_store(pool):
    """A host being rebuilt takes no new sandbox however good its store is:
    what is placed there would be destroyed with it."""
    alice = pool.room("alice", 2)
    [bob] = pool.room("bob", 1)
    [carol] = pool.room("carol", 1)

    cached = pool.place("alice", alice[0])
    pool.up(cached)
    assert pool.place("bob", bob) == cached
    other = pool.place("carol", carol)
    assert other != cached
    pool.up(other)
    _empty_host(pool, cached, draining=True)

    assert pool.place("alice", alice[1]) == other


def _enrolled_long_ago_and_offline(pool, host_id, device, *, offline_for=None):
    async def go():
        async with pool.client.test_request_factory() as db:
            host = await db.get(CloudHost, host_id)
            host.enrolled_at = datetime.now(UTC) - timedelta(hours=1)
            if offline_for is not None:
                host.offline_since = datetime.now(UTC) - offline_for
            await db.commit()

    pool.run(go)
    pool.online.discard(device)


def test_an_idle_host_not_yet_dialled_back_after_a_restart_is_kept(pool):
    """Right after the backend restarts, no host's connector has dialled back
    yet. An idle host the sweep finds offline then is not one that never
    connected, and is kept."""
    [alice] = pool.room("alice", 1)
    first = pool.place("alice", alice)
    device = pool.up(first)
    _enrolled_long_ago_and_offline(pool, first, device)

    pool.pool("maintain")

    assert pool.host(first).released_at is None


def test_an_idle_host_whose_connector_stays_away_is_replaced(pool):
    """A host whose connector has stayed away past the time one takes to dial
    in, with nobody working on it, holds nothing anyone needs: it goes."""
    [alice] = pool.room("alice", 1)
    first = pool.place("alice", alice)
    device = pool.up(first)
    _enrolled_long_ago_and_offline(
        pool, first, device, offline_for=timedelta(minutes=6)
    )

    pool.pool("maintain")

    assert pool.host(first).released_at is not None


def test_a_host_whose_connector_went_away_takes_no_new_session(pool):
    """A host whose connector was up and has been gone past the time a
    connector takes to dial in cannot run a sandbox now, and may not for
    hours. A new session is not put there to wait on it: it goes where a
    sandbox can start."""
    [alice] = pool.room("alice", 1)
    [bob] = pool.room("bob", 1)
    first = pool.place("alice", alice)
    device = pool.up(first)

    async def gone_since_long_ago():
        async with pool.client.test_request_factory() as db:
            host = await db.get(CloudHost, first)
            host.enrolled_at = datetime.now(UTC) - timedelta(hours=1)
            host.last_seen_at = datetime.now(UTC) - timedelta(minutes=50)
            await db.commit()

    pool.run(gone_since_long_ago)
    pool.online.discard(device)

    assert pool.place("bob", bob) != first


def test_a_host_takes_no_more_sandboxes_than_its_memory_holds(pool, monkeypatch):
    """Cores leave room for two sandboxes, but a 4 GiB host keeps 1 GiB for
    itself and has 3 GiB for its sandboxes: one at a 3 GiB limit. The second
    session's sandbox goes to another host."""
    monkeypatch.setattr(settings, "cloud_sandbox_memory_mb", 3072)
    [alice] = pool.room("alice", 1)
    [bob] = pool.room("bob", 1)
    first = pool.place("alice", alice)
    pool.up(first)

    assert pool.place("bob", bob) != first


def _reads(pool, host_id: uuid.UUID, *, available_gib: int, pressure: float) -> None:
    """The host's disk check has just read its memory."""

    async def go():
        async with pool.client.test_request_factory() as db:
            db.add(
                HostReading(
                    host_id=host_id,
                    read_at=datetime.now(UTC),
                    disk_bytes=64 << 30,
                    disk_free_bytes=40 << 30,
                    memory_bytes=4 << 30,
                    memory_available_bytes=available_gib << 30,
                    memory_pressure_some_avg60=pressure,
                )
            )
            await db.commit()

    pool.run(go)


def test_a_full_host_takes_one_more_when_it_reads_the_memory_free(pool, monkeypatch):
    """Its one 3 GiB slot is taken, but the host reads 8 GiB available and no
    pressure: the second session's sandbox goes on it, up to its two cores.
    The third goes to another host."""
    monkeypatch.setattr(settings, "cloud_sandbox_memory_mb", 3072)
    [alice] = pool.room("alice", 1)
    [bob] = pool.room("bob", 1)
    [carol] = pool.room("carol", 1)
    first = pool.place("alice", alice)
    pool.up(first)
    _reads(pool, first, available_gib=8, pressure=0.0)

    assert pool.place("bob", bob) == first
    assert pool.place("carol", carol) != first


def test_a_full_host_under_memory_pressure_takes_no_more(pool, monkeypatch):
    monkeypatch.setattr(settings, "cloud_sandbox_memory_mb", 3072)
    [alice] = pool.room("alice", 1)
    [bob] = pool.room("bob", 1)
    first = pool.place("alice", alice)
    pool.up(first)
    _reads(pool, first, available_gib=8, pressure=20.0)

    assert pool.place("bob", bob) != first


def test_sessions_placed_at_once_share_the_one_host_being_created(pool):
    [alice] = pool.room("alice", 1)
    [bob] = pool.room("bob", 1)

    async def both():
        async def one(owner, session_id):
            async with pool.client.test_request_factory() as db:
                host = await HostPool(db, pool.cloud).place(
                    pool.environments[session_id],
                    actor=pool.projects[owner]["actor"],
                    resource_id=str(uuid.uuid4()),
                )
                await db.commit()
                return host.id

        return await asyncio.gather(one("alice", alice), one("bob", bob))

    a, b = pool.run(both)

    assert a == b
    assert len(pool.cloud.created) == 1


@pytest.mark.parametrize("previous_image", [False, True])
def test_a_full_host_takes_a_warm_machine_before_creating_one(pool, previous_image):
    first_two = pool.room("alice", 2)
    [bob] = pool.room("bob", 1)
    full = pool.place("alice", first_two[0])
    pool.up(full)
    assert pool.place("alice", first_two[1]) == full
    warm = _warm_machine_ready(pool)
    if previous_image:

        async def use_previous():
            async with pool.client.test_request_factory() as db:
                row = await db.scalar(
                    select(WarmMachine).where(WarmMachine.device_id == warm)
                )
                assert row is not None
                row.sandbox_image = "ghcr.io/example/sandbox@sha256:" + "a" * 64
                await db.commit()

        pool.run(use_previous)

    claimed = pool.place("bob", bob)

    assert claimed != full
    assert len(pool.cloud.created) == 1
    [(machine_id, claim)] = pool.cloud.claims
    assert machine_id == 500
    # Claimed for the pool under the platform's account, keyed by the host.
    assert claim["claimKey"] == str(claimed)
    assert claim["customerId"] == pool.cloud.customers[CUSTOMER_REF]["id"]
    host = pool.host(claimed)
    assert host.device_id == warm and not host.warm_claim_pending

    async def device():
        async with pool.client.test_request_factory() as db:
            row = await db.get(DeviceRow, warm)
            owner = await UserRepository(db).get_by_handle(HOST_OWNER)
            from app.domain.device.wiring import sql_device_service

            visible = await sql_device_service(db).list_devices_for_team(row.team_id)
            return row.owner_user_id == owner.id, visible

    owned_by_pool, visible = pool.run(device)
    assert owned_by_pool and visible == []


def test_with_the_warm_pool_empty_a_new_host_is_created(pool):
    first_two = pool.room("alice", 2)
    [bob] = pool.room("bob", 1)
    full = pool.place("alice", first_two[0])
    pool.up(full)
    pool.place("alice", first_two[1])

    cold = pool.place("bob", bob)

    assert cold != full
    assert len(pool.cloud.created) == 2
    assert pool.cloud.claims == []
    assert pool.host(cold).device_id is None  # bob waits for it to come up


def test_an_idle_host_is_released_after_the_hold_and_not_before(pool):
    [alice] = pool.room("alice", 1)
    host_id = pool.place("alice", alice)
    pool.up(host_id)

    async def sandbox_destroyed():
        # What the idle sweep does once it has destroyed the sandbox there.
        async with pool.client.test_request_factory() as db:
            await db.execute(delete(SandboxHome).where(SandboxHome.host_id == host_id))
            await db.commit()

    pool.run(sandbox_destroyed)

    pool.pool("maintain")
    host = pool.host(host_id)
    assert host.idle_since is not None and host.released_at is None
    assert pool.cloud.deleted == []

    async def long_ago():
        async with pool.client.test_request_factory() as db:
            row = await db.get(CloudHost, host_id)
            row.idle_since = datetime.now(UTC) - timedelta(
                seconds=settings.cloud_host_idle_hold_s + 1
            )
            await db.commit()

    pool.run(long_ago)
    pool.pool("maintain")

    assert pool.host(host_id).released_at is not None
    assert pool.cloud.deleted == [pool.host(host_id).machine_id]


def test_the_pool_adds_a_host_before_its_free_slots_run_out(pool, monkeypatch):
    monkeypatch.setattr(settings, "cloud_pool_min_free_slots", 2)
    [alice] = pool.room("alice", 1)
    host_id = pool.place("alice", alice)
    pool.up(host_id)
    # One slot of two is free: below the floor of two.

    pool.pool("maintain")

    assert len(pool.cloud.created) == 2

    async def hosts():
        async with pool.client.test_request_factory() as db:
            return list(await db.scalars(select(CloudHost.id)))

    spare = next(h for h in pool.run(hosts) if h != host_id)
    pool.up(spare)

    async def long_ago():
        async with pool.client.test_request_factory() as db:
            row = await db.get(CloudHost, spare)
            row.idle_since = datetime.now(UTC) - timedelta(days=1)
            await db.commit()

    pool.run(long_ago)
    pool.pool("maintain")
    # Idle past the hold, but releasing it would leave fewer free slots than
    # the floor: it stays, and no third host is asked for.
    assert pool.host(spare).released_at is None
    assert len(pool.cloud.created) == 2


def _with_the_default_host_size(monkeypatch) -> None:
    """A host runs four sandboxes, and the floor is what a deployment that
    leaves `cloud_pool_min_free_slots` alone gets. The fixture turns
    pre-scaling off, so the tests about it set both back."""
    monkeypatch.setattr(settings, "cloud_host_slots_per_core", 2)
    monkeypatch.setattr(settings, "microcloud_default_memory_mb", 16384)
    monkeypatch.setattr(settings, "cloud_sandbox_memory_mb", 3072)
    monkeypatch.setattr(
        settings,
        "cloud_pool_min_free_slots",
        Settings.model_fields["cloud_pool_min_free_slots"].default,
    )


def test_the_pool_adds_a_host_while_three_of_four_slots_are_free(pool, monkeypatch):
    """A host of the default size runs four sandboxes. One session on it
    leaves three free — less than a whole host's worth — so the sweep adds a
    host then, instead of waiting until the pool is full and the next session
    has to wait for it."""
    _with_the_default_host_size(monkeypatch)
    [alice] = pool.room("alice", 1)
    host_id = pool.place("alice", alice)
    pool.up(host_id)

    pool.pool("maintain")

    assert len(pool.cloud.created) == 2


def test_the_pool_at_a_whole_hosts_slots_adds_no_host(pool, monkeypatch):
    """One empty host of the default size leaves exactly a whole host's slots
    free, which is not below the floor: the sweep leaves the pool there."""
    _with_the_default_host_size(monkeypatch)

    pool.pool("maintain")  # no host yet: no free slots, below the floor

    async def hosts():
        async with pool.client.test_request_factory() as db:
            return list(await db.scalars(select(CloudHost.id)))

    [host_id] = pool.run(hosts)
    pool.up(host_id)

    pool.pool("maintain")

    assert len(pool.cloud.created) == 1


def test_a_full_pool_tells_the_session_to_try_later(pool, monkeypatch):
    monkeypatch.setattr(settings, "cloud_pool_max_hosts", 1)
    sessions = pool.room("alice", 3)
    host_id = pool.place("alice", sessions[0])
    pool.up(host_id)
    pool.place("alice", sessions[1])

    with pytest.raises(CloudPoolFull) as refused:
        pool.place("alice", sessions[2])

    assert "资源紧张" in str(refused.value)
    assert len(pool.cloud.created) == 1


def test_a_host_the_provider_failed_is_let_go_and_its_session_placed_again(pool):
    [alice] = pool.room("alice", 1)
    failed = pool.place("alice", alice)
    pool.pool("tell_waiting", pool.environments[alice])
    pool.cloud.machines[pool.host(failed).machine_id]["status"] = "error"
    pool.pool("refresh_due")

    again = pool.place("alice", alice)

    assert again != failed
    host = pool.host(failed)
    assert host.released_at is not None and host.failed_at is not None
    assert pool.cloud.deleted == [host.machine_id]
    assert len(pool.cloud.created) == 2
    lines = pool.room_lines("alice")
    assert lines == ["正在准备环境", "环境准备失败，正在重新准备"]


def test_a_provider_that_keeps_failing_stops_the_pool_creating_hosts(pool):
    [alice] = pool.room("alice", 1)
    for _ in range(3):
        host_id = pool.place("alice", alice)
        pool.cloud.machines[pool.host(host_id).machine_id]["status"] = "error"
        pool.pool("refresh_due")
        pool.pool("maintain")

    with pytest.raises(CloudKeepsFailing):
        pool.place("alice", alice)
    assert len(pool.cloud.created) == 3


def _fail_hosts(pool, owner, session, count):
    """``count`` hosts in a row that the provider builds into ``error``, each
    then deleted at the provider and forgotten by it, as MicroCloud does."""
    for _ in range(count):
        host_id = pool.place(owner, session)
        pool.cloud.machines[pool.host(host_id).machine_id]["status"] = "error"
        pool.pool("refresh_due")
        pool.pool("maintain")
        pool.pool("refresh_due")


def test_failures_still_count_after_the_provider_forgot_the_machines(pool, monkeypatch):
    monkeypatch.setattr(settings, "microcloud_reconcile_interval_s", 0)
    [alice] = pool.room("alice", 1)
    _fail_hosts(pool, "alice", alice, 3)

    with pytest.raises(CloudKeepsFailing):
        pool.place("alice", alice)
    assert len(pool.cloud.created) == 3


def test_a_failing_provider_is_tried_again_after_the_probe_interval(pool, monkeypatch):
    monkeypatch.setattr(settings, "microcloud_reconcile_interval_s", 0)
    [alice] = pool.room("alice", 1)
    _fail_hosts(pool, "alice", alice, 3)

    async def six_minutes_ago():
        async with pool.client.test_request_factory() as db:
            for host in await db.scalars(
                select(CloudHost).where(CloudHost.failed_at.is_not(None))
            ):
                host.failed_at -= timedelta(minutes=6)
            await db.commit()

    pool.run(six_minutes_ago)

    probe = pool.place("alice", alice)

    assert len(pool.cloud.created) == 4
    assert pool.host(probe).failed_at is None


def test_the_failure_that_stops_the_pool_is_reported_as_an_error(
    pool, monkeypatch, caplog
):
    monkeypatch.setattr(settings, "microcloud_reconcile_interval_s", 0)
    [alice] = pool.room("alice", 1)

    with caplog.at_level(logging.WARNING, logger="cheese.machine"):
        _fail_hosts(pool, "alice", alice, 2)
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
        _fail_hosts(pool, "alice", alice, 1)

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert "failed 3 hosts" in errors[0].getMessage()


def test_the_room_hears_about_the_sandbox_not_the_host(pool):
    [alice] = pool.room("alice", 1)
    host_id = pool.place("alice", alice)
    pool.pool("tell_waiting", pool.environments[alice])
    pool.pool("tell_waiting", pool.environments[alice])  # said once
    pool.up(host_id)

    pool.pool("maintain")

    lines = pool.room_lines("alice")
    assert lines == ["正在准备环境", "环境已就绪"]
    hostname = pool.host(host_id).hostname
    assert not any(hostname in line for line in lines)


def test_a_tasks_sandbox_is_reported_in_the_task_not_its_channel(pool):
    # The task page's 现场 shows the task's own conversation: a sandbox made
    # for the session working the task is that conversation's running.
    [alice] = pool.room("alice", 1, in_task=True)
    host_id = pool.place("alice", alice)
    pool.pool("tell_waiting", pool.environments[alice])
    pool.up(host_id)

    pool.pool("maintain")

    assert pool.room_lines("alice", "conversation") == ["正在准备环境", "环境已就绪"]
    assert pool.room_lines("alice") == []


def test_the_device_owner_admits_tool_calls_only_on_live_hosts(pool):
    [alice] = pool.room("alice", 1)
    host_id = pool.place("alice", alice)

    async def device_row():
        async with pool.client.test_request_factory() as db:
            owner = await IdentityService(db).ensure_agent_user(handle=HOST_OWNER)
            db.add(
                DeviceRow(
                    team_id=await enrollment_team(sql_device_service(db), owner.id),
                    device_id="host-device",
                    name="host",
                    owner_user_id=owner.id,
                    supply=Supply.cloud,
                    created_at=datetime.now(UTC),
                )
            )
            await db.commit()

    pool.run(device_row)
    pool.up(host_id, "host-device")

    async def admitted():
        async with pool.client.test_request_factory() as db:
            return await owner_reads.active_cloud_host(db, "host-device")

    assert pool.run(admitted)

    async def release():
        async with pool.client.test_request_factory() as db:
            row = await db.get(CloudHost, host_id)
            row.released_at = datetime.now(UTC)
            await db.commit()

    pool.run(release)
    assert not pool.run(admitted)


def test_a_lost_claim_answer_is_retried_as_the_same_claim(pool):
    [alice] = pool.room("alice", 1)
    _warm_machine_ready(pool)
    pool.cloud.fail_claim = True

    first = pool.place("alice", alice)
    assert pool.host(first).warm_claim_pending
    pool.cloud.fail_claim = False
    again = pool.place("alice", alice)

    assert again == first
    assert pool.host(first).device_id == "warm-1"
    assert len(pool.cloud.claims) == 2
    assert pool.cloud.claims[0] == pool.cloud.claims[1]
    assert pool.cloud.created == []


def test_asking_again_while_the_claim_is_out_waits_for_it(pool):
    [alice] = pool.room("alice", 1)
    _warm_machine_ready(pool)
    in_flight = asyncio.Event()
    release = asyncio.Event()
    claim = pool.cloud.claim_warm_machine

    async def slow_claim(machine_id, body):
        in_flight.set()
        await release.wait()
        return await claim(machine_id, body)

    pool.cloud.claim_warm_machine = slow_claim

    async def place():
        async with pool.client.test_request_factory() as db:
            host = await HostPool(db, pool.cloud).place(
                pool.environments[alice],
                actor=pool.projects["alice"]["actor"],
                resource_id=str(uuid.uuid4()),
            )
            await db.commit()
            return host.id, host.device_id

    async def run():
        first = asyncio.create_task(place())
        await asyncio.wait_for(in_flight.wait(), timeout=5)
        second = asyncio.create_task(place())
        await asyncio.sleep(0.3)  # the second is waiting for the claim
        release.set()
        return await asyncio.wait_for(asyncio.gather(first, second), timeout=10)

    a, b = pool.run(run)

    assert a == b and a[1] == "warm-1"
    assert len(pool.cloud.claims) == 1


def test_a_warm_machine_that_cannot_be_claimed_is_given_up(pool):
    [alice] = pool.room("alice", 1)
    _warm_machine_ready(pool)
    pool.cloud.fail_claim = True
    stuck = pool.place("alice", alice)
    hosts = {stuck}
    for _ in range(4):
        hosts.add(pool.place("alice", alice))

    # The fifth refused claim gives the host up; the session is placed on a
    # host created for it instead.
    [fresh] = hosts - {stuck}
    assert pool.host(stuck).released_at is not None
    assert pool.host(fresh).released_at is None
    assert len(pool.cloud.claims) == 5
    assert len(pool.cloud.created) == 1


def test_an_enrolled_host_in_error_is_given_up_and_its_session_placed_again(pool):
    """A sandbox is disposable: a host the provider reports broken is not
    waited on, even with the session's work on it."""
    [alice] = pool.room("alice", 1)
    host_id = pool.place("alice", alice)
    pool.works_on(alice, pool.up(host_id))
    pool.cloud.machines[pool.host(host_id).machine_id]["status"] = "error"

    async def stale():
        async with pool.client.test_request_factory() as db:
            row = await db.get(CloudHost, host_id)
            row.last_seen_at = None
            await db.commit()

    pool.run(stale)
    pool.pool("refresh_due")
    pool.pool("maintain")

    host = pool.host(host_id)
    assert host.released_at is not None
    # The provider failed it, so it counts against the provider's record.
    assert host.failed_at is not None
    assert pool.cloud.deleted == [host.machine_id]
    assert pool.place("alice", alice) != host_id
    assert pool.said("alice") == [LOST_LINE]


def test_a_host_with_no_data_disk_is_given_up_and_its_session_placed_again(pool):
    """No sandbox starts without a disk limit, and the limit needs the host's
    data disk: a host that has none recorded — one enrolled before hosts had
    them — runs nothing again, so its session is placed on one that does
    rather than failing every tool call there."""
    [alice] = pool.room("alice", 1)
    host_id = pool.place("alice", alice)
    pool.works_on(alice, pool.up(host_id))

    async def without_a_data_disk():
        async with pool.client.test_request_factory() as db:
            row = await db.get(CloudHost, host_id)
            row.sandbox_disk_gb = None
            await db.commit()

    pool.run(without_a_data_disk)
    pool.pool("maintain")

    host = pool.host(host_id)
    assert host.released_at is not None
    assert host.failed_at is None, "the provider did not fail it"
    assert pool.place("alice", alice) != host_id
    assert pool.said("alice") == [LOST_LINE]


def test_a_session_whose_host_stopped_answering_gets_a_new_sandbox(pool, monkeypatch):
    """On 2026-10-05 sessions waited hours on a host whose connector hung. A
    host gone ten minutes, while another host answers, is given up."""
    alice, lost, other, device, _ = _two_hosts_at_work(pool)
    pool.online.discard(device)

    pool.pool("maintain")
    # Away for a moment is not lost: links drop and come back.
    assert pool.host(lost).released_at is None

    _later(monkeypatch, timedelta(minutes=11))
    pool.pool("maintain")

    host = pool.host(lost)
    assert host.released_at is not None
    # Not counted as the provider failing: nothing says it did.
    assert host.failed_at is None
    assert pool.cloud.deleted == [host.machine_id]
    assert pool.host(other).released_at is None
    assert pool.place("alice", alice) not in {lost, None}
    assert pool.said("alice") == [LOST_LINE]
    assert pool.said("bob") == []


def test_with_every_host_away_nothing_is_given_up_until_one_answers(pool, monkeypatch):
    """Every connector gone at once is the platform's outage — a restart, a
    cut link — not every host lost: the sandboxes are kept for when it ends."""
    alice, lost, other, device, his_device = _two_hosts_at_work(pool)
    pool.online.discard(device)
    pool.online.discard(his_device)
    pool.pool("maintain")
    _later(monkeypatch, timedelta(hours=1))

    pool.pool("maintain")

    assert pool.host(lost).released_at is None
    assert pool.host(other).released_at is None
    assert pool.cloud.deleted == []

    # Bob's host is back and Alice's is not: hers is lost.
    pool.online.add(his_device)
    pool.pool("maintain")

    assert pool.host(lost).released_at is not None
    assert pool.host(other).released_at is None


def test_the_admin_page_counts_a_host_given_up_and_the_sandbox_lost_with_it(
    pool, monkeypatch
):
    """The host's row goes once the provider has deleted it; what the admin
    machines page counts for the last day must not go with it."""
    alice, lost, _, device, _ = _two_hosts_at_work(pool)
    pool.online.discard(device)
    pool.pool("maintain")
    _later(monkeypatch, timedelta(minutes=11))
    pool.pool("maintain")
    monkeypatch.setattr(settings, "platform_admin_handles", ["ops"])

    history = pool.client.get(
        "/admin/stats/machines", headers=session_auth_headers("ops")
    ).json()["data"]["history"]

    assert history["hosts_lost"] == 1
    assert history["hosts_lost_by_reason"] == {"connector_away": 1}
    assert history["sandboxes_lost"] == 1


@contextmanager
def _statements(pool, starting: str) -> Iterator[list[str]]:
    """The SQL statements starting with ``starting`` that the pool's sessions
    send meanwhile (the fixture's engine is the one they all share)."""
    sent: list[str] = []

    def keep(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith(starting):
            sent.append(statement)

    engine = pool.client.test_app_engine.sync_engine
    event.listen(engine, "before_cursor_execute", keep)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", keep)


def test_a_host_given_up_loses_its_homes_in_one_statement(pool, monkeypatch):
    """Every room on the host is told first, then its homes go together: one
    DELETE, not one a home."""
    monkeypatch.setattr(settings, "microcloud_default_cores", 4)
    monkeypatch.setattr(settings, "microcloud_default_memory_mb", 8192)
    sessions = pool.room("alice", 4)
    [host_id] = {pool.place("alice", session) for session in sessions}
    for waiting in sessions[1:]:
        pool.pool("tell_waiting", pool.environments[waiting])
    pool.works_on(sessions[0], pool.up(host_id))
    pool.cloud.machines[pool.host(host_id).machine_id]["status"] = "error"

    async def broken():
        async with pool.client.test_request_factory() as db:
            row = await db.get(CloudHost, host_id)
            row.status = MachineStatus.error
            await db.commit()

    pool.run(broken)
    with _statements(pool, "DELETE FROM SANDBOX_HOMES") as deletes:
        pool.pool("maintain")

    assert len(deletes) == 1
    assert pool.host(host_id).released_at is not None
    assert pool.said("alice") == [LOST_LINE]
    assert pool.room_lines("alice").count("环境准备失败，正在重新准备") == 3

    async def left():
        async with pool.client.test_request_factory() as db:
            return list(
                await db.scalars(
                    select(SandboxHome).where(SandboxHome.host_id == host_id)
                )
            )

    assert pool.run(left) == []


def test_the_provider_is_asked_about_each_host_with_nothing_held_on_device(
    pool, monkeypatch
):
    """A host the provider forgot takes its machine's record with it; the
    provider is not then asked about the next host while that transaction is
    still open on `device` (#5507)."""
    monkeypatch.setattr(settings, "microcloud_reconcile_interval_s", 0)
    sessions = pool.room("alice", 3)
    first = pool.place("alice", sessions[0])
    pool.up(first)
    pool.place("alice", sessions[1])
    second = pool.place("alice", sessions[2])
    assert second != first
    pool.up(second)
    pool.cloud.machines.pop(pool.host(first).machine_id)
    asked = pool.cloud.get_machine
    parked: list[list[str]] = []

    async def get_machine(machine_id):
        parked.append(await parked_on(pool.client.test_factory))
        return await asked(machine_id)

    monkeypatch.setattr(pool.cloud, "get_machine", get_machine)
    pool.pool("refresh_due")

    assert len(parked) == 2, "the provider was asked about both hosts"
    assert parked == [[], []]
    assert pool.host(first) is None, "the host the provider forgot is let go"


def test_a_tool_call_on_a_host_still_starting_asks_the_provider_holding_nothing(
    pool, monkeypatch
):
    """A tool call whose sandbox is on a host MicroCloud is still bringing up
    asks MicroCloud how far it got. The turn read its machine's record and
    locked its room before that; neither is held while MicroCloud answers, so
    a migration on `device` is not kept waiting behind it (#5507)."""
    [session] = pool.room("alice", 1)
    host_id = pool.place("alice", session)
    assert pool.host(host_id).status == MachineStatus.provisioning
    asked = pool.cloud.get_machine
    parked: list[list[str]] = []

    async def get_machine(machine_id):
        parked.append(
            await parked_on(
                pool.client.test_factory, (*MACHINE_TABLES, "topics", "conversations")
            )
        )
        return await asked(machine_id)

    monkeypatch.setattr(pool.cloud, "get_machine", get_machine)

    async def tool_call():
        async with pool.client.test_request_factory() as db:
            # What a turn reads before it places its sandbox (`session_work`).
            await db.execute(select(DeviceRow).limit(1))
            host = await HostPool(db, pool.cloud).place(
                pool.environments[session],
                actor=pool.projects["alice"]["actor"],
                resource_id=str(uuid.uuid4()),
            )
            await db.commit()
            return host.id

    assert pool.run(tool_call) == host_id, "the sandbox stays where it is"
    assert parked == [[]], "MicroCloud was asked once, with nothing held"


def test_a_vanished_host_still_counted_as_failed_drops_its_homes_at_once(
    pool, monkeypatch
):
    """The provider forgot a host it failed minutes ago: its row stays for the
    failure count, and every home on it goes in one statement."""
    monkeypatch.setattr(settings, "microcloud_reconcile_interval_s", 0)
    sessions = pool.room("alice", 2)
    [host_id] = {pool.place("alice", session) for session in sessions}

    async def failed_just_now():
        async with pool.client.test_request_factory() as db:
            row = await db.get(CloudHost, host_id)
            row.failed_at = datetime.now(UTC)
            row.released_at = datetime.now(UTC)
            await db.commit()
            return row.machine_id

    pool.cloud.machines.pop(pool.run(failed_just_now))
    with _statements(pool, "DELETE FROM SANDBOX_HOMES") as deletes:
        pool.pool("refresh_due")

    assert len(deletes) == 1
    assert pool.host(host_id) is not None

    async def left():
        async with pool.client.test_request_factory() as db:
            return list(
                await db.scalars(
                    select(SandboxHome).where(SandboxHome.host_id == host_id)
                )
            )

    assert pool.run(left) == []


def test_rooms_whose_host_came_up_are_settled_in_one_transaction(pool):
    """The homes waiting on hosts that are up are locked together and committed
    once; one on a host still coming up keeps waiting."""
    sessions = pool.room("alice", 3)
    hosts = [pool.place("alice", session) for session in sessions]
    up, coming = hosts[0], hosts[2]
    assert hosts[1] == up and coming != up
    for session in sessions:
        pool.pool("tell_waiting", pool.environments[session])
    pool.up(up)

    async def settle():
        async with pool.client.test_request_factory() as db:
            commits = 0
            commit = db.commit

            async def counted():
                nonlocal commits
                commits += 1
                await commit()

            db.commit = counted
            await HostPool(db, pool.cloud).settle_waiting()
            return commits

    with _statements(pool, "SELECT") as selects:
        commits = pool.run(settle)

    assert commits == 1
    assert len([sql for sql in selects if "FOR UPDATE" in sql.upper()]) == 1
    assert pool.room_lines("alice").count("环境已就绪") == 2

    async def still_waiting():
        async with pool.client.test_request_factory() as db:
            return list(
                await db.scalars(
                    select(SandboxHome.host_id).where(
                        SandboxHome.waiting_since.is_not(None)
                    )
                )
            )

    assert pool.run(still_waiting) == [coming]


def test_a_home_another_transaction_holds_is_left_for_the_next_sweep(pool):
    """A tool call holding its own home (``place`` locks it, then may delete
    the rest of its host's) is not waited on: the batch settles the others,
    and that one on a later sweep."""
    sessions = pool.room("alice", 2)
    [host_id] = {pool.place("alice", session) for session in sessions}
    for session in sessions:
        pool.pool("tell_waiting", pool.environments[session])
    pool.up(host_id)

    async def settle_while_one_is_held():
        async with pool.client.test_request_factory() as held:
            home_id = await held.scalar(
                select(SandboxHome.id)
                .join(Environment, Environment.sandbox_home_id == SandboxHome.id)
                .where(Environment.id == pool.environments[sessions[0]])
                .with_for_update(of=SandboxHome)
            )
            async with pool.client.test_request_factory() as db:
                await asyncio.wait_for(
                    HostPool(db, pool.cloud).settle_waiting(), timeout=10
                )
            await held.rollback()
            return home_id

    held_id = pool.run(settle_while_one_is_held)

    async def waiting():
        async with pool.client.test_request_factory() as db:
            return list(
                await db.scalars(
                    select(SandboxHome.id).where(SandboxHome.waiting_since.is_not(None))
                )
            )

    assert pool.run(waiting) == [held_id]
    assert pool.room_lines("alice").count("环境已就绪") == 1

    pool.pool("settle_waiting")

    assert pool.run(waiting) == []
    assert pool.room_lines("alice").count("环境已就绪") == 2


def test_an_existing_sandbox_keeps_its_image_when_its_host_switches(pool):
    first, second = pool.room("alice", 2)
    host_id = pool.place("alice", first)
    device = pool.up(host_id)
    old = enrollment.sandbox_image.default_image()["reference"]
    new = "ghcr.io/example/sandbox@sha256:" + "f" * 64

    async def pin_then_switch():
        async with pool.client.test_request_factory() as db:
            assert await image_for_session(db, device, first) == old
            host = await db.get(CloudHost, host_id)
            host.sandbox_image = new
            await db.commit()

    pool.run(pin_then_switch)
    assert pool.place("alice", second) == host_id

    async def images():
        async with pool.client.test_request_factory() as db:
            return (
                await image_for_session(db, device, first),
                await image_for_session(db, device, second),
            )

    assert pool.run(images) == (old, new)


def test_a_prepared_host_finishes_maintenance_without_waiting_for_prewarm(
    pool, monkeypatch
):
    (first,) = pool.room("alice", 1)
    host_id = pool.place("alice", first)
    pool.up(host_id)

    async def unavailable(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(sandbox_images.device_hub, "exec", unavailable)

    async def sweep():
        await asyncio.wait_for(
            sandbox_images.sweep(pool.client.test_request_factory), timeout=1
        )

    pool.run(sweep)
