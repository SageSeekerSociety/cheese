"""Lost runner results must fail even when every reported runner passed.

Each partition's evidence is made the way CI makes it: the partition's own
verification step (``assert_suite_ran --executed-output``) over its JUnit report
and selection manifest, and the plan's by ``assert_shards_complete
--write-plan`` over the independent collection's manifest.
"""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from scripts.assert_shards_complete import assert_complete
from scripts.assert_shards_complete import main as shards_main
from scripts.assert_suite_ran import SuiteDidNotRun
from scripts.assert_suite_ran import main as suite_main


def manifest(directory: Path, selected: list[str], *, count: int = 1) -> None:
    """What scripts.ci_shard writes for shard 0 of ``count``."""
    assigned = [
        nodeid
        for nodeid in selected
        if int.from_bytes(hashlib.sha256(nodeid.encode()).digest()) % count == 0
    ]
    directory.mkdir(parents=True)
    (directory / "selection-main.json").write_text(
        json.dumps(
            {
                "shard_index": 0,
                "shard_count": count,
                "selected": selected,
                "assigned": assigned,
            }
        )
    )


def case_xml(nodeid: str, outcome: str = "") -> str:
    return (
        f'<testcase name="{nodeid}"><properties>'
        f'<property name="cheese_nodeid" value="{nodeid}"/>'
        f"</properties>{outcome}</testcase>"
    )


def plan(root: Path, cases: list[str], monkeypatch) -> None:
    selection = root / "work" / "plan"
    manifest(selection, cases)
    output = root / "artifacts" / "plan-1" / "cases.json"
    monkeypatch.setattr(
        sys,
        "argv",
        ["assert_shards_complete", "--write-plan", str(selection), str(output)],
    )
    shards_main()


def partition(
    root: Path,
    name: str,
    cases: list[str],
    monkeypatch,
    *,
    attempt: int = 1,
    ran: list[str] | None = None,
    body: str | None = None,
) -> int:
    """Run one partition's verification step; its evidence lands in the
    artifact directory only if the step passes. Returns the step's exit code."""
    work = root / "work" / f"{name}-{attempt}"
    manifest(work, cases)
    if body is None:
        body = "".join(case_xml(case) for case in (cases if ran is None else ran))
    (work / "results.xml").write_text(f"<testsuite>{body}</testsuite>")
    output = root / "artifacts" / f"{name}-{attempt}" / "cases.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "assert_suite_ran",
            str(work / "results.xml"),
            "--at-least",
            "0",
            "--allow-empty",
            "--selection-dir",
            str(work),
            "--executed-output",
            str(output),
        ],
    )
    return suite_main()


def test_complete_results_include_the_separate_search_suite(tmp_path, monkeypatch):
    plan(tmp_path, ["pure", "integration", "search"], monkeypatch)
    partition(tmp_path, "fast", ["pure"], monkeypatch)
    partition(tmp_path, "database", ["integration"], monkeypatch)
    partition(tmp_path, "search", ["search"], monkeypatch)
    assert assert_complete(tmp_path / "artifacts", "plan") == 3


def test_an_entire_missing_runner_fails_even_with_all_received_reports_green(
    tmp_path, monkeypatch
):
    plan(tmp_path, ["pure", "integration", "search"], monkeypatch)
    partition(tmp_path, "fast", ["pure"], monkeypatch)
    partition(tmp_path, "database", ["integration"], monkeypatch)
    with pytest.raises(SuiteDidNotRun, match="1 missing.*search"):
        assert_complete(tmp_path / "artifacts", "plan")


def test_duplicate_runner_execution_is_not_coverage(tmp_path, monkeypatch):
    plan(tmp_path, ["same"], monkeypatch)
    partition(tmp_path, "first", ["same"], monkeypatch)
    partition(tmp_path, "second", ["same"], monkeypatch)
    with pytest.raises(SuiteDidNotRun, match="multiple runners"):
        assert_complete(tmp_path / "artifacts", "plan")


def test_a_stale_report_cannot_replace_a_current_case(tmp_path, monkeypatch):
    plan(tmp_path, ["current"], monkeypatch)
    partition(tmp_path, "old", ["old"], monkeypatch)
    with pytest.raises(SuiteDidNotRun, match="1 missing.*1 unexpected"):
        assert_complete(tmp_path / "artifacts", "plan")


def test_a_manifest_without_execution_is_not_coverage(tmp_path, monkeypatch):
    plan(tmp_path, ["case"], monkeypatch)
    assert partition(tmp_path, "runner", ["case"], monkeypatch, ran=[]) == 1
    with pytest.raises(SuiteDidNotRun, match="1 missing.*case"):
        assert_complete(tmp_path / "artifacts", "plan")


def test_a_skipped_case_leaves_its_partition_without_evidence(tmp_path, monkeypatch):
    plan(tmp_path, ["case"], monkeypatch)
    skipped = case_xml("case", '<skipped message="binary missing"/>')
    assert partition(tmp_path, "runner", ["case"], monkeypatch, body=skipped) == 1
    (tmp_path / "artifacts" / "runner-1").mkdir()
    with pytest.raises(SuiteDidNotRun, match="does not exist"):
        assert_complete(tmp_path / "artifacts", "plan")


def test_an_empty_partition_of_a_narrowed_selection_is_not_a_failure(
    tmp_path, monkeypatch
):
    plan(tmp_path, ["case"], monkeypatch)
    assert partition(tmp_path, "runner", ["case"], monkeypatch) == 0
    assert partition(tmp_path, "empty", [], monkeypatch) == 0
    assert assert_complete(tmp_path / "artifacts", "plan") == 1


def test_a_sharded_plan_is_refused(tmp_path, monkeypatch):
    selection = tmp_path / "plan"
    manifest(selection, [f"case-{n}" for n in range(20)], count=2)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "assert_shards_complete",
            "--write-plan",
            str(selection),
            str(tmp_path / "cases.json"),
        ],
    )
    with pytest.raises(SystemExit) as raised:
        shards_main()
    assert "must not be sharded" in str(raised.value)
    assert not (tmp_path / "cases.json").exists()


def test_failed_job_rerun_reuses_successes_and_preserves_previous_evidence(
    tmp_path, monkeypatch
):
    plan(tmp_path, ["pure", "integration"], monkeypatch)
    partition(tmp_path, "fast", ["pure"], monkeypatch)
    partition(tmp_path, "database", ["wrong"], monkeypatch)
    partition(tmp_path, "database", ["integration"], monkeypatch, attempt=2)
    assert assert_complete(tmp_path / "artifacts", "plan") == 2
    assert (tmp_path / "artifacts" / "database-1" / "cases.json").exists()
