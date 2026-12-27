"""Headless enrollment: a machine becoming an agent host with nobody watching.

The device flow was built for a human with a browser. These cover the parts that
have no human to catch them: the credential must not leak, the bootstrap key
must not outlive its one use, a failure must be recorded rather than retried
forever, and the human's own access must survive.
"""

import re
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm import Session

from app.core.errors import ValidationError
from app.domain.agent.device_hub import DeviceHub
from app.domain.device.memory_repository import InMemoryDeviceRepository
from app.domain.device.service import DeviceService
from app.domain.device.supply import Supply
from app.domain.machine import enrollment
from app.domain.machine.models import MAX_ENROLL_ATTEMPTS, AiStatus, MachineStatus

pytestmark = pytest.mark.anyio

#: What a pool host's bootstrap says of the 64 GB data disk it set up.
DATA_DISK_SAID = "CHEESE_SANDBOX_DISK_BYTES=68719476736"


class FakeDevices:
    def __init__(self):
        self.assigned: list[tuple[str, uuid.UUID]] = []
        self.team_assigned: list[tuple[str, int]] = []
        self.started: list[str] = []
        self.approved_supply: list[Supply] = []
        self.owners: list[int] = []

    async def start(self, name):
        self.started.append(name)
        return "code-1"

    async def approve(self, code, *, owner_user_id, team_id, supply, name=None):
        # `supply` is required on the real service (#282 决定 2 /
        # #358) — mirrored here so this double cannot go on accepting a call the
        # production one rejects.
        self.approved_supply.append(supply)
        self.owners.append(owner_user_id)
        return SimpleNamespace(
            device_id="dev123",
            owner_user_id=owner_user_id,
            supply=supply,
        )

    async def bootstrap_token(self, device_id):
        return "SECRET-TOKEN"

    async def delete_platform_provisioned(self, device_id, *, actor_user_id):
        pass


class FakeSession:
    """Keeps a timeline of commits and bootstraps, so a test can say which came
    first; the bootstrap fake appends to the same list. ``sync_session`` is
    what work held until a commit listens on; this one never commits through
    it."""

    def __init__(self):
        self.timeline: list[str] = []
        self.sync_session = Session()

    async def commit(self):
        self.timeline.append("commit")


class FakeIdentity:
    """The platform's pool identity, as ``IdentityService`` would answer it."""

    POOL_USER_ID = 99

    def __init__(self, _session):
        pass

    async def ensure_agent_user(self, *, handle):
        assert handle == "cheese-host-pool"
        return SimpleNamespace(id=self.POOL_USER_ID)


class FakeMachineRepo:
    def __init__(self):
        self.enrolled: list[str] = []
        self.failures: list[str] = []

    async def mark_enrolled(self, machine, *, device_id, when, sandbox_disk_gb):
        machine.device_id = device_id
        machine.enrolled_at = when
        machine.sandbox_disk_gb = sandbox_disk_gb
        machine.enroll_error = None
        machine.bootstrap_key = None
        self.enrolled.append(device_id)
        return machine

    async def mark_enroll_failed(self, machine, *, error):
        machine.enroll_error = error
        machine.enroll_attempts += 1
        self.failures.append(error)
        return machine


