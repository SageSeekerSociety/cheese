"""A person's cleared memory leaves the answers their conversations kept

Revision ID: c4f1a7e2d9b3
Revises: 74772fa0e4c4
Create Date: 2026-12-02

Clearing a person's memory now takes the memory's words off what the answers
of their own 芝士 kept (``assistant_messages.parts``): each ``cheese_memory``
call keeps only its verb, and each memory card's copy is cleared as the card
itself is (``assistant.memory.clear``). A person who cleared before this
release still has those words in the answers kept before their clear; this
takes them off the same way.

Who cleared, and when, is read off their memory cards: a clear marks every
one of them ``cleared`` and writes it, so the latest ``updated_at`` among
them is their last clear. Only answers kept before it are touched; what their
芝士 remembered after it is not what they cleared.

Data only, on a handful of rows (none on dev when it was written), so one
pass in Python. Idempotent: a second run finds the same answers and writes
what they already hold. The previous release reads the rewritten parts as it
read them before, with less in them.
"""

import copy
import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c4f1a7e2d9b3"
down_revision: str | Sequence[str] | None = "74772fa0e4c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# `app.domain.assistant.memory.TOOL`, `CARD` and `CLEARED`, and below
# `cleared_parts` / `cleared_card` as of this revision, copied rather than
# imported so this migration keeps meaning what it meant when it was written.
_TOOL = "cheese_memory"
_CARD = "memory"
_CLEARED = "cleared"

_KEPT_BEFORE_A_CLEAR = sa.text(
    """
    SELECT m.id, m.parts
      FROM assistant_messages m
      JOIN assistant_conversations c ON c.id = m.conversation_id
      JOIN (
            SELECT user_id, max(updated_at) AS at
              FROM assistant_changes
             WHERE kind = :card AND (payload ->> :cleared)::boolean IS TRUE
             GROUP BY user_id
           ) cleared ON cleared.user_id = c.user_id
     WHERE m.created_at <= cleared.at
       AND (m.parts @> CAST(:own AS jsonb)
            OR m.parts @> CAST(:branch AS jsonb)
            OR m.parts @> CAST(:edit AS jsonb))
    """
)


def _cleared_card(card: dict) -> dict:
    out = copy.deepcopy(card)
    kept = out.setdefault("changed", {}).setdefault("memory", {})
    for side in ("before", "after"):
        if kept.get(side) is not None:
            kept[side] = ""
    kept["label"] = ""
    kept[_CLEARED] = True
    out[_CLEARED] = True
    return out


def _verb_only(args: object) -> str:
    try:
        said = json.loads(args) if isinstance(args, str) else None
    except ValueError:
        said = None
    verb = said.get("action") if isinstance(said, dict) else None
    return json.dumps({"action": verb}) if isinstance(verb, str) else ""


def _cleared_parts(parts: dict) -> dict:
    out = copy.deepcopy(parts)
    steps = [
        *(out.get("steps") or []),
        *(s for b in out.get("subagents") or [] for s in b.get("steps") or []),
    ]
    for step in steps:
        if step.get("name") != _TOOL:
            continue
        step["args"] = _verb_only(step.get("args"))
        step.pop("shown", None)
        if "failed" in step:
            step["failed"] = ""
    if out.get("edits"):
        out["edits"] = [
            _cleared_card(e) if e.get("kind") == _CARD else e for e in out["edits"]
        ]
    return out


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        _KEPT_BEFORE_A_CLEAR,
        {
            "card": _CARD,
            "cleared": _CLEARED,
            "own": json.dumps({"steps": [{"name": _TOOL}]}),
            "branch": json.dumps({"subagents": [{"steps": [{"name": _TOOL}]}]}),
            "edit": json.dumps({"edits": [{"kind": _CARD}]}),
        },
    ).all()
    for message_id, parts in rows:
        cleared = _cleared_parts(parts)
        if cleared == parts:
            continue
        bind.execute(
            sa.text(
                "UPDATE assistant_messages SET parts = CAST(:p AS jsonb) WHERE id = :id"
            ),
            {"p": json.dumps(cleared, ensure_ascii=False), "id": message_id},
        )


def downgrade() -> None:
    """The words taken off are gone: the person asked for them to be."""
