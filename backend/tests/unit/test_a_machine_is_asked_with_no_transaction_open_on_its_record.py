"""A machine is asked with no transaction of ours left open on its record.

Asking a machine takes seconds — a sandbox check, a logout, a skill scan run
there. A transaction that read the machine's row and is still open while it
waits holds a lock on ``device`` (or ``claude_logins``) all that time; a
migration on those tables then cannot take its lock, and overlapping waits as
every machine reconnects after a restart kept a deploy from ever getting it
(#5507). Each path below asks a machine as it really does and checks, at the
moment the machine is asked, that nothing of ours is parked on those tables;
then that what the machine said was kept, so ending the read early did not
lose the write after it.
"""

import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from app.api.routes import machine_skills
from app.api.routes.connector import connections
from app.api.routes.connector import devices as device_routes
from app.domain.agent import carried_bodies as carried
from app.domain.agent.harness.claude_code import owner_login
from app.domain.device.login_kind import FIRST_LOGIN
from app.domain.device.models import DeviceClaudeLoginRow, DeviceRow
from app.domain.device.supply import Supply
from app.domain.device.wiring import sql_device_service
from app.domain.machine_skill.service import MachineSkillService
from app.domain.user.models import User
from tests.support.devices import enrollment_team
from tests.support.held_locks import parked_on


class _Machine:
    """A connected machine that answers every command with ``answer``, and
    notes, as each command reaches it, which machine tables we hold open."""

    def __init__(self, factory, answer: dict):
        self._factory = factory
        self._answer = answer
        self.parked: list[list[str]] = []

    def is_online(self, device_id: str) -> bool:
        return True

    async def exec(self, device_id, argv, *, stdin=None, timeout=None, **_):
        self.parked.append(await parked_on(self._factory))
        return {"exit": 0, "stdout": json.dumps(self._answer) + "\n", "stderr": ""}


async def _enrolled(factory) -> tuple[str, int]:
    """A machine a person enrolled, and that person."""
    suffix = uuid.uuid4().hex[:12]
    async with factory() as session:
        owner = User(
            username=f"u{suffix}",
            email=f"{suffix}@example.io",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        session.add(owner)
        await session.flush()
        devices = sql_device_service(session)
        device = await devices.approve(
            await devices.start("laptop"),
            owner_user_id=owner.id,
            team_id=await enrollment_team(devices, owner.id),
            supply=Supply.self_hosted,
        )
        await devices.issue_token(device.device_id)
        await session.commit()
        return device.device_id, owner.id


def _signed_in(user_id: int):
    async def resolve(**_):
        return SimpleNamespace(authenticated=True, user_id=user_id)

    return SimpleNamespace(resolve=resolve)


async def test_a_connecting_machine_is_asked_about_its_sandbox_with_nothing_held(
    db_factory, monkeypatch
):
    device, _ = await _enrolled(db_factory)
    machine = _Machine(db_factory, {"isolates": True})
    monkeypatch.setattr(device_routes, "device_hub", machine)

    await device_routes._check_sandbox(db_factory, device)

    assert machine.parked == [[]]
    async with db_factory() as session:
        said = await sql_device_service(session).sandbox_check(device)
    assert said is not None and said.isolates


async def test_its_owner_asking_again_about_its_sandbox_holds_nothing(
    db_factory, monkeypatch
):
    device, owner = await _enrolled(db_factory)
    machine = _Machine(db_factory, {"isolates": True})
    monkeypatch.setattr(connections, "device_hub", machine)

    async with db_factory() as db:
        answer = await connections.check_my_sandbox(
            device, _signed_in(owner), sql_device_service(db), db
        )

    assert machine.parked == [[]]
    assert answer is not None and answer["isolates"]


async def test_a_login_removed_while_away_is_logged_out_with_nothing_held(
    db_factory,
):
    device, _ = await _enrolled(db_factory)
    async with db_factory() as db:
        team = (await db.get(DeviceRow, device)).team_id
        db.add(
            DeviceClaudeLoginRow(
                id=device,
                local_id=FIRST_LOGIN,
                host_id=device,
                team_id=team,
                installed=True,
                logged_in=True,
                checked_at=datetime.now(UTC),
                revoked_at=datetime.now(UTC),
            )
        )
        await db.commit()
    machine = _Machine(db_factory, {"installed": True, "logins": []})

    await owner_login.refresh(db_factory, machine, device)

    assert machine.parked and all(held == [] for held in machine.parked)
    async with db_factory() as db:
        login = await db.get(DeviceClaudeLoginRow, device)
    assert login is not None and login.revoked_at is None, "the removal is settled"


async def test_scanning_a_machine_for_skills_holds_nothing(db_factory, monkeypatch):
    device, owner = await _enrolled(db_factory)
    skill = {"name": "notes", "source_root": "/home/me/skills", "digest": "d1"}
    machine = _Machine(db_factory, {"skills": [skill]})
    monkeypatch.setattr(machine_skills, "device_hub", machine)

    async with db_factory() as db:
        await machine_skills.scan_machine_skills(device, db, _signed_in(owner))

    assert machine.parked == [[]]
    async with db_factory() as db:
        indexed = await MachineSkillService(db).list(device)
    assert [row.name for row in indexed] == ["notes"]


async def test_a_turn_reads_a_machine_skill_with_nothing_held(db_factory, monkeypatch):
    device, _ = await _enrolled(db_factory)
    async with db_factory() as db:
        await MachineSkillService(db).record_scan(
            device, [{"name": "notes", "source_root": "/home/me/notes", "digest": "d7"}]
        )
        await db.commit()
    machine = _Machine(db_factory, {"say": "take notes"})
    monkeypatch.setattr(carried, "device_hub", machine)
    monkeypatch.setattr(carried, "room_device", lambda topic: device)
    monkeypatch.setattr(carried, "_BODIES", {})

    async with db_factory() as db:
        # What a turn has read by then includes the machine it runs on.
        await sql_device_service(db).get_device(device)
        room = SimpleNamespace(id=uuid.uuid4())
        body = await carried.carried_bodies(db, room, ["notes"])

    assert machine.parked == [[]]
    assert body == json.dumps({"say": "take notes"})
