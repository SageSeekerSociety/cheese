"""Build the standalone executor installation sent through DeviceHub.exec."""

import base64
import functools
import hashlib
import hmac
import json
from pathlib import Path

from app.core.config import settings
from app.domain.agent import (
    environment_runner,
    forge_cli,
    machine_tunnel,
    package_mirrors,
    preview_tunnel,
    rootfs_snapshot,
    sandbox_image,
    toolchain,
)
from app.domain.agent.harness.claude_code.remote_execution import (
    bootstrap,
    cli_client,
    confinement,
    private,
    runtime,
    sandbox_host,
)
from app.domain.agent.machine_launcher import CHEESE_PREVIEW_UP, toolchain_fetcher
from app.domain.agent.place import PLATFORM_PYTHON, session_platform_dirs
from app.domain.project_skill.service import project_skill_names, session_skill_files
from app.domain.skill_library import (
    SKILLS_SHIPPED_BEFORE_THE_LIST,
    shipped_skill_names,
)

# What the session's Stop checkpoint runs on the executor (`runtime.control`):
# every task checkout with unpushed commits pushed.
CHEESE_SYNC_SCRIPT = """#!/bin/sh
exec cheese sync --all
"""

#: The platform's CLI as a room runs it by name (`cheese …`), the end-of-turn
#: checkpoint (`cheese-sync`) included: its client, shipped beside it, runs on
#: the platform's Python (`place.PLATFORM_PYTHON`), never on the `python3` a
#: room's PATH finds, which is the project's and may be broken or missing.
CHEESE_CLI_SCRIPT = (
    f'#!/bin/sh\nexec {PLATFORM_PYTHON} "$(dirname -- "$0")/../cli_client.py" "$@"\n'
)


class SandboxRefused(RuntimeError):
    """The machine refused to install a room's executor because it cannot
    give the room its isolated environment (`bootstrap.SandboxUnavailable`).
    ``said`` is the sentence for its owner about what would let it."""

    def __init__(self, said: dict):
        super().__init__(said.get("key"))
        self.said = said


def refused(installed: dict) -> SandboxRefused | None:
    """The refusal an install's exec result reports, if it is one: the last
    line of its stderr. What the install said before it — how far a download
    got — is not the refusal."""
    if installed.get("exit") != bootstrap.SANDBOX_UNAVAILABLE_EXIT:
        return None
    said = (installed.get("stderr") or "").strip().splitlines()
    return SandboxRefused(json.loads(said[-1] if said else ""))


_IMAGE_UNSPECIFIED = object()


def can_prepare(info, sandbox=None, image=_IMAGE_UNSPECIFIED):
    """Whether the running executor that answered `info` can be prepared in
    place: it runs this release, and, when `sandbox` is given, runs in a
    sandbox exactly when asked to. One that does not is installed again, and
    the install replaces it once it is idle (`bootstrap.prepared`)."""
    return (
        (sandbox is None or bool(info.get("sandbox")) == bool(sandbox))
        and (
            image is _IMAGE_UNSPECIFIED
            or (info.get("sandbox_image") or None) == (image or None)
        )
        and "prepare" in info.get("capabilities", [])
        and not info.get("upgrading")
        and info.get("protocol_version") == runtime.PROTOCOL_VERSION
        and all(
            info.get("files", {}).get(name) == digest
            for name, digest in _file_digests().items()
        )
    )


BACKEND = Path(__file__).resolve().parents[6]


def file_sources():
    return dict(_file_sources())


