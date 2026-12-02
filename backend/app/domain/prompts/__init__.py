"""Every prompt the platform assembles: the prose in `pieces/*.md`, and for each
kind of session a profile (`profiles.py`) that says which pieces it reads, when,
and with which tools. Standard library only: the docs site's generator runs it
on a machine without the backend's dependencies.
"""

from app.domain.prompts.memory import (
    PERSON_TOLD,
    PRIVATE_INDEX_TOLD,
    TALK_TOLD,
    memory_block,
    private_index_note,
    talk_notes,
)
from app.domain.prompts.notices import (
    HIDDEN_TYPES,
    LEGACY_MARKER,
    NoticeType,
    blocked_report_reminder,
    notice_template,
    platform_prompt,
    silence_reminder,
    stale_checklist_reminder,
    stale_progress_reminder,
    still_working_reminder,
    strip_platform_notice,
    without_reminders,
)
from app.domain.prompts.opening import (
    OVERVIEW_DOC_CHAR_BUDGET,
    TOPIC_DOC_CHAR_BUDGET,
    TRACKED_SECTIONS,
    SessionOpening,
    became_task_prompt,
    build_session_opening,
    default_teaching_prompt,
    fit_doc_to_budget,
    opening_changes,
    stages_section,
    task_opening_prompt,
    task_section,
    task_wrap_up,
    teaching_section,
)
from app.domain.prompts.profile import Facts, Kind, Profile, ProfileError
from app.domain.prompts.profiles import PROFILES
from app.domain.prompts.render import (
    check,
    render_notice,
    render_opening,
    render_system,
    selected,
)
from app.domain.prompts.text import PieceError, in_language, piece

#: 读不到主会话系统提示词的每个分身都补这一段，同一份：Claude Code 起的 agent 由
#: SubagentStart hook 补在开头，pi 的分身追加在系统提示词末尾。
SUBAGENT_RULES = piece("system/subagent_rules")


def untitled_task(title_chars: int) -> str:
    """任务还没名字、平台自己又起不了名时，跟着这一轮的消息提醒一句。不进系统
    提示词：起完名就不该再说，而系统提示词在会话里是不变的。"""
    return piece("notices/untitled_task", title_chars=title_chars)


def left_unread(count: int, since: str, until: str, people: str, before: str) -> str:
    """一轮读入的消息有上限（`agent_input_window_*`），超出的那部分没有交给会话，
    它的已读位置却照样越过了它们：这一轮是唯一能说一声的时候。"""
    return piece(
        "notices/left_unread",
        count=count,
        since=since,
        until=until,
        people=people,
        before=before,
    )


def resume_notice() -> str:
    """The one thing that is true of a turn rather than of its session."""
    return piece("notices/resume")


__all__ = [
    "OVERVIEW_DOC_CHAR_BUDGET",
    "PERSON_TOLD",
    "PRIVATE_INDEX_TOLD",
    "HIDDEN_TYPES",
    "LEGACY_MARKER",
    "NoticeType",
    "PROFILES",
    "SUBAGENT_RULES",
    "TOPIC_DOC_CHAR_BUDGET",
    "TRACKED_SECTIONS",
    "Facts",
    "Kind",
    "PieceError",
    "Profile",
    "ProfileError",
    "SessionOpening",
    "became_task_prompt",
    "blocked_report_reminder",
    "build_session_opening",
    "check",
    "default_teaching_prompt",
    "fit_doc_to_budget",
    "in_language",
    "left_unread",
    "memory_block",
    "notice_template",
    "opening_changes",
    "piece",
    "platform_prompt",
    "private_index_note",
    "render_notice",
    "render_opening",
    "render_system",
    "resume_notice",
    "selected",
    "silence_reminder",
    "stages_section",
    "stale_checklist_reminder",
    "stale_progress_reminder",
    "still_working_reminder",
    "strip_platform_notice",
    "task_opening_prompt",
    "task_section",
    "TALK_TOLD",
    "talk_notes",
    "task_wrap_up",
    "teaching_section",
    "untitled_task",
    "without_reminders",
]
