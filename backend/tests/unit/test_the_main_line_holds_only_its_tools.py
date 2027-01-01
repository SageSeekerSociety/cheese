"""The channel's main line holds full file and document tools for light work,
and refuses task-only tools before they reach the platform.

The main line talks with members, handles quick answers, document writing, and
small file edits directly, and delegates heavy or isolated work to dedicated
task sessions. Its launch says what it holds (`session_env`), and the
platform's tool table is read through that on every harness (`sandbox/cheese`
`offered_tools`, `run_platform_tool`).
"""

import importlib.util
import json
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

from app.domain.agent.harness.claude_code.remote_execution.client import (
    NARROWABLE_NATIVE,
)
from app.domain.agent.room.system_prompt import TOOLS_ENV, session_env
from app.domain.prompts import Kind

_CHEESE = Path(__file__).resolve().parents[2] / "sandbox" / "cheese"


def _load():
    loader = SourceFileLoader("cheese_main_line_tools", str(_CHEESE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


cheese = _load()


class Host:
    def __init__(self, environ):
        self.environ = dict(environ)
        self.requests: list[dict] = []

    def request(self, plan):
        self.requests.append(plan)
        return {"data": {}}

    def sync_task(self, task_id):
        raise AssertionError("no machine is reached")


def _offered(environ) -> dict[str, list[str] | None]:
    out = {}
    for row in cheese.offered_tools(environ):
        action = row["inputSchema"]["properties"].get("action")
        out[row["name"]] = sorted(action["enum"]) if action else None
    return out


def test_the_main_line_holds_full_file_and_document_tools_and_no_task_only_tools():
    env = session_env(Kind.main_line)
    offered = _offered(env)
    assert "chat_send" in offered
    assert offered["cheese_doc"] == ["edit", "get", "list", "new", "set"]
    assert "cheese_library" in offered
    assert "cheese_canvas" in offered
    assert "cheese_app" in offered
    assert "open" in (offered["cheese_task"] or [])
    assert "tell" in (offered["cheese_task"] or [])

    # Task-only tools stay out of the main line.
    assert "cheese_card" not in offered
    assert "todo_write" not in offered
    assert "state" not in (offered["cheese_task"] or [])

    # Native file/code tools are held and not stripped by NARROWABLE_NATIVE.
    held = set(json.loads(env[TOOLS_ENV]))
    for native in ("Read", "Write", "Edit", "Glob", "Grep", "Bash", "Skill"):
        assert native in held
    disallowed = {tool for tool in NARROWABLE_NATIVE if tool not in held}
    for native in ("Read", "Write", "Edit", "Glob", "Grep", "Bash"):
        assert native not in disallowed
    assert "Agent" in disallowed


def test_a_call_outside_what_the_main_line_holds_is_refused():
    host = Host(session_env(Kind.main_line))
    with pytest.raises(cheese.PlatformToolError):
        cheese.run_platform_tool(
            "cheese_task", {"action": "state", "state": "working"}, host
        )
    assert host.requests == []


def test_a_task_session_is_offered_the_whole_table():
    assert _offered(session_env(Kind.task)) == _offered({})