# Read and hashed once per process: these are the image's own files, fixed for
# as long as it runs, and every tool call a session makes compares against them
# (`machine.session_work`), each time on the event loop every request shares.
@functools.cache
def _file_sources():
    return {
        "remote-execution/bootstrap.py": Path(bootstrap.__file__).read_text(),
        "remote-execution/bin/cheese": CHEESE_CLI_SCRIPT,
        "remote-execution/cli_client.py": Path(cli_client.__file__).read_text(),
        "remote-execution/bin/gh": Path(forge_cli.__file__).read_text(),
        "remote-execution/bin/fj": Path(forge_cli.__file__).read_text(),
        "cheese-environment.py": Path(environment_runner.__file__).read_text(),
        "cheese-toolchain": toolchain_fetcher(),
        "cheese-tunnel.py": Path(machine_tunnel.__file__).read_text(),
        "cheese-preview.py": Path(preview_tunnel.__file__).read_text(),
        "cheese-preview-up": CHEESE_PREVIEW_UP,
        "cheese-sync": CHEESE_SYNC_SCRIPT,
        "remote-execution/sandbox_host.py": Path(sandbox_host.__file__).read_text(),
        "remote-execution/sandbox_image.py": Path(sandbox_image.__file__).read_text(),
        "remote-execution/confinement.py": Path(confinement.__file__).read_text(),
        "remote-execution/rootfs_snapshot.py": Path(
            rootfs_snapshot.__file__
        ).read_text(),
        **{
            name: (BACKEND / source).read_text()
            for name, source in runtime.RELEASE_FILES.items()
        },
    }


@functools.cache
def _file_digests():
    return {
        name: hashlib.sha256(content.encode()).hexdigest()
        for name, content in _file_sources().items()
    }


def payload_for(
    project_id, resource_id, env, known_files=None, *, sandbox, platform_machine
):
    """What the executor is installed or prepared from. ``sandbox`` says
    whether it runs in a sandbox of its own (`confinement.sandbox_argv`) or over
    the whole machine, as the room's access to that machine decides.
    ``platform_machine``: the platform provisioned the machine, so the install
    may add what a sandbox needs there and the sandbox gets a network and
    limits of its own, sent here. On a machine a person enrolled nothing is
    installed and there is no root to give either: its sandbox is sent
    without limits and shares the machine's network."""
    files = file_sources()
    values = {
        name: value
        for name, value in env.items()
        if name.startswith(("CHEESE_", "GIT_"))
    }
    environment = (
        json.loads(values.pop("CHEESE_ENVIRONMENT"))
        if values.get("CHEESE_ENVIRONMENT")
        else None
    )
    image = values.pop("CHEESE_SANDBOX_IMAGE", None)
    root_snapshot = values.pop("CHEESE_ROOT_SNAPSHOT", None)
    return {
        "protocol_version": runtime.PROTOCOL_VERSION,
        "toolchain_fonts": toolchain.fonts_pin(),
        "sandbox": (
            {
                "memory_mb": settings.cloud_sandbox_memory_mb,
                "swap_mb": settings.cloud_sandbox_swap_mb,
                "cpus": settings.cloud_sandbox_cpus,
                "pids": settings.cloud_sandbox_pids,
                "disk_mib": settings.cloud_sandbox_disk_budget_gb * 10**9 >> 20,
                "inodes": settings.cloud_sandbox_inode_budget,
            }
            if platform_machine
            else {"limits": None}
        )
        if sandbox
        else None,
        "platform_machine": platform_machine,
        "sandbox_image": (image or None) if sandbox and platform_machine else None,
        "root_snapshot": json.loads(root_snapshot) if root_snapshot else None,
        "project": str(project_id),
        "resource": str(resource_id),
        "proxy_proof": hmac.new(
            settings.sandbox_signing_secret.encode(),
            f"machine-proxy:{project_id}".encode(),
            hashlib.sha256,
        ).hexdigest(),
        "env": values,
        "environment": environment,
        # Where this room's package downloads come from. The addresses travel
        # here rather than through `env`, which is the *session's* environment:
        # this is the platform's own policy for the machine, and the executor
        # decides from it, on the machine, which mirrors answer (`bootstrap`).
        "package_mirrors": package_mirrors.configuration(settings),
        # Carried as content, not as a release file: the agent's shell runs on
        # THIS machine, and the skill text it was handed names
        # `$CLAUDE_CONFIG_DIR/skills/...` — a path that only resolves here. The
        # executor has no claude of its own, so nothing else on this side
        # installs them (bootstrap.prepared writes them out). Kept out of
        # `file_sources()` on purpose: a skill edit is not a reason to
        # restart every room's executor, and the release digest would make it one.
        "skills": session_skill_files(project_id),
        # The project's own skills, by folder: one deleted since the last
        # prepare is removed from the machine instead of lingering there.
        "project_skills": project_skill_names(project_id),
        # The platform's own, so a skill it stopped shipping is removed here.
        "platform_skills": shipped_skill_names(),
        "skills_before_list": list(SKILLS_SHIPPED_BEFORE_THE_LIST),
        "file_names": list(files),
        "files": {
            name: base64.b64encode(content.encode()).decode()
            for name, content in files.items()
            if (known_files or {}).get(name) != _file_digests()[name]
        },
    }


