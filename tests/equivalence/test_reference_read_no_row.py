"""A reference that read no row is said, and an item that compared results on it is no pass.

In a copy of the Chinook example every date of the corpus is moved to a year the seeded rows
do not hold: every reference reads no row. The run, the report, the coverage and ``fact
status`` say so, on the local path and on the path the owner runs. Since D-043 each of the 29
items that compare results is ``empty``, and the layer is not proven; the tests of the rule
itself are in ``test_empty_reference.py``.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
import sqlglot
from sqlalchemy import create_engine, text
from typer.testing import CliRunner

from factmodel import status
from factmodel.cli import app
from factmodel.equivalence import compare, harness
from factmodel.equivalence import trace as tracing
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2]
LAYER = "customer-purchases"
DAY = "2026-12-22"
PG_DSN = os.environ.get("FACT_PG_DSN")
runner = CliRunner()
needs_sqlite3 = pytest.mark.skipif(
    shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed"
)
needs_duckdb = pytest.mark.skipif(
    importlib.util.find_spec("duckdb_engine") is None, reason="extra [duckdb] not installed"
)


def _seed(root: Path):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("chinook_seed_rows", root / "seed" / "seed.py")
    assert spec and spec.loader
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    return seed


def chinook(tmp_path: Path, year: str | None = "1990") -> tuple[Path, str]:
    """A copy of the Chinook example and the URL of its seeded SQLite file. With ``year``,
    every date of the corpus, in the request and in the reference alike, is moved from 2024
    to that year and from 2025 to the year after: no seeded row is that old."""
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    url: str = _seed(root).load_sqlite(tmp_path / "chinook.db")
    if year is not None:
        for path in (root / "semantic" / LAYER / "corpus").iterdir():
            moved = path.read_text(encoding="utf-8").replace("'2024-", f"'{year}-")
            moved = moved.replace("'2025-", f"'{int(year) + 1}-")
            path.write_text(moved, encoding="utf-8")
    return root, url


def _run(root: Path, url: str) -> harness.RunResult:
    run = {"url": url, "source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    return harness.run(root, load_model(root), LAYER, **run)


# --- what counts as a row --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rows", "counts", "read"),
    [
        ([], frozenset(), False),  # no rows
        ([(None,)], frozenset(), False),  # SUM over no row
        ([(None, None)], frozenset(), False),
        ([(0,)], frozenset({0}), False),  # COUNT over no row
        ([(None, 0)], frozenset({1}), False),
        ([(0,)], frozenset(), True),  # a sum of 0 is a value
        ([(0.0,)], frozenset(), True),
        ([("",)], frozenset(), True),
        ([(False,)], frozenset(), True),
        ([(None,), (3,)], frozenset(), True),
        ([(None, "x")], frozenset(), True),
        ([(2,)], frozenset({0}), True),
        ([(0, 5)], frozenset({0}), True),
    ],
)
def test_a_result_holds_a_value(
    rows: list[tuple[object, ...]], counts: frozenset[int], read: bool
) -> None:
    assert compare.holds_a_value(rows, counts) is read


@pytest.mark.parametrize(
    ("sql", "counts"),
    [
        ("SELECT COUNT(*) FROM t", {0}),
        ("SELECT COUNT(DISTINCT a) AS value FROM t", {0}),
        ("SELECT SUM(a) AS value, COUNT(a) AS n FROM t", {1}),
        ("WITH s AS (SELECT * FROM t) SELECT COUNT(*) AS n FROM s", {0}),
        ("SELECT SUM(a) FROM t", set()),
        ("SELECT COUNT(*) FILTER (WHERE a > 1) AS n, SUM(a) FILTER (WHERE a > 1) FROM t", {0}),
        ("SELECT COUNT(*) + 1 FROM t", set()),  # not a plain count: 1 over no row
        ("SELECT 'all' AS label, COUNT(*) AS n FROM t", {1}),
        ("SELECT COALESCE(COUNT(a), 0) FROM t", set()),
        ("SELECT a FROM t", set()),
        ("SELECT COUNT(*) FROM t UNION ALL SELECT COUNT(*) FROM u", set()),
    ],
)
def test_the_count_columns_of_a_query(sql: str, counts: set[int]) -> None:
    assert compare.count_columns(sqlglot.parse_one(sql)) == counts


VALUES = [
    ("SELECT a FROM t WHERE a > 100", 0),
    ("SELECT SUM(a) AS value FROM t WHERE a > 100", 0),
    ("SELECT SUM(a) AS value, MIN(b) AS first FROM t WHERE a > 100", 0),
    ("SELECT COUNT(*) AS n FROM t WHERE a > 100", 0),
    ("SELECT SUM(a) AS value, COUNT(*) AS n FROM t WHERE a > 100", 0),
    ("WITH s AS (SELECT * FROM t WHERE a > 100) SELECT SUM(a) FROM s", 0),
    ("SELECT a, b FROM t", 3),
    ("SELECT b FROM t", 2),  # distinct rows that hold a value: 'x', 'y'; the NULL is none
    ("SELECT SUM(a) AS value FROM t", 1),
    ("SELECT COUNT(*) AS n FROM t", 1),
    ("SELECT SUM(a) FROM t WHERE a > 100 UNION ALL SELECT SUM(a) FROM t", 1),
    # over no row, and a value all the same: the check does not name these
    ("SELECT COALESCE(SUM(a), 0) AS value FROM t WHERE a > 100", 1),
    ("SELECT 'all' AS label, COUNT(*) AS n FROM t WHERE a > 100", 1),
    # rows read and no value returned: named, though the engine read rows
    ("SELECT b FROM t WHERE a = 3", 0),
    # a COUNT the check does not see as one: its 0 over no row is taken as a value
    ("SELECT COUNT(*) + 0 AS n FROM t WHERE a > 100", 1),
    ("SELECT COUNT(*) FROM t WHERE a > 100 UNION ALL SELECT COUNT(*) FROM t WHERE a > 200", 1),
    # a reference that selects * does not say how many columns it returns: NULL alone is no value
    ("SELECT * FROM t WHERE a > 100", 0),
    ("SELECT * FROM (SELECT SUM(a) AS value FROM t WHERE a > 100) AS s", 0),
]


def _table(url: str) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE t (a INTEGER, b VARCHAR(5), d DATE, n NUMERIC(9, 2))"))
        conn.execute(
            text(
                "INSERT INTO t VALUES (1, 'x', DATE '2024-01-01', 1.5), "
                "(2, 'y', DATE '2024-01-02', 2.5), (3, NULL, NULL, NULL)"
            )
            if not url.startswith("sqlite")
            else text(
                "INSERT INTO t VALUES (1, 'x', '2024-01-01', 1.5), "
                "(2, 'y', '2024-01-02', 2.5), (3, NULL, NULL, NULL)"
            )
        )
    engine.dispose()


def _values(url: str, dialect: str, sql: str) -> tuple[int, bool]:
    """The count the owner's script asks for, and what the local path says of the same rows."""
    tree = sqlglot.parse_one(sql)
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            asked = compare.value_query(tree, dialect)
            assert asked is not None
            query = compare.render(asked, dialect)
            counted = int(conn.execute(text(query)).scalar_one())
            rows = [tuple(r) for r in conn.execute(text(compare.render(tree, dialect)))]
            return counted, compare.holds_a_value(rows, compare.count_columns(tree))
    finally:
        engine.dispose()


