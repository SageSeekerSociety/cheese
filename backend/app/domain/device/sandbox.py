"""Whether a machine a person enrolled can give a session a sandbox.

Settled when the machine connects, and again when its owner asks, by running
on it the check its install runs (`executor_launch.sandbox_check_script`), and
kept (`DeviceSandboxRow`): the automatic pick passes over a machine that said
it cannot (`DeviceService.refusing_sandboxes`), a room choosing it is told so
before anything is installed, and its owner reads the machine's own reason on
the devices page, in their language. A Cloud machine is the platform's, which
adds what its sandbox needs, so it is never asked.
"""

import json
import logging
import re
import shlex

from app.core import sentences
from app.core.device_programs import PLATFORM_PYTHON
from app.domain.device.repository import Device
from app.domain.device.service import DeviceService
from app.domain.device.supply import Supply

logger = logging.getLogger(__name__)


async def ask(hub, device_id: str, program: str) -> tuple[bool, dict | None] | None:
    """Run the check on the machine: whether it can, and if not the sentence
    for its owner about why (``{"key", "params"}``, the `apiError` catalog's).
    None when the machine gave no answer to read, which records nothing.
    Raises what ``hub.exec`` raises when the machine is not there."""
    result = await hub.exec(
        device_id, [PLATFORM_PYTHON, "-"], stdin=program, timeout=90
    )
    try:
        answer = json.loads(str(result.get("stdout") or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        answer = None
    if result.get("exit") != 0 or not isinstance(answer, dict):
        logger.warning(
            "sandbox check gave no answer on %s: %s",
            device_id,
            str(result.get("stderr") or "")[-500:],
        )
        return None
    said = answer.get("said")
    return bool(answer.get("isolates")), said if isinstance(said, dict) else None


async def refresh(service: DeviceService, hub, device: Device, program: str) -> None:
    """Ask a machine a person enrolled and keep its answer."""
    if device.supply is not Supply.self_hosted:
        return
    answer = await ask(hub, device.device_id, program)
    if answer is not None:
        isolates, said = answer
        await service.record_sandbox_check(
            device.device_id, isolates=isolates, reason=kept(said)
        )


def kept(said: dict | None) -> str | None:
    """The sentence a machine said, as `device_sandbox.reason` keeps it."""
    return json.dumps(said)[:1000] if said else None


def status(check) -> dict | None:
    """What the machine last said, for its owner to read; None when it has not
    been asked yet."""
    if check is None:
        return None
    said = _sentence(check.reason)
    return {
        "isolates": check.isolates,
        # The sentence for its owner, rendered in their language.
        "reason": said,
        "command": fix_command(said),
        "checked_at": check.checked_at.isoformat(),
    }


def for_connector(check) -> dict | None:
    """What the machine last said, for `cheesehost link connect` to print
    after it connects: the sentence in English, which is what the command
    line speaks, and the command that fixes it."""
    if check is None:
        return None
    said = _sentence(check.reason)
    return {
        "isolates": check.isolates,
        "reason": sentences.render(said, "en") if said else None,
        "command": fix_command(said),
        "checked_at": check.checked_at.isoformat(),
    }


# A profile name as `cheesehost --profile` takes it (`config.ProfilePath`).
_PROFILE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_SYSCTL = (
    "echo {} | sudo tee /etc/sysctl.d/90-cheese-userns.conf && sudo sysctl --system"
)


def fix_command(said: dict | None) -> str | None:
    """The one command that, run on the machine, removes what it said stops
    the sandbox; None where no command does (Windows, a Mac without
    `sandbox-exec`, an error the machine reported as it was).

    The account and profile are the connector's own (`bootstrap
    .connector_identity`). They come from the machine and the command is
    copied into a root shell there, perhaps by an administrator who is not
    its owner, so the account is shell-quoted and a profile that is not one
    `cheesehost` accepts is left out."""
    if not said:
        return None
    params = said.get("params") or {}
    profile = str(params.get("profile") or "")
    cheesehost = (
        f"--profile {profile} "
        if _PROFILE.fullmatch(profile) and profile != "default"
        else ""
    )
    match said.get("key"):
        case "sandboxAppArmor":
            user = params.get("user")
            account = f" --user {shlex.quote(str(user))}" if user else ""
            return f'sudo "$(command -v cheesehost)" {cheesehost}sandbox allow{account}'
        case "sandboxNotPlaced":
            return f"cheesehost {cheesehost}link connect"
        case "sandboxUsernsCloneOff":
            return _SYSCTL.format("kernel.unprivileged_userns_clone=1")
        case "sandboxUserNamespacesOff":
            return _SYSCTL.format("user.max_user_namespaces=15000")
    return None


def _sentence(reason: str | None) -> dict | None:
    """``reason`` as the sentence it keeps, or None for a row whose reason is
    not one: English text written before reasons were keyed, which the release
    still serving during a deploy can write too. The devices page asks the
    machine again as it opens, which replaces it."""
    try:
        said = json.loads(reason or "")
    except ValueError:
        return None
    return said if isinstance(said, dict) and isinstance(said.get("key"), str) else None
