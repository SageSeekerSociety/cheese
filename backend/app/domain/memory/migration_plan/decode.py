"""模型的输出 → 校验过的一串决定，再合成一份计划。

`decode_answer` 只认两种形状的 JSON（`{"decisions": [...]}` 和裸的 `[...]`），
`build_plan` 把调用方读好的旧记忆（`OldEntry`）和这串决定合成一份
`MigrationPlan`。这一块判的是「这份计划搬不搬得动」：去处不合法、缺理由、目标那条
记忆不存在、private 升级进 team…… 每一条拒绝都点名**是哪一条、哪里不对**，因为这次
迁移要人复核。

形状和常量在 `plan.py`，要写的记忆由 `layout.py` 码，报告在 `report.py`。
"""

import json

from app.core.sentences import listing, say
from app.domain.memory.files import MemoryFileScope, MemoryType, clean_name, valid_name
from app.domain.memory.migration_sources import OldEntry, Source, sources_digest

from .layout import Existing, _lay_out
from .plan import (
    _ALLOWED_TYPES,
    REASON_MAX,
    Decision,
    Destination,
    MigrationError,
    MigrationPlan,
    where_of,
)


def decode_answer(answer: str) -> list[dict]:
    """模型那段 JSON → 一串原始决定。

    只认两种形状：`{"decisions": [...]}` 和裸的 `[...]`。别的都是错——一个能
    「尽力而为」地解析的读取器，会在模型少写半个花括号时把大部分决定读成空，而
    空决定在这里意味着「有几条旧记忆没有去处」，那正是最不能猜的地方。
    """
    text = answer.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        text = text.rsplit("```", 1)[0]
        text = text.strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MigrationError(say("migrationNotJson", error=str(exc))) from exc
    if isinstance(parsed, dict):
        parsed = parsed.get("decisions")
    if not isinstance(parsed, list):
        raise MigrationError(say("migrationNoDecisions"))
    decisions: list[dict] = []
    for item in parsed:
        if not isinstance(item, dict):
            raise MigrationError(say("migrationDecisionNotObject", item=repr(item)))
        decisions.append(item)
    return decisions


def build_plan(
    *,
    project_id: str,
    entries: list[OldEntry],
    existing: Existing,
    owners: list[str],
    raw_decisions: list[dict],
) -> MigrationPlan:
    """决定 → 完整计划（要写什么 + 报告）。

    `existing` 是现在已经有的记忆：位置（`team/x`、`private/alice/y`）→ 那一条和
    它的版本，由调用方从 `memory_files` 读出来，这里只看不读。`owners` 是**可以收
    private 记忆的人**：一个还没有私人记忆的人可以现有，一个不在名单上的人不行
    ——那是把记忆写给一个不存在的人。
    """
    by_id = {entry.source_id: entry for entry in entries}
    if len(by_id) != len(entries):
        raise MigrationError(say("migrationDuplicateSource"))
    decisions = _decisions(raw_decisions, by_id=by_id, owners=owners, existing=existing)
    planned, suggestions = _lay_out(decisions=decisions, existing=existing)
    return MigrationPlan(
        project_id=project_id,
        sources=tuple(entries),
        decisions=tuple(decisions),
        memories=tuple(planned),
        suggestions=tuple(suggestions),
        team_before=sum(1 for where in existing if where.startswith("team/")),
        sources_digest=sources_digest(entries),
        raw_decisions=tuple(raw_decisions),
    )


def _decisions(
    raw: list[dict],
    *,
    by_id: dict[str, OldEntry],
    owners: list[str],
    existing: Existing,
) -> list[Decision]:
    """一串原始决定 → 校验过的决定，**一条旧记忆都不许漏**。

    `keep` 是「能写的地方」：`team` 永远可以（一个项目的 team 记忆还没写过就是
    空的），`private/<handle>` 要这个人在名单上（名单里已经包括有私人记忆的人）。
    别的一律拒——写给一个不存在的人，和写错地方是同一种错。
    """
    keep = {"team"} | {where_of(MemoryFileScope.private, owner) for owner in owners}
    decisions: list[Decision] = []
    seen: set[str] = set()
    for item in raw:
        decision = _one(item, by_id=by_id, owners=owners, keep=keep)
        if decision.source_id in seen:
            raise MigrationError(
                say("migrationTwoDestinations", source=decision.source_id)
            )
        seen.add(decision.source_id)
        target = decision.target_where()
        if decision.destination is Destination.merge and target not in existing:
            raise MigrationError(
                say(
                    "migrationMergeTargetMissing",
                    source=decision.source_id,
                    target=target,
                )
            )
        if (
            decision.destination in (Destination.team, Destination.private)
            and target in existing
        ):
            # 新建一条撞上已经存在的那一条，落笔就是**整条覆盖**——把那条记忆连同
            # 别人写进去的东西一起换掉。这次迁移没有「覆盖」这个动作：要动一条已经
            # 存在的记忆，只有 merge。
            raise MigrationError(
                say("migrationCreateExists", source=decision.source_id, target=target)
            )
        decisions.append(decision)
    missing = sorted(set(by_id) - seen)
    if missing:
        raise MigrationError(
            say(
                "migrationUnplaced",
                count=len(missing),
                sources=listing(missing[:10]),
                more="…" if len(missing) > 10 else "",
            )
        )
    return decisions