@pytest.mark.parametrize(("sql", "expected"), VALUES)
def test_the_count_of_rows_that_hold_a_value_on_sqlite(
    tmp_path: Path, sql: str, expected: int
) -> None:
    url = f"sqlite:///{tmp_path / 'v.db'}"
    _table(url)
    counted, local = _values(url, "sqlite", sql)
    assert counted == expected
    assert local is (counted > 0)


@needs_duckdb
@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize(("sql", "expected"), VALUES)
def test_the_count_of_rows_that_hold_a_value_on_duckdb(
    tmp_path: Path, sql: str, expected: int
) -> None:
    url = f"duckdb:///{tmp_path / 'v.duckdb'}"
    _table(url)
    assert _values(url, "duckdb", sql)[0] == expected


TYPED = [
    # the NULL the count takes out has no type of its own: each column gives it one
    ("SELECT MIN(d) AS first, SUM(n) AS value, MAX(b) AS last FROM t WHERE a > 100", 0),
    ("SELECT d, n, b FROM t", 2),
]


@pytest.mark.skipif(PG_DSN is None, reason="needs FACT_PG_DSN")
@pytest.mark.parametrize(("sql", "expected"), [*VALUES, *TYPED])
def test_the_count_of_rows_that_hold_a_value_on_postgres(sql: str, expected: int) -> None:
    assert PG_DSN is not None
    schema = f"read_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
    try:
        _table(url)
        assert _values(url, "postgres", sql)[0] == expected
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


