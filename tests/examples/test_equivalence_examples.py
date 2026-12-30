"""Both reference consumers prove their layers (D-021) on SQLite and DuckDB, and the
QCEW corpus keeps at least five naive-versus-correct pairs whose answers really differ."""

import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
import sqlglot
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import compare, harness
from factmodel.equivalence.compare import same_rows
from factmodel.equivalence.corpus import read_corpus
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()
DAY = "2026-11-22"
# the day each accepted run was made (Chinook again in 0.8.0, D-031; QCEW again when its seed
# gained the rows seven references read, when its layer answered the joins that repeat, D-060,
# when it told a row that is no record from a published 0, and when a measure named the predicate
# it applies, D-071)
RAN_ON = {"qcew": "2026-12-29", "chinook": "2026-12-20"}
CASES = {
    "qcew": ("employment-wages", "qcew-sqlite", "qcew-duckdb"),
    "chinook": ("customer-purchases", "chinook-sqlite", "chinook-pg"),
}
needs_duckdb = pytest.mark.skipif(
    importlib.util.find_spec("duckdb_engine") is None, reason="extra [duckdb] not installed"
)


def _seed(example: str) -> ModuleType:
    path = ROOT / "examples" / example / "seed" / "seed.py"
    spec = importlib.util.spec_from_file_location(f"{example}_seed_eq", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _accepted(example: str, layer: str) -> dict[str, object]:
    path = ROOT / "examples" / example / "equivalence" / "accepted.json"
    data: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))["layers"][layer]
    return data


def _run(example: str, url: str, source: str, dialect: str) -> harness.RunResult:
    root = ROOT / "examples" / example
    layer = CASES[example][0]
    return harness.run(
        root,
        load_model(root),
        layer,
        url=url,
        source=source,
        dialect=dialect,
        ran_on=RAN_ON[example],
    )


@pytest.mark.parametrize("example", sorted(CASES))
def test_sqlite_run_reproduces_the_accepted_run_and_report(example: str, tmp_path: Path) -> None:
    layer, source, _ = CASES[example]
    url = _seed(example).load_sqlite(tmp_path / "db.sqlite")
    result = _run(example, url, source, "sqlite")
    assert result.proven()
    summary = result.summary()
    assert summary == _accepted(example, layer)  # coverage included (D-023)
    last = ROOT / "examples" / example / "equivalence" / "last-run.json"
    assert json.loads(last.read_text(encoding="utf-8"))["layers"][layer] == summary
    report = ROOT / "examples" / example / "generated" / f"equivalence-{layer}.md"
    assert harness.report(result) == report.read_text(encoding="utf-8")


@needs_duckdb
@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("example", sorted(CASES))
def test_duckdb_gives_the_same_outcomes(example: str, tmp_path: Path) -> None:
    layer, _, _ = CASES[example]
    seed = _seed(example)
    if example == "qcew":
        url = seed.load_duckdb(tmp_path / "db.duckdb")
    else:
        url = f"duckdb:///{tmp_path / 'db.duckdb'}"
        seed.load_postgres(url)
    result = _run(example, url, "duckdb", "duckdb")
    accepted = _accepted(example, layer)
    assert result.proven()
    assert result.summary()["items"] == accepted["items"]


@pytest.mark.parametrize("example", sorted(CASES))
def test_every_reference_reads_a_row_on_the_seed(example: str) -> None:
    """An item whose reference returns no value compares nothing, so an item that pins a
    defect would still pass with the defect back. The seeds hold a row for every reference."""
    layer = CASES[example][0]
    accepted = _accepted(example, layer)
    items = accepted["items"]
    assert isinstance(items, dict)
    assert [name for name, item in items.items() if item["reference_read"] is not True] == []
    coverage = accepted["coverage"]
    assert isinstance(coverage, dict) and coverage["tested_by_no_row_only"] == []


@pytest.mark.parametrize("example", sorted(CASES))
def test_corpus_has_thirty_items_besides_known_gaps(example: str) -> None:
    layer = CASES[example][0]
    items = read_corpus(ROOT / "examples" / example / "semantic" / layer / "corpus")
    assert len([i for i in items if i.known_gap is None]) >= 30


def test_qcew_naive_queries_give_different_answers(tmp_path: Path) -> None:
    url = _seed("qcew").load_sqlite(tmp_path / "db.sqlite")
    folder = ROOT / "examples" / "qcew" / "semantic" / "employment-wages" / "corpus"
    pairs = [i for i in read_corpus(folder) if "naive" in (i.tags or [])]
    assert len(pairs) >= 5
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        for item in pairs:
            assert item.note is not None
            match = re.search(r"Naive SQL: (.*?) Why it differs:", item.note)
            assert match, item.id
            naive = conn.execute(match.group(1)).fetchall()
            correct = conn.execute(item.reference).fetchall()
            # compare the values only: the correct answer also reports suppressed cells
            width = len(naive[0])
            assert not same_rows(naive, [row[:width] for row in correct]), item.id