def _one(
    item: dict,
    *,
    by_id: dict[str, OldEntry],
    owners: list[str],
    keep: set[str],
) -> Decision:
    source_id = str(item.get("source") or item.get("source_id") or "").strip()
    if source_id not in by_id:
        raise MigrationError(say("migrationUnknownSource", source=repr(source_id)))
    entry = by_id[source_id]
    raw_destination = str(item.get("destination") or "").strip().lower()
    try:
        destination = Destination(raw_destination)
    except ValueError as exc:
        raise MigrationError(
            say(
                "migrationDestinationInvalid",
                source=source_id,
                destination=repr(raw_destination),
            )
        ) from exc
    reason = " ".join(str(item.get("reason") or "").split())[:REASON_MAX]
    if not reason:
        raise MigrationError(say("migrationNoReason", source=source_id))
    scope: MemoryFileScope | None = None
    if destination is Destination.private:
        scope = MemoryFileScope.private
    elif destination is Destination.merge:
        scope = (
            MemoryFileScope.private
            if str(item.get("scope") or "").strip().lower() == "private"
            else MemoryFileScope.team
        )
    owner = str(item.get("owner") or "").strip()
    if scope is MemoryFileScope.private and owner not in owners:
        raise MigrationError(
            say(
                "migrationOwnerNotInMigration",
                source=source_id,
                owner=owner or say("migrationOwnerUnnamed"),
            )
        )
    type_name = str(item.get("type") or "").strip().lower()
    try:
        kind = MemoryType(type_name) if type_name else None
    except ValueError as exc:
        raise MigrationError(
            say("migrationTypeInvalid", source=source_id, type=repr(type_name))
        ) from exc
    decision = Decision(
        source_id=source_id,
        destination=destination,
        reason=reason,
        name=_slug(item, destination=destination, source_id=source_id),
        owner=owner,
        scope=scope,
        type=kind,
        description=" ".join(str(item.get("description") or "").split()),
        body=str(item.get("body") or "").strip(),
        target=str(item.get("target") or "").strip(),
    )
    _check(decision, entry=entry, keep=keep)
    return decision


def _slug(item: dict, *, destination: Destination, source_id: str) -> str:
    """`name` 当 slug 收，`.md` 后缀写了也认（模型习惯这么写）。"""
    raw = clean_name(str(item.get("name") or ""))
    if raw and not valid_name(raw):
        raise MigrationError(
            say("migrationNameNotKebab", source=source_id, name=repr(raw))
        )
    if not raw and destination in (
        Destination.team,
        Destination.private,
        Destination.merge,
    ):
        raise MigrationError(say("migrationNoFileName", source=source_id))
    return raw


def _check(decision: Decision, *, entry: OldEntry, keep: set[str]) -> None:
    """一条决定的硬规矩。三条，每条都对应一次真出过的错。"""
    if entry.origin is Source.person and decision.destination in (
        Destination.team,
        Destination.merge,
    ):
        if decision.target_scope() == "team":
            raise MigrationError(
                say("migrationPersonalIntoTeam", source=decision.source_id)
            )
    if decision.destination is Destination.suggest and not decision.target:
        raise MigrationError(say("migrationSuggestNoTarget", source=decision.source_id))
    if decision.destination is Destination.discard:
        return
    if decision.destination is Destination.suggest:
        return
    if decision.destination is Destination.merge:
        # 并进去的那一段要有正文；目标那条的 type 说了算，不从这一条上取。
        if not decision.body:
            raise MigrationError(say("migrationMergeNoBody", source=decision.source_id))
        return
    if decision.type is None:
        raise MigrationError(say("migrationNoType", source=decision.source_id))
    allowed = _ALLOWED_TYPES[decision.destination]
    if decision.type not in allowed:
        raise MigrationError(
            say(
                "migrationTypeWrongPlace",
                source=decision.source_id,
                type=decision.type.value,
                destination=decision.destination.value,
            )
        )
    if not decision.description:
        raise MigrationError(say("migrationNoDescription", source=decision.source_id))
    if not decision.body:
        raise MigrationError(say("migrationNoBody", source=decision.source_id))
    where = decision.target_scope()
    if where not in keep:
        raise MigrationError(
            say("migrationScopeMissing", source=decision.source_id, scope=where)
        )