# --- the run, the report and the coverage ------------------------------------------------------


def test_every_reference_of_the_moved_corpus_read_no_row_and_the_layer_is_not_proven(
    tmp_path: Path,
) -> None:
    root, url = chinook(tmp_path)
    result = _run(root, url)
    summary = result.summary()
    assert summary["counts"]["all"] == {"pass": 2, "fail": 0, "error": 0, "empty": 29}
    assert not result.proven() and summary["share"] == round(2 / 31, 6)
    assert len(result.no_row()) == 31 and result.read_not_known() == []
    assert all(row["reference_read"] is False for row in summary["items"].values())
    assert result.empty() == summary["unexplained"] == result.regressions
    assert len(result.empty()) == 29
    # the two same_predicate items compare text and pass: what they use is tested, and named
    only = summary["coverage"]["tested_by_no_row_only"]
    assert len(only) == 12 and only == summary["coverage"]["tested"]
    assert len(summary["coverage"]["no_passing_item"]) == 1
    report = harness.report(result)
    assert "Items whose reference read no row: 31 of 31 (" in report
    assert "threshold 0.9 (D-021): not proven." in report
    assert "| Mode | pass | fail | error | empty |" in report
    assert "| same_rows | 0 | 0 | 0 | 29 |" in report
    section = report.split("### Tested only by items whose reference read no row")[1]
    listed = section.split("###")[0].strip().splitlines()
    assert len(listed) == 12 and listed[0].startswith("- entity invoice_line")


def test_the_example_as_it_is_reads_rows_and_names_no_item(tmp_path: Path) -> None:
    """The same corpus on the dates the seed holds: no item is named, none is empty, and the
    run holds the three outcomes a run held before the fourth."""
    root, url = chinook(tmp_path, year=None)
    result = _run(root, url)
    assert result.no_row() == [] and result.read_not_known() == [] and result.empty() == []
    assert result.summary()["coverage"]["tested_by_no_row_only"] == []
    assert result.summary()["counts"]["all"] == {"pass": 31, "fail": 0, "error": 0}
    report = harness.report(result)
    assert "Items whose reference read no row: 0 of 31. The reference returned" in report
    assert "Empty items: none" in report
    assert "| Mode | pass | fail | error |\n" in report
    assert "could not tell whether the reference read a row: none" in report


def test_the_gate_fails_the_moved_corpus_and_status_names_it(tmp_path: Path) -> None:
    root, url = chinook(tmp_path)
    harness.write(root, _run(root, url))
    assert harness.accept(root, LAYER)
    report = run_gate(root)
    assert report.failed == ["layers"]
    assert [i.code for s in report.stages for i in s.issues] == ["not_accepted"]
    lines = status.status(root).lines()
    at = lines.index("accepted equivalence runs: 1")
    assert lines[at + 1] == (
        f"  {LAYER}: 31 items; reference read no row 31; not recorded 0; "
        "elements tested only by items whose reference read no row: 12"
    )
    assert lines[at + 2].startswith("    reference read no row: customers-active-by-country-2024,")
    assert lines[at + 3] == "    tested only by such items: entity invoice_line"
    assert any(
        line.startswith(
            f"  - look at the 31 corpus items of layer {LAYER} whose reference read no row "
            "(it returned no row, or no value in any row): each compared no value; "
        )
        for line in lines
    )