COVERAGE = {
    "chinook": {
        "not_exercised": [],
        "not_found_as_written": [],
        "no_passing_item": [],
        "not_evaluated": [],
    },
    "qcew": {
        # each carries an untested entry in the layer (D-023)
        "not_exercised": [
            "entity industry_titles",
            "join qtrly.to-industry",
            "join annual.to-area",
        ],
        # the references count withheld changes in a CASE, where the trace does not look, and
        # write the area kinds with LIKE, not with the concept's substr form
        "not_found_as_written": [
            "concept suppressed_oty (as written)",
            "concept area_kind_county (as written)",
            "concept area_kind_state (as written)",
            "concept area_kind_msa (as written)",
        ],
        "no_passing_item": [],
        "not_evaluated": [
            "concept level_matrix (values_table)",
            "concept cbsa_kind (values_table)",
            "concept distinct_areas (distinct)",
        ],
    },
}
REASONS = {
    "chinook": set(),
    "qcew": {
        ("entity", "industry_titles"),
        ("join", "qtrly.to-industry"),
        ("join", "annual.to-area"),
    },
}


@pytest.mark.parametrize("example", sorted(CASES))
def test_coverage_vectors(example: str) -> None:
    layer = CASES[example][0]
    coverage = _accepted(example, layer)["coverage"]
    assert isinstance(coverage, dict)
    for key, expected in COVERAGE[example].items():
        assert coverage[key] == expected, key
    assert coverage["unresolved_items"] == 0
    untested = load_model(ROOT / "examples" / example).layers[layer].untested or []
    assert {(u.kind, u.id) for u in untested} == REASONS[example]
    report = (ROOT / "examples" / example / "generated" / f"equivalence-{layer}.md").read_text(
        encoding="utf-8"
    )
    if example == "qcew":
        assert (
            "- entity industry_titles (referred to by rollup of measure employment_month3 "
            "(industry_titles.parent); reason recorded under untested)" in report
        )
        # the area join goes through a de-duplicated subquery (F-0001): weak class only
        assert "| join qtrly.to-area | 5 | 5 | 0 | 5 |" in report


# D-031: the entities a request needs as an inner join, because it asks rows by their concept
GROUPED_BY = {"chinook": {"genre": {"track", "genre"}}, "qcew": {}}


def _kept_rows(sql: str, inner: set[str]) -> str:
    """The SQL with every join made a LEFT JOIN, but those to ``inner``."""
    tree = sqlglot.parse_one(sql)
    for join in tree.find_all(sqlglot.exp.Join):
        if not (isinstance(join.this, sqlglot.exp.Table) and join.this.name in inner):
            join.set("side", "LEFT")
            join.set("kind", None)
    return tree.sql()


REAL = os.environ.get("FACT_DSN_QCEW_REAL", "")


@pytest.mark.opt_in("FACT_DSN_QCEW_REAL")
@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("case", ["chinook", "qcew", "qcew on the published rows"])
def test_no_join_the_request_did_not_ask_for_removes_a_row(case: str, tmp_path: Path) -> None:
    """D-031: each reference, and the consumer's SQL for its request, gives the same rows with
    its joins made LEFT JOIN, but the joins to an entity the request asks rows by. A row with no
    genre is kept unless the request asks by genre or names one. QCEW on the published rows
    runs with ``FACT_DSN_QCEW_REAL`` set to the database ``scripts/load.sh`` built."""
    example, _, real = case.partition(" ")
    if real and not REAL.startswith("duckdb:///"):
        pytest.skip("set FACT_DSN_QCEW_REAL to a database built by examples/qcew/scripts/load.sh")
    root = ROOT / "examples" / example
    model = load_model(root)
    setup = harness.setup(root, model, CASES[example][0])
    compile_ = harness.load_compile(root, setup.consumer)
    if real:
        duckdb = pytest.importorskip("duckdb")
        conn, dialect = duckdb.connect(REAL.removeprefix("duckdb:///"), read_only=True), "duckdb"
    else:
        url = _seed(example).load_sqlite(tmp_path / "db.sqlite")
        conn, dialect = sqlite3.connect(url.removeprefix("sqlite:///")), "sqlite"

    def rows(sql: str) -> list[tuple[object, ...]]:
        bound = compare.render(compare.bind(sql, setup.tables), dialect)
        return sorted(conn.execute(bound).fetchall(), key=repr)

    checked, joined = 0, 0
    try:
        for item in setup.items:
            inner: set[str] = set()
            for concept, entities in GROUPED_BY[example].items():
                if item.request.get("by") == concept:
                    inner |= entities
            for sql in (item.reference, harness._compile(compile_, item, setup.layer)):
                if sql is None:
                    continue
                checked += 1
                kept = _kept_rows(sql, inner)
                if kept != sqlglot.parse_one(sql).sql():
                    joined += 1
                    assert rows(kept) == rows(sql), (item.id, sql)
    finally:
        conn.close()
    assert checked >= len(setup.items) and joined > 0


