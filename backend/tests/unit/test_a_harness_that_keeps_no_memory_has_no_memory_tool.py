"""Only a session whose harness keeps the project's memory (Claude Code) holds
`cheese_memory`: its session host writes ``CHEESE_KEEPS_MEMORY=1`` into the
session's environment, and the tool table offers the tool, and runs a call
of it, only then. A Codex or pi session neither sees it nor gets a call
through to the platform.

The tool is new with this change, so this could not be red against main.
"""

import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

_CHEESE = Path(__file__).resolve().parents[2] / "sandbox" / "cheese"
_ROOM = "11111111-1111-4111-8111-111111111111"


def _load():
    loader = SourceFileLoader("cheese_memory_gate", str(_CHEESE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


cheese = _load()


class Host:
    """Where the session runs: its environment, and the platform it asks."""

    def __init__(self, environ):
        self.environ = {"CHEESE_TOPIC": _ROOM, "CHEESE_PROJECT": "p", **environ}
        self.requests: list[dict] = []

    def request(self, plan):
        self.requests.append(plan)
        return {"data": {"entries": [], "next_cursor": None}}

    def sync_task(self, task_id):
        raise AssertionError("memory never touches the machine")


def _offered(environ) -> set[str]:
    return {row["name"] for row in cheese.offered_tools(environ)}


@pytest.mark.parametrize("environ", [{}, {"CHEESE_KEEPS_MEMORY": "0"}])
def test_a_session_that_keeps_no_memory_is_neither_offered_nor_runs_it(environ):
    host = Host(environ)

    assert "cheese_memory" not in _offered(host.environ)
    with pytest.raises(cheese.PlatformToolError):
        cheese.run_platform_tool(
            "cheese_memory", {"action": "list", "scope": "team"}, host
        )
    assert host.requests == []


def test_a_session_that_keeps_memory_asks_the_platform_for_this_conversation():
    host = Host({"CHEESE_KEEPS_MEMORY": "1"})

    assert "cheese_memory" in _offered(host.environ)
    cheese.run_platform_tool("cheese_memory", {"action": "list", "scope": "team"}, host)
    [asked] = host.requests
    assert (asked["method"], asked["path"]) == ("POST", f"/topics/{_ROOM}/memory/agent")
