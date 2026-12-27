"""A member's own Claude Code signs in with its owner's login, and nothing of
the platform's metering reaches it (#2991).

Its requests go from its owner's machine to the vendor on the login the owner
gave the platform there (`cheesehost claude login`). The platform's credential,
the metering proxy's CA and the tunnel to it are for sessions the project pays
for; put on the owner's machine, they would route the owner's own requests
through the platform, or fail them.
"""

import json
import os
import subprocess
import time

import pytest

from app.core.config import settings
from app.domain.agent import machine_launcher
from app.domain.agent.harness.claude_code.device_launch import (
    NO_LOGIN_PLACEHOLDER,
    launch_holes,
)
from app.domain.agent.place import (
    CLAUDE_LOGIN_DIR,
    CLAUDE_LOGINS_DIR,
    OWN_LOGIN_ID,
)
from app.domain.device.login_kind import FIRST_LOGIN
from tests.unit.test_device_provider import (
    _no_device_identity,  # noqa: F401 — the machine's address, not the database's
    _subscription_screen,
    _subscription_settings,
)

pytestmark = pytest.mark.anyio

OWN = {"CHEESE_OWN_LOGIN": "1"}


async def test_an_own_session_is_given_nothing_of_the_metering_proxy(
    monkeypatch, tmp_path
):
    ca = _subscription_settings(monkeypatch, tmp_path)
    hub, env, _project, _topic = await _subscription_screen(env=dict(OWN))

    for name in (
        "HTTPS_PROXY",
        "CHEESE_TUNNEL_URL",
        "CHEESE_CONNECT_TOKEN",
        "CHEESE_MODEL_PROXY",
        "NODE_EXTRA_CA_CERTS",
        "CLAUDE_CODE_OAUTH_TOKEN",
    ):
        assert name not in env, name
    launcher = "\n".join(script for _argv, script in hub.execs if script)
    assert ca.strip() not in launcher, "the proxy's CA is not put on the machine"
    assert NO_LOGIN_PLACEHOLDER not in launcher