def _literals(sql: str) -> set[str]:
    tree = sqlglot.parse_one(sql)
    return {
        lit.this
        for lit in tree.find_all(sqlglot.exp.Literal)
        if lit.is_string and len(lit.this) >= 4 and re.search(r"[A-Za-z-]", lit.this)
    }


@pytest.mark.parametrize("example", sorted(CASES))
def test_no_corpus_literal_in_any_output(example: str) -> None:
    layer = CASES[example][0]
    folder = ROOT / "examples" / example / "semantic" / layer / "corpus"
    items = read_corpus(folder)
    literals = set().union(*(_literals(i.reference) for i in items))
    assert "genre-1" in literals or example != "chinook"
    outputs = [
        ROOT / "examples" / example / "generated" / f"equivalence-{layer}.md",
        ROOT / "examples" / example / "equivalence" / "last-run.json",
        ROOT / "examples" / example / "equivalence" / "accepted.json",
    ]
    for path in outputs:
        text = path.read_text(encoding="utf-8")
        # item ids are authored names and some spell a value (customers-genre-1-2024q1)
        for item in sorted(items, key=lambda i: -len(i.id)):
            text = text.replace(item.id, "")
        assert not [lit for lit in literals if lit in text], path


def test_a_corpus_kept_outside_the_repository_backs_a_reviewed_layer(tmp_path: Path) -> None:
    """D-027: the corpus is named by a pin in consumer.yaml; the run reads it from a folder
    given at run time, accept takes the run, and the gate passes on a copy without the corpus."""
    url = _seed("chinook").load_sqlite(tmp_path / "db.sqlite")
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    corpus = tmp_path / "corpus"
    shutil.move(root / "semantic" / "customer-purchases" / "corpus", corpus)
    consumer = root / "semantic" / "customer-purchases" / "consumer.yaml"
    text = consumer.read_text(encoding="utf-8")
    assert "  location: corpus\n" in text
    consumer.write_text(
        text.replace("  location: corpus\n", "  location: corpus\n  pin: questions@2026-11-30\n"),
        encoding="utf-8",
    )
    layer = ["--root", str(root), "--layer", "customer-purchases"]
    os.environ["FACT_DSN_CHINOOK_SQLITE"] = url
    try:
        ran = runner.invoke(
            app, ["equivalence", "run", *layer, "--corpus", str(corpus), "--date", DAY]
        )
    finally:
        del os.environ["FACT_DSN_CHINOOK_SQLITE"]
    assert ran.exit_code == 0, ran.output
    accepted = runner.invoke(app, ["equivalence", "accept", *layer])
    assert accepted.exit_code == 0, accepted.output
    assert accepted.output.strip() == "customer-purchases: accepted"
    report = run_gate(root)
    assert report.passed, list(report.lines())


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed")
def test_a_corpus_kept_outside_is_proven_through_the_owner_run_script(tmp_path: Path) -> None:
    """D-027: the script and its results read the outside corpus given by --corpus, the run is
    accepted, and the gate passes on a copy without the corpus."""
    db = tmp_path / "db.sqlite"
    _seed("chinook").load_sqlite(db)
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    corpus = tmp_path / "corpus"
    shutil.move(root / "semantic" / "customer-purchases" / "corpus", corpus)
    consumer = root / "semantic" / "customer-purchases" / "consumer.yaml"
    consumer.write_text(
        consumer.read_text(encoding="utf-8").replace(
            "  location: corpus\n", "  location: corpus\n  pin: questions@2026-11-30\n"
        ),
        encoding="utf-8",
    )
    layer = ["--root", str(root), "--layer", "customer-purchases"]
    wrote = runner.invoke(
        app, ["equivalence", "script", *layer, "--dialect", "sqlite", "--corpus", str(corpus)]
    )
    assert wrote.exit_code == 0, wrote.output
    script = root / wrote.output.strip()
    done = subprocess.run(
        ["bash", str(script)],
        env={**os.environ, "SQLITE_DB": str(db)},
        capture_output=True,
        text=True,
        check=True,
    )
    results = tmp_path / "results.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    run = ["equivalence", "run", *layer, "--results", str(results), "--date", DAY]
    ran = runner.invoke(app, [*run, "--corpus", str(corpus)])
    assert ran.exit_code == 0, ran.output
    assert "share 1.000, threshold 0.9: proven" in ran.output
    accepted = runner.invoke(app, ["equivalence", "accept", *layer])
    assert accepted.exit_code == 0, accepted.output
    report = run_gate(root)
    assert report.passed, list(report.lines())
    # the script read that folder: results compared without it, or after it changed, are refused
    refused = runner.invoke(app, run)
    assert refused.exit_code == 1
    item = next(p for p in sorted(corpus.glob("*.yaml")) if "mode: same_rows" in p.read_text())
    item.write_text(item.read_text(encoding="utf-8").replace("mode: same_rows", "mode: same_count"))
    changed = runner.invoke(app, [*run, "--corpus", str(corpus)])
    assert changed.exit_code == 1
    assert "written from other files (corpus)" in changed.output