def script(project_id, resource_id, env, *, sandbox, platform_machine):
    payload = payload_for(
        project_id,
        resource_id,
        env,
        sandbox=sandbox,
        platform_machine=platform_machine,
    )
    return (
        _file_sources()["remote-execution/bootstrap.py"]
        + "\nconfigure(json.loads("
        + repr(json.dumps(payload))
        + "))\n"
    )


# The install's own sandbox check, alone: what a machine a person enrolled
# answers when it connects (`device.sandbox`), so the answer recorded for it is
# the one its install would give.
_SANDBOX_CHECK = """
try:
    sandbox_tools(None, False)
    print(json.dumps({"isolates": True}))
except SandboxUnavailable as exc:
    print(json.dumps({"isolates": False, "said": exc.said}))
"""


def sandbox_check_script() -> str:
    return Path(bootstrap.__file__).read_text() + _SANDBOX_CHECK


def private_script(target: dict, env: dict) -> str:
    source = Path(private.__file__).read_text()
    return (
        "import json, os\n"
        f"scope = {{'__name__': 'cheese_private_executor'}}\nexec({source!r}, scope)\n"
        f"target = json.loads({json.dumps(target)!r})\n"
        f"env = json.loads({json.dumps(env)!r})\n"
        "from pathlib import Path\n"
        "directory = Path(target['home'].replace('${CHEESE_PROFILE_ROOT:-.cheese}', os.environ.get('CHEESE_PROFILE_ROOT', '.cheese')).replace('$HOME', str(Path.home())))\n"
        "print(json.dumps(scope['ensure'](target, directory, env)))\n"
    )


def relay_script(target: dict, env: dict, *, cap: int) -> str:
    """The program that makes a member's private chat ready on the session
    host when the member's own Claude Code runs on their computer and its
    commands come through the platform (`private_chat.relay_targets`): the
    oldest of the member's other containers go until this one is one of at
    most ``cap`` (`private.make_room`), and the container is started, or
    reused and given ``env`` (`private.ensure`).

    The chat's home there holds nothing but the target and the `private.py`
    that releases it, where the room's cleanup reads them on that host
    (`resource_cleanup.target_markers`, `private_helper`): no session runs
    there, so no launcher writes them. Prints which containers were taken."""
    source = Path(private.__file__).read_text()
    return (
        "import json, os\n"
        "from pathlib import Path\n"
        f"source = {source!r}\n"
        "scope = {'__name__': 'cheese_private_executor'}\nexec(source, scope)\n"
        f"target = json.loads({json.dumps(target)!r})\n"
        f"env = json.loads({json.dumps(env)!r})\n"
        "home = Path(target['home'].replace('${CHEESE_PROFILE_ROOT:-.cheese}', "
        "os.environ.get('CHEESE_PROFILE_ROOT', '.cheese')).replace('$HOME', "
        "str(Path.home())))\n"
        f"installed = home / {session_platform_dirs()[0]!r}\n"
        "(installed / 'remote-execution').mkdir(parents=True, exist_ok=True, mode=0o700)\n"
        "(installed / 'remote-execution' / 'private.py').write_text(source)\n"
        "(installed / 'remote-target.json').write_text(json.dumps(target))\n"
        f"taken = scope['make_room'](target, {int(cap)})\n"
        "scope['ensure'](target, home, env)\n"
        "print(json.dumps({'taken': taken}))\n"
    )