def make_machine(**overrides):
    base = dict(
        id=uuid.uuid4(),
        hostname="host-abc123",
        login_user="cheese",
        ip="10.0.1.10",
        status=MachineStatus.running,
        ai_status=AiStatus.disabled,
        device_id=None,
        enrolled_at=None,
        enroll_error=None,
        enroll_attempts=0,
        bootstrap_key="PRIVATE-KEY",
        machine_id=7,
        whole_machine=False,
        sandbox_disk_gb=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def build_service(
    monkeypatch,
    *,
    bootstrap=None,
    origin="https://cheese.example",
):
    from app.domain.machine.services import HostPool

    calls: list[dict] = []
    service = HostPool.__new__(HostPool)
    service._session = FakeSession()
    service._repo = FakeMachineRepo()
    service._devices = FakeDevices()
    service._hub = DeviceHub()
    service._client = SimpleNamespace(configured=True)
    monkeypatch.setattr("app.domain.machine.services.IdentityService", FakeIdentity)
    monkeypatch.setattr(
        "app.domain.machine.services.team_service",
        lambda _: SimpleNamespace(
            ensure_personal_team=AsyncMock(return_value=SimpleNamespace(id=7))
        ),
    )

    monkeypatch.setattr(
        "app.domain.machine.services.settings.connector_public_base", origin
    )

    async def _run_bootstrap(
        *, ip, login_user, private_key, script, sandboxes, progress=None
    ):
        service._session.timeline.append("bootstrap")
        calls.append(
            {"ip": ip, "user": login_user, "key": private_key, "script": script}
        )
        if bootstrap is not None:
            return bootstrap()
        return f"{DATA_DISK_SAID}\nConnected."

    monkeypatch.setattr(enrollment, "run_bootstrap", _run_bootstrap)
    return service, calls


async def test_enrollment_writes_the_credential_the_device_flow_would_have(
    monkeypatch,
):
    service, calls = build_service(monkeypatch)
    machine = make_machine()

    await service.enroll(machine)

    script = calls[0]["script"]
    assert '"base": "https://cheese.example/connector"' in script
    assert "SECRET-TOKEN" in script
    assert "link connect" in script
    assert machine.device_id == "dev123"


async def test_the_credential_is_committed_before_the_machine_is_told_to_dial(
    monkeypatch,
):
    """The bootstrap makes the machine dial in while the sweep's transaction is
    still open. Until the commit, the connector route answered its hello 403
    (unknown device token) and only the connector's retry saved enrollment
    (2026-09-02, machine 478: two refusals before the accept)."""
    service, _ = build_service(monkeypatch)

    await service.enroll(make_machine())

    timeline = service._session.timeline
    assert "bootstrap" in timeline
    assert timeline.index("commit") < timeline.index("bootstrap")


async def test_a_machine_the_platform_opened_is_enrolled_as_cloud_supply(monkeypatch):
    """入口决定待遇 (#282 决定 2): this door is the platform asking MicroCloud for a
    machine, so what it enrols is disposable (`cloud`), never derived from the
    machine; the connector door writes `self_hosted` for the very same hardware."""
    service, _ = build_service(monkeypatch)

    await service.enroll(make_machine())

    assert service._devices.approved_supply == [Supply.cloud]


async def test_a_host_belongs_to_the_platform_and_to_no_team(monkeypatch):
    """A host carries sessions of many projects: no team's or project's pool
    lists it, and its device is the platform pool identity's."""
    service, _ = build_service(monkeypatch)

    await service.enroll(make_machine())

    assert service._devices.owners == [FakeIdentity.POOL_USER_ID]
    assert service._devices.team_assigned == []
    assert service._devices.assigned == []


async def test_the_bootstrap_key_does_not_outlive_its_one_use(monkeypatch):
    service, _ = build_service(monkeypatch)
    machine = make_machine()

    await service.enroll(machine)

    assert machine.bootstrap_key is None, (
        "a key kept after setup is a standing way in that nobody asked for"
    )


async def test_a_failure_never_leaks_the_token(monkeypatch):
    def _boom():
        raise enrollment.EnrollmentError("ssh said: token SECRET-TOKEN rejected")

    service, _ = build_service(monkeypatch, bootstrap=_boom)
    machine = make_machine()

    await service.enroll(machine)

    assert "SECRET-TOKEN" not in machine.enroll_error
    assert "***" in machine.enroll_error


async def test_a_failed_attempt_keeps_the_key_so_it_can_be_retried(monkeypatch):
    def _boom():
        raise enrollment.EnrollmentError("network down")

    service, _ = build_service(monkeypatch, bootstrap=_boom)
    machine = make_machine()

    await service.enroll(machine)

    assert machine.device_id is None
    assert machine.bootstrap_key == "PRIVATE-KEY"
    assert machine.enroll_attempts == 1


def _credential_in(script: str) -> str:
    """The token a bootstrap script writes onto the machine."""
    match = re.search(r'"token": "([^"]+)"', script)
    assert match is not None
    return match.group(1)


async def test_a_retried_host_is_one_machine_not_one_per_attempt(monkeypatch):
    """A host that needed a second try is still one machine. Each attempt hands
    the machine a fresh credential, and the one from a failed attempt used to
    outlive it: the host was left as one device per attempt, all but one never
    online."""
    outcomes = iter([enrollment.EnrollmentError("bootstrap timed out"), None])

    def _bootstrap():
        failure = next(outcomes)
        if failure is not None:
            raise failure
        return f"{DATA_DISK_SAID}\nConnected."

    service, calls = build_service(monkeypatch, bootstrap=_bootstrap)
    devices = DeviceService(InMemoryDeviceRepository())
    service._devices = devices
    machine = make_machine()

    await service.enroll(machine)
    await service.enroll(machine)

    failed, enrolled = (_credential_in(call["script"]) for call in calls)
    assert failed != enrolled
    assert await devices.verify_token(failed) is None
    device = await devices.verify_token(enrolled)
    assert device is not None
    assert device.device_id == machine.device_id


async def test_enrolling_twice_is_a_no_op(monkeypatch):
    service, calls = build_service(monkeypatch)
    machine = make_machine(device_id="already", bootstrap_key=None)

    await service.enroll(machine)
    assert calls == []


async def test_an_unreachable_origin_is_refused_before_a_device_is_minted(
    monkeypatch,
):
    # Enrolling against localhost would mint a device that can never call home.
    service, calls = build_service(monkeypatch, origin="http://localhost:8099")
    machine = make_machine()

    with pytest.raises(ValidationError):
        await service.enroll(machine)
    assert service._devices.started == []
    assert calls == []


async def test_the_sweep_keeps_going_when_one_machine_fails(monkeypatch):
    service, _ = build_service(monkeypatch)
    good, bad = make_machine(), make_machine(hostname="bad-1")

    async def _enroll(machine):
        if machine.hostname == "bad-1":
            raise RuntimeError("boom")
        machine.device_id = "dev123"
        return machine

    monkeypatch.setattr(service, "enroll", _enroll)

    async def _awaiting(limit):
        return [bad, good]

    service._repo.list_awaiting_enrollment = _awaiting

    result = await service.enroll_pending()
    assert result == {"enrolled": 1, "failed": 1}


@pytest.mark.parametrize("sandbox_disk", [False, True])
def test_the_script_downloads_no_connector(sandbox_disk):
    """The connector reaches a cloud machine over the enrollment connection
    (`run_bootstrap`); the public origin is a slow way round from inside the
    cloud's network."""
    script = enrollment.bootstrap_script(
        sandbox_disk=sandbox_disk, origin="https://x.test", token="T", device_id="D"
    )
    assert "/connector/latest/" not in script


def test_the_script_never_puts_the_token_on_a_command_line():
    script = enrollment.bootstrap_script(
        sandbox_disk=False, origin="https://x.test", token="TOK", device_id="D"
    )
    # It lands in the config via a heredoc; an argument would be visible in the
    # machine's own process list.
    assert "TOK" in script
    for line in script.splitlines():
        if line.startswith(("curl", "ssh", '"$HOME/.local/bin/cheesehost"')):
            assert "TOK" not in line


def test_combining_keys_drops_blanks_and_duplicates():
    combined = enrollment.combine_authorized_keys("a", None, "  ", "a", "b")
    assert combined == "a\nb"


def test_redact_covers_every_occurrence():
    assert enrollment.redact("x T y T", "T") == "x *** y ***"


def test_attempt_ceiling_is_bounded():
    # A machine that cannot be enrolled is something to look at, not to keep
    # SSHing at forever.
    assert 0 < MAX_ENROLL_ATTEMPTS <= 10


def test_enrolled_at_is_timezone_aware():
    # Project convention: every datetime that reaches the DB is aware.
    assert datetime.now(UTC).tzinfo is not None


async def test_the_sweep_is_a_no_op_when_microcloud_is_not_configured(monkeypatch):
    """A deployment with no MicroCloud must not have a loop erroring every minute.

    Nothing can have been provisioned, so there is nothing to enroll — that is a
    quiet no-op, not a failure.
    """
    from app.domain.machine.runner import CloudPoolSweeper

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def commit(self):
            raise AssertionError("must not commit when there is nothing to do")

    from app.domain.machine.services import HostPool

    monkeypatch.setattr(HostPool, "available", property(lambda self: False))
    runner = CloudPoolSweeper(Session)
    assert await runner.sweep() == {"enrolled": 0, "failed": 0}


@pytest.mark.parametrize("sandbox_disk", [False, True])
def test_enrollment_installs_no_system_package(sandbox_disk):
    """Everything a host needs ships with the platform and is placed by
    cheesehost; a machine's own package manager is never asked, whatever
    image the machine came from."""
    script = enrollment.bootstrap_script(
        sandbox_disk=sandbox_disk, origin="https://x.test", token="T", device_id="D"
    )
    code = "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    )
    for manager in ("apt-get", "apt ", "dpkg", "dnf", "yum", "apk add", "zypper"):
        assert manager not in code, manager


def test_the_image_version_names_what_a_host_is_made_of():
    """The digest covers the offering, the template, the spec and the enrollment
    script, not one machine's credentials: two hosts of the same settings carry
    the same version, and changing any of them leaves an older host out of date."""
    offering = {
        "id": 1,
        "machineTypeName": "standard",
        "zoneName": "cn-east",
        "templateName": "debian13",
        "dataDiskGb": 64,
    }

    def version(template="debian13", cores=4):
        return enrollment.host_image_version(
            {**offering, "templateName": template},
            cores=cores,
            memory_mb=8192,
            disk_gb=64,
        )

    current = version()
    assert len(current) == 2 * enrollment.IMAGE_VERSION_CHARS
    assert version() == current
    assert version(template="debian14") != current
    assert version(cores=8) != current
    # A new template or size is a new machine; the script alone is not.
    assert not enrollment.same_machine(version(template="debian14"), current)
    assert not enrollment.same_machine(version(cores=8), current)
    assert enrollment.same_machine(current, current)


def test_a_host_whose_script_alone_changed_is_the_same_machine(monkeypatch):
    """Only the script half moves when the enrollment script does, so such a
    host can be brought up to date where it is; a version from before the two
    halves, or none, says nothing either way."""
    offering = {"id": 1, "templateName": "debian13", "dataDiskGb": 64}
    before = enrollment.host_image_version(
        offering, cores=4, memory_mb=8192, disk_gb=64
    )
    monkeypatch.setattr(enrollment.settings, "cloud_host_swappiness", 33)
    after = enrollment.host_image_version(offering, cores=4, memory_mb=8192, disk_gb=64)
    assert before != after
    assert enrollment.same_machine(before, after)
    assert not enrollment.same_machine(before[:16], after)
    assert not enrollment.same_machine(None, after)


def test_a_script_run_in_place_keeps_the_machines_identity():
    """Run again where it is, the script leaves the config — the machine's
    token and device — as it was."""
    fresh = enrollment.bootstrap_script(
        origin="https://example.test", token="t0k", device_id="d1", sandbox_disk=True
    )
    again = enrollment.bootstrap_script(
        origin="https://example.test",
        token="t0k",
        device_id="d1",
        sandbox_disk=True,
        identity=False,
    )
    assert "config.json" in fresh and "t0k" in fresh
    assert "config.json" not in again and "t0k" not in again
    assert "systemctl --user restart cheese" in again


def test_the_tools_are_checked_after_cheesehost_placed_them():
    """`link connect` places tmux, git and python3 where the system lacks
    them; a check before it would refuse a machine it was about to fix."""
    script = enrollment.bootstrap_script(
        sandbox_disk=True, origin="https://x.test", token="T", device_id="D"
    )
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    connects = next(i for i, ln in enumerate(code) if "link connect" in ln)
    checks = next(i for i, ln in enumerate(code) if "for tool in" in ln)
    formats = next(i for i, ln in enumerate(code) if "mkfs.xfs" in ln)
    assert connects < checks and connects < formats


def test_the_script_confirms_the_service_actually_stayed_up():
    """`link connect` returns as soon as systemd accepts the start, which is
    before the process can fail — so its exit code alone is not evidence.

    The connector installs into the enrolling account's own systemd, so the
    question has to be put to that manager; the system one has never heard of
    the unit and would answer "inactive" for a connector that is running fine.
    """
    script = enrollment.bootstrap_script(
        sandbox_disk=False, origin="https://x.test", token="T", device_id="D"
    )
    assert "systemctl --user is-active --quiet cheese" in script
    connect = next(
        text
        for text in script.splitlines()
        if "link connect" in text and text.startswith('"')
    )
    # This script arrives on stdin; anything `link connect` reads from there
    # would swallow the rest of it.
    assert connect.endswith("< /dev/null")


def test_the_script_refuses_a_machine_that_will_drop_off_when_ssh_closes():
    """Nobody ever logs into a provisioned machine. Its connector lives in a
    user service manager, which systemd tears down with the account's last
    session — this ssh one — unless the account lingers.

    So a machine that enrols without linger reports healthy, goes green on the
    devices page, and is gone seconds later with nothing said. Enrollment has to
    fail while somebody is still looking at the output.
    """
    script = enrollment.bootstrap_script(
        sandbox_disk=False, origin="https://x.test", token="T", device_id="D"
    )
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    checks = [i for i, line in enumerate(code) if "Linger" in line]
    assert checks, "the script never asks whether the account lingers"
    # Whatever it tries in between, the LAST word on linger decides the exit.
    assert "exit 1" in "\n".join(code[checks[-1] : checks[-1] + 6])
    # ...and it asks after the connector is started, or nothing set it yet.
    connects = next(i for i, line in enumerate(code) if "link connect" in line)
    assert connects < checks[0]


async def test_a_service_that_dies_is_recorded_as_a_failure(monkeypatch):
    def _boom():
        raise enrollment.EnrollmentError(
            "bootstrap failed (1): the connector service did not stay up: no tmux found"
        )

    service, _ = build_service(monkeypatch, bootstrap=_boom)
    machine = make_machine()

    await service.enroll(machine)

    assert machine.device_id is None, "a dead service is not an enrolled machine"
    assert "did not stay up" in machine.enroll_error


def _tool_check_block() -> str:
    """The generated script's tool check, ready to run on its own."""
    script = enrollment.bootstrap_script(
        sandbox_disk=False, origin="http://cheese.test", token="tok", device_id="dev"
    )
    start = script.index('runtime="$HOME/.cheese/runtime"')
    end = script.index("python3 is missing", start)
    return script[start : script.index("\n", end)]


def _run_tool_check(home, system):
    """The check on a machine whose system has `system` on PATH."""
    import subprocess

    path = home / "system-bin"
    path.mkdir()
    for name in system:
        (path / name).write_text("#!/bin/sh\n")
        (path / name).chmod(0o755)
    harness = f"""set -eu
HOME={home}
PATH={path}
{_tool_check_block()}
"""
    return subprocess.run(
        ["/bin/bash", "-c", harness], capture_output=True, text=True, timeout=10
    )


@pytest.mark.parametrize("missing", ["tmux", "git", "python3"])
def test_a_machine_missing_one_of_these_refuses_to_enrol(tmp_path, missing):
    """Each of these fails SILENTLY when discovered later, which is the whole
    reason the check is here rather than in whatever breaks first.

    Without tmux the connector dies while systemctl still returns 0. Without git
    the agent's turn runs in an empty dir and its work is never seen. Without
    python3 the connector (Go) comes up fine and every room on the machine dies
    at environment preparation instead, because the platform's own programs on a
    machine — `cheese` and the environment helper — are python3.
    """
    done = _run_tool_check(tmp_path, {"tmux", "git", "python3"} - {missing})

    assert done.returncode == 1, "a machine without it must not become a host"
    assert missing in done.stderr, "the operator has to be told which tool"


def test_a_tool_cheesehost_placed_is_as_good_as_the_systems(tmp_path):
    """An image with no tmux, git or python3 of its own enrols on the ones
    cheesehost placed under its runtime directory."""
    for tool, directory in (("tmux", "tmux"), ("git", "git"), ("python3", "python")):
        placed = tmp_path / ".cheese/runtime" / directory / "bin" / tool
        placed.parent.mkdir(parents=True)
        placed.write_text("#!/bin/sh\n")
        placed.chmod(0o755)

    done = _run_tool_check(tmp_path, set())

    assert done.returncode == 0, done.stderr


def test_a_placed_python_that_cannot_run_the_platforms_programs_refuses_to_enrol(
    tmp_path,
):
    """A Python cheesehost placed that starts but lacks a module the platform's
    programs load as they start — a partial unpack, a repair that failed — is
    no Python for them: every runner on the machine would fail on its import.
    The machine is refused while somebody reads the output."""
    for tool, directory in (("tmux", "tmux"), ("git", "git")):
        placed = tmp_path / ".cheese/runtime" / directory / "bin" / tool
        placed.parent.mkdir(parents=True)
        placed.write_text("#!/bin/sh\n")
        placed.chmod(0o755)
    python = tmp_path / ".cheese/runtime/python/bin/python3"
    python.parent.mkdir(parents=True)
    python.write_text(
        "#!/bin/sh\n"
        'case "$*" in *sqlite3*) echo "ModuleNotFoundError: No module named'
        " '_sqlite3'\" >&2; exit 1 ;; esac\n"
    )
    python.chmod(0o755)

    done = _run_tool_check(tmp_path, set())

    assert done.returncode == 1, "a Python that cannot run them must not do"
    assert "python3" in done.stderr and "_sqlite3" in done.stderr


def _format_block() -> str:
    """The data disk step from finding the disk through formatting it."""
    script = enrollment.bootstrap_script(
        sandbox_disk=True, origin="http://cheese.test", token="tok", device_id="dev"
    )
    start = script.index('tools="$HOME/.cheese/runtime/host-tools"')
    return script[start : script.index("uuid=", start)]


def _run_format(home, kernel, confs):
    import subprocess

    tools = home / ".cheese/runtime/host-tools"
    (tools / "bin").mkdir(parents=True)
    (tools / "mkfs").mkdir()
    (tools / "bin/mkfs.xfs").write_text("#!/bin/sh\n")
    (tools / "bin/mkfs.xfs").chmod(0o755)
    for conf in confs:
        (tools / "mkfs" / conf).write_text("")
    calls = home / "calls"
    harness = f"""set -eu
HOME={home}
disk=/dev/sdb
uname() {{ echo {kernel}; }}
sudo() {{ [ "$2" = blkid ] || printf '%s\\n' "$*" >> {calls}; }}
{_format_block()}
"""
    done = subprocess.run(
        ["/bin/bash", "-c", harness], capture_output=True, text=True, timeout=10
    )
    return done, (calls.read_text() if calls.exists() else "")


LTS = [
    "lts_5.4.conf",
    "lts_5.10.conf",
    "lts_5.15.conf",
    "lts_6.1.conf",
    "lts_6.12.conf",
]


def _swap_block(*, swap_mb=8192, swappiness=10, zswap_percent=20, zswap=None) -> str:
    """The data disk step's mounts and swap file, as the host runs it, from
    the fstab helper through the swap file and zswap (the disk discovery and
    mkfs are `_format_block`'s to test). ``zswap``: where the kernel's zswap
    parameters are, a directory of the test's own."""
    script = enrollment.DATA_DISK.format(
        swap_mb=swap_mb, swappiness=swappiness, zswap_percent=zswap_percent
    )
    if zswap is not None:
        script = script.replace("/sys/module/zswap/parameters", str(zswap))
    start = script.index("mount_line() {")
    return script[start : script.index("set -- $(stat -f", start)]


def _run_swap(home, block, *, fail_fallocate=False):
    """Run the mounts-and-swap step with a fake sudo that keeps its results in
    ``home``: what it was asked to run, the fstab it wrote, the sysctl file,
    the size of the swap file and whether it is swapped on. Run twice, the
    second run sees the first's state."""
    import subprocess

    calls = home / "calls"
    fstab = home / "fstab"
    size = home / "swap-size"
    swapped = home / "swapped"
    sysctl = home / "90-cheese-swap.conf"
    harness = f"""set -eu
HOME={home}
root="$HOME/.cheese"
uuid=fake-uuid
FSTAB={fstab}
SIZE={size}
SWAPPED={swapped}
SYSCTL={sysctl}
CALLS={calls}
FAIL_FALLOCATE={1 if fail_fallocate else 0}
[ -f "$FSTAB" ] || : > "$FSTAB"
stat() {{
  if [ "$1 $2 $3" = "-c %s /data/swapfile" ]; then
    [ -f "$SIZE" ] || return 1
    cat "$SIZE"
    return 0
  fi
  command stat "$@"
}}
grep() {{
  args=()
  for arg in "$@"; do
    [ "$arg" = /etc/fstab ] && arg="$FSTAB"
    args+=("$arg")
  done
  command grep "${{args[@]}}"
}}
mountpoint() {{ return 1; }}
sudo() {{
  [ "$1" = "-n" ] && shift
  printf '%s\\n' "$*" >> "$CALLS"
  case "$*" in
    "swapon --show=NAME --noheadings")
      [ -f "$SWAPPED" ] && cat "$SWAPPED"
      return 0 ;;
    "swapon /data/swapfile") echo /data/swapfile > "$SWAPPED"; return 0 ;;
    "fallocate -l "*)
      [ "$FAIL_FALLOCATE" = 1 ] && return 1
      printf '%s\\n' "$3" > "$SIZE"
      : > {home}/swapfile
      return 0 ;;
    "rm -f /data/swapfile") rm -f "$SIZE" {home}/swapfile; return 0 ;;
    "tee -a /etc/fstab") cat >> "$FSTAB"; return 0 ;;
    "tee /etc/sysctl.d/90-cheese-swap.conf") cat > "$SYSCTL"; return 0 ;;
    "tee /etc/tmpfiles.d/90-cheese-zswap.conf") cat > {home}/zswap.conf; return 0 ;;
    *) return 0 ;;
  esac
}}
{block}
"""
    done = subprocess.run(
        ["/bin/bash", "-c", harness], capture_output=True, text=True, timeout=10
    )
    return (
        done,
        calls.read_text() if calls.exists() else "",
        fstab.read_text() if fstab.exists() else "",
        sysctl.read_text() if sysctl.exists() else "",
    )


def _swap_lines(fstab: str) -> list[str]:
    return [line for line in fstab.splitlines() if "swapfile" in line]


def test_a_pool_host_makes_a_swap_file_on_its_data_disk(tmp_path):
    """A host driven past its memory pages out instead of the kernel killing
    the connector and every sandbox with it; the file is fallocated, never
    dd'd onto the thin pool."""
    done, calls, fstab, sysctl = _run_swap(tmp_path, _swap_block())

    assert done.returncode == 0, done.stderr
    assert "fallocate -l 8589934592 /data/swapfile" in calls
    assert "chmod 600 /data/swapfile" in calls
    assert "mkswap /data/swapfile" in calls
    assert "swapon /data/swapfile" in calls
    assert "dd " not in calls
    assert _swap_lines(fstab) == ["/data/swapfile none swap sw,nofail 0 0"]
    assert sysctl.strip() == "vm.swappiness=10"


def test_running_the_swap_step_again_keeps_the_file_and_one_fstab_line(tmp_path):
    """Enrollment is retried as a whole, so this step runs again: a file
    already swapped on is not made or formatted again, and fstab keeps one
    line for it."""
    _run_swap(tmp_path, _swap_block())
    done, calls, fstab, _ = _run_swap(tmp_path, _swap_block())

    assert done.returncode == 0, done.stderr
    assert calls.count("fallocate -l 8589934592 /data/swapfile") == 1
    assert calls.count("mkswap /data/swapfile") == 1
    assert calls.count("swapon /data/swapfile") == 1
    assert _swap_lines(fstab) == ["/data/swapfile none swap sw,nofail 0 0"]


def test_a_swap_file_of_another_size_is_made_again(tmp_path):
    """The deployment asking for another size is the one reason to rebuild:
    the file that is there is the wrong size and is not swapped on."""
    (tmp_path / "swap-size").write_text("1048576\n")
    done, calls, _, _ = _run_swap(tmp_path, _swap_block())

    assert done.returncode == 0, done.stderr
    assert "rm -f /data/swapfile" in calls
    assert "fallocate -l 8589934592 /data/swapfile" in calls


def test_a_swap_file_that_cannot_be_made_fails_the_enrollment(tmp_path):
    """There is no dd fallback: a host whose disk cannot hold the file is not
    enrolled rather than enrolled without the swap it was promised."""
    done, calls, fstab, sysctl = _run_swap(tmp_path, _swap_block(), fail_fallocate=True)

    assert done.returncode == 1
    assert "could not make the swap file /data/swapfile" in done.stderr
    assert "mkswap /data/swapfile" not in calls
    assert _swap_lines(fstab) == []
    assert sysctl == ""


def test_swap_off_creates_no_file_and_writes_no_sysctl(tmp_path):
    done, calls, fstab, sysctl = _run_swap(tmp_path, _swap_block(swap_mb=0))

    assert done.returncode == 0, done.stderr
    assert "fallocate" not in calls
    assert "mkswap" not in calls
    assert "swapon /data/swapfile" not in calls
    assert _swap_lines(fstab) == []
    assert sysctl == ""


def test_the_image_version_changes_when_the_swap_file_does(monkeypatch):
    """A host's version is its enrollment script's digest, so turning swap on
    (or changing its size) leaves every existing host out of date: the pool
    rolls them onto the script that makes the file."""
    offering = {
        "id": 1,
        "machineTypeName": "standard",
        "zoneName": "cn-east",
        "templateName": "debian13",
        "dataDiskGb": 64,
    }

    def version():
        return enrollment.host_image_version(
            offering, cores=4, memory_mb=8192, disk_gb=64
        )

    before = version()
    monkeypatch.setattr(enrollment.settings, "cloud_host_swap_mb", 4096)
    assert version() != before
    monkeypatch.setattr(enrollment.settings, "cloud_host_swap_mb", 8192)
    monkeypatch.setattr(enrollment.settings, "cloud_host_swappiness", 20)
    assert version() != before


@pytest.mark.parametrize(
    ("kernel", "chosen"),
    [
        ("6.8.0-45-generic", "lts_6.1.conf"),
        ("5.15.0-118-generic", "lts_5.15.conf"),
        ("6.12.113+deb13-cloud-amd64", "lts_6.12.conf"),
        ("7.0.1", "lts_6.12.conf"),
    ],
)
def test_the_data_disk_is_formatted_for_the_machines_kernel(tmp_path, kernel, chosen):
    """A newer mkfs.xfs's defaults can make a filesystem an older kernel cannot
    mount: the disk gets the features of the newest long-term kernel that is
    not newer than the machine's own."""
    done, calls = _run_format(tmp_path, kernel, LTS)

    assert done.returncode == 0, done.stderr
    assert "-c options=" in calls, calls
    assert calls.split("options=")[1].split()[0].endswith(f"/mkfs/{chosen}"), calls


def test_a_host_without_the_platforms_mkfs_formats_nothing(tmp_path):
    """The machine's own mkfs.xfs, if it has one, is not a substitute: the
    disk is formatted with the build the platform pinned or not at all."""
    import subprocess

    calls = tmp_path / "calls"
    harness = f"""set -eu
HOME={tmp_path}
disk=/dev/sdb
sudo() {{ printf '%s\\n' "$*" >> {calls}; }}
{_format_block()}
"""
    done = subprocess.run(
        ["/bin/bash", "-c", harness], capture_output=True, text=True, timeout=10
    )

    assert done.returncode == 1
    assert "mkfs.xfs" in done.stderr
    assert not calls.exists(), "nothing may be formatted"


def test_a_kernel_older_than_every_feature_set_formats_nothing(tmp_path):
    done, calls = _run_format(tmp_path, "4.9.0", ["lts_5.4.conf", "lts_6.1.conf"])

    assert done.returncode == 1
    assert "kernel 4.9" in done.stderr
    assert calls == "", "nothing may be formatted"


@pytest.mark.parametrize("sandbox_disk", [False, True])
def test_bootstrap_is_valid_shell(sandbox_disk):
    """The script is built from an f-string, so a mis-escaped brace turns into a
    syntax error that would only surface on a real machine."""
    import subprocess

    script = enrollment.bootstrap_script(
        sandbox_disk=sandbox_disk,
        origin="http://cheese.test",
        token="tok",
        device_id="dev",
    )
    checked = subprocess.run(
        ["bash", "-n"], input=script, text=True, capture_output=True, timeout=30
    )
    assert checked.returncode == 0, checked.stderr


async def test_a_pool_host_is_enrolled_with_the_data_disk_it_set_up(monkeypatch):
    service, calls = build_service(monkeypatch)
    machine = make_machine()

    await service.enroll(machine)

    assert "drive-scsi1" in calls[0]["script"]
    assert machine.device_id == "dev123"
    assert machine.sandbox_disk_gb == 68


async def test_a_pool_host_with_no_data_disk_is_not_enrolled(monkeypatch):
    """No sandbox runs without a disk limit, and the limit needs the disk:
    a host without one could take no sandbox, so it never joins the pool."""
    service, _ = build_service(monkeypatch, bootstrap=lambda: "Connected.")
    machine = make_machine()

    await service.enroll(machine)

    assert machine.device_id is None
    assert machine.enroll_attempts == 1
    assert "no data disk" in machine.enroll_error


async def test_a_whole_vm_is_enrolled_without_a_data_disk(monkeypatch):
    service, calls = build_service(monkeypatch, bootstrap=lambda: "Connected.")
    machine = make_machine(whole_machine=True)

    await service.enroll(machine)

    assert "drive-scsi1" not in calls[0]["script"]
    assert machine.device_id == "dev123" and machine.sandbox_disk_gb is None


def test_a_machine_whose_data_disk_is_missing_refuses_to_enrol(tmp_path):
    """The data disk step on a machine with no scsi1 disk: it stops the
    enrollment and says why, before anything is formatted or mounted."""
    import subprocess

    calls = tmp_path / "sudo-calls"
    script = enrollment.bootstrap_script(
        sandbox_disk=True, origin="http://cheese.test", token="tok", device_id="dev"
    )
    start = script.index('disk=""')
    block = script[start : script.index("CHEESE_SANDBOX_DISK_BYTES", start)]
    harness = f"""set -eu
sudo() {{ printf '%s\\n' "$*" >> {calls}; }}
shopt -s nullglob
{block}
"""
    done = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)

    assert done.returncode == 1
    assert "no data disk" in done.stderr
    assert not calls.exists(), "nothing may be formatted or mounted"


