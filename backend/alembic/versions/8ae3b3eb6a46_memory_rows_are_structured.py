"""Memory rows are structured; the session file tree and its index go

Revision ID: 8ae3b3eb6a46
Revises: e5a7c3d91b20
Create Date: 2026-12-01

Project memory stops living as a markdown file tree copied into every session
(`~/.cheese/memory/`, one `.md` per memory plus a hand-kept `MEMORY.md`) and
becomes rows the platform tool `cheese_memory` reads and writes directly
(docs/plans/2026-12-01-memory-tools-and-dream.md §1). In one transaction:

- `memory_files` gains `name`, `memory_type`, `description`, `body` and
  `provenance`, filled from each row's frontmatter; every `MEMORY.md` row is
  deleted after the lines of it that point at no memory are kept as a memory of
  their own; `path` and `content` are dropped.
- `memory_file_changes` names the memory instead of its file, may hold
  personal changes (no project), records which row and versions it was, and
  accepts the `assistant_tidy` writer; its `MEMORY.md` rows are deleted.
- `memory_handoffs_applied` is dropped: no seat hands a tree back any more.
- a skill proposal names the team memories it folds in by name, not by path;
  an old-table migration plan still waiting is closed, to be drafted again
  (production held none).
- `turn_memory_grants` is created: what one turn may do to memory.

This is a one-step cutover by the owner's ruling of 2026-12-01: the release
still serving while this runs breaks on the memory tables until the new one
takes over, and memory a running session wrote but had not synced is lost. The
way back is the backup taken before the deploy, restoring only the memory
tables (plan §9.2), so `downgrade` refuses.

The audit of production before this ran (plan §1.4 item 1) found 680 rows, no
pending migration plans, one row whose type is not a type, 24 descriptions
over 120 characters (6 over 200), two indexes with a title heading and one
index line pointing at a missing file; the rules below cover those and the
general case, since other deployments run this too. A row the rules cannot
turn into a valid memory raises, and nothing is changed.
"""

# migration-safety: allow-file constraint-not-valid, alter-column-existing — one-step cutover ruled by the owner on 2026-12-01: the memory tables hold under a thousand rows and are locked for the whole conversion anyway

import hashlib
import json
import re
from collections.abc import Sequence

import sqlalchemy as sa
from migration_helpers import with_lock_retries
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "8ae3b3eb6a46"
down_revision: str | Sequence[str] | None = "e5a7c3d91b20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# --- Frozen from app/domain/memory/files.py @ e65ffa8f4 (rule 8: no app.*) ---
_NAME_RE = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
_INDEX_LINE_RE = re.compile(
    r"\A\s*-\s*\[(?P<title>[^\]]*)\]\((?P<path>[^)]+)\)"
    r"\s*[—–-]?\s*(?P<hook>.*)\Z"
)
_TYPES = ("user", "feedback", "project", "reference", "communication")
INDEX_NAME = "MEMORY.md"
BODY_MAX = 1000
TALK_BODY_MAX = 300
# Column widths of the new columns.
NAME_WIDTH = 200
DESCRIPTION_WIDTH = 200
# Copied from app/domain/memory/writers.py as it is at this revision.
_WRITERS = (
    "turn",
    "dream_team",
    "dream_private",
    "panel",
    "restore",
    "skill",
    "migration",
    "assistant",
    "assistant_tidy",
)
#: Which types each scope may hold (app/domain/memory/rules.py at this revision).
_TYPE_SCOPE_CHECK = (
    "(scope = 'team' AND memory_type IN ('feedback', 'project', 'reference'))"
    " OR (scope = 'private')"
    " OR (scope = 'personal' AND memory_type IN"
    " ('user', 'feedback', 'project', 'reference'))"
)
#: What a scope's memory of a forbidden type becomes, and the fallback type for
#: a row whose type cannot be read. Never `communication`: that is the one type
#: a private note is carried into rooms with other people in, and only a row
#: the old talk view already carried keeps it (plan §1.4 item 3).
_DOWNGRADE = {"user": "project", "communication": "feedback"}
_FALLBACK_TYPE = "project"
EMPTY_BODY = "（这条旧记忆没有正文）"
RESCUED_NAME = "legacy-memory-index-notes"
RESCUED_DESCRIPTION = "旧索引里没有对应记忆的几行，切换时原样保留"
#: The summary of a migration plan this cutover closes (`memory_migration_plans`).
STALE_PLAN = "记忆切换成结构化之后，这份计划描述的文件和索引已经不在了；需要重新生成"