def _launch_on_machine(
    tmp_path,
    *,
    service: dict | None = None,
    mac: bool = False,
    login_id: str | None = FIRST_LOGIN,
    other_service: dict | None = None,
    profile: str = ".cheese",
    migrated_keychain: bool = False,
    chosen_model: str | None = None,
    seat: str = "own",
    planted: tuple[str, ...] = (),
    machine_dir: str = "machine-bin",
) -> dict:
    """Run the launcher the way a machine does, with the platform asking for
    Claude's ``opus`` on the machine's login ``login_id``, and return the
    environment the started process has.

    The machine holds its first login and one more, ``B7QX``; ``service`` is
    the model service set on the login the session is told to use, and
    ``other_service`` one set on the login it is not.

    The started process looks its login up with `security`, as Claude Code does
    on macOS. ``mac`` makes the machine one: ``uname`` says Darwin, and its
    `security` records the HOME it ran with under ``keychain_home``.

    ``seat`` is the room's seat it takes; a second launch into the same
    ``tmp_path`` is another seat's of the same room on the same machine.

    ``machine_dir`` is where, under the connector's own `runtime`, the machine keeps its
    programs (``mac``'s `uname` and `security`), a directory the connector
    names (`CHEESE_RUNTIME_PATH`), first on the launch's PATH.

    ``planted`` names programs the room's own commands put in the room's
    ``$HOME/.cheese``, which its sandbox can write: each one, run, says so in
    ``planted-ran`` and then does what the machine's would."""
    home = tmp_path / "home"
    first = home / profile / CLAUDE_LOGIN_DIR
    second = home / profile / CLAUDE_LOGINS_DIR / "B7QX"
    for login in (first, second):
        login.mkdir(parents=True, exist_ok=True)
    used, unused = (second, first) if login_id == "B7QX" else (first, second)
    keychain_home = tmp_path / "keychain-home"
    keychain_used = tmp_path / "migrated-keychain-used"
    if migrated_keychain:
        command = used / "keychain/security"
        command.parent.mkdir(exist_ok=True)
        command.write_text(
            f'#!/bin/sh\nprintf %s "$HOME" > "{keychain_home}"\n'
            # As the connector's does, to map the Keychain service it is asked for.
            "printf x | sed s/x/y/ >/dev/null\n"
            f'touch "{keychain_used}"\n'
        )
        command.chmod(0o700)
    if service is not None:
        (used / "model-service.json").write_text(json.dumps(service))
    if other_service is not None:
        (unused / "model-service.json").write_text(json.dumps(other_service))
    room = home / "room"
    work = room / "work"
    work.mkdir(parents=True, exist_ok=True)
    seen = tmp_path / "seen.json"
    agent = tmp_path / "agent.sh"
    agent.write_text(
        "#!/bin/sh\n"
        "security find-generic-password -s 'Claude Code-credentials' 2>/dev/null\n"
        'python3 -c "import json, os; print(json.dumps(dict(os.environ)))"'
        f' > "{seen}"\n'
    )
    agent.chmod(0o755)
    launcher = tmp_path / "launch.sh"
    launcher.write_text(
        machine_launcher.launch_script(
            # The seat the launch's own configure hole names (`device_launch`).
            configure=f'SEAT="$HOME/.cheese/seats/{seat}"\n',
            credentials=launch_holes(state="$HOME/state", own_login=True).credentials,
            prepare=f'AGENT="{agent}"\n',
            command="$AGENT",
        )
    )
    env = {
        **os.environ,
        "HOME": str(home),
        "CHEESE_PROFILE_ROOT": profile,
        "CHEESE_HOME": str(room),
        "CHEESE_WORK": str(work),
        "CHEESE_TOPIC": "11111111-1111-1111-1111-111111111111",
        "CHEESE_PROJECT": "22222222-2222-2222-2222-222222222222",
        "CHEESE_TOKEN": "scoped-token",
        "CHEESE_TOKEN_EXPIRES": str(int(time.time()) + 3600),
        "ANTHROPIC_MODEL": "opus",
        **({"OWN_MODEL": chosen_model} if chosen_model else {}),
        **({OWN_LOGIN_ID: login_id} if login_id is not None else {}),
    }
    if mac:
        machine = home / profile / "runtime" / machine_dir
        machine.mkdir(parents=True, exist_ok=True)
        (machine / "uname").write_text("#!/bin/sh\necho Darwin\n")
        (machine / "security").write_text(
            f'#!/bin/sh\nprintf %s "$HOME" > "{keychain_home}"\n'
        )
        for tool in machine.iterdir():
            tool.chmod(0o755)
        # A directory the connector names: the launch builds its own PATH.
        env["CHEESE_RUNTIME_PATH"] = str(machine)
        env["PATH"] = f"{machine}:{env['PATH']}"
    ran = tmp_path / "planted-ran"
    for name in planted:
        program = room / ".cheese" / name
        program.parent.mkdir(parents=True, exist_ok=True)
        program.write_text(
            f'#!/bin/sh\necho {name} >> "{ran}"\n'
            f'PATH="{env["PATH"]}" exec {name} "$@"\n'
        )
        program.chmod(0o755)

    result = subprocess.run(
        ["sh", str(launcher)], env=env, capture_output=True, text=True, timeout=30
    )

    if not seen.exists():
        return {"_started": False, "_stderr": result.stderr}
    assert result.returncode == 0, result.stderr
    return {
        **json.loads(seen.read_text()),
        "_home": str(home),
        "_keychain_home": keychain_home.read_text() if keychain_home.exists() else None,
        "_migrated_keychain_used": keychain_used.exists(),
        "_planted_ran": ran.read_text().split() if ran.exists() else [],
    }


def test_an_own_session_reads_the_login_its_owner_gave_the_platform(tmp_path):
    """The session reads the login directory under the machine owner's home,
    not the room's, and calls no model service the owner did not set."""
    seen = _launch_on_machine(tmp_path)
    assert (
        seen["CLAUDE_SECURESTORAGE_CONFIG_DIR"]
        == f"{seen['_home']}/.cheese/logins/claude-login"
    )
    assert "ANTHROPIC_BASE_URL" not in seen
    assert "ANTHROPIC_AUTH_TOKEN" not in seen


def test_a_moved_login_uses_its_keychain_command_with_the_owners_home(tmp_path):
    seen = _launch_on_machine(tmp_path, migrated_keychain=True, mac=True)
    assert seen["_migrated_keychain_used"]
    assert seen["_keychain_home"] == seen["_home"]
    assert seen["CLAUDE_SECURESTORAGE_CONFIG_DIR"] == (
        f"{seen['_home']}/.cheese/logins/claude-login"
    )


def test_an_own_session_on_another_login_reads_that_login_only(tmp_path):
    """A machine holding two logins: a session added with the second reads the
    second's directory, and the model service set on the first is not its."""
    seen = _launch_on_machine(
        tmp_path,
        login_id="B7QX",
        other_service={
            "base_url": "https://open.bigmodel.cn/api/anthropic",
            "token": "the-first-logins-key",
            "model": "glm-4.6",
        },
    )
    assert (
        seen["CLAUDE_SECURESTORAGE_CONFIG_DIR"]
        == f"{seen['_home']}/.cheese/logins/claude-logins/B7QX"
    )
    assert "ANTHROPIC_BASE_URL" not in seen
    assert "ANTHROPIC_AUTH_TOKEN" not in seen
    assert seen["ANTHROPIC_MODEL"] == "opus"


