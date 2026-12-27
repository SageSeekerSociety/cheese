"""The Claude Code adapter, and the whole of what is private to it.

What is inside this package is how ONE harness happens to work: a runner that
holds a headless ``claude -p`` by its stream-json pipes, the translation of its
records into the room's events, the launcher that pins the build and isolates
its config, and the remote-execution plugin that sends its tools to the room's
executor. None of it is a fact about running an agent.

So the boundary is the point. ``tests/unit/test_harness_boundary.py`` holds it:
outside this package you import from HERE, never from a submodule, and only a
name this file's ``__all__`` lists. That list is everything that crosses.
"""

from app.domain.agent.harness.claude_code import owner_login
from app.domain.agent.harness.claude_code.behaviour import declaration
from app.domain.agent.harness.claude_code.device_launch import (
    CLAUDE_MIN_VERSION,
    CLAUDE_PINNED_VERSION,
    DEVICE_TUNNEL_PROBE,
    ClaudeLaunch,
)
from app.domain.agent.harness.claude_code.events import Assembler
from app.domain.agent.harness.claude_code.remote_execution import (
    launch as executor_launch,
)
from app.domain.agent.harness.claude_code.remote_execution import (
    release as resident_release,
)
from app.domain.agent.harness.claude_code.remote_execution.private import (
    container_name as private_container_name,
)
from app.domain.agent.harness.claude_code.remote_execution.private import (
    target as private_execution_target,
)
from app.domain.agent.harness.claude_code.restore import Restore
from app.domain.agent.harness.claude_code.runner import AGENT_ENV, NEVER_STARTED, ended

__all__ = [
    "AGENT_ENV",
    "CLAUDE_MIN_VERSION",
    "CLAUDE_PINNED_VERSION",
    "DEVICE_TUNNEL_PROBE",
    "NEVER_STARTED",
    "Assembler",
    "ClaudeLaunch",
    "Restore",
    "declaration",
    "ended",
    "executor_launch",
    "owner_login",
    "private_container_name",
    "private_execution_target",
    "resident_release",
]
