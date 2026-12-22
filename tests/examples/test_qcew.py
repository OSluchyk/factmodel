"""The QCEW example: a domain without a subject (D-015), join expressions (D-017) and BLS code
lists as fixtures (D-016), on SQLite, PostgreSQL and DuckDB.

The model is bound to the published BLS rows (source qcew-duckdb-real); these tests run on the
seeded fixtures, so CI never downloads from BLS. ``RESULTS`` is the seeded SQLite run, the
counts every seeded engine must reproduce. tests/examples/test_qcew_real.py covers the
published rows."""

import hashlib
import importlib.util
import json
import re
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.base import with_date
from factmodel.adapters.git import GitAdapter
from factmodel.adapters.sql import SqlAdapter, measure
from factmodel.cli import app
from factmodel.core.derived import derive_model
from factmodel.core.status import effective_status
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import load_model
from factmodel.model.types import Snapshot
from factmodel.probes import GENERATED_HEADER, generate, render, written_by_hand
from factmodel.repo import dump_yaml
from tests.adapters.helpers import PG_DSN, needs_pg, neutral

ROOT = Path(__file__).resolve().parents[2]
QCEW = ROOT / "examples" / "qcew"
DAY = "2026-10-27"
# The seeded counts, measured again after the seed grew (2026-12-22). They are a fixture of
# the suite, kept outside the model so that they are never taken in as evidence: the records
# of 2026-10-27 stay as they were taken in, on the seed of that day.
RESULTS = Path(__file__).parent / "seeded" / "qcew-sqlite.jsonl"
needs_duckdb = pytest.mark.skipif(
    importlib.util.find_spec("duckdb_engine") is None, reason="extra [duckdb] not installed"
)


