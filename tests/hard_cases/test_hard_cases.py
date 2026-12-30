"""Run fact check and fact project on every hard case."""

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate, stage_specs

CASES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases"
CASES = sorted(p.name for p in CASES_DIR.iterdir() if p.is_dir())
FAILED_LINE = re.compile(r"^FAIL  (?P<stage>\S+)")
runner = CliRunner()


def _verdict(case: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((CASES_DIR / case / "expected" / "verdict.json").read_text())
    return data


@pytest.mark.parametrize("case", CASES)
def test_fact_check_gives_the_expected_verdict(case: str) -> None:
    expected = _verdict(case)["failed"]
    result = runner.invoke(app, ["check", "--root", str(CASES_DIR / case)])
    failed = [m["stage"] for line in result.output.splitlines() if (m := FAILED_LINE.match(line))]
    assert failed == expected, result.output
    assert result.exit_code == (1 if expected else 0)


@pytest.mark.parametrize("case", CASES)
def test_fact_project_writes_the_expected_files(case: str, tmp_path: Path) -> None:
    root = tmp_path / case
    shutil.copytree(CASES_DIR / case, root, ignore=shutil.ignore_patterns("expected", "generated"))
    result = runner.invoke(app, ["project", "--root", str(root)])
    if _verdict(case)["project"] == "refused":
        assert result.exit_code == 1
        assert not (root / "generated").exists()
        return
    assert result.exit_code == 0, result.output
    expected_dir = CASES_DIR / case / "expected" / "generated"
    expected = {p.name: p.read_text(encoding="utf-8") for p in expected_dir.iterdir()}
    written = {p.name: p.read_text(encoding="utf-8") for p in (root / "generated").iterdir()}
    assert written == expected


@pytest.mark.parametrize(
    "case", [c for c in CASES if "status_contains" in _verdict(c)], ids=lambda c: c
)
def test_fact_status(case: str) -> None:
    result = runner.invoke(app, ["status", "--root", str(CASES_DIR / case)])
    assert result.exit_code == 0
    for text in _verdict(case)["status_contains"]:
        assert text in result.output


def test_every_gate_stage_has_a_failing_hard_case() -> None:
    failed = {stage for case in CASES for stage in _verdict(case)["failed"]}
    assert failed == {s.name for s in stage_specs() if s.enabled}


def test_every_plan_case_is_present() -> None:
    plan = {
        "soft-delete",
        "key-not-unique",
        "polymorphic",
        "per-tenant-target",
        "nullable-fk",
        "reference-chain",
        "nested-field",
        "stale-evidence",
        "retraction",
    }
    assert plan <= set(CASES)


EXPRESSION = CASES_DIR / "expression-join"


@pytest.mark.parametrize("dialect", ["sqlite", "postgres"])
def test_expression_join_probes_render_as_expected(dialect: str) -> None:
    from factmodel.model.loader import load_model
    from factmodel.probes import generate

    model = load_model(EXPRESSION)
    docs, skipped = generate(model.entities, model.sources, {"stats-db": dialect})
    assert skipped == []
    got = {d["id"]: d["sql"] + "\n" for d in docs if d["probe_kind"] in ("join_match", "fan_out")}
    folder = EXPRESSION / "expected" / "probes" / dialect
    assert got == {p.stem: p.read_text(encoding="utf-8") for p in folder.glob("*.sql")}


def test_expression_join_probes_count_on_sqlite(tmp_path: Path) -> None:
    import sqlite3

    from factmodel.model.loader import load_model
    from factmodel.model.types import Probe
    from factmodel.probes import generate, render

    model = load_model(EXPRESSION)
    docs, _ = generate(model.entities, model.sources, {"stats-db": "sqlite"})
    rows = ["01000", "02000", "01001", "01003", "02001", "03001"]
    results = {}
    with sqlite3.connect(":memory:") as conn:
        # the entity's physical name is stats.areas: a schema named stats
        conn.execute("ATTACH DATABASE ':memory:' AS stats")
        conn.execute("CREATE TABLE stats.areas (area_fips TEXT NOT NULL, area_title TEXT)")
        conn.executemany("INSERT INTO stats.areas VALUES (?, 'x')", [(r,) for r in rows])
        for doc in docs:
            if doc["probe_kind"] in ("join_match", "fan_out"):
                cursor = conn.execute(render(Probe.model_validate(doc), "sqlite") or "")
                names = [c[0] for c in cursor.description]
                results[doc["id"]] = dict(zip(names, cursor.fetchone(), strict=True))
    # four counties, one without its state (03001); no county points to a county
    assert results == {
        "join-match-areas-in-state": {
            "source_rows": 4,
            "orphans_left": 1,
            "orphans_right": 4,
            "target_rows": 6,
        },
        "fan-out-areas-in-state": {"max_fan_out": 1, "rows_read": 6},
    }


# The issue codes each case gives, by name; a case that passes gives none.
CODES = {
    "authored-scope": ["derived_key"],
    "deleted-finding": ["missing_register_id"],
    "named-finding-missing": ["unknown_register_id"],
    "duplicate-key": ["yaml"],
    "evidence-not-finite": ["non_finite_measurement"],
    "join-compares-nothing": ["nothing_compared"],
    "key-not-unique-unique-basis": ["residue", "non_unique_target"],
    "layer-accepted-inconsistent": ["inconsistent_accepted"] * 2,
    "layer-accepted-no-fingerprint": ["no_fingerprint"],
    "layer-accepted-no-reference-read": ["no_reference_read"],
    "layer-accepted-stale": ["stale_accepted"],
    "layer-applies-another-entity": ["bad_applies"],
    "layer-applies-no-predicate": ["bad_applies"],
    "layer-applies-unknown": ["bad_applies"],
    "layer-free-sql-join": ["schema", "missing_relationship"],
    "layer-missing-hazard": ["missing_hazard"],
    "layer-other-grain-unanswered": ["unanswered_grain"],
    "layer-picked-rows-not-by-each-read": ["missing_picking_join"] * 2,
    "layer-picked-rows-without-the-join": ["missing_picking_join"],
    "layer-repeat-unanswered": ["unanswered_repeat"],
    "layer-role-conflict": ["role_conflict"],
    "layer-role-not-named": ["unknown_role"],
    "layer-role-unknown": ["unknown_role"],
    "layer-role-without-its-rule": ["missing_current_rule"],
    "layer-rows-not-picked": ["rows_not_picked"],
    "layer-rows-not-versions": ["rows_not_versions"],
    "layer-unresolved-join": ["unresolved_join"],
    "layer-untested-missing-reason": ["missing_reason"],
    "layer-untested-no-coverage": ["no_coverage"],
    "layer-untested-stale": ["stale_untested"],
    "layer-untested-unknown": ["unknown_untested", "unknown_untested"],
    "layer-version-grain": ["version_grain"],
    "polymorphic-missing-target": ["missing_entity"],
    "probe-changed-current-row-rule": ["probe_changed"],
    "probe-changed-join": ["probe_changed"],
    "probe-changed-values": ["probe_changed"],
    "probe-error-with-row": ["email"],
    "reference-chain": ["residue", "reference_end"],
    "retracted-still-cited": ["retracted_only"],
    "retraction-without-error": ["schema"],
    "soft-delete-without-rule": ["residue", "no_current_row_rule"],
    "stale-generated": ["stale"],
    "subject-profile-without-anchor": ["missing_anchor"],
    "trigger-without-follow-up": ["no_follow_up"],
    "versions-outside-vocabulary": ["schema"],
}


@pytest.mark.parametrize("case", CASES)
def test_each_case_gives_exactly_its_codes(case: str) -> None:
    report = run_gate(CASES_DIR / case)
    codes = [i.code for stage in report.stages for i in stage.issues]
    assert codes == CODES.get(case, []), list(report.lines())
