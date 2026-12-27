"""The memory limits page's numbers, worked out by the code that enforces them.

Two pieces of `backend/app/domain/memory/` are asked for real: `files.breach`
(the single-entry limits every write goes through) and `index.render_index`
(the injection budget of the index a session opens with). The page then
re-computes the same answers in the browser (src/memory-limits.mjs) from the
constants below; build.mjs compares the two and fails if a sample differs, so a
change to the limits cannot leave the page describing the old ones.

Samples are indexed by whole numbers a reader can drag: how many memories a
scope holds and how many bytes each index line takes; how long a new memory's
name, description and body are, and whether it is a `communication` one. Every
synthetic index line has the same length (fixed-width names, ASCII
descriptions), so the browser only needs the count and the line's byte cost.

`index.py` names `sqlalchemy.orm.Mapped` in a typing protocol and nothing else
from SQLAlchemy; the docs build machine has no backend dependencies, so when
SQLAlchemy is missing a stand-in that only supports `Mapped[...]` takes its
place for that one import.
"""

import importlib.util
import json
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))

if importlib.util.find_spec("sqlalchemy") is None:
    # Type-only import in index.py (see the module docstring).
    class _Mapped:
        def __class_getitem__(cls, _item):
            return cls

    _sa = types.ModuleType("sqlalchemy")
    _orm = types.ModuleType("sqlalchemy.orm")
    _orm.Mapped = _Mapped
    _sa.orm = _orm
    sys.modules["sqlalchemy"] = _sa
    sys.modules["sqlalchemy.orm"] = _orm

from app.domain.memory import files  # noqa: E402
from app.domain.memory.index import line_of, render_index  # noqa: E402

CONSTANTS = (
    "NAME_MAX",
    "NAME_WIDTH",
    "DESCRIPTION_MAX",
    "BODY_MAX",
    "TALK_BODY_MAX",
    "INDEX_MAX_LINES",
    "INDEX_MAX_BYTES",
)

#: Every synthetic memory is `m-0001`, `m-0002`, … of this type in team.
TYPE = files.MemoryType.feedback
SCOPE = files.MemoryFileScope.team
START = datetime(2026, 1, 1, tzinfo=UTC)


def row(n: int, line_bytes: int, overhead: int) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        name=f"m-{n:04d}",
        memory_type=TYPE,
        description="x" * max(line_bytes - overhead, 0),
        updated_at=START + timedelta(minutes=n),
    )


#: Bytes of one synthetic line with an empty description: the least a line costs.
LINE_OVERHEAD = len(line_of(row(0, 0, 0)).encode())


def index_case(rows: int, line_bytes: int) -> dict:
    text = render_index([row(n, line_bytes, LINE_OVERHEAD) for n in range(rows)], SCOPE)
    kept = sum(1 for line in text.splitlines() if line.startswith("- `"))
    return {
        "rows": rows,
        "lineBytes": line_bytes,
        "keptLines": kept,
        "keptBytes": len(text.encode()),
        "truncated": kept < rows,
    }


def entry_case(name: int, description: int, body: int, talk: bool, new: bool) -> dict:
    """One memory being written, sized in characters: which limit refuses it."""
    memory = files.Memory(
        name="a" * name,
        type=files.MemoryType.communication if talk else files.MemoryType.project,
        description="述" * description,
        body="正" * body,
    )
    reason = files.breach(memory, files.MemoryFileScope.private, new=new)
    return {
        "name": name,
        "description": description,
        "body": body,
        "talk": talk,
        "new": new,
        "refused": reason is not None,
    }


json.dump(
    {
        "constants": {name: getattr(files, name) for name in CONSTANTS},
        "lineOverhead": LINE_OVERHEAD,
        "scope": SCOPE.value,
        "indexCases": [
            index_case(rows, line_bytes)
            for rows in (0, 50, 199, 200, 201, 400)
            for line_bytes in (LINE_OVERHEAD, 60, 128, 256, 400)
        ],
        "entryCases": [
            entry_case(name, description, body, talk, new)
            for name in (8, 64, 65, 200, 201)
            for description in (1, 120, 121)
            for body in (1, 300, 301, 1000, 1001)
            for talk in (False, True)
            for new in (False, True)
        ],
    },
    sys.stdout,
    ensure_ascii=False,
)