def _parse(text: str) -> tuple[dict[str, str], str, str | None]:
    """(frontmatter fields, body, why it is not a valid memory file or None)."""
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        return {}, text.strip(), "no-frontmatter"
    fields: dict[str, str] = {}
    error = None
    for line in match.group(1).splitlines():
        if not line.strip():
            continue
        key, separator, value = line.partition(":")
        if not separator:
            error = error or "bad-frontmatter-line"
            continue
        fields[key.strip().lower()] = value.strip()
    body = text[match.end() :].strip()
    if error is None:
        for required in ("name", "description", "type"):
            if not fields.get(required):
                error = f"missing-{required}"
                break
    if error is None and fields["type"] not in _TYPES:
        error = "bad-type"
    if error is None and not body:
        error = "empty-body"
    if error is None and not _NAME_RE.match(fields["name"]):
        error = "bad-name"
    return fields, body, error


def _slug(stem: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
    return (slug or "memory")[: NAME_WIDTH - 8]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _names(paths: list[str]) -> dict[str, str]:
    """Each path of one scope → a name unique in that scope."""
    names: dict[str, str] = {}
    taken: set[str] = set()
    # Valid ones first, so a valid name never gets a suffix to make room for a
    # dirty one.
    stems = {p: p[:-3] if p.endswith(".md") else p for p in paths}
    for path in sorted(paths, key=lambda p: (not _NAME_RE.match(stems[p]), p)):
        stem = stems[path]
        name = stem if _NAME_RE.match(stem) else _slug(stem)
        if name in taken:
            name = f"{name}-{hashlib.sha1(path.encode()).hexdigest()[:6]}"
        names[path] = name
        taken.add(name)
    return names


def _convert(row: dict, name: str, hooks: dict[str, str]) -> dict:
    """One memory file row → the structured columns."""
    fields, body, error = _parse(row["content"])
    scope = row["scope"]
    provenance: dict = {
        "source_kind": "legacy_file",
        "actor_handle": row["updated_by"] or "",
        "recorded_at": row["updated_at"],
    }
    if row["path"] != f"{name}.md":
        provenance["legacy_path"] = row["path"]
    kind = fields.get("type", "")
    if error is not None:
        provenance["legacy_flag"] = error
        # A row that is not a valid memory file was never in the talk view, so
        # it never keeps (or becomes) `communication`.
        if kind not in _TYPES or kind == "communication":
            kind = _FALLBACK_TYPE
    allowed = {
        "team": ("feedback", "project", "reference"),
        "private": _TYPES,
        "personal": ("user", "feedback", "project", "reference"),
    }[scope]
    if kind not in allowed:
        provenance["legacy_flag"] = provenance.get("legacy_flag") or f"{scope}-{kind}"
        kind = _DOWNGRADE.get(kind, _FALLBACK_TYPE)
        if kind not in allowed:
            kind = _FALLBACK_TYPE
    description = _one_line(fields.get("description", ""))
    if not description:
        description = _one_line(hooks.get(row["path"], ""))
    if not description:
        description = next(
            (_one_line(line) for line in body.splitlines() if line.strip()), name
        )
    if len(description) > DESCRIPTION_WIDTH:
        provenance["legacy_raw_description"] = description
        description = description[: DESCRIPTION_WIDTH - 1] + "…"
    extra = {
        k: v for k, v in fields.items() if k not in ("name", "description", "type")
    }
    if extra:
        provenance["legacy_extra_frontmatter"] = extra
    if not body:
        body = EMPTY_BODY
        provenance["legacy_empty"] = True
    if len(body) > (TALK_BODY_MAX if kind == "communication" else BODY_MAX):
        provenance["legacy_over_limit"] = True
    return {
        "id": row["id"],
        "name": name,
        "memory_type": kind,
        "description": description,
        "body": body,
        "provenance": json.dumps(provenance, ensure_ascii=False),
    }


def _index_leftovers(text: str, present: set[str]) -> tuple[dict[str, str], list[str]]:
    """(path → hook for each pointer line, lines kept as a memory of their own).

    A line is kept when it is neither blank, nor a markdown heading (an index's
    title), nor a pointer at a memory that exists: what it says is recorded
    nowhere else.
    """
    hooks: dict[str, str] = {}
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _INDEX_LINE_RE.match(line)
        if match is not None and match.group("path").strip() in present:
            path = match.group("path").strip()
            hooks[path] = match.group("hook").strip() or match.group("title").strip()
            continue
        kept.append(stripped)
    return hooks, kept


def _scope_key(row) -> tuple:
    return (row["project_id"], row["scope"], row["owner_handle"])


def upgrade() -> None:
    # Every table altered or dropped here, and the tables the new foreign keys
    # of `turn_memory_grants` point at.
    with_lock_retries(
        "memory_files, memory_file_changes, memory_handoffs_applied,"
        " project_skills, memory_migration_plans, agent_turns, projects"
    )
    bind = op.get_bind()

    op.add_column("memory_files", sa.Column("name", sa.String(NAME_WIDTH)))
    op.add_column("memory_files", sa.Column("memory_type", sa.String(16)))
    op.add_column(
        "memory_files", sa.Column("description", sa.String(DESCRIPTION_WIDTH))
    )
    op.add_column("memory_files", sa.Column("body", sa.Text()))
    op.add_column(
        "memory_files",
        sa.Column(
            "provenance",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    rows = [
        dict(r._mapping)
        for r in bind.execute(
            sa.text(
                "SELECT id, project_id, scope, owner_handle, path, content,"
                " updated_by, updated_at::text AS updated_at FROM memory_files"
            )
        )
    ]
    groups: dict[tuple, list[dict]] = {}
    for row in rows:
        groups.setdefault(_scope_key(row), []).append(row)

    converted: list[dict] = []
    rescued: list[dict] = []
    names_by_scope: dict[tuple, dict[str, str]] = {}
    for key, members in groups.items():
        files = [r for r in members if r["path"] != INDEX_NAME]
        index = next((r for r in members if r["path"] == INDEX_NAME), None)
        names = _names([r["path"] for r in files])
        names_by_scope[key] = names
        hooks, leftovers = _index_leftovers(
            index["content"] if index else "", {r["path"] for r in files}
        )
        converted += [_convert(r, names[r["path"]], hooks) for r in files]
        if leftovers:
            assert index is not None  # leftovers come from an index
            name, n = RESCUED_NAME, 2
            while name in names.values():
                name, n = f"{RESCUED_NAME}-{n}", n + 1
            body = "\n".join(leftovers)
            provenance = {
                "source_kind": "legacy_file",
                "actor_handle": index["updated_by"] or "",
                "recorded_at": index["updated_at"],
                "legacy_path": INDEX_NAME,
                "legacy_flag": "index-leftovers",
            }
            if len(body) > BODY_MAX:
                provenance["legacy_over_limit"] = True
            rescued.append(
                {
                    "project_id": key[0],
                    "scope": key[1],
                    "owner_handle": key[2],
                    "name": name,
                    "memory_type": _FALLBACK_TYPE,
                    "description": RESCUED_DESCRIPTION,
                    "body": body,
                    "provenance": json.dumps(provenance, ensure_ascii=False),
                    "updated_by": index["updated_by"] or "",
                }
            )

    if converted:
        bind.execute(
            sa.text(
                "UPDATE memory_files SET name = :name, memory_type = :memory_type,"
                " description = :description, body = :body,"
                " provenance = CAST(:provenance AS jsonb) WHERE id = :id"
            ),
            converted,
        )
    op.execute(
        sa.text("DELETE FROM memory_files WHERE path = :index").bindparams(
            index=INDEX_NAME
        )
    )
    if rescued:
        bind.execute(
            sa.text(
                "INSERT INTO memory_files (id, project_id, scope, owner_handle, path,"
                " content, name, memory_type, description, body, provenance,"
                " version, updated_by, created_at, updated_at)"
                " VALUES (gen_random_uuid(), :project_id, :scope, :owner_handle,"
                " :name || '.md', '', :name, :memory_type, :description, :body,"
                " CAST(:provenance AS jsonb), 1, :updated_by, now(), now())"
            ),
            rescued,
        )

    # Every row converted, and every row within the rules; else nothing changes.
    bad = bind.execute(
        sa.text(
            "SELECT count(*) FROM memory_files WHERE name IS NULL"
            " OR memory_type IS NULL OR description IS NULL OR body IS NULL"
            " OR body = '' OR description = '' OR NOT (" + _TYPE_SCOPE_CHECK + ")"
        )
    ).scalar_one()
    if bad:
        raise RuntimeError(
            f"{bad} memory rows could not be converted; nothing was changed"
        )

    for column in ("name", "memory_type", "description", "body"):
        op.alter_column("memory_files", column, nullable=False)
    op.drop_index("uq_memory_files_scope_path", table_name="memory_files")
    op.drop_index("uq_memory_files_personal_path", table_name="memory_files")
    # migration-safety: allow drop-column — one-step cutover ruled by the owner on 2026-12-01; errors from the release still serving are accepted
    op.drop_column("memory_files", "content")
    # migration-safety: allow drop-column — one-step cutover ruled by the owner on 2026-12-01; `name` replaces it
    op.drop_column("memory_files", "path")
    op.create_check_constraint(
        "ck_memory_files_memory_type",
        "memory_files",
        "memory_type IN ('user', 'feedback', 'project', 'reference', 'communication')",
    )
    op.create_check_constraint(
        "ck_memory_files_type_in_scope", "memory_files", _TYPE_SCOPE_CHECK
    )
    # migration-safety: allow index-not-concurrent — inside the cutover's lock on a table of under a thousand rows
    op.create_index(
        "uq_memory_files_scope_name",
        "memory_files",
        ["project_id", "scope", "owner_handle", "name"],
        unique=True,
    )
    # migration-safety: allow index-not-concurrent — inside the cutover's lock on a table of under a thousand rows
    op.create_index(
        "uq_memory_files_personal_name",
        "memory_files",
        ["owner_handle", "name"],
        unique=True,
        postgresql_where=sa.text("scope = 'personal'"),
    )
    # migration-safety: allow index-not-concurrent — inside the cutover's lock on a table of under a thousand rows
    op.create_index(
        "ix_memory_files_scope_updated",
        "memory_files",
        ["project_id", "scope", "owner_handle", sa.text("updated_at DESC")],
    )

    # --- memory_file_changes ---
    op.execute(
        sa.text("DELETE FROM memory_file_changes WHERE path = :index").bindparams(
            index=INDEX_NAME
        )
    )
    op.add_column("memory_file_changes", sa.Column("name", sa.String(NAME_WIDTH)))
    changes = [
        dict(r._mapping)
        for r in bind.execute(
            sa.text(
                "SELECT id, project_id, scope, owner_handle, path FROM memory_file_changes"
            )
        )
    ]
    renamed = []
    for change in changes:
        names = names_by_scope.get(_scope_key(change), {})
        path = change["path"]
        stem = path[:-3] if path.endswith(".md") else path
        name = names.get(path) or (stem if _NAME_RE.match(stem) else _slug(stem))
        renamed.append({"id": change["id"], "name": name})
    if renamed:
        bind.execute(
            sa.text("UPDATE memory_file_changes SET name = :name WHERE id = :id"),
            renamed,
        )
    op.alter_column("memory_file_changes", "name", nullable=False)
    # migration-safety: allow drop-column — one-step cutover ruled by the owner on 2026-12-01; `name` replaces it
    op.drop_column("memory_file_changes", "path")
    op.add_column("memory_file_changes", sa.Column("entry_id", sa.Uuid()))
    op.add_column("memory_file_changes", sa.Column("before_version", sa.Integer()))
    op.add_column("memory_file_changes", sa.Column("after_version", sa.Integer()))
    op.alter_column("memory_file_changes", "project_id", nullable=True)
    op.create_check_constraint(
        "ck_memory_file_changes_scope_project",
        "memory_file_changes",
        "(scope = 'personal' AND project_id IS NULL)"
        " OR (scope != 'personal' AND project_id IS NOT NULL)",
    )
    op.drop_constraint(
        "ck_memory_file_changes_writer", "memory_file_changes", type_="check"
    )
    op.create_check_constraint(
        "ck_memory_file_changes_writer",
        "memory_file_changes",
        "writer IN (" + ", ".join(f"'{w}'" for w in _WRITERS) + ")",
    )
    # migration-safety: allow index-not-concurrent — inside the cutover's lock on a table of a few hundred rows
    op.create_index(
        "ix_memory_file_changes_personal_created",
        "memory_file_changes",
        ["owner_handle", sa.text("created_at DESC")],
        postgresql_where=sa.text("scope = 'personal'"),
    )

    # --- skill proposals: the team memories a proposal folds in, by name ---
    proposals = [
        dict(r._mapping)
        for r in bind.execute(
            sa.text(
                "SELECT id, project_id, proposal::text AS proposal FROM project_skills"
                " WHERE jsonb_typeof(proposal->'absorbs') = 'array'"
                " AND jsonb_array_length(proposal->'absorbs') > 0"
            )
        )
    ]
    for proposal in proposals:
        body = json.loads(proposal["proposal"])
        names = names_by_scope.get((proposal["project_id"], "team", ""), {})
        absorbs = []
        for item in body["absorbs"]:
            path = str(item.get("path") or item.get("name") or "")
            path = path.removeprefix("team/")
            stem = path[:-3] if path.endswith(".md") else path
            name = names.get(path) or (stem if _NAME_RE.match(stem) else _slug(stem))
            absorbs.append({"name": name, "title": item.get("title") or name})
        body["absorbs"] = absorbs
        bind.execute(
            sa.text(
                "UPDATE project_skills SET proposal = CAST(:proposal AS jsonb)"
                " WHERE id = :id"
            ),
            {"id": proposal["id"], "proposal": json.dumps(body, ensure_ascii=False)},
        )

    # --- old-table migration plans still waiting describe files and an index
    # that no longer exist; they are closed, to be drafted again.
    op.execute(
        sa.text(
            "UPDATE memory_migration_plans SET status = 'failed', summary = :why,"
            " updated_at = now() WHERE status IN ('draft', 'approved')"
        ).bindparams(why=STALE_PLAN)
    )

    # migration-safety: allow drop-table — one-step cutover ruled by the owner on 2026-12-01; no seat hands a tree back any more
    op.drop_table("memory_handoffs_applied")

    op.create_table(
        "turn_memory_grants",
        sa.Column(
            "work_id",
            sa.Uuid(),
            sa.ForeignKey(
                "agent_turns.id",
                ondelete="CASCADE",
                name="fk_turn_memory_grants_work_id_agent_turns",
            ),
            primary_key=True,
        ),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey(
                "projects.id",
                ondelete="CASCADE",
                name="fk_turn_memory_grants_project_id_projects",
            ),
            nullable=False,
        ),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("agent_handle", sa.String(128), nullable=False),
        sa.Column("harness", sa.String(32), nullable=False),
        sa.Column("launch_id", sa.String(128), nullable=False),
        sa.Column("host_id", sa.String(128), nullable=False),
        sa.Column("allow_team_write", sa.Boolean(), nullable=False),
        sa.Column("private_mode", sa.String(16), nullable=False),
        sa.Column(
            "allowed_owners",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("grant_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "private_mode IN ('none', 'full', 'communication')",
            name="ck_turn_memory_grants_private_mode",
        ),
    )
    op.create_index(
        "ix_turn_memory_grants_project_id", "turn_memory_grants", ["project_id"]
    )


def downgrade() -> None:
    raise RuntimeError(
        "irreversible: memory rows were converted and MEMORY.md deleted in one step;"
        " roll back by restoring the memory tables from the pre-deploy backup"
        " (docs/plans/2026-12-01-memory-tools-and-dream.md §9.2)"
    )