def _seed() -> ModuleType:
    spec = importlib.util.spec_from_file_location("qcew_seed", QCEW / "seed" / "seed.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _committed(source: str) -> Snapshot:
    return Snapshot.model_validate(
        load(QCEW / "sources" / "snapshots" / f"{source}@{DAY}.yaml").data
    )


# The committed run on the published rows (2026-11-28) is older than the row counts a probe
# returns (D-032), so a run of today is compared with it on the keys it holds. The seeded run
# holds the row counts and is compared whole.
ROW_COUNTS = ("rows_read", "target_rows")


def before_row_counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The measurements of a run by probe, without the row counts of D-032."""
    return {
        r["probe"]: {k: v for k, v in r["measurement"].items() if k not in ROW_COUNTS} for r in rows
    }


def _measurements(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {r["probe"]: r["measurement"] for r in rows}


def _results() -> dict[str, Any]:
    rows = [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines()]
    return {r["probe"]: r["measurement"] for r in rows[1:]}


def model_values(entity: str, field: str) -> list[object]:
    found = next(f for f in load_model(QCEW).entities[entity].fields if f.name == field)
    return list(found.values or [])


def _queries(dialect: str) -> list[tuple[str, str]]:
    model = load_model(QCEW)
    return [(pid, render(p, dialect) or "") for pid, p in model.probes.items()]


def test_gate_is_green() -> None:
    report = run_gate(QCEW)
    assert report.passed, "\n".join(report.lines())


def test_expected_shape() -> None:
    model = load_model(QCEW)
    assert model.config is not None and model.config.anchor_entity is None
    assert model.profile is not None and model.profile.subject is None
    values = derive_model(model)
    assert values is not None
    assert {r.subject_scope for r in values.scope.rows.values()} == {"none"}
    assert values.projection.residue == ()
    classes = {e.id: e.class_ for e in model.entities.values()}
    assert {k for k, v in classes.items() if v == "data"} == {"annual", "qtrly"}
    labels = {label.relationship: label.label for label in values.projection.labels}
    for entity in ("annual", "qtrly"):
        for key in ("to-area", "to-ownership", "to-industry", "to-agglevel", "to-size"):
            assert labels[f"{entity}.{key}"] == "dimension"
        assert labels[f"{entity}.prior-year"] == "lineage"
    assert labels["annual.to-quarters"] == "lineage"
    assert labels["area_titles.in-state"] == "hierarchy"
    assert labels["industry_titles.parent"] == "hierarchy"
    for ref in ("area_titles.in-msa", "area_titles.in-csa", "industry_titles.to-supersector"):
        assert labels[ref] == "unresolved"


def test_fourteen_findings_and_two_hazards_have_evidence() -> None:
    model = load_model(QCEW)
    assert sorted(model.findings) == [f"F-{n:04d}" for n in range(1, 15)]
    for finding in model.findings.values():
        assert finding.evidence, finding.id
        assert all(ref in model.evidence for ref in finding.evidence), finding.id
    probe_backed = {
        f.id for f in model.findings.values() if any(model.evidence[e].probe for e in f.evidence)
    }
    # R1 key_duplicates, V1 value_set, V2 null_rate, G2 value_set, H5 rollup, V3 join_match,
    # and the two prior-year join_match probes that are out of range on the published rows
    assert probe_backed == {
        "F-0001",
        "F-0002",
        "F-0003",
        "F-0006",
        "F-0007",
        "F-0008",
        "F-0010",
        "F-0011",
    }
    assert sorted(model.hazards) == ["H-0001", "H-0002"]
    assert all(h.evidence for h in model.hazards.values())


def test_area_duplicates_and_industry_ranges_are_measured() -> None:
    results = _results()
    assert results["key-duplicates-area-titles"]["duplicate_keys"] == 4649
    assert results["row-count-area-titles"]["row_count"] == 9458
    assert results["join-match-industry-titles-parent"]["orphans_left"] == 53
    assert results["value-set-qtrly-disclosure-code"]["outside_values"] == 0  # '-' documented
    assert model_values("qtrly", "disclosure_code") == ["N", "-"]
    assert results["join-match-area-titles-in-state"]["orphans_left"] == 0


def test_every_resolved_relationship_has_probe_evidence() -> None:
    model = load_model(QCEW)
    for ref, (_, rel) in model.relationships.items():
        if rel.status is not None:
            continue
        assert effective_status(rel.evidence, model.evidence) == "confirmed", ref
        assert any(model.evidence[e].probe for e in rel.evidence or []), ref


def test_code_lists_are_the_committed_bls_files() -> None:
    sources = (QCEW / "sources" / "codelists" / "SOURCES.md").read_text(encoding="utf-8")
    listed = dict(re.findall(r"\| `(\w+_titles\.csv)` \|.*\| `([0-9a-f]{64})` \|", sources))
    files = sorted((QCEW / "sources" / "codelists").glob("*.csv"))
    assert sorted(listed) == [p.name for p in files]
    for path in files:
        assert hashlib.sha256(path.read_bytes()).hexdigest() == listed[path.name], path.name
    assert sum(p.stat().st_size for p in files) < 1_000_000  # D-016


def test_seed_is_deterministic_and_reproduces_the_patterns() -> None:
    seed = _seed()
    assert seed.rows() == seed.rows()
    qtrly = seed.rows()["qtrly"]
    codes = {row[7] for row in qtrly}
    assert codes == {None, "N", "-"}
    keys = [row[:7] for row in qtrly]
    assert len(keys) == len(set(keys))  # G1
    for row in qtrly:
        if row[7] == "N":
            assert row[8] > 0 and row[9:16] == (0,) * 7  # V2: establishments kept
        if row[7] == "-":
            assert row[8:16] == (0,) * 8  # G2
    assert {row[4] for row in qtrly} == {"0"}
    assert "4" not in {row[1] for row in qtrly}


def test_seed_holds_the_rows_the_corpus_asks_for() -> None:
    """The areas, totals, flags and codes that corpus references read: without them each
    compared no value with no value."""
    rows = _seed().rows()
    qtrly = {row[:7]: row for row in rows["qtrly"]}
    q1 = ("0", "2025", "1")
    month3 = 11
    # the nation and a MicroSA: a total row only, at levels 10 and 80 (F-0009)
    assert qtrly[("US000", "0", "10", "10", *q1)][month3] > 0
    assert qtrly[("C1570", "0", "10", "80", *q1)][month3] > 0
    assert {key[2:4] for key in qtrly if key[0] in ("US000", "C1570")} == {
        ("10", "10"),
        ("10", "80"),
    }
    # total government is a state row at level 96, the sum of ownerships 1, 2 and 3
    government = qtrly[("10000", "8", "10", "96", *q1)]
    parts = [qtrly[("10000", own, "10", "51", *q1)] for own in ("1", "2", "3")]
    assert government[month3] == sum(part[month3] for part in parts) > 0
    assert {key[0] for key in qtrly if key[1] == "8"} == {"10000", "24000"}
    assert all(row[1] != "8" for row in rows["annual"])
    # a disclosed cell with a withheld over-the-year change (F-0013)
    oty_code = 25  # after the key, 8 measures, the location quotient flag and 8 quotients
    unclassified = qtrly[("10000", "5", "99", "54", *q1)]
    assert unclassified[7] is None and unclassified[month3] > 0
    assert unclassified[oty_code] == "N" and set(unclassified[oty_code + 1 :]) == {0}
    # health care by county: the withheld county keeps its establishment count (F-0003)
    health = {area: qtrly[(area, "5", "62", "74", *q1)] for area in ("10001", "10003", "10005")}
    assert [row[7] for row in health.values()] == ["N", None, None]
    assert all(row[8] > 0 for row in health.values())
    # the seven Maryland counties of the Baltimore MSA, none withheld at level 71
    baltimore = ("24003", "24005", "24013", "24025", "24027", "24035", "24510")
    q3 = ("0", "2025", "3")
    assert all(qtrly[(area, "5", "10", "71", *q3)][7] is None for area in baltimore)
    # cells outside the drawn hierarchy with the codes the rules of a measure read (D-038):
    # a group of counties with a withheld cell, a disclosed one and one without a record
    code, estabs = 7, 8
    petroleum = {area: qtrly[(area, "5", "4247", "76", *q3)] for area in health}
    assert [row[code] for row in petroleum.values()] == ["N", None, "-"]
    assert [row[estabs] > 0 for row in petroleum.values()] == [True, True, False]
    assert [row[month3] > 0 for row in petroleum.values()] == [False, True, False]
    # and the zeros of a '-' row under a blank code (F-0014), withheld in the quarter after it
    coal = [qtrly[("C3798", "5", "2121", "46", "0", "2025", str(q))] for q in (1, 2, 3)]
    assert [row[code] for row in coal] == [None, "N", "-"]
    assert set(coal[0][estabs : estabs + 8]) == {0} and coal[1][estabs] > 0
    assert all(row[2] not in ("4247", "2121") for row in rows["annual"])
    # annual averages miss their parent by rounding where a corpus item shows it (H-0001)
    annual = {row[:6]: row[9] for row in rows["annual"]}
    counties = sum(annual[(area, "5", "10", "71", "0", "2025")] for area in health)
    assert 0 < abs(annual[("10000", "5", "10", "51", "0", "2025")] - counties) <= 3


def test_sqlite_snapshot_and_probes_reproduce(tmp_path: Path) -> None:
    url = _seed().load_sqlite(tmp_path / "qcew.db")
    model = load_model(QCEW)
    fresh = with_date(SqlAdapter().reflect(model.sources["qcew-sqlite"], url), DAY)
    assert fresh == _committed("qcew-sqlite")
    measured = measure(url, _queries("sqlite"))
    assert _measurements(measured) == _results()
    # D-032: no seeded table is empty, so every probe that counts its rows read at least one
    counted = {
        r["probe"]: r["measurement"]["rows_read"]
        for r in measured
        if "rows_read" in r["measurement"]
    }
    assert len(counted) > 20 and all(n > 0 for n in counted.values()), counted


def test_generated_probes_are_committed_unchanged() -> None:
    model = load_model(QCEW)
    dialects = {"qcew-duckdb-real": "duckdb"}
    by_hand = written_by_hand(QCEW / "probes")
    assert by_hand == {"null-rate-annual-annual-avg-emplvl", "null-rate-qtrly-month1-emplvl"}
    docs, _ = generate(
        model.entities, model.sources, dialects, layers=model.layers, by_hand=by_hand
    )
    assert not by_hand & {d["id"] for d in docs}
    for doc in docs:
        path = QCEW / "probes" / f"{doc['id']}.yaml"
        assert path.read_text(encoding="utf-8") == GENERATED_HEADER + "\n" + dump_yaml(doc)


def test_ddl_agrees_with_the_catalog() -> None:
    assert neutral(_committed("qcew-ddl")) == neutral(_committed("qcew-sqlite"))
    model = load_model(QCEW)
    fresh = with_date(GitAdapter().snapshot(model.sources["qcew-ddl"], QCEW), DAY)
    assert fresh == _committed("qcew-ddl")


@needs_duckdb
@pytest.mark.filterwarnings("ignore")
def test_duckdb_gives_the_same_answers(tmp_path: Path) -> None:
    url = _seed().load_duckdb(tmp_path / "qcew.duckdb")
    model = load_model(QCEW)
    snap = SqlAdapter().reflect(model.sources["qcew-duckdb"], url, DAY)
    assert neutral(snap) == neutral(_committed("qcew-sqlite"))
    assert _measurements(measure(url, _queries("duckdb"))) == _results()


@needs_pg
def test_postgres_gives_the_same_answers() -> None:
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    schema = f"qcew_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
    try:
        _seed().load_postgres(url)
        model = load_model(QCEW)
        snap = SqlAdapter().reflect(model.sources["qcew-pg"], url, DAY)
        assert neutral(snap) == neutral(_committed("qcew-sqlite"))
        assert _measurements(measure(url, _queries("postgres"))) == _results()
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def test_rollups_confirm_m5_and_measure_h5_and_h0001() -> None:
    results = _results()
    month3 = results["rollup-employment-month3-area-titles-in-state"]
    assert month3["parents_compared"] == month3["exact"] > 0  # M5: monthly levels add up
    assert month3["parents_with_suppressed_child"] > 0  # H5 measured
    industry = results["rollup-employment-month3-industry-titles-parent"]
    assert industry["exact"] == industry["parents_compared"] > 0
    assert industry["suppressed_parents_disclosed_children"] > 0
    annual = results["rollup-annual-employment-area-titles-in-state"]
    assert annual["within_rounding"] > 0 and annual["beyond"] == 0  # H-0001: rounding only


def test_layer_lists_required_concepts_and_hazards() -> None:
    layer = load_model(QCEW).layers["employment-wages"]
    required = {c.id for c in layer.concepts or [] if c.required}
    assert {"level", "distinct_areas"} <= required
    # a code means another thing for each measure, so no concept removes rows by code for
    # every query: each measure names its rules of no value (D-038)
    assert not {"disclosed", "disclosed_annual", "suppressed", "no_record"} & required
    filters = [f for e in layer.entities for f in e.default_filters or []]
    assert "disclosed" not in filters and "disclosed_annual" not in filters
    assert layer.hazards == ["H-0001", "H-0002"]
    sums = [m for m in layer.measures or [] if m.expression.startswith("annual.")]
    assert all(m.aggregation != "sum" for m in sums)  # never a sum of annual averages


def test_status_reads_as_kept() -> None:
    """The whole of ``fact status`` as a reader sees it, with what each layer rests on and
    the next actions, against a kept text (round 62 residue, part E)."""
    kept = Path(__file__).parent / "status" / "qcew.txt"
    result = CliRunner().invoke(app, ["status", "--root", str(QCEW)])
    assert result.exit_code == 0, result.output
    assert result.output == kept.read_text(encoding="utf-8")
