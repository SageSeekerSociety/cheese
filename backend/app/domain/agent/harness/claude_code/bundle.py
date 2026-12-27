"""The Claude Code runner archive the session machine runs.

The runner stamps a session's records with whose private memory they hold, and
shows the room a private call in the same shape a stored record is read in
(`session_record.privacy.hidden_input`). So that one pure module goes onto the
machine with the runner: the same code at both ends, not two versions that
ought to agree and are found not to the day they don't.
"""

from pathlib import Path

from app.domain.agent.harness.driven import bundle

#: 会话机上也要用的平台模块：别人看到的 private 调用长什么样。纯的：没有数据库、
#: 没有 IO。
PRIVACY_MODULES = (
    "domain/session_record/__init__.py",
    "domain/session_record/privacy.py",
)


def build() -> bytes:
    source = Path(__file__).resolve().parents[4]
    return bundle.build(
        "app.domain.agent.harness.claude_code.entry",
        (
            "domain/agent/harness/claude_code/journal.py",
            "domain/agent/harness/driven/lifecycle.py",
            "domain/agent/harness/claude_code/stuck.py",
            "domain/agent/harness/claude_code/compaction.py",
            "domain/agent/harness/claude_code/grant.py",
            "domain/agent/harness/claude_code/processes.py",
            "domain/agent/harness/claude_code/restore.py",
            "domain/agent/harness/claude_code/runner.py",
            "domain/agent/harness/claude_code/entry.py",
        ),
        extra={
            f"app/{relative}": (source / relative).read_text()
            for relative in PRIVACY_MODULES
        },
    )