def test_status_says_when_an_accepted_run_is_older_than_the_record(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path, year=None)
    path = root / harness.ACCEPTED
    data = json.loads(path.read_text(encoding="utf-8"))
    run = data["layers"][LAYER]
    for row in run["items"].values():
        del row["reference_read"]
    del run["coverage"]["tested_by_no_row_only"]
    path.write_text(json.dumps(data), encoding="utf-8")
    lines = status.status(root).lines()
    assert (
        f"  {LAYER}: 31 items; reference read no row 0; not recorded 31; "
        "elements tested only by items whose reference read no row: not recorded"
    ) in lines
    assert (
        f"  - run fact equivalence run and fact equivalence accept for layer {LAYER} again, "
        "to record whether each reference read a row"
    ) in lines
    # the run says what its items give, and the gate asks for it again (D-043)
    assert harness.disagreements(run, LAYER, run["threshold"], None) == []
    assert len(harness.passes_not_told(run)) == 29
    report = run_gate(root)
    assert [i.code for s in report.stages for i in s.issues] == ["no_reference_read"]


def test_status_of_a_model_without_an_accepted_run(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path, year=None)
    (root / harness.ACCEPTED).unlink()
    assert "accepted equivalence runs: 0" in status.status(root).lines()
    (root / harness.ACCEPTED).write_text("not json", encoding="utf-8")
    assert "accepted equivalence runs: 0" in status.status(root).lines()


def test_fact_equivalence_run_prints_the_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, url = chinook(tmp_path)
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", url)
    args = ["equivalence", "run", "--root", str(root), "--layer", LAYER, "--date", DAY]
    done = runner.invoke(app, args)
    assert done.exit_code == 1, done.output
    lines = done.output.splitlines()
    assert lines[0] == f"{LAYER}: 2 pass, 0 fail, 0 error, 29 empty of 31"
    assert lines[1] == "share 0.065, threshold 0.9: not proven"
    assert lines[2].startswith("references that read no row: 31 of 31 items (")
    assert lines[3].startswith("empty, not a pass (D-043): customers-active-by-country-2024, ")
    plain, plain_url = chinook(tmp_path / "plain", year=None)
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", plain_url)
    done = runner.invoke(app, [*args[:3], str(plain), *args[4:]])
    assert done.exit_code == 0, done.output
    assert done.output.splitlines()[0] == f"{LAYER}: 31 pass, 0 fail, 0 error of 31"
    assert "read no row" not in done.output and "empty" not in done.output


def test_one_item_about_a_period_without_rows_is_named_alone(tmp_path: Path) -> None:
    root, url = chinook(tmp_path, year=None)
    path = root / "semantic" / LAYER / "corpus" / "01-customers-genre-1-2024q1.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("'2024-", "'1990-"), encoding="utf-8")
    result = _run(root, url)
    assert result.no_row() == ["customers-genre-1-2024q1"]
    assert result.summary()["coverage"]["tested_by_no_row_only"] == []


def test_a_same_predicate_item_runs_its_reference_for_the_record_only(tmp_path: Path) -> None:
    """The outcome of the mode compares text. The reference runs to say whether it read a
    row, and a reference that does not run leaves the outcome as it is."""
    root, url = chinook(tmp_path)
    result = _run(root, url)
    predicates = [i for i in result.items if i.mode == "same_predicate"]
    assert len(predicates) == 2
    assert all(i.outcome == "pass" and i.reference_read is False for i in predicates)
    gone = _run(root, f"sqlite:///{tmp_path / 'no-such-folder' / 'x.db'}")
    predicates = [i for i in gone.items if i.mode == "same_predicate"]
    assert all(i.outcome == "pass" and i.reference_read is None for i in predicates)
    assert "reference_read" not in gone.summary()["items"][predicates[0].id]
    assert len(gone.read_not_known()) == 31 and gone.no_row() == []