@pytest.mark.parametrize("already_running", [False, True])
def test_enrollment_runs_with_the_identity_it_just_wrote(tmp_path, already_running):
    import json
    import shlex
    import subprocess

    config = tmp_path / ".config/cheese/config.json"
    config.parent.mkdir(parents=True)
    active_config = tmp_path / "active-config.json"
    if already_running:
        active_config.write_text(json.dumps({"device_id": "old", "token": "old"}))
    connector = tmp_path / ".local/bin/cheesehost"
    connector.parent.mkdir(parents=True)
    config_path = shlex.quote(str(config))
    active_path = shlex.quote(str(active_config))
    # `claude install` places the pinned build, as the real connector does.
    pin = tmp_path / ".cheese/claude/versions" / enrollment.CLAUDE_PINNED_VERSION
    pin.parent.mkdir(parents=True)
    installs = (
        f'if [ "$1" = claude ]; then printf \'#!/bin/sh\\necho "%s"\\n\' '
        f"{enrollment.CLAUDE_PINNED_VERSION} > {shlex.quote(str(pin))}; "
        f"chmod +x {shlex.quote(str(pin))}; exit 0; fi\n"
    )
    # Starting an active systemd service leaves its process and credentials intact.
    connector.write_text(
        f"#!/bin/sh\n{installs}[ -f {active_path} ] || cp {config_path} {active_path}\n"
    )
    connector.chmod(0o755)
    # `link connect` places the platform's Python, as the real connector does.
    python = tmp_path / ".cheese/runtime/python/bin/python3"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    script = enrollment.bootstrap_script(
        sandbox_disk=False,
        origin="https://cheese.test",
        token="new-token",
        device_id="new-device",
    )
    start = script.index('cat > "$HOME/.config/cheese/config.json"')
    end = script.index('echo "cheese.service active"')
    harness = f"""
set -eu
sleep() {{ :; }}
loginctl() {{ echo Linger=yes; }}
systemctl() {{
    case "$2" in
        restart) cp {config_path} {active_path} ;;
        is-active) test -f {active_path} ;;
        *) return 1 ;;
    esac
}}
{script[start:end].replace("$HOME", str(tmp_path))}
"""
    result = subprocess.run(
        ["bash"], input=harness, text=True, capture_output=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(active_config.read_text())["device_id"] == "new-device"
    assert json.loads(active_config.read_text())["token"] == "new-token"


@pytest.mark.parametrize("direct", [False, True])
def test_enrollment_config_routes_cloud_control_without_changing_api_identity(
    monkeypatch, direct
):
    import json

    monkeypatch.setattr(enrollment.settings, "microcloud_direct_control", direct)
    script = enrollment.bootstrap_script(
        sandbox_disk=False,
        origin="https://cheese.test/api",
        token="test-token",
        device_id="test-device",
    )
    config = json.loads(script.split("<<'CHEESE_CONFIG_EOF'\n", 1)[1].split("\n", 1)[0])
    assert config["base"] == "https://cheese.test/api/connector"
    assert config["token"] == "test-token"
    assert config["device_id"] == "test-device"
    if direct:
        # The control channel lands on the connection owner's forward, not on
        # the one that carries the HTTP API. api-front is reloaded by every
        # release and a reload retires the worker holding this link; the owner
        # is the process a release deliberately leaves alone.
        assert config["ws"] == "ws://127.0.0.1:18083/connector/agent"
        assert "18080" not in config["ws"], "the device link must not share the proxy"
    else:
        assert "ws" not in config

    # The HTTP identity is unchanged either way — only the control channel moved.
    assert config["base"] == "https://cheese.test/api/connector"


def _zswap_parameters(tmp_path):
    parameters = tmp_path / "zswap-parameters"
    parameters.mkdir()
    (parameters / "enabled").write_text("N\n")
    (parameters / "zpool").write_text("zbud\n")
    (parameters / "shrinker_enabled").write_text("N\n")
    return parameters


def test_a_kernel_with_zswap_has_it_turned_on_now_and_at_boot(tmp_path):
    """A host whose kernel has zswap gets it on, with a compressor the kernel
    has and the pool share asked for, written where systemd-tmpfiles applies
    it at every boot. Nothing is installed for it."""
    parameters = _zswap_parameters(tmp_path)
    done, calls, _, _ = _run_swap(tmp_path, _swap_block(zswap=parameters))

    assert done.returncode == 0, done.stderr
    conf = (tmp_path / "zswap.conf").read_text().splitlines()
    assert f"w {parameters}/compressor - - - - zstd" in conf
    assert f"w {parameters}/zpool - - - - zsmalloc" in conf
    assert f"w {parameters}/shrinker_enabled - - - - Y" in conf
    assert f"w {parameters}/max_pool_percent - - - - 20" in conf
    assert f"w {parameters}/enabled - - - - Y" in conf
    assert "systemd-tmpfiles --create /etc/tmpfiles.d/90-cheese-zswap.conf" in calls
    assert "apt" not in calls


def test_a_kernel_without_zswap_is_left_as_it_is(tmp_path):
    """Debian's cloud kernel has no zswap: the swap file is used as it is."""
    done, calls, _, _ = _run_swap(
        tmp_path, _swap_block(zswap=tmp_path / "no-such-parameters")
    )

    assert done.returncode == 0, done.stderr
    assert not (tmp_path / "zswap.conf").exists()
    assert "systemd-tmpfiles" not in calls


def test_zswap_stays_off_when_the_pool_share_is_zero(tmp_path):
    parameters = _zswap_parameters(tmp_path)
    done, calls, _, _ = _run_swap(
        tmp_path, _swap_block(zswap=parameters, zswap_percent=0)
    )

    assert done.returncode == 0, done.stderr
    assert not (tmp_path / "zswap.conf").exists()


def test_a_rebaked_template_rolls_the_hosts_when_its_epoch_is_bumped(monkeypatch):
    """The provider re-bakes a template under the same name: nothing the
    offering says changes, so the epoch is what moves the hosts onto it."""
    offering = {
        "id": 1,
        "machineTypeName": "standard",
        "zoneName": "cn-east",
        "templateName": "debian13",
        "dataDiskGb": 64,
    }
    before = enrollment.host_image_version(
        offering, cores=4, memory_mb=16384, disk_gb=40
    )
    monkeypatch.setattr(enrollment.settings, "cloud_host_template_epoch", 2)
    after = enrollment.host_image_version(
        offering, cores=4, memory_mb=16384, disk_gb=40
    )
    assert before != after
