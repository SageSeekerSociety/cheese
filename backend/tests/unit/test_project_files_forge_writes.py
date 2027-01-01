"""Project-level official file rules: `.gitignore` filtering, project checkout
live filesystem operations, and shared-workspace / per-person isolated PTY
shells in the executor.
"""

import base64
import json
import subprocess
import sys
import uuid
from types import SimpleNamespace

import pytest

from app.domain.agent.harness.claude_code.remote_execution import (
    runtime_context,
    runtime_core,
)
from app.domain.repository.forge_writes import gitignore_ancestors, is_ignored_by_rules
from tests.support import executor_release


def test_gitignore_ancestors_walks_root_down_to_parent():
    assert gitignore_ancestors("README.md") == [".gitignore"]
    assert gitignore_ancestors("src/app/main.py") == [
        ".gitignore",
        "src/.gitignore",
        "src/app/.gitignore",
    ]


def test_gitignore_rules_exclude_build_outputs_and_honor_negation_and_nesting():
    rules = {
        ".gitignore": b"dist/*\n*.o\n__pycache__/\n!dist/keep.txt\n",
        "src/.gitignore": b"*.generated.ts\n",
    }
    assert is_ignored_by_rules("dist/bundle.js", rules) is True
    assert is_ignored_by_rules("app/__pycache__", rules, is_dir=True) is True
    assert is_ignored_by_rules("src/main.o", rules) is True
    assert is_ignored_by_rules("app/__pycache__/a.pyc", rules) is True
    assert is_ignored_by_rules("src/api.generated.ts", rules) is True
    # Nested rule only applies inside src/
    assert is_ignored_by_rules("docs/api.generated.ts", rules) is False
    # Negation rule keeps explicitly un-ignored file
    assert is_ignored_by_rules("dist/keep.txt", rules) is False
    # Source files and `.gitignore` itself are never treated as ignored artifacts
    assert is_ignored_by_rules("src/main.c", rules) is False
    assert is_ignored_by_rules(".gitignore", rules) is False
    assert is_ignored_by_rules("src/.gitignore", rules) is False
    assert is_ignored_by_rules("dist/bundle.js", {}) is False


def test_project_task_fs_excludes_gitignored_artifacts_and_supports_force_sync(
    tmp_path,
):
    home = tmp_path / "home"
    checkout = home / ".cheese" / "checkout"
    checkout.mkdir(parents=True)
    subprocess.run(
        ["git", "-C", str(checkout), "init", "-q"],
        check=True,
        capture_output=True,
    )
    (checkout / ".gitignore").write_text("build/\n*.o\n", encoding="utf-8")
    (checkout / "src").mkdir()
    (checkout / "src" / "main.c").write_text(
        "int main() { return 0; }\n", encoding="utf-8"
    )
    (checkout / "src" / "main.o").write_bytes(b"\x7fELF")
    (checkout / "build").mkdir()
    (checkout / "build" / "app").write_bytes(b"bin")

    executor = SimpleNamespace(
        home=str(home),
        root=str(home / "room"),
        env={"HOME": str(home)},
    )

    tree = runtime_context.task_fs(executor, {"in_project": True, "operation": "tree"})
    paths = {item["path"] for item in tree["files"]}
    assert "src/main.c" in paths
    assert ".gitignore" in paths
    assert "src/main.o" not in paths
    assert "build/app" not in paths

    # Force-write syncs an official forge commit directly into the shared checkout.
    written = runtime_context.task_fs(
        executor,
        {
            "in_project": True,
            "operation": "write",
            "path": "src/main.c",
            "content": "int main() { return 42; }\n",
            "force": True,
        },
    )
    assert written["version"]
    read_back = runtime_context.task_fs(
        executor,
        {"in_project": True, "operation": "read", "path": "src/main.c"},
    )
    assert (
        base64.b64decode(read_back["data"]).decode("utf-8")
        == "int main() { return 42; }\n"
    )
    assert read_back["version"] == written["version"]


@pytest.mark.skipif(
    sys.platform == "win32", reason="a terminal is a POSIX pseudo-terminal"
)
def test_project_terminal_shares_checkout_while_isolating_shells_per_person(tmp_path):
    runtime = executor_release.install(tmp_path / "platform")
    home = tmp_path / "home"
    checkout = home / ".cheese" / "checkout"
    checkout.mkdir(parents=True)
    (home / "room").mkdir()
    state = tmp_path / "state"
    subprocess.run(
        [sys.executable, str(runtime), "start", "--state", str(state)],
        input=json.dumps({"workspace": str(home / "room"), "env": {"HOME": str(home)}}),
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    try:
        from tests.unit.test_a_persons_terminal_on_the_machine import (
            _attached,
            _Terminal,
        )

        def open_project_shell(owner: str, tid: str) -> _Terminal:
            conn = runtime_core.connect(state)
            header = {
                "method": "terminal",
                "params": {
                    "owner": owner,
                    "id": tid,
                    "in_project": True,
                    "caller": {"attachment": str(uuid.uuid4()), "author": owner},
                    "cols": 100,
                    "rows": 30,
                },
            }
            conn.sendall(json.dumps(header).encode() + b"\n")
            return _Terminal(conn).until(_attached)

        alice = open_project_shell("alice", "p1")
        bob = open_project_shell("bob", "p1")
        try:
            # Both shells land in the shared project checkout and see the same files.
            alice.type(
                "pwd && echo shared-from-alice > shared.txt && echo ALICE-$((40 + 2))\n"
            )
            alice.until(lambda t: "ALICE-42" in t.text())
            assert str(checkout.resolve()) in alice.text()

            bob.type("cat shared.txt && echo BOB-$((20 + 2))\n")
            bob.until(
                lambda t: "shared-from-alice" in t.text() and "BOB-22" in t.text()
            )
            # Output and shell lists remain strictly isolated per owner.
            assert "BOB-22" not in alice.text()
            assert runtime_core.request(state, "terminal_list", {"owner": "alice"}) == {
                "terminals": [
                    {"id": "p1", "ended": False, "number": 1, "program": None}
                ]
            }
            assert runtime_core.request(state, "terminal_list", {"owner": "bob"}) == {
                "terminals": [
                    {"id": "p1", "ended": False, "number": 1, "program": None}
                ]
            }
        finally:
            alice.close()
            bob.close()
    finally:
        subprocess.run(
            [sys.executable, str(runtime), "stop", "--state", str(state)],
            capture_output=True,
            timeout=30,
        )