@pytest.mark.parametrize("address", ["nosuchengine://h/db", "not a url", "sqlite:////no/such/x.db"])
def test_a_run_on_an_address_that_cannot_be_loaded_goes_on_as_before(
    tmp_path: Path, address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A corpus of ``same_predicate`` items alone needs no engine for its verdict. The
    reference of each is run for the record only: an address no driver loads, or an engine
    that does not answer, leaves the record out, costs one try, and fails no run."""
    root, _ = chinook(tmp_path, year=None)
    corpus = root / "semantic" / LAYER / "corpus"
    for path in corpus.iterdir():
        if "mode: same_predicate" not in path.read_text(encoding="utf-8"):
            path.unlink()
    (root / harness.ACCEPTED).unlink()
    tried: list[str] = []
    connects = harness._connects
    monkeypatch.setattr(harness, "_connects", lambda url: tried.append(url) or connects(url))
    result = _run(root, address)
    assert [(i.mode, i.outcome, i.reference_read) for i in result.items] == [
        ("same_predicate", "pass", None)
    ] * 2
    assert result.proven() and tried == [address]
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", address)
    args = ["equivalence", "run", "--root", str(root), "--layer", LAYER, "--date", DAY]
    done = runner.invoke(app, args)
    assert done.exit_code == 0, done.output
    assert done.output.splitlines()[:2] == [
        f"{LAYER}: 2 pass, 0 fail, 0 error of 2",
        "share 1.000, threshold 0.9: proven",
    ]


def test_a_reference_that_read_rows_and_returned_no_value_is_named(tmp_path: Path) -> None:
    """The record says that the reference returned no value, and the outputs say so: no
    seeded customer has a company, so the reference reads every customer and returns NULLs."""
    root, url = chinook(tmp_path, year=None)
    item = {
        "id": "companies",
        "request": {"ask": "companies"},
        "reference": "SELECT c.Company FROM customer AS c",
        "mode": "same_rows",
        "known_gap": "the consumer has no such request",
    }
    path = root / "semantic" / LAYER / "corpus" / "40-companies.yaml"
    path.write_text(json.dumps(item), encoding="utf-8")
    result = _run(root, url)
    assert result.no_row() == ["companies"]
    assert (
        "Items whose reference read no row: 1 of 32 (companies). The reference returned no "
        "row, or no value in any row (NULL, or a COUNT of 0): the item compared no value."
    ) in harness.report(result)


def test_an_item_the_consumer_does_not_answer_still_says_what_its_reference_read(
    tmp_path: Path,
) -> None:
    root, url = chinook(tmp_path)
    corpus = root / "semantic" / LAYER / "corpus"
    item = {
        "id": "no-such-measure",
        "request": {"ask": "measure", "measure": "no_such_measure"},
        "reference": "SELECT SUM(l.UnitPrice) AS value FROM invoice_line AS l",
        "mode": "same_rows",
        "known_gap": "the consumer has no such measure",
    }
    (corpus / "40-no-such-measure.yaml").write_text(json.dumps(item), encoding="utf-8")
    result = _run(root, url)
    found = next(i for i in result.items if i.id == "no-such-measure")
    assert found.outcome != "pass" and found.reference_read is True
    assert len(result.no_row()) == 31


# --- the path the owner runs ---------------------------------------------------------------------


def _script_results(root: Path, url: str, tmp_path: Path) -> Path:
    script = tmp_path / "eq.sh"
    script.write_text(harness.script(root, load_model(root), LAYER, "sqlite"), encoding="utf-8")
    env = {**os.environ, "SQLITE_DB": url.removeprefix("sqlite:///")}
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=True
    )
    results = tmp_path / "results.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    return results


def _owner(root: Path, results: Path) -> harness.RunResult:
    run = {"source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    return harness.from_results(root, load_model(root), LAYER, results, **run)


@needs_sqlite3
@pytest.mark.parametrize("year", ["1990", None])
def test_the_script_gives_the_record_the_local_run_gives(tmp_path: Path, year: str | None) -> None:
    root, url = chinook(tmp_path, year=year)
    owner = _owner(root, _script_results(root, url, tmp_path))
    assert owner.summary() == _run(root, url).summary()
    assert len(owner.no_row()) == (31 if year else 0)


def test_the_script_asks_one_count_per_reference_and_keeps_no_row() -> None:
    root = ROOT / "examples" / "chinook"
    lines = harness.script(root, load_model(root), LAYER, "sqlite").splitlines()
    asked = [line for line in lines if line.startswith("run_reference ")]
    assert len(asked) == 31 and all('"reference_values"' in line for line in asked)
    assert len([line for line in lines if line.startswith("run_item ")]) == 29


@needs_sqlite3
def test_output_of_a_script_written_before_the_count(tmp_path: Path) -> None:
    """Such output holds row counts only. A reference that returned no row is still told; one
    that returned a row is not, since the row may be the NULL of an aggregate."""
    root, url = chinook(tmp_path)
    results = _script_results(root, url, tmp_path)
    kept = [
        line
        for line in results.read_text(encoding="utf-8").splitlines()
        if '"reference"' not in line.split(",")[0]
    ]
    results.write_text("\n".join(kept) + "\n", encoding="utf-8")
    owner = _owner(root, results)
    local = _run(root, url)
    assert owner.no_row() and set(owner.no_row()) < set(local.no_row())
    assert set(owner.no_row()) | set(owner.read_not_known()) == set(local.no_row())
    by_id = {i.id: i for i in owner.items}
    none = by_id["customers-genre-1-2024q1"]  # no row at all
    assert (none.reference_read, none.outcome) == (False, "empty")
    null = by_id["revenue-genre-5-2024"]  # one row of NULL: the output cannot tell
    assert (null.reference_read, null.outcome, null.detail) == (None, "error", harness.NOT_TOLD)
    assert not any(i.outcome == "pass" for i in owner.items if i.mode != "same_predicate")


@needs_sqlite3
@pytest.mark.parametrize("year", ["1990", None])
def test_a_count_that_failed_leaves_no_pass_the_run_cannot_tell(
    tmp_path: Path, year: str | None
) -> None:
    """An item that compares results passes only when the run knows that its reference read a
    row (D-043). With every count of values failed, a reference that returned rows is not
    told, and its item is an error; one that returned no row at all is still empty."""
    root, url = chinook(tmp_path, year=year)
    results = _script_results(root, url, tmp_path)
    lines = [
        json.dumps({"reference": json.loads(line)["reference"], "error": "QUERY FAILED"})
        if line.startswith('{"reference"')
        else line
        for line in results.read_text(encoding="utf-8").splitlines()
    ]
    results.write_text("\n".join(lines) + "\n", encoding="utf-8")
    owner = _owner(root, results)
    compared = [i for i in owner.items if i.mode != "same_predicate"]
    assert not owner.proven() and len(compared) == 29
    assert {i.outcome for i in compared} <= {"error", "empty"}
    assert all(i.detail == harness.NOT_TOLD for i in compared if i.outcome == "error")
    assert all(i.reference_read is False for i in compared if i.outcome == "empty")
    errors = sum(i.outcome == "error" for i in compared)
    assert errors == 29 if year is None else 0 < errors < 29


# --- coverage ---------------------------------------------------------------------------------


def test_an_element_a_passing_item_with_rows_uses_is_not_listed(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path, year=None)
    model = load_model(root)
    layer = model.layers[LAYER]
    corpus = harness.setup(root, model, LAYER).items
    traced = [("pass", tracing.trace(i.reference, layer, model)) for i in corpus]
    none = tracing.coverage(layer, model, traced)
    assert none.tested_by_no_row_only == []
    every = tracing.coverage(layer, model, traced, [True] * len(traced))
    assert every.tested_by_no_row_only == every.tested
    # one item with rows that uses an element takes the element off the list
    first = traced[0][1]
    one = tracing.coverage(layer, model, traced, [False, *[True] * (len(traced) - 1)])
    left = {e.id for e in one.tested_by_no_row_only}
    assert left == {e.id for e in every.tested} - set(first.entities) - set(first.joins) - set(
        first.concepts
    ) - set(first.measures_weak)
    # an item that does not pass tests nothing, with rows or without
    failing = [("fail", t) for _, t in traced]
    assert tracing.coverage(layer, model, failing, [True] * len(traced)).tested_by_no_row_only == []


# --- SQL that does not parse, on the path the owner runs -----------------------------------------


def _unparsed(root: Path, mode: str = "same_rows") -> None:
    item = {
        "id": "xe-noparse",
        "request": {
            "ask": "measure",
            "measure": "revenue",
            "from": "2024-01-01",
            "to": "2024-04-01",
        },
        "reference": "SELEC nothing FRM",
        "mode": mode,
        "finding": "F-9999",
    }
    path = root / "semantic" / LAYER / "corpus" / "90-xe-noparse.yaml"
    path.write_text(json.dumps(item), encoding="utf-8")


def test_the_script_is_written_when_a_reference_does_not_parse(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path, year=None)
    _unparsed(root)
    lines = harness.script(root, load_model(root), LAYER, "sqlite").splitlines()
    assert lines.count("# xe-noparse: the reference does not parse") == 1
    assert not [line for line in lines if line.startswith(("run_item xe-", "run_reference xe-"))]
    assert len([line for line in lines if line.startswith("run_item ")]) == 29
    done = runner.invoke(
        app, ["equivalence", "script", "--root", str(root), "--layer", LAYER, "--dialect", "sqlite"]
    )
    assert done.exit_code == 0 and done.exception is None
    written = (root / done.output.strip()).read_text(encoding="utf-8")
    assert "# xe-noparse: the reference does not parse" in written.splitlines()


def test_the_script_names_an_item_whose_consumer_sql_does_not_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = chinook(tmp_path, year=None)
    compiled = harness._compile
    broken = "revenue-genre-5-2024"
    monkeypatch.setattr(
        harness,
        "_compile",
        lambda fn, item, layer: (
            "SELEC nothing FRM" if item.id == broken else compiled(fn, item, layer)
        ),
    )
    lines = harness.script(root, load_model(root), LAYER, "sqlite").splitlines()
    assert f"# {broken}: the consumer's SQL does not parse" in lines
    assert any(line.startswith(f"run_reference {broken} ") for line in lines)
    assert not any(line.startswith(f"run_item {broken} ") for line in lines)


@needs_sqlite3
@pytest.mark.parametrize("mode", ["same_rows", "same_count", "same_predicate"])
def test_sql_that_does_not_parse_reads_the_same_on_both_paths(tmp_path: Path, mode: str) -> None:
    root, url = chinook(tmp_path, year=None)
    _unparsed(root, mode)
    owner = _owner(root, _script_results(root, url, tmp_path))
    local = _run(root, url)
    found = next(i for i in owner.items if i.id == "xe-noparse")
    assert (found.outcome, found.detail) == ("error", "SQL does not parse")
    assert owner.summary() == local.summary()


def test_an_item_the_script_did_not_measure_is_still_no_result(tmp_path: Path) -> None:
    """Only SQL that does not parse changes the detail: an item that parses and has no line in
    the output is ``no result``, as before."""
    root, _ = chinook(tmp_path, year=None)
    _unparsed(root)
    text = harness.script(root, load_model(root), LAYER, "sqlite")
    stamp = next(line for line in text.splitlines() if line.startswith("printf '%s"))
    results = tmp_path / "results.jsonl"
    results.write_text(stamp.split("'")[3] + "\n", encoding="utf-8")
    by_id = {i.id: i for i in _owner(root, results).items}
    assert by_id["xe-noparse"].detail == "SQL does not parse"
    assert by_id["revenue-genre-5-2024"].detail == "no result"