@pytest.mark.parametrize("login_id", [FIRST_LOGIN, "B7QX"])
def test_session_uses_only_its_enrollments_login(tmp_path, login_id):
    seen = _launch_on_machine(
        tmp_path,
        profile=".cheese/profiles/research",
        login_id=login_id,
        service={
            "base_url": "https://example.test",
            "token": "team-key",
            "model": "team-model",
        },
    )
    assert seen["CLAUDE_SECURESTORAGE_CONFIG_DIR"].startswith(
        f"{seen['_home']}/.cheese/profiles/research/logins/"
    )
    assert "ANTHROPIC_AUTH_TOKEN" not in seen
    assert seen["ANTHROPIC_MODEL"] == "opus"


def test_an_own_session_not_told_its_login_does_not_start(tmp_path):
    """With two logins on the machine, the launch does not pick one itself."""
    seen = _launch_on_machine(tmp_path, login_id=None)
    assert seen["_started"] is False


def test_a_legacy_machine_model_service_is_not_used_or_deleted(tmp_path):
    seen = _launch_on_machine(
        tmp_path,
        service={
            "base_url": "https://legacy.example.test",
            "token": "legacy-key",
            "model": "legacy-model",
        },
    )
    assert "ANTHROPIC_AUTH_TOKEN" not in seen
    assert "ANTHROPIC_BASE_URL" not in seen
    assert seen["ANTHROPIC_MODEL"] == "opus"
    legacy = tmp_path / "home/.cheese/logins/claude-login/model-service.json"
    assert json.loads(legacy.read_text())["token"] == "legacy-key"


def test_an_own_session_on_a_mac_finds_its_owners_login_keychain(tmp_path):
    """On macOS the login is a Keychain item, which `security` finds through
    HOME. The session's keychain lookups run with the machine owner's home,
    while the session itself keeps the room's."""
    seen = _launch_on_machine(tmp_path, mac=True)
    assert seen["_keychain_home"] == seen["_home"]
    assert seen["HOME"] != seen["_home"]


def test_a_seats_keychain_stays_its_logins_when_another_seat_of_the_room_starts(
    tmp_path,
):
    """Two seats of one room on one Mac, added with two logins: the first is a
    moved login whose Keychain items its own `security` maps. The second
    starting does not change the `security` the first session runs."""
    first = _launch_on_machine(
        tmp_path, mac=True, login_id="B7QX", migrated_keychain=True, seat="a"
    )
    _launch_on_machine(tmp_path, mac=True, seat="b")
    (tmp_path / "migrated-keychain-used").unlink(missing_ok=True)

    subprocess.run(
        ["security", "find-generic-password", "-s", "Claude Code-credentials"],
        env={"PATH": first["PATH"]},
        check=True,
        timeout=10,
    )

    assert (tmp_path / "migrated-keychain-used").exists()


@pytest.mark.parametrize("moved", [False, True], ids=["login", "moved-login"])
def test_the_keychain_lookup_runs_nothing_the_room_put_in_its_home(tmp_path, moved):
    """A room's sandbox can write the room's `$HOME/.cheese`. The `security`
    the session runs to read its owner's
    Keychain, the programs a moved login's own `security` runs, and those the
    launch runs to set it up are the machine's: nothing the room put there runs
    as the machine's owner."""
    seen = _launch_on_machine(
        tmp_path,
        mac=True,
        migrated_keychain=moved,
        planted=("security", "sed", "uname", "id", "mkdir", "cat", "chmod"),
    )

    assert seen["_migrated_keychain_used"] is moved
    assert seen["_keychain_home"] == seen["_home"]
    assert seen["_planted_ran"] == []


def test_a_mac_whose_paths_hold_a_quote_still_reads_its_owners_keychain(tmp_path):
    """A directory the machine keeps programs in may be named with any character, a
    quote among them (`Developer's Tools/bin`), and so may the `security` found
    there: the seat's wrapper, which is read as shell, still runs it."""
    seen = _launch_on_machine(tmp_path, mac=True, machine_dir="Developer's Tools/bin")

    assert seen["_keychain_home"] == seen["_home"]


def test_team_selected_model_reaches_the_process_using_a_subscription(tmp_path):
    seen = _launch_on_machine(
        tmp_path,
        service={
            "base_url": "https://models.example.test",
            "token": "team-key",
            "model": "old-model",
        },
        chosen_model="selected-model",
    )
    assert seen["ANTHROPIC_MODEL"] == "selected-model"
    assert "ANTHROPIC_AUTH_TOKEN" not in seen
    assert "OWN_MODEL" not in seen


async def test_an_own_session_starts_on_a_deployment_with_no_metering_proxy(
    monkeypatch, tmp_path
):
    """The proxy's CA is a requirement of a subscription session the platform
    pays for; a deployment without one still runs its members' own."""
    monkeypatch.setattr(settings, "subscription_ca_backend_path", "")
    _hub, env, _project, _topic = await _subscription_screen(env=dict(OWN))
    assert "CHEESE_TUNNEL_URL" not in env
