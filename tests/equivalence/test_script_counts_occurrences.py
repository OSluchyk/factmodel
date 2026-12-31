"""The script the owner runs gives each item the outcome of a local run, or an error that says
why it cannot: rows are compared with the number of times they occur, and a ``same_count`` item
by its two row counts alone. The whole way runs here: ``fact equivalence script``, the script on
SQLite, DuckDB and PostgreSQL, ``fact equivalence run --results`` beside a local run."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
import sqlglot
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import compare, harness

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "chinook"
LAYER = "customer-purchases"
CORPUS = Path("semantic") / LAYER / "corpus"
DAY = "2026-12-28"
runner = CliRunner()

CONSUMER = "def compile(request, layer):\n    return request['sql']\n"
# runs one query as a database shell does: the text on stdin, the one value on stdout
SHELL = """import json, os, sys
kind, _, place = os.environ["SCRIPT_URL"].partition(":")
query = sys.stdin.read()
if kind == "sqlite":
    import sqlite3
    conn = sqlite3.connect(place.removeprefix("///"))
elif kind == "duckdb":
    import duckdb
    conn = duckdb.connect(place.removeprefix("///"))
else:
    import psycopg
    conn = psycopg.connect("postgresql:" + place)
found = conn.execute(query)
(row,) = found.fetchall()
if len(row) > 1 or isinstance(row[0], int):  # the counts, not put together as JSON
    row = [dict(zip((column[0] for column in found.description), row))]
print(row[0] if isinstance(row[0], str) else json.dumps(row[0]))
"""


NULL = "CAST(NULL AS INTEGER)"
NOCASE = "'a' COLLATE NOCASE"


def rows(*values: str, names: str = "x") -> str:
    """A query that returns the rows ``values``, each ``1, 'x'``, in columns ``names``."""
    columns = names.split()
    selects = []
    for value in values:
        cells = zip(value.split(", "), columns, strict=True)
        selects.append("SELECT " + ", ".join(f"{cell} AS {name}" for cell, name in cells))
    return " UNION ALL ".join(selects)


def star(sql: str) -> str:
    return f"SELECT * FROM ({sql}) AS s"


ONE, TWO = "SELECT 1 AS x", "SELECT 1 AS a, 2 AS b"
NO_ROW = " WHERE 1 = 0"
# item: mode, the consumer's SQL, the reference, the outcome of a local run, and that of the
# script where it cannot tell
ITEMS: dict[str, tuple[str, str, str, str, str]] = {
    "xw-cols-count": ("same_count", ONE, TWO, "pass", ""),
    "star-count": ("same_count", ONE, star(TWO), "pass", ""),
    "xw-cols-rows": ("same_rows", ONE, TWO, "fail", ""),
    "ms-rows": ("same_rows", rows("10", "20", "20"), rows("10", "10", "20"), "fail", ""),
    "ms-null": ("same_rows", rows(NULL, NULL, "2"), rows(NULL, "2", "2"), "fail", ""),
    "ms-two-cols": (
        "same_rows",
        rows("1, 'x'", "2, 'y'", "2, 'y'", names="a b"),
        rows("1, 'x'", "1, 'x'", "2, 'y'", names="a b"),
        "fail",
        "",
    ),
    "ms-count": ("same_count", rows("10", "20", "20"), rows("10", "10", "20"), "pass", ""),
    "ms-reorder": ("same_rows", rows("10", "10", "20"), rows("20", "10", "10"), "pass", ""),
    "ms-null-reorder": (
        "same_rows",
        rows(NULL, NULL, "2"),
        rows("2", NULL, NULL),
        "pass",
        "",
    ),
    # two columns of one name, as a join of two tables gives
    "ms-one-name": (
        "same_rows",
        rows("1, 5", "1, 5", "2, 5", names="k k"),
        rows("1, 5", "2, 5", "2, 5", names="k k"),
        "fail",
        "",
    ),
    "with-reorder": (
        "same_rows",
        f"WITH w AS ({rows('10', '10', '20')}) SELECT w.x FROM w ORDER BY w.x",
        rows("20", "10", "10"),
        "pass",
        "",
    ),
    "star-diff": (
        "same_rows",
        rows("10", "20", "20"),
        star(rows("10", "10", "20")),
        "fail",
        "reference",
    ),
    "star-rows": ("same_rows", star(TWO), star(TWO), "pass", "consumer and of the reference"),
    # the row counts alone say that the rows are not the same, or that there is none
    "star-more": ("same_rows", rows("10", "20"), star(rows("10", "10", "20")), "fail", ""),
    "star-none": ("same_rows", ONE + NO_ROW, star(TWO) + NO_ROW, "empty", ""),
    "values-rows": ("same_rows", "VALUES (1), (2), (2)", rows("1", "1", "2"), "fail", ""),
    "values-reorder": ("same_rows", rows("2", "1", "2"), "VALUES (1), (2), (2)", "pass", ""),
    "xw-cols-none": ("same_rows", ONE + NO_ROW, TWO + NO_ROW, "empty", ""),
}


# a collation takes 'a' and 'A' as one, and a local run compares the text itself
CASES = {
    "ms-nocase": ("same_rows", rows(NOCASE, "'A'", "'A'"), rows(NOCASE, "'a'", "'A'"), "fail", ""),
    "nocase-reorder": (
        "same_rows",
        rows(NOCASE, "'A'", "'A'"),
        rows("'A'", NOCASE, "'A'"),
        "pass",
        "",
    ),
}
# SQLite runs no query in parentheses alone, so an item that has one is an error on both paths
PARENTHESES = {
    "paren-count": ("same_count", ONE, "(SELECT 1 AS x, 2 AS y)"),
    "paren-rows": ("same_rows", ONE, f"({ONE})"),
    "paren-consumer": ("same_rows", f"({ONE})", ONE),
}
# DuckDB makes a column of each field of a struct, and the SQL does not say how many
STRUCT = "SELECT UNNEST(STRUCT_PACK(a := 1, b := 2))"
STRUCTS = {
    "struct-same": ("same_rows", STRUCT, TWO, "pass", "consumer"),
    "struct-other": ("same_rows", ONE, STRUCT, "fail", "reference"),
    "struct-count": ("same_count", ONE, STRUCT, "pass", ""),
}
# DuckDB puts two queries together by the names of their columns, and the SQL says how many
ACCENT = 'SELECT 1 AS "É" UNION ALL BY NAME SELECT 2 AS "é"'
BY_LETTER = 'SELECT 1 AS "A" UNION ALL BY NAME SELECT 2 AS "a"'
BY_NAME = {
    "by-name-wide": (
        "same_rows",
        f"{TWO} UNION ALL BY NAME SELECT 3 AS a, 4 AS b",
        rows("1", "3", names="a"),
        "fail",
        "",
    ),
    "by-name-rows": (
        "same_rows",
        rows("1", "1", "2").replace("UNION ALL", "UNION ALL BY NAME"),
        rows("1", "2", "2"),
        "fail",
        "",
    ),
    "by-name-reorder": (
        "same_rows",
        f"{TWO} UNION ALL BY NAME SELECT 4 AS B, 3 AS A",
        rows("3, 4", "1, 2", names="a b"),
        "pass",
        "",
    ),
    # DuckDB takes A and a as one name, and É and é as two
    "by-name-accent-one": ("same_rows", ACCENT, rows("1", "2"), "fail", ""),
    "by-name-accent-two": (
        "same_rows",
        ACCENT,
        rows("1, NULL", "NULL, 2", names="x y"),
        "pass",
        "",
    ),
    "by-name-letter": ("same_rows", BY_LETTER, rows("1", "2"), "pass", ""),
    "by-name-count": ("same_count", ONE, "SELECT 1 AS a UNION BY NAME SELECT 1 AS a", "pass", ""),
}
ON = {"sqlite": ITEMS | CASES, "duckdb": ITEMS | CASES | STRUCTS | BY_NAME, "postgres": ITEMS}


# whether the reference read a row (D-043), where its SQL does not say how many columns it returns.
# item: mode, the consumer's SQL, the reference, the outcome of a local run, whether it read a row
NULLS = "SELECT NULL AS a, NULL AS b"
ROWS_TWO = "SELECT 1 AS x UNION ALL SELECT 2 AS x"
READS: dict[str, tuple[str, str, str, str, bool]] = {
    "null-star-two": ("same_count", ONE, star(NULLS), "empty", False),
    "null-star-one": ("same_count", ONE, star("SELECT NULL AS a"), "empty", False),
    "null-qstar": ("same_count", ONE, f"SELECT s.* FROM ({NULLS}) AS s", "empty", False),
    "null-values": ("same_count", ONE, "VALUES (NULL, NULL)", "empty", False),
    "null-values-rows": ("same_rows", "SELECT NULL AS x", "VALUES (NULL)", "empty", False),
    "val-star": ("same_count", ONE, star("SELECT NULL AS a, 1 AS b"), "pass", True),
    "val-values": ("same_count", ONE, "VALUES (NULL, 1)", "pass", True),
    "zero-star": ("same_count", ONE, star("SELECT 0 AS a"), "pass", True),
    "empty-text-star": ("same_count", ONE, star("SELECT NULL AS a, '' AS b"), "pass", True),
    "count-star": (
        "same_count",
        ONE,
        star("SELECT COUNT(*) AS n FROM genre WHERE 1 = 0"),
        "pass",
        True,
    ),
    "count-null-star": (
        "same_count",
        ONE,
        star("SELECT COUNT(*) AS n, NULL AS m FROM genre WHERE 1 = 0"),
        "pass",
        True,
    ),
    "sum-star": (
        "same_count",
        ONE,
        star("SELECT SUM(genre.genre_id) AS n FROM genre WHERE 1 = 0"),
        "empty",
        False,
    ),
    "null-star-rows": (
        "same_count",
        ROWS_TWO,
        star("SELECT NULL AS a UNION ALL SELECT NULL AS a"),
        "empty",
        False,
    ),
    "null-values-two": ("same_count", ROWS_TWO, "VALUES (NULL), (NULL)", "empty", False),
    "one-value-star": (
        "same_count",
        ROWS_TWO,
        star(f"SELECT {NULL} AS a UNION ALL SELECT 2 AS a"),
        "pass",
        True,
    ),
    "null-star-beside": (
        "same_count",
        ONE,
        "SELECT *, NULL AS c FROM (SELECT NULL AS a) AS s",
        "empty",
        False,
    ),
    "val-star-beside": (
        "same_count",
        ONE,
        "SELECT *, 1 AS c FROM (SELECT NULL AS a) AS s",
        "pass",
        True,
    ),
    "null-star-union": (
        "same_count",
        ROWS_TWO,
        f"SELECT NULL AS a, NULL AS b UNION ALL {star(NULLS)}",
        "empty",
        False,
    ),
    "null-star-with": ("same_count", ONE, f"WITH w AS ({NULLS}) SELECT * FROM w", "empty", False),
    "null-star-one-name": ("same_count", ONE, star("SELECT NULL AS n, NULL AS n"), "empty", False),
    "null-star-fail": ("same_count", ROWS_TWO, star(NULLS), "fail", False),
    "star-table-count": (
        "same_count",
        "SELECT * FROM genre",
        "SELECT * FROM genre",
        "pass",
        True,
    ),
    "norow-star": ("same_count", ONE + NO_ROW, star("SELECT 1 AS a" + NO_ROW), "empty", False),
}
# on DuckDB a column stands for several in other ways than with a star
READS_DUCKDB = {
    "null-in-json": (
        "same_count",
        ONE,
        "SELECT s.j -> 'a' AS v, NULL AS k FROM (SELECT CAST('{\"a\": null}' AS JSON) AS j) AS s",
        "empty",
        False,
    ),
    "null-json-qstar": (
        "same_count",
        ONE,
        star("SELECT CAST('null' AS JSON) AS j"),
        "empty",
        False,
    ),
    "null-union": (
        "same_count",
        ONE,
        "SELECT UNION_VALUE(k := CAST(NULL AS INTEGER)) AS a, NULL AS b",
        "empty",
        False,
    ),
    "null-union-union": (
        "same_count",
        ONE,
        "SELECT UNION_VALUE(a := UNION_VALUE(b := CAST(NULL AS INTEGER))) AS x",
        "empty",
        False,
    ),
    "val-union-list": ("same_count", ONE, "SELECT [UNION_VALUE(k := 1)] AS a", "pass", True),
    "val-union-text": ("same_count", ONE, "SELECT UNION_VALUE(k := 'NULL') AS a", "pass", True),
    "val-union-json": (
        "same_count",
        ONE,
        "SELECT UNION_VALUE(j := CAST('null' AS JSON)) AS a",
        "pass",
        True,
    ),
    "val-union": ("same_count", ONE, star("SELECT UNION_VALUE(k := 0) AS a"), "pass", True),
    "text-null": ("same_count", ONE, star("SELECT 'null' AS j"), "pass", True),
    "count-columns": (
        "same_count",
        ONE,
        "SELECT COUNT(COLUMNS(*)) FROM (SELECT 1 AS a, 2 AS b) AS s",
        "pass",
        True,
    ),
    "columns-count": (
        "same_count",
        ONE,
        f"SELECT COLUMNS(*), COUNT(*) AS n FROM ({TWO}) AS s GROUP BY ALL",
        "pass",
        True,
    ),
    "nested-null": ("same_count", ONE, "SELECT [NULL] AS a, {'x': NULL} AS b", "pass", True),
    "null-columns": ("same_count", ONE, f"SELECT COLUMNS(*) FROM ({NULLS}) AS s", "empty", False),
    "val-columns": (
        "same_count",
        ONE,
        "SELECT COLUMNS(*) FROM (SELECT NULL AS a, 1 AS b) AS s",
        "pass",
        True,
    ),
}
# an EXCEPT of PostgreSQL cannot compare these types, and a local run reads them
READS_POSTGRES = {
    "json": ("same_count", ONE, "SELECT CAST('{}' AS JSON) AS v", "pass", True),
    "null-json": ("same_count", ONE, "SELECT CAST('null' AS JSON) AS v", "empty", False),
    "null-jsonb": ("same_count", ONE, "SELECT CAST('null' AS JSONB) AS v", "empty", False),
    "null-jsonb-values": ("same_count", ONE, "VALUES (CAST('null' AS JSONB))", "empty", False),
    "count-null-jsonb": (
        "same_count",
        ONE,
        "SELECT COUNT(*) AS n, CAST('null' AS JSONB) AS j FROM genre WHERE 1 = 0",
        "empty",
        False,
    ),
    "json-no-character": (
        "same_count",
        ONE,
        star("SELECT CAST('\"\\u0000\"' AS JSON) AS v"),
        "pass",
        True,
    ),
    "json-half-character": (
        "same_count",
        ONE,
        star("SELECT CAST('\"\\ud800\"' AS JSON) AS v"),
        "pass",
        True,
    ),
    "point": ("same_count", ONE, "SELECT CAST('(1,2)' AS POINT) AS v", "pass", True),
    "json-star": (
        "same_count",
        ONE,
        star("SELECT CAST('{}' AS JSON) AS v, CAST(NULL AS JSON) AS w"),
        "pass",
        True,
    ),
    "null-json-star": ("same_count", ONE, star("SELECT CAST(NULL AS JSON) AS v"), "empty", False),
}
READS_ON = {
    "sqlite": READS,
    "duckdb": READS | READS_DUCKDB,
    "postgres": READS | READS_POSTGRES,
}


def _model(tmp_path: Path, names: list[str]) -> Path:
    root = Path(shutil.copytree(EXAMPLE, tmp_path / "chinook"))
    shutil.rmtree(root / CORPUS)
    (root / CORPUS).mkdir()
    for name in names:
        mode, sql, reference, *_ = ON["duckdb"][name]
        item = {"id": name, "request": {"sql": sql}, "reference": reference, "mode": mode}
        text = json.dumps(item | {"finding": "F-0001"})
        (root / CORPUS / f"{name}.yaml").write_text(text, encoding="utf-8")
    (root / "consumers" / "filter-sql" / "compile.py").write_text(CONSUMER, encoding="utf-8")
    return root


def _engine(tmp_path: Path, dialect: str) -> str:
    if dialect == "sqlite":
        return f"sqlite:///{tmp_path / 'x.db'}"
    if dialect == "duckdb":
        pytest.importorskip("duckdb")
        return f"duckdb:///{tmp_path / 'x.duckdb'}"
    dsn = os.environ.get("FACT_PG_DSN")
    if dsn is None:
        pytest.skip("needs FACT_PG_DSN")
    return dsn


@contextmanager
def _genre(root: Path, url: str) -> Iterator[None]:
    """A table of two rows for the entity ``genre``, in a schema of its own on PostgreSQL."""
    from sqlalchemy import create_engine, text

    schema = f"read_{uuid.uuid4().hex[:8]}" if url.startswith("postgres") else ""
    name = f"{schema}.genre" if schema else "genre"
    path = root / "physical" / "entities" / "genre.yaml"
    model = path.read_text(encoding="utf-8")
    old = next(x for x in model.splitlines() if x.startswith("physical_name:"))
    path.write_text(model.replace(old, f"physical_name: {name}"), encoding="utf-8")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            if schema:
                conn.execute(text(f"CREATE SCHEMA {schema}"))
            conn.execute(text(f"CREATE TABLE {name} (genre_id INTEGER, name VARCHAR(20))"))
            conn.execute(text(f"INSERT INTO {name} VALUES (1, 'Rock'), (2, NULL)"))
        engine.dispose()  # DuckDB lets one process write a file
        yield
    finally:
        if schema:
            with engine.begin() as conn:
                conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


def _source(root: Path, dialect: str) -> None:
    text = (root / "sources" / "chinook-sqlite.yaml").read_text(encoding="utf-8")
    text = text.replace("id: chinook-sqlite", "id: engine").replace("engine: sqlite", "engine: X")
    text = text.replace("engine: X", f"engine: {dialect}")
    text = text.replace("FACT_DSN_CHINOOK_SQLITE", "FACT_DSN_ENGINE")
    (root / "sources" / "engine.yaml").write_text(text, encoding="utf-8")


def _run(root: Path, *more: str) -> tuple[dict[str, Any], dict[str, str]]:
    """The last run, and the detail of each item in the report."""
    (root / harness.LAST_RUN).unlink()  # a run that stops leaves nothing to read
    args = ["equivalence", "run", "--root", str(root), "--layer", LAYER, "--source", "engine"]
    done = runner.invoke(app, [*args, "--date", DAY, *more])
    assert done.exception is None or isinstance(done.exception, SystemExit), repr(done.exception)
    last = json.loads((root / harness.LAST_RUN).read_text(encoding="utf-8"))["layers"][LAYER]
    report = (root / "generated" / f"equivalence-{LAYER}.md").read_text(encoding="utf-8")
    cells = [line.split(" | ") for line in report.splitlines() if line.startswith("| ")]
    details = {c[0].removeprefix("| "): c[3] for c in cells if len(c) > 3}
    return last, details


def _script(root: Path, dialect: str) -> str:
    args = ["equivalence", "script", "--root", str(root), "--layer", LAYER, "--dialect", dialect]
    done = runner.invoke(app, args)
    assert done.exit_code == 0, done.output
    return (root / done.output.strip()).read_text(encoding="utf-8")


def _output(root: Path, dialect: str, url: str) -> Path:
    """The output of the script, run on the engine at ``url``."""
    shell, script = root.parent / "shell.py", root.parent / "eq.sh"
    shell.write_text(SHELL, encoding="utf-8")
    script.write_text(_script(root, dialect), encoding="utf-8")
    # the address may hold a password, and a path a quote: the command names neither
    env = {**os.environ, "RUN_SQL": '"$SCRIPT_PYTHON" -W ignore "$SCRIPT_SHELL"'}
    env |= {"SCRIPT_PYTHON": sys.executable, "SCRIPT_SHELL": str(shell), "SCRIPT_URL": url}
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=True
    )
    results = root.parent / "results.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    return results


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_the_script_gives_the_outcomes_of_a_local_run(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = ON[dialect]
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, list(items))
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    assert {k: v["outcome"] for k, v in local["items"].items()} == {
        name: item[3] for name, item in items.items()
    }
    owner, details = _run(root, "--results", str(_output(root, dialect, url)))
    assert {k: v["outcome"] for k, v in owner["items"].items()} == {
        name: "error" if item[4] else item[3] for name, item in items.items()
    }
    for name, item in items.items():
        if item[4]:
            assert details[name] == harness.NOT_COMPARED.format(item[4])
        assert owner["items"][name]["reference_read"] is (item[3] != "empty"), name


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_the_verdict_is_the_same_on_both_paths(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two right items of three do not prove the layer; a pass of the third would."""
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, ["ms-reorder", "ms-null-reorder", "ms-rows"])
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    owner, _ = _run(root, "--results", str(_output(root, dialect, url)))
    assert (local["proven"], local["share"]) == (False, 0.666667)
    keys = ("items", "counts", "share", "proven")
    assert {k: owner[k] for k in keys} == {k: local[k] for k in keys}


def _by_hand(root: Path, name: str, measurement: dict[str, Any]) -> tuple[str, str]:
    """The outcome and the detail of an item from a results file written by hand."""
    stamp = next(x for x in _script(root, "sqlite").splitlines() if '{"fingerprint"' in x)
    lines = [
        stamp[stamp.index("{") : stamp.rindex("}") + 1],
        json.dumps({"reference": name, "measurement": {"reference_values": 2}}),
        json.dumps({"item": name, "measurement": measurement}),
    ]
    results = root.parent / "by-hand.jsonl"
    results.write_text("\n".join(lines) + "\n", encoding="utf-8")
    last, details = _run(root, "--results", str(results))
    return last["items"][name]["outcome"], details[name]


OLD = {"consumer_rows": 3, "reference_rows": 3, "only_consumer": 0, "only_reference": 0}


NULL_LIST = "(SELECT [CAST(NULL AS INTEGER)] AS xs) AS s"


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("expect", [None, "empty"])
@pytest.mark.parametrize(
    ("sql", "reference", "value"),
    [
        (ONE, f"SELECT UNNEST(s.xs) AS x FROM {NULL_LIST}", False),
        (rows("1", "2"), "SELECT NULL AS a UNION ALL BY NAME SELECT NULL AS a", False),
        (rows("1", "2"), "SELECT NULL AS a UNION ALL BY NAME SELECT NULL AS b", False),
        (rows("1", "2"), "SELECT NULL AS a UNION ALL BY NAME SELECT 0 AS b", True),
        (ONE, "SELECT UNNEST(STRUCT_PACK(a := NULL, b := NULL))", False),
        (ONE, "SELECT UNNEST(STRUCT_PACK(a := NULL, b := 0))", True),
        (ONE, "SELECT UNNEST([0]) AS x", True),
    ],
)
def test_a_reference_of_null_alone_read_no_row_on_duckdb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sql: str,
    reference: str,
    value: bool,
    expect: str | None,
) -> None:
    """The width of the reference is no reason to take NULL for a value (D-043)."""
    url = _engine(tmp_path, "duckdb")
    root = _model(tmp_path, [])
    item = {"id": "nulls", "request": {"sql": sql}, "reference": reference, "mode": "same_count"}
    item |= {"finding": "F-0001"} | ({"expect": expect} if expect else {})
    (root / CORPUS / "nulls.yaml").write_text(json.dumps(item), encoding="utf-8")
    _source(root, "duckdb")
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    owner, _ = _run(root, "--results", str(_output(root, "duckdb", url)))
    assert owner["items"] == local["items"]
    found = local["items"]["nulls"]
    outcome = ("error" if value else "pass") if expect else ("pass" if value else "empty")
    assert (found["outcome"], found["reference_read"]) == (outcome, value)


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize(
    ("dialect", "outcome"), [("sqlite", "error"), ("duckdb", "pass"), ("postgres", "pass")]
)
def test_a_query_in_parentheses_runs_where_it_runs_alone(
    tmp_path: Path, dialect: str, outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, [])
    _write_reads(root, {k: (*v, "", True) for k, v in PARENTHESES.items()}, marked=False)
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    owner, _ = _run(root, "--results", str(_output(root, dialect, url)))
    for last in (local, owner):
        assert {v["outcome"] for v in last["items"].values()} == {outcome}


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_a_text_inside_a_value_is_not_compared_by_its_collation(dialect: str) -> None:
    """Two lists that a collation takes as equal and that hold other texts are not called the
    same: each row with a list is counted as one the script cannot tell."""
    from sqlalchemy import create_engine, text

    if dialect == "postgres":
        url = os.environ.get("FACT_PG_DSN") or pytest.skip("needs FACT_PG_DSN")
        setup = [
            "CREATE SCHEMA script_nested",
            "SET LOCAL search_path = script_nested, public",
            "CREATE COLLATION nocase "
            "(provider = icu, locale = 'und-u-ks-level2', deterministic = false)",
            "CREATE TABLE t (n INTEGER, b TEXT COLLATE nocase)",
        ]
        forms = ["ARRAY[t.b]", "ROW(t.b, 1)"]
    else:
        pytest.importorskip("duckdb")
        url = "duckdb:///:memory:"
        setup = ["CREATE TABLE t (n INTEGER, b VARCHAR COLLATE NOCASE)"]
        forms = ["[t.b]", "STRUCT_PACK(q := t.b)"]
    engine = create_engine(url)
    with engine.connect() as conn:  # nothing is committed
        for statement in [*setup, "INSERT INTO t VALUES (1, 'a'), (1, 'A'), (2, 'a'), (2, 'a')"]:
            conn.execute(text(statement))
        for form in forms:
            left, right = (
                sqlglot.parse_one(f"SELECT {form} AS x FROM t WHERE t.n = {n}", dialect=dialect)
                for n in (1, 2)
            )
            for other in (right, left):
                query = compare.count_query(left, other, "same_rows", dialect)
                found = conn.exec_driver_sql(compare.render(query, dialect)).one()
                assert found.untold_rows == 4, form
    engine.dispose()


UUID = "'00000000-0000-0000-0000-000000000001'"
UNION = "UNION(k INTEGER, s VARCHAR)"
# of a type the engine and a local run may compare in two ways: two values, the outcome of a local
# run, and that of the script
OTHER_TYPES: dict[str, dict[str, tuple[str, str, str, str]]] = {
    "sqlite": {
        "blob": ("CAST('a' AS BLOB)", "CAST('a' AS BLOB)", "pass", "error"),
        "blob-and-text": ("CAST('a' AS BLOB)", "'a'", "fail", "error"),
        "blob-as-python": ("CAST('a' AS BLOB)", "'b''a'''", "pass", "error"),
        "number-and-text": ("65", "'A'", "fail", "fail"),
        "text-as-bytes": ("'A'", "'41'", "fail", "fail"),
    },
    "duckdb": {
        "list-same": ("['a', 'b']", "['a', 'b']", "pass", "error"),
        "list-other": ("[1, 2]", "[1, 3]", "fail", "error"),
        "list-interval": ("[INTERVAL '1 day']", "[INTERVAL '24 hours']", "pass", "error"),
        "struct-same": ("{'a': 'x', 'i': 1}", "{'a': 'x', 'i': 1}", "pass", "error"),
        "list-zero": ("[CAST('-0' AS DOUBLE)]", "[CAST(0 AS DOUBLE)]", "fail", "error"),
        "json": ("CAST('1.0' AS JSON)", "CAST('1.00' AS JSON)", "pass", "error"),
        "json-rest": ("1 AS n, CAST('1' AS JSON)", "2 AS n, CAST('1' AS JSON)", "fail", "error"),
        "list-of-text": ("['1']", "[1]", "fail", "error"),
        "list-of-boolean": ("['true']", "[true]", "fail", "error"),
        "list-of-list": ("['[a]']", "[['a']]", "fail", "error"),
        "list-of-double": ("[1]", "[CAST(1 AS DOUBLE)]", "fail", "error"),
        "list-null": ("1 AS n, CAST(NULL AS INTEGER[])", "1 AS n, NULL", "pass", "pass"),
        "struct-of-text": ("STRUCT_PACK(v := '1')", "STRUCT_PACK(v := 1)", "fail", "error"),
        "json-and-text": ("CAST('1' AS JSON)", "'1'", "fail", "error"),
        "plain-types": (
            "CAST(1 AS BIGINT) AS n, [1]",
            "CAST(1 AS DOUBLE) AS n, [1]",
            "pass",
            "error",
        ),
        "union-same": (f"CAST(1 AS {UNION})", f"CAST(1 AS {UNION})", "pass", "error"),
        "union-member": (f"CAST(1 AS {UNION})", f"CAST('1' AS {UNION})", "fail", "error"),
        "union-list": (f"[CAST(1 AS {UNION})]", f"[CAST('1' AS {UNION})]", "fail", "error"),
        "union-null": (f"CAST('NULL' AS {UNION})", f"CAST(NULL AS {UNION})", "fail", "error"),
        "union-in-key": (
            f"MAP([ROW(CAST(1 AS {UNION}))], [1])",
            f"MAP([ROW(CAST('1' AS {UNION}))], [1])",
            "fail",
            "error",
        ),
        "variant": ("CAST(1 AS VARIANT)", "CAST('1' AS VARIANT)", "fail", "error"),
        "variant-date": (
            "CAST(DATE '2024-01-01' AS VARIANT)",
            "CAST('2024-01-01' AS VARIANT)",
            "pass",
            "error",
        ),
        "enum-other": (
            "CAST('a' AS ENUM('a', 'b'))",
            "CAST('b' AS ENUM('a', 'b'))",
            "fail",
            "fail",
        ),
        "enum-list": (
            "CAST(['a'] AS ENUM('a', 'b')[])",
            "CAST(['b'] AS ENUM('a', 'b')[])",
            "fail",
            "error",
        ),
        "blob": ("CAST('a' AS BLOB)", "CAST('a' AS BLOB)", "pass", "error"),
        "blob-and-text": ("CAST('a' AS BLOB)", "'a'", "fail", "error"),
        "uuid": (f"CAST({UUID} AS UUID)", f"CAST({UUID} AS UUID)", "pass", "error"),
        "uuid-and-number": (f"CAST({UUID} AS UUID)", "CAST(1 AS UHUGEINT)", "fail", "error"),
        "uuid-null": ("CAST(NULL AS UUID)", "CAST(NULL AS UUID)", "empty", "empty"),
        "list-of-null": ("[NULL]", "[NULL]", "pass", "error"),
        "seconds": (
            "CAST('2024-01-01' AS TIMESTAMP_S)",
            "CAST('2024-01-01' AS TIMESTAMP)",
            "pass",
            "pass",
        ),
        "decimal": ("CAST(1.5 AS DECIMAL(9, 2))", "CAST(1.5 AS DECIMAL(9, 1))", "pass", "pass"),
    },
    "postgres": {
        "bytea": ("CAST('a' AS BYTEA)", "CAST('a' AS BYTEA)", "pass", "error"),
        "uuid": (f"CAST({UUID} AS UUID)", f"CAST({UUID} AS UUID)", "pass", "error"),
        "row-of-null": ("ROW(NULL, 1)", "ROW(NULL, 1)", "pass", "error"),
        "list-same": ("ARRAY['a', 'b']", "ARRAY['a', 'b']", "pass", "error"),
        "list-other": ("ARRAY[1, 2]", "ARRAY[1, 3]", "fail", "error"),
        "list-interval": ("ARRAY[INTERVAL '1 day']", "ARRAY[INTERVAL '24 hours']", "pass", "error"),
        "list-from": ("CAST('[0:1]={1,2}' AS INT[])", "ARRAY[1, 2]", "pass", "error"),
        "list-of-varchar": (
            "ARRAY[CAST('a' AS VARCHAR)]",
            "ARRAY[CAST('a' AS TEXT)]",
            "pass",
            "error",
        ),
        "row-same": ("ROW('a', 1)", "ROW('a', 1)", "pass", "error"),
        "interval-same": ("INTERVAL '1 day'", "INTERVAL '1 day'", "pass", "error"),
        "interval-year": ("INTERVAL '1 year'", "INTERVAL '360 days'", "fail", "error"),
        "jsonb": ("CAST('[1.0]' AS JSONB)", "CAST('[1]' AS JSONB)", "fail", "error"),
        "json-same": ("CAST('{}' AS JSON)", "CAST('{}' AS JSON)", "pass", "error"),
        "xid-same": ("CAST('1' AS XID)", "CAST('1' AS XID)", "pass", "error"),
        "number-and-list": ("1.50 AS n, ARRAY[1]", "1.5 AS n, ARRAY[1]", "pass", "error"),
        "plain-types": (
            "CAST(1 AS BIGINT) AS n, ARRAY[1]",
            "CAST(1 AS NUMERIC) AS n, ARRAY[1]",
            "pass",
            "error",
        ),
        "number-other": ("1.50 AS n, ARRAY[1]", "2.5 AS n, ARRAY[1]", "fail", "error"),
        "text-and-quote": ("'a\"b,c' AS n, NULL", "'a\"b,c' AS n, NULL", "pass", "pass"),
    },
}
# of a type the script compares: the same value is a pass and another one a fail
PLAIN = {
    "boolean": ("CAST(TRUE AS BOOLEAN)", "CAST(FALSE AS BOOLEAN)"),
    "smallint": ("CAST(1 AS SMALLINT)", "CAST(2 AS SMALLINT)"),
    "integer": ("CAST(1 AS INTEGER)", "CAST(2 AS INTEGER)"),
    "bigint": ("CAST(9007199254740993 AS BIGINT)", "CAST(9007199254740992 AS BIGINT)"),
    "decimal": ("CAST(1.5 AS DECIMAL(9, 2))", "CAST(1.6 AS DECIMAL(9, 2))"),
    "real": ("CAST(1.5 AS REAL)", "CAST(2.5 AS REAL)"),
    "double": ("CAST(1.5 AS DOUBLE PRECISION)", "CAST(2.5 AS DOUBLE PRECISION)"),
    "text": ("CAST('a' AS TEXT)", "CAST('b' AS TEXT)"),
    "varchar": ("CAST('a' AS VARCHAR(9))", "CAST('b' AS VARCHAR(9))"),
    "char": ("CAST('a' AS CHAR(3))", "CAST('b' AS CHAR(3))"),
    "date": ("CAST('2024-01-01' AS DATE)", "CAST('2024-01-02' AS DATE)"),
    "time": ("CAST('10:00:00' AS TIME)", "CAST('10:00:01' AS TIME)"),
    "timestamp": (
        "CAST('2024-01-01 10:00:00' AS TIMESTAMP)",
        "CAST('2024-01-01 10:00:01' AS TIMESTAMP)",
    ),
    "timestamptz": (
        "CAST('2024-01-01 10:00:00+00' AS TIMESTAMPTZ)",
        "CAST('2024-01-01 10:00:01+00' AS TIMESTAMPTZ)",
    ),
}
for _items in (OTHER_TYPES["duckdb"], OTHER_TYPES["postgres"]):
    for _name, (_one, _two) in PLAIN.items():
        _items[f"same-{_name}"] = (_one, _one, "pass", "pass")
        _items[f"not-{_name}"] = (_one, _two, "fail", "fail")


@pytest.mark.parametrize("path", ["{0}, public", "public"])
def test_a_row_type_with_the_name_of_a_text_is_not_told(path: str) -> None:
    """The two numbers 1.0 and 1.00 are one for the engine and two texts for a local run."""
    from sqlalchemy import create_engine

    url = os.environ.get("FACT_PG_DSN") or pytest.skip("needs FACT_PG_DSN")
    engine = create_engine(url)
    with engine.connect() as conn:  # nothing is committed
        conn.exec_driver_sql("CREATE SCHEMA script_types")
        conn.exec_driver_sql("SET LOCAL search_path = " + path.format("script_types"))
        for name in ("citext", "text", "name"):
            held = f'script_types."{name}"'
            conn.exec_driver_sql(f"CREATE TYPE {held} AS (n NUMERIC)")
            conn.exec_driver_sql(f'CREATE TABLE script_types."t_{name}" (k INTEGER, a {held})')
            table = f'script_types."t_{name}"'
            conn.exec_driver_sql(f"INSERT INTO {table} VALUES (1, ROW(1.0)), (2, ROW(1.00))")
            one, two = (
                sqlglot.parse_one(f"SELECT a AS x FROM {table} WHERE k = {k}", dialect="postgres")
                for k in (1, 2)
            )
            query = compare.count_query(one, two, "same_rows", "postgres")
            found = conn.exec_driver_sql(compare.render(query, "postgres")).one()
            assert found.untold_rows == 2, name
    engine.dispose()


def test_an_enum_a_name_and_an_oid_are_told_on_postgres() -> None:
    from sqlalchemy import create_engine

    url = os.environ.get("FACT_PG_DSN") or pytest.skip("needs FACT_PG_DSN")
    engine = create_engine(url)
    with engine.connect() as conn:  # nothing is committed
        conn.exec_driver_sql("CREATE TYPE pg_temp.script_mood AS ENUM ('1', '2')")
        for name in ("pg_temp.script_mood", "NAME", "OID"):
            one, two = (
                sqlglot.parse_one(f"SELECT CAST('{k}' AS {name}) AS x", dialect="postgres")
                for k in (1, 2)
            )
            for other, unmatched in ((one, 0), (two, 1)):
                query = compare.count_query(one, other, "same_rows", "postgres")
                found = conn.exec_driver_sql(compare.render(query, "postgres")).one()
                assert tuple(found) == (1, 1, unmatched, unmatched, 0), name
    engine.dispose()


# a column of a type the script does not compare that is all NULL, beside one with a value: the
# engine makes the two one type. DuckDB reads the text 'a' as no JSON, UUID or list
REFUSED = ("json-text", "uuid", "list")
NULL_BESIDE = {
    "duckdb": {
        "json-number": ("CAST(NULL AS JSON)", "1"),
        "json-text": ("CAST(NULL AS JSON)", "'a'"),
        "json-date": ("CAST(NULL AS JSON)", "CAST('2024-01-01' AS DATE)"),
        "json-path": ("CAST('{\"a\": 1}' AS JSON) -> 'b'", "1"),
        "nanoseconds": (
            "CAST(NULL AS TIMESTAMP_NS)",
            "CAST('2024-01-01 10:00:00' AS TIMESTAMP)",
        ),
        "uuid": ("CAST(NULL AS UUID)", "'a'"),
        "list": ("CAST(NULL AS INTEGER[])", "'a'"),
        "blob": ("CAST(NULL AS BLOB)", "'a'"),
    },
    "postgres": {
        "timetz": ("CAST(NULL AS TIMETZ)", "CAST('10:00' AS TIME)"),
        "regclass": ("CAST(NULL AS REGCLASS)", "1"),
    },
}


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_null_of_another_type_is_no_value_of_the_other_side(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, [])
    reads: dict[str, tuple[str, str, str, str, bool]] = {}
    for name, (null, value) in NULL_BESIDE[dialect].items():
        one, two = f"SELECT 1 AS k, {null} AS x", f"SELECT 1 AS k, {value} AS x"
        reads[name] = ("same_rows", one, two, "fail", True)
        reads[f"{name}-reference"] = ("same_rows", two, one, "fail", True)
        reads[f"{name}-both"] = (
            "same_rows",
            one,
            f"{two} WHERE 1 = 0 UNION ALL {one}",
            "pass",
            True,
        )
    _write_reads(root, reads, marked=False)
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    expected = {name: read[3] for name, read in reads.items()}
    local, _ = _run(root)
    assert {k: v["outcome"] for k, v in local["items"].items()} == expected
    owner, _ = _run(root, "--results", str(_output(root, dialect, url)))
    refused = {name for name in expected if name.removesuffix("-reference") in REFUSED}
    assert {k: v["outcome"] for k, v in owner["items"].items()} == {
        name: "error" if name in refused else outcome for name, outcome in expected.items()
    }


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_a_value_of_another_type_is_not_told(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two such values are never a pass or a fail from the script, also when they are the same: a
    local run decides. A NULL of such a type is no value. A plain value is still decided."""
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, [])
    items = OTHER_TYPES[dialect]
    reads = {
        k: ("same_rows", f"SELECT {v[0]} AS x", f"SELECT {v[1]} AS x", "", True)
        for k, v in items.items()
    }
    _write_reads(root, reads, marked=False)
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    assert {k: v["outcome"] for k, v in local["items"].items()} == {
        k: v[2] for k, v in items.items()
    }
    owner, details = _run(root, "--results", str(_output(root, dialect, url)))
    assert {k: v["outcome"] for k, v in owner["items"].items()} == {
        k: v[3] for k, v in items.items()
    }
    for name, (*_, outcome) in items.items():
        assert (details[name] == harness.OTHER_TYPE) is (outcome == "error")


BAD_JOIN = "json_extract(b.txt, '$.x') > 0"
JSONS = "(SELECT '1' AS txt UNION ALL SELECT 'bad' AS txt) AS s"
WORDS = "(SELECT '1' AS txt UNION ALL SELECT 'n/a' AS txt) AS s"
WORD = "(SELECT 'n/a' AS txt) AS s"
NUMBER = "CAST(txt AS INTEGER)"
# a side the engine rejects when it is run alone: in its only row, in a later one, in the second
# column, in the order, behind a star
REJECTED = {
    "sqlite": {
        "json": "SELECT json_extract('bad', '$.x') AS x",
        "abs": "SELECT abs(-9223372036854775808) AS x",
        "later": f"SELECT json_extract(txt, '$') AS x FROM {JSONS}",
        "second": f"SELECT 1 AS x, json_extract(txt, '$') AS y FROM {JSONS}",
        "order": f"SELECT 1 AS x FROM {JSONS} ORDER BY json_extract(txt, '$')",
        "star": f"SELECT * FROM (SELECT json_extract(txt, '$') AS x FROM {JSONS}) AS q",
        # an order of one row, which an engine can leave out of a query around it
        "order-one": f"SELECT 1 AS x FROM (SELECT txt FROM {JSONS} ORDER BY txt DESC LIMIT 1) AS q "
        "ORDER BY json_extract(txt, '$')",
        "table": "SELECT x FROM no_such_table",
    },
    "duckdb": {"list": f"SELECT [{NUMBER}] AS x FROM {WORDS}"},
    "postgres": {"list": f"SELECT ARRAY[{NUMBER}] AS x FROM {WORDS}"},
}
for _dialect in ("duckdb", "postgres"):
    REJECTED[_dialect] |= {
        "cast": "SELECT CAST('n/a' AS INTEGER) AS x",
        "cast-sub": f"SELECT {NUMBER} AS x FROM {WORD}",
        "later": f"SELECT {NUMBER} AS x FROM {WORDS}",
        "second": f"SELECT 1 AS x, {NUMBER} AS y FROM {WORDS}",
        "order": f"SELECT 1 AS x FROM {WORDS} ORDER BY {NUMBER}",
        "star": f"SELECT * FROM (SELECT {NUMBER} AS x FROM {WORDS}) AS q",
        "table": "SELECT x FROM no_such_table",
    }


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_a_side_the_engine_rejects_is_an_error(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A count of rows alone lets the engine leave the values out, and a side that cannot be run
    would pass. A value that no column returns is no part of the side."""
    reads: dict[str, tuple[str, str, str, str, bool]] = {}
    for name, bad in REJECTED[dialect].items():
        reads[f"{name}-count"] = ("same_count", bad, ONE, "error", True)
        reads[f"{name}-reference"] = ("same_count", ROWS_TWO, bad, "error", True)
        reads[f"{name}-rows"] = ("same_rows", bad, ONE, "error", True)
        reads[f"{name}-rows-reference"] = ("same_rows", ONE, bad, "error", True)
    bad = REJECTED[dialect]["later"]
    for mode in ("same_count", "same_rows"):
        reads |= {
            f"{mode[5:]}-both": (mode, bad, bad, "error", True),
            f"{mode[5:]}-both-two": (mode, bad, ROWS_TWO, "error", True),
            f"{mode[5:]}-no-row": (mode, bad, f"{ONE} WHERE 1 = 0", "error", True),
        }
    rejected = set(reads)
    # SQLite reads the row that a LIMIT inside the side leaves out: never a guess, an error
    not_told = {"row-left-out-star-unsorted", "row-left-out-reference-unsorted"}
    if dialect != "sqlite":
        hidden = f"SELECT x FROM (SELECT 1 AS x, {NUMBER} AS y FROM {WORD}) AS q"
        reads["not-returned"] = ("same_count", hidden, ONE, "pass", True)
        reads["number-and-text"] = ("same_count", ONE, "SELECT 'a' AS x", "pass", True)
    else:
        # the join is left out when the side is run alone, and its condition with it
        joined = f"SELECT a.i AS x FROM {{0}} AS a LEFT JOIN {{0}} AS b ON b.i = a.i AND {BAD_JOIN}"
        reads["join-left-out"] = ("same_count", joined.format("words"), ROWS_TWO, "pass", True)
        reads["join-left-out-rows"] = ("same_rows", joined.format("words"), ROWS_TWO, "pass", True)
        # a value of a row that the LIMIT leaves out is not read, whether an index gives the order
        # or the engine sorts the rows
        for table in ("words", "unsorted"):
            top = f"SELECT LENGTH(json_extract(txt, '$')) AS x FROM {table} ORDER BY i LIMIT 1"
            reads[f"row-left-out-{table}"] = ("same_count", top, ONE, "pass", True)
            reads[f"row-left-out-rows-{table}"] = ("same_rows", top, ONE, "pass", True)
            reads[f"row-left-out-star-{table}"] = ("same_count", star(top), ONE, "pass", True)
            reads[f"row-left-out-reference-{table}"] = ("same_count", ONE, star(top), "pass", True)
    reads["two-names"] = ("same_count", "SELECT 1 AS a, 2 AS a", ONE, "pass", True)
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, [])
    _write_reads(root, reads, marked=False)
    for name in rejected:
        if name.endswith("-no-row"):
            path = root / CORPUS / f"{name}.yaml"
            item = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps(item | {"expect": "empty"}), encoding="utf-8")
    if dialect == "sqlite":
        with closing(sqlite3.connect(tmp_path / "x.db")) as db:
            db.execute("CREATE TABLE words (i INTEGER PRIMARY KEY, txt TEXT)")
            db.execute("CREATE TABLE unsorted (i INTEGER, txt TEXT)")
            for table in ("words", "unsorted"):
                db.execute(f"INSERT INTO {table} VALUES (1, '1'), (2, 'bad')")
            db.commit()
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    expected = {name: read[3] for name, read in reads.items()}
    local, _ = _run(root)
    assert {k: v["outcome"] for k, v in local["items"].items()} == expected
    results = _output(root, dialect, url)
    owner, details = _run(root, "--results", str(results))
    not_told &= set(reads)
    told = expected | dict.fromkeys(not_told, "error")
    assert {k: v["outcome"] for k, v in owner["items"].items()} == told
    lines = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines()]
    assert {
        x["item"] for x in lines if "item" in x and x.get("error") == "QUERY FAILED"
    } == rejected | not_told
    assert {details[name] for name in rejected | not_told} == {"no result"}


# tables of the three engines: each row of ``one`` meets two rows of ``many``; ``txt`` holds a text
# that no engine reads as a number (``READ``), in a row that a right query leaves out
TABLES = (
    "CREATE TABLE {s}one (i INTEGER, txt VARCHAR(9))",
    "CREATE TABLE {s}many (i INTEGER, txt VARCHAR(9))",
    "CREATE TABLE {s}kind (k INTEGER, is_number INTEGER)",
    "INSERT INTO {s}one VALUES (1, '1'), (2, 'bad'), (3, '3')",
    "INSERT INTO {s}many SELECT i, txt FROM {s}one",
    "INSERT INTO {s}many SELECT i, txt FROM {s}one",
    "INSERT INTO {s}kind VALUES (1, 1), (2, 0), (3, 1)",
    "CREATE VIEW {s}numbers AS SELECT i, {read} AS n FROM {s}one",
)
READ = {
    "sqlite": "ABS(JSON_EXTRACT(txt, '$'))",
    "duckdb": "CAST(txt AS INTEGER)",
    "postgres": "CAST(txt AS INTEGER)",
}


@contextmanager
def _tables(url: str, dialect: str) -> Iterator[str]:
    """``TABLES`` in the engine, and what stands before the name of each."""
    from sqlalchemy import create_engine

    name = "" if dialect == "sqlite" else f"sides_{uuid.uuid4().hex[:8]}"
    schema = f"{name}." if name else ""
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            if name:
                conn.exec_driver_sql(f"CREATE SCHEMA {name}")
            for statement in TABLES:
                conn.exec_driver_sql(statement.format(s=schema, read=READ[dialect]))
            if dialect == "postgres":
                conn.exec_driver_sql(
                    f"CREATE TABLE {name}.big AS SELECT i, MOD(i, 7) AS k, "
                    "CASE WHEN i = 2500 THEN 'bad' ELSE '1' END AS txt "
                    "FROM GENERATE_SERIES(0, 4999) AS s(i)"
                )
                conn.exec_driver_sql(f"CREATE INDEX ON {name}.big (i)")
                conn.exec_driver_sql(f"ANALYZE {name}.big")
        engine.dispose()  # DuckDB has one process at a time
        yield schema
    finally:
        if name:
            with engine.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA IF EXISTS {name} CASCADE")
        engine.dispose()


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_a_side_is_counted_as_it_runs_alone(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inside another query an engine can leave out a join whose columns nothing reads, with the
    rows it repeats and the condition that fails, or work out a value of a row that the side
    leaves out."""
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, [])
    read = READ[dialect]
    b_read = read.replace("txt", "b.txt")
    with _tables(url, dialect) as s:
        each = f"SELECT i AS x FROM {s}one"
        joined = f"SELECT a.i AS x FROM {s}one AS a {{0}} JOIN {s}many AS b ON b.i = a.i"
        repeated, inner = joined.format("LEFT"), joined.format("INNER")
        nulls = f"SELECT NULL AS x FROM {s}one AS a LEFT JOIN {s}many AS b ON b.i = a.i"
        failing = f"{repeated} AND {b_read} > 0"
        kinds = f"FROM {s}one AS b JOIN {s}kind AS q ON q.k = b.i WHERE q.is_number = 1"
        met = f"SELECT v.n AS x FROM {s}kind AS q LEFT JOIN {s}numbers AS v ON v.i = q.k"
        sides = {
            "repeated": (repeated, each, "fail"),
            "repeated-inner": (repeated, inner, "pass"),
            "repeated-star": (star(repeated), inner, "pass"),
            "repeated-with": (f"WITH w AS ({repeated}) SELECT x FROM w", each, "fail"),
            "failing": (failing, each, "error"),
            "failing-star": (star(failing), each, "error"),
            "failing-view": (met, each, "error"),
            "kinds": (f"SELECT {b_read} AS x {kinds}", f"{each} WHERE i <> 2", "pass"),
        }
        if dialect == "postgres":
            sides["exists"] = (
                f"SELECT EXISTS(SELECT 1 FROM {s}big AS z WHERE z.i = g.k "
                f"AND CAST(z.txt AS INTEGER) < 9) AS x FROM {s}big AS g",
                f"SELECT i AS x FROM {s}big",
                "error",
            )
        reads = {}
        for name, (one, two, outcome) in sides.items():
            for mode in ("same_count", "same_rows"):
                if "star" in name and mode == "same_rows" and outcome != "error":
                    continue  # the SQL does not say how many columns there are
                reads[f"{name}-{mode}"] = (mode, one, two, outcome, True)
            reads[f"{name}-reference"] = ("same_count", two, one, outcome, True)
        reads["repeated-nulls"] = ("same_count", each, nulls, "fail", False)
        # no result is compared, and a reference that cannot be run says nothing of its rows
        none = f"SELECT b.i AS x FROM {s}one AS a JOIN {s}one AS b ON b.i = {read} WHERE b.i > 9"
        none = none.replace("txt", "a.txt")
        reads["no-row"] = ("same_predicate", none, none, "pass", False)
        _write_reads(root, reads, marked=False)
        _source(root, dialect)
        monkeypatch.setenv("FACT_DSN_ENGINE", url)
        expected = {name: read[3] for name, read in reads.items()}
        local, _ = _run(root)
        assert {k: v["outcome"] for k, v in local["items"].items()} == expected
        results = _output(root, dialect, url)
        owner, details = _run(root, "--results", str(results))
    assert {k: v["outcome"] for k, v in owner["items"].items()} == expected
    assert owner["items"]["no-row"] == local["items"]["no-row"]
    assert {details[k] for k, outcome in expected.items() if outcome == "error"} == {"no result"}


TOP = "SELECT LENGTH(json_extract(txt, '$')) AS x FROM t1 ORDER BY i LIMIT 1"
WITHIN = f"SELECT x FROM ({TOP}) AS q"
LARGE = "SELECT {} UNION ALL SELECT i AS x FROM b WHERE id = {}"
TENS = "SELECT a AS x FROM r WHERE 0 UNION ALL SELECT 10 UNION ALL SELECT {} UNION ALL SELECT 20"
# the consumer, the reference, the outcome of a local run and that of the script in same_rows
LIMITS = {
    # SQLite works out the row that the LIMIT leaves out: never a pass or a fail by a guess
    "left": (WITHIN, ONE, "pass", "error"),
    "right": (ONE, WITHIN, "pass", "error"),
    "with": (f"WITH u AS ({TOP}) SELECT x FROM u", ONE, "pass", "error"),
    "other": (WITHIN, "SELECT 2 AS x", "fail", "error"),
    "index": (WITHIN.replace("t1", "ti"), ONE, "pass", "pass"),
    "outermost": (TOP, ONE, "pass", "pass"),
    "filter": (WITHIN.replace("ORDER", "WHERE json_valid(txt) ORDER"), ONE, "pass", "pass"),
    "read": (WITHIN.replace("LIMIT 1", "LIMIT 2"), ONE, "error", "error"),
    "outermost-read": (TOP.replace("LIMIT 1", "LIMIT 2"), ONE, "error", "error"),
    # SQLite reads the name of a view as its query in a subquery
    "view": ("SELECT x FROM top1", ONE, "pass", "error"),
    "view-right": (ONE, "SELECT x FROM top1", "pass", "error"),
    "view-other": ("SELECT x FROM top1", "SELECT 2 AS x", "fail", "error"),
    "view-of-view": ("SELECT x FROM vv", ONE, "pass", "error"),
    "view-filter": ("SELECT x FROM top1f", ONE, "pass", "pass"),
    "view-outermost": ("SELECT x FROM allx ORDER BY i LIMIT 1", ONE, "pass", "pass"),
    "view-read": ("SELECT x FROM top2", ONE, "error", "error"),
    # a column that starts as REAL makes each whole number one, and the rows repeat all the same
    "real": (TENS.format(20), TENS.format(10), "fail", "fail"),
    "large": (LARGE.format("0.5 AS x", 1), LARGE.format("0.5 AS x", 2), "fail", "fail"),
}


@pytest.mark.filterwarnings("ignore")
def test_a_limit_inside_a_side_is_never_a_guess_on_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _model(tmp_path, [])
    _write_reads(root, {k: ("same_rows", *v[:3], True) for k, v in LIMITS.items()}, marked=False)
    with closing(sqlite3.connect(tmp_path / "x.db")) as db:
        db.executescript(
            "CREATE TABLE t1 (i INTEGER, txt TEXT); INSERT INTO t1 VALUES (1, '1'), (2, 'bad');"
            "CREATE TABLE ti AS SELECT * FROM t1; CREATE INDEX sorted ON ti (i);"
            "CREATE TABLE r (a REAL); INSERT INTO r VALUES (0.5);"
            "CREATE TABLE b (id INTEGER, i INTEGER);"
            "INSERT INTO b VALUES (1, 9007199254740993), (2, 9007199254740992);"
            f"CREATE VIEW top1 AS {TOP}; CREATE VIEW vv AS SELECT x FROM top1;"
            f"CREATE VIEW top2 AS {TOP.replace('LIMIT 1', 'LIMIT 2')};"
            f"CREATE VIEW top1f AS {TOP.replace('ORDER', 'WHERE json_valid(txt) ORDER')};"
            "CREATE VIEW allx AS SELECT i, LENGTH(json_extract(txt, '$')) AS x FROM t1;"
        )
    _source(root, "sqlite")
    url = _engine(tmp_path, "sqlite")
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    assert {k: v["outcome"] for k, v in local["items"].items()} == {
        k: v[2] for k, v in LIMITS.items()
    }
    owner, _ = _run(root, "--results", str(_output(root, "sqlite", url)))
    assert {k: v["outcome"] for k, v in owner["items"].items()} == {
        k: v[3] for k, v in LIMITS.items()
    }


def test_a_result_of_many_columns_is_compared_on_sqlite() -> None:
    """SQLite has at most 2000 columns in a result and 1000 conditions in a chain."""
    query = "SELECT " + ", ".join(f"{i} AS c{i}" for i in range(1500))
    side = sqlglot.parse_one(query, dialect="sqlite")
    counts = compare.render(compare.count_query(side, side, "same_rows", "sqlite"), "sqlite")
    with closing(sqlite3.connect(":memory:")) as db:
        assert db.execute(counts).fetchall() == [(1, 1, 0, 0, 0)]


def _dates(*values: str) -> str:
    return " UNION ALL ".join(f"SELECT {value} AS x" for value in values)


LAST, FIRST = "CAST('9999-12-31' AS DATE)", "CAST('0001-01-01' AS DATE)"
END, NEG = "CAST('infinity' AS DATE)", "CAST('-infinity' AS DATE)"
DAY_ONE = "CAST('2024-01-01' AS DATE)"
T_LAST = "CAST('9999-12-31 23:59:59.999999' AS TIMESTAMP)"
T_FIRST = "CAST('0001-01-01 00:00:00' AS TIMESTAMP)"
T_END, T_NEG = "CAST('infinity' AS TIMESTAMP)", "CAST('-infinity' AS TIMESTAMP)"
# an infinite value on DuckDB: two sides, the outcome of a local run, and that of the script
INFINITE = {
    "date-rep": (_dates(END, END, LAST), _dates(END, LAST, LAST), "pass", "pass"),
    "date-same": (_dates(END, LAST), _dates(LAST, END), "pass", "pass"),
    "date-one": (_dates(END), _dates(LAST), "pass", "pass"),
    "date-all": (_dates(END, LAST), _dates(END, END), "pass", "pass"),
    "date-fail": (_dates(END, END), _dates(DAY_ONE, END), "fail", "fail"),
    "date-null": (_dates(END, END), _dates("NULL", END), "fail", "fail"),
    "date-other-end": (_dates(END), _dates(NEG), "fail", "fail"),
    "ts-rep": (_dates(T_END, T_END, T_LAST), _dates(T_END, T_LAST, T_LAST), "pass", "pass"),
    "ts-one": (_dates(T_END), _dates(T_LAST), "pass", "pass"),
    "neg-date-one": (_dates(NEG), _dates(FIRST), "pass", "pass"),
    "neg-ts-one": (_dates(T_NEG), _dates(T_FIRST), "pass", "pass"),
    "column": (f"SELECT x FROM ({_dates(END)}) AS d", _dates(LAST), "pass", "pass"),
    "max": (f"SELECT MAX(x) AS x FROM ({_dates(END, DAY_ONE)}) AS d", _dates(LAST), "pass", "pass"),
    "star": (f"SELECT * FROM ({_dates(END)}) AS d", _dates(LAST), "pass", "error"),
    # a local run takes a date and its text as one value
    "date-and-text": (_dates(LAST, END), _dates("'9999-12-31'", "'9999-12-31'"), "pass", "pass"),
    "ts-and-text": (_dates(T_NEG), _dates("'0001-01-01 00:00:00'"), "pass", "pass"),
    "date-and-word": (_dates(END), _dates("'infinity'"), "fail", "fail"),
    "date-and-ts": (_dates(END), _dates(T_END), "fail", "fail"),
    "date-and-midnight": (
        _dates(END),
        _dates("CAST('9999-12-31 00:00:00' AS TIMESTAMP)"),
        "fail",
        "fail",
    ),
    "date-and-last-ts": (_dates(END), _dates(T_LAST), "fail", "fail"),
    "first-and-neg-ts": (_dates(FIRST), _dates(T_NEG), "fail", "fail"),
    "seconds-and-ts": (
        _dates("CAST('0001-01-01 00:00:00' AS TIMESTAMP_S)"),
        _dates(T_FIRST),
        "pass",
        "pass",
    ),
    "milliseconds": (
        _dates("CAST('infinity' AS TIMESTAMP_MS)"),
        _dates("CAST('infinity' AS TIMESTAMP_MS)"),
        "pass",
        "error",
    ),
    "time-zone": (
        _dates("CAST('infinity' AS TIMESTAMPTZ)"),
        _dates("CAST('infinity' AS TIMESTAMPTZ)"),
        "pass",
        "error",
    ),
    "table": ("SELECT x FROM days", _dates(LAST), "pass", "pass"),
    "seconds": (
        _dates("CAST('infinity' AS TIMESTAMP_S)"),
        _dates("CAST('9999-12-31 23:59:59' AS TIMESTAMP_S)"),
        "fail",
        "error",
    ),
}


@pytest.mark.filterwarnings("ignore")
def test_an_infinite_date_is_the_value_a_local_run_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Python driver of DuckDB reads an infinite date as the last or the first date it has."""
    url = _engine(tmp_path, "duckdb")
    root = _model(tmp_path, [])
    import duckdb

    with closing(duckdb.connect(str(tmp_path / "x.duckdb"))) as db:
        db.execute("CREATE TABLE days (x DATE)")
        db.execute("INSERT INTO days VALUES ('infinity')")
    reads = {k: ("same_rows", v[0], v[1], "", True) for k, v in INFINITE.items()}
    _write_reads(root, reads, marked=False)
    _source(root, "duckdb")
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    assert {k: v["outcome"] for k, v in local["items"].items()} == {
        k: v[2] for k, v in INFINITE.items()
    }
    owner, details = _run(root, "--results", str(_output(root, "duckdb", url)))
    assert {k: v["outcome"] for k, v in owner["items"].items()} == {
        k: v[3] for k, v in INFINITE.items()
    }
    for name in ("seconds", "milliseconds", "time-zone"):
        assert details[name] == harness.OTHER_TYPE


@pytest.mark.filterwarnings("ignore")
def test_a_date_the_driver_cannot_read_is_told_by_its_repeats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Python driver of PostgreSQL has no infinite date and none before the year 1, so a local
    run is an error. The rows of the engine decide."""
    old, new = "CAST('0044-03-15 BC' AS DATE)", "CAST('0044-03-15' AS DATE)"
    reads = {
        "repeats": ("same_rows", _dates(END, END, LAST), _dates(END, LAST, LAST), "fail", True),
        "same": ("same_rows", _dates(END), _dates(END), "pass", True),
        "old-repeats": ("same_rows", _dates(old, old, new), _dates(old, new, new), "fail", True),
        "count": ("same_count", _dates(END), _dates(LAST), "pass", True),
    }
    url = _engine(tmp_path, "postgres")
    root = _model(tmp_path, [])
    _write_reads(root, reads, marked=False)
    _source(root, "postgres")
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    assert {v["outcome"] for v in local["items"].values()} == {"error"}
    owner, _ = _run(root, "--results", str(_output(root, "postgres", url)))
    assert {k: v["outcome"] for k, v in owner["items"].items()} == {
        k: v[3] for k, v in reads.items()
    }


@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_the_names_of_the_query_are_no_names_of_a_table(dialect: str) -> None:
    """A table with the name of a part of the query would be hidden by it, so each name is made
    from the SQL of the two sides."""
    sides = [sqlglot.parse_one(q) for q in ("SELECT COUNT(*) AS n FROM consumer", "VALUES (3)")]
    query = compare.count_query(sides[0], sides[1], "same_rows", dialect)
    names = {cte.alias for cte in query.find_all(sqlglot.exp.CTE)}
    assert len(names) == (3 if dialect == "duckdb" else 4)
    assert all(
        re.fullmatch("(held_consumer|held_reference|consumer|reference|side)_[0-9a-f]{16}", name)
        for name in names
    )


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_the_output_is_read_by_the_dialect_of_its_script(tmp_path: Path, dialect: str) -> None:
    """``run --results`` names no source: the source of the layer is SQLite."""
    names = ["ms-rows", "ms-reorder", "xw-cols-rows"]
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, names)
    # the SQL of this one says how many columns it returns on PostgreSQL alone
    if dialect == "postgres":
        listed = "SELECT UNNEST(q.a) AS x FROM (SELECT ARRAY[1, 2] AS a) AS q"
        _write_reads(root, {"unnest": ("same_rows", listed, listed, "", True)}, marked=False)
    results = _output(root, dialect, url)
    args = ["equivalence", "run", "--root", str(root), "--layer", LAYER, "--date", DAY]
    runner.invoke(app, [*args, "--results", str(results)])
    last = json.loads((root / harness.LAST_RUN).read_text(encoding="utf-8"))["layers"][LAYER]
    found = {k: v["outcome"] for k, v in last["items"].items()}
    expected = {name: ITEMS[name][3] for name in names}
    assert found == expected | ({"unnest": "pass"} if dialect == "postgres" else {})


def _write_reads(
    root: Path, reads: dict[str, tuple[str, str, str, str, bool]], marked: bool = True
) -> None:
    """Each item of ``reads``, and with ``marked`` beside it ``<name>-expected``, marked
    ``expect: empty``."""
    for name, (mode, sql, reference, *_) in reads.items():
        item = {"id": name, "request": {"sql": sql}, "reference": reference, "mode": mode}
        item |= {"finding": "F-0001"}
        expected = item | {"id": f"{name}-expected", "expect": "empty"}
        for each in (item, expected) if marked else (item,):
            path = root / CORPUS / f"{each['id']}.yaml"
            path.write_text(json.dumps(each), encoding="utf-8")


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_the_script_tells_whether_a_reference_read_a_row(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NULL alone is no value behind ``*`` and in ``VALUES`` too, on both paths (D-043)."""
    url = _engine(tmp_path, dialect)
    reads = READS_ON[dialect]
    root = _model(tmp_path, [])
    _write_reads(root, reads)
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    with _genre(root, url):
        local, _ = _run(root)
        owner, _ = _run(root, "--results", str(_output(root, dialect, url)))
    expected = {}
    for name, (*_, outcome, read) in reads.items():
        expected[name] = (outcome, read)
        marked = "error" if read else "fail" if outcome == "fail" else "pass"
        expected[f"{name}-expected"] = (marked, read)
    found = {k: (v["outcome"], v["reference_read"]) for k, v in local["items"].items()}
    assert found == expected
    assert owner["items"] == local["items"]
    keys = ("counts", "share", "proven")
    assert {k: owner[k] for k in keys} == {k: local[k] for k in keys}


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_a_count_beside_a_star_is_never_a_guess(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local run reads the place of the ``COUNT`` in the SQL, before the ``*`` is spread. DuckDB
    and PostgreSQL say what stands in that place, and SQLite does not."""
    url = _engine(tmp_path, dialect)
    group = " GROUP BY s.a, s.b"
    typed = f"(SELECT {NULL} AS a, {NULL} AS b) AS s"
    reads = {
        "star-then-count": ("same_count", ONE, "SELECT s.*, COUNT(s.a) AS n FROM ", "pass", True),
        "count-then-star": ("same_count", ONE, "SELECT COUNT(s.a) AS n, s.* FROM ", "empty", False),
        "star-count-fail": (
            "same_count",
            ROWS_TWO,
            "SELECT s.*, COUNT(*) AS n FROM ",
            "fail",
            True,
        ),
    }
    reads = {k: (v[0], v[1], v[2] + typed + group, *v[3:]) for k, v in reads.items()}
    none = f"SELECT s.*, COUNT(*) AS n FROM {typed}{NO_ROW}{group}"
    reads["star-count-none"] = ("same_count", ONE + NO_ROW, none, "empty", False)
    root = _model(tmp_path, [])
    _write_reads(root, reads)
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    for name, (*_, outcome, read) in reads.items():
        row = local["items"][name]
        assert (row["outcome"], row["reference_read"]) == (outcome, read), name
    owner, details = _run(root, "--results", str(_output(root, dialect, url)))
    if dialect != "sqlite":
        assert owner["items"] == local["items"]
        return
    for name in ("star-then-count", "count-then-star", "star-count-fail"):
        assert owner["items"][name]["outcome"] == "error"
        assert "reference_read" not in owner["items"][name]
        assert details[name] == harness.NOT_TOLD
    assert owner["items"]["star-count-none"] == local["items"]["star-count-none"]


NULLS = "(SELECT NULL AS a, NULL AS b) AS s"
STAR_COUNT = f"SELECT s.*, COUNT(s.a) AS n FROM {NULLS}"
COUNT_STAR = f"SELECT COUNT(s.a) AS n, s.* FROM {NULLS}"
GROUPED = f"(SELECT {NULL} AS a, {NULL} AS b) AS s GROUP BY s.a, s.b"
# references with a ``*`` beside a ``COUNT``: whether a local run takes the one row for a value
BESIDE = {
    "star-count": (STAR_COUNT, True),
    "count-star": (COUNT_STAR, False),
    "bare-star": (f"SELECT *, COUNT(a) AS n FROM {NULLS}", True),
    "value": ("SELECT s.*, COUNT(s.a) AS n FROM (SELECT 1 AS a, NULL AS b) AS s", True),
    "grouped": (f"SELECT s.*, COUNT(s.a) AS n FROM {GROUPED}", True),
    "grouped-first": (f"SELECT COUNT(s.a) AS n, s.* FROM {GROUPED}", False),
}
GIVEN = {
    "two": ROWS_TWO,
    "one": ONE,
    "none": ONE + NO_ROW,
    "nulls-zero": f"SELECT {NULL} AS a, {NULL} AS b, 0 AS n",
    "zero-nulls": f"SELECT 0 AS n, {NULL} AS a, {NULL} AS b",
}


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_a_count_beside_a_star_whatever_the_consumer_gives(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An item marked ``expect: empty`` is an ``error`` when its reference read a row (D-043).
    Where the script cannot tell, no item is a ``fail``: the mark may be wrong, and a run says of
    each outcome whether the reference read a row."""
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, [])
    reads = {}
    for about, (reference, read) in BESIDE.items():
        for given, sql in GIVEN.items():
            if dialect != "sqlite" and not about.startswith("grouped") and given != "two":
                continue
            for mode in ("same_count", "same_rows"):
                reads[f"{about}-{given}-{mode[5:]}"] = (mode, sql, reference, "", read)
    _write_reads(root, reads)
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, said = _run(root)
    owner, details = _run(root, "--results", str(_output(root, dialect, url)))
    for name, (mode, *_, read) in reads.items():
        about, given = next((a, g) for a in BESIDE for g in GIVEN if name == f"{a}-{g}-{mode[5:]}")
        for item in (name, f"{name}-expected"):
            mine, theirs = owner["items"][item], local["items"][item]
            if dialect != "sqlite" and not about.startswith("grouped"):
                # the engine takes no column beside an aggregate
                assert (mine["outcome"], theirs["outcome"]) == ("error", "error"), item
                assert (details[item], said[item]) == ("no result", "reference query failed")
                continue
            assert theirs["reference_read"] is read, item
            assert mine["outcome"] in ("error", theirs["outcome"]), item
            if mine["outcome"] != "error":
                assert mine == theirs, item
            else:
                assert details[item] != "no result", item
        if (dialect == "sqlite" or about.startswith("grouped")) and read:
            assert theirs["outcome"] == "error" and said[item] == harness.EXPECTED_EMPTY, item
            assert mine["outcome"] == "error", item
    if dialect == "sqlite":
        same = {"star-count": "nulls-zero", "count-star": "zero-nulls"}
        for about, given in same.items():
            row = local["items"][f"{about}-{given}-rows"]
            assert row["outcome"] == ("pass" if BESIDE[about][1] else "empty")
        for given in ("two", "none"):
            assert local["items"][f"star-count-{given}-count"]["outcome"] == "fail"
            for item in (f"star-count-{given}-count", f"star-count-{given}-count-expected"):
                assert details[item] == harness.NOT_TOLD


@pytest.mark.parametrize("newer", [True, False])
def test_an_item_of_which_the_script_does_not_say_the_read(tmp_path: Path, newer: bool) -> None:
    """No count of values in the output: a ``fail`` is an ``error`` where the item is marked or the
    script asks for no such count. Output of an older script, whose first line names no dialect, is
    read as it was."""
    root = _model(tmp_path, [])
    reads = {
        "asked": ("same_count", ONE, ONE, "", True),
        "not-asked": ("same_count", ONE, STAR_COUNT, "", True),
        "no-row": ("same_count", ONE, STAR_COUNT, "", False),
        "same-text": ("same_predicate", STAR_COUNT, STAR_COUNT, "", True),
        "other-text": ("same_predicate", ONE, STAR_COUNT, "", True),
    }
    _write_reads(root, reads, marked=False)
    marked = json.loads((root / CORPUS / "asked.yaml").read_text(encoding="utf-8"))
    marked |= {"id": "asked-marked", "expect": "empty"}
    (root / CORPUS / "asked-marked.yaml").write_text(json.dumps(marked), encoding="utf-8")
    _source(root, "sqlite")
    script = _script(root, "sqlite")
    stamp = json.loads(next(x for x in script.splitlines() if '"fingerprint"' in x).split("'")[3])
    if not newer:
        del stamp["dialect"]
    lines = [stamp]
    for name, theirs in (("asked", 1), ("asked-marked", 1), ("not-asked", 1), ("no-row", 0)):
        counts = {"consumer_rows": 2, "reference_rows": theirs}
        lines.append({"item": name, "measurement": counts})
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    owner, details = _run(root, "--results", str(results))
    assert {k: v["outcome"] for k, v in owner["items"].items()} == {
        "asked": "fail",
        "asked-marked": "error" if newer else "fail",
        "not-asked": "error" if newer else "fail",
        "no-row": "fail",
        "same-text": "pass",
        "other-text": "fail",
    }
    assert (details["not-asked"] == harness.NOT_TOLD) is newer


SETTINGS = {"sqlite": "version=3", "duckdb": "version=1.0", "postgres": "version=16"}


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("dialect", list(SETTINGS))
def test_a_dialect_with_settings_is_compared_as_its_engine(
    tmp_path: Path, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    half = "SELECT CAST(3 AS BIGDECIMAL) / 2 AS x"
    items = {
        "repeats": ("same_rows", rows("1", "2", "2"), rows("1", "1", "2"), "fail"),
        "half": ("same_rows", half, "SELECT 1.5 AS x", "pass"),
        "half-whole": ("same_rows", half, "SELECT 1 AS x", "fail"),
        "bad-cast": ("same_count", REJECTED[dialect]["later"], ONE, "error"),
    }
    if dialect != "sqlite":  # NULL inside JSON is no value
        items["json-null"] = ("same_count", ONE, "SELECT CAST('null' AS JSON) AS x", "empty")
    if dialect == "postgres":  # the type is not one of PostgreSQL
        del items["half"], items["half-whole"]
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, [])
    _write_reads(root, {k: (*v[:3], "", True) for k, v in items.items()}, marked=False)
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    results = _output(root, f"{dialect}, {SETTINGS[dialect]}", url)
    owner, _ = _run(root, "--results", str(results))
    for run in (local, owner):
        found = {k: v["outcome"] for k, v in run["items"].items()}
        assert found == {k: v[3] for k, v in items.items()}


def test_the_row_counts_are_plain_numbers_on_duckdb() -> None:
    """A HUGEINT is a text in the JSON the shell of DuckDB prints, and a text is no count."""
    duckdb = pytest.importorskip("duckdb")
    side = sqlglot.parse_one(ONE, dialect="duckdb")
    for mode in ("same_rows", "same_count"):
        query = compare.render(compare.count_query(side, side, mode, "duckdb"), "duckdb")
        kinds = {str(kind) for kind in duckdb.connect().sql(query).types}
        assert kinds == {"BIGINT"}


@pytest.mark.filterwarnings("ignore")
def test_a_marked_item_is_an_error_when_only_the_count_of_values_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL returns 1664 columns at most, and the count of values needs one more."""
    url = _engine(tmp_path, "postgres")
    wide = "SELECT " + ", ".join(f"{i} AS c{i}" for i in range(1664))
    root = _model(tmp_path, [])
    _write_reads(root, {"wide": ("same_count", ROWS_TWO, wide, "", True)})
    _source(root, "postgres")
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    owner, details = _run(root, "--results", str(_output(root, "postgres", url)))
    for run in (local, owner):
        found = {k: v["outcome"] for k, v in run["items"].items()}
        assert found == {"wide": "fail", "wide-expected": "error"}
    assert details["wide-expected"] == harness.NOT_TOLD


@pytest.mark.parametrize("counted", [(3, 3), (5, 1)])
@pytest.mark.parametrize("name", ["ms-rows", "ms-reorder", "star-diff", "star-rows"])
def test_output_of_an_older_script_decides_no_rows(
    tmp_path: Path, name: str, counted: tuple[int, int]
) -> None:
    root = _model(tmp_path, [name])
    _source(root, "sqlite")
    outcome, detail = _by_hand(
        root, name, OLD | dict(zip(harness.ROW_COUNTS, counted, strict=True))
    )
    assert (outcome, detail) == ("error", harness.OLD_SCRIPT)
    assert "write the script again" in detail


@pytest.mark.parametrize(("consumer_rows", "outcome"), [(3, "pass"), (2, "fail")])
def test_output_of_an_older_script_still_counts_rows(
    tmp_path: Path, consumer_rows: int, outcome: str
) -> None:
    root = _model(tmp_path, ["ms-count"])
    _source(root, "sqlite")
    found = _by_hand(root, "ms-count", OLD | {"consumer_rows": consumer_rows})
    assert found == (outcome, f"{consumer_rows} vs 3 rows")


@pytest.mark.parametrize("name", ["ms-rows", "star-diff", "xw-cols-rows"])
@pytest.mark.parametrize(
    "more",
    [
        {"only_consumer": 0},
        {"only_consumer": "bad", "only_reference": 0},
        {"consumer_unmatched": 1},
        {"consumer_unmatched": 1, "reference_unmatched": None},
        {"consumer_unmatched": 1, "reference_unmatched": 1, "only_consumer": 0},
    ],
)
def test_a_damaged_line_is_no_result(tmp_path: Path, name: str, more: dict[str, Any]) -> None:
    """The two row counts differ, and a line the script does not print still decides nothing."""
    root = _model(tmp_path, [name])
    _source(root, "sqlite")
    found = _by_hand(root, name, {"consumer_rows": 5, "reference_rows": 1} | more)
    assert found == ("error", "no result")


def test_other_numbers_of_rows_decide_beside_a_value_that_is_not_told(tmp_path: Path) -> None:
    root = _model(tmp_path, ["ms-rows"])
    _source(root, "sqlite")
    counts = {"consumer_rows": 3, "reference_rows": 2, "untold_rows": 5}
    counts |= dict.fromkeys(harness.UNMATCHED, 0)
    assert _by_hand(root, "ms-rows", counts)[0] == "fail"


def test_the_script_prints_counts_only(tmp_path: Path) -> None:
    root = _model(tmp_path, list(ITEMS))
    output = _output(root, "sqlite", f"sqlite:///{tmp_path / 'x.db'}")
    printed = [
        pair
        for line in output.read_text(encoding="utf-8").splitlines()[1:]
        for pair in json.loads(line)["measurement"].items()
    ]
    assert {type(value) for _, value in printed} == {int}
    counts = {*harness.ROW_COUNTS, *harness.UNMATCHED, harness.UNTOLD, "reference_values"}
    assert {key for key, _ in printed} == counts


@pytest.mark.parametrize(
    ("sql", "columns"),
    [
        ("SELECT 1 AS a, COUNT(*) AS n FROM t", 2),
        ("WITH w AS (SELECT * FROM t) SELECT w.a FROM w", 1),
        ("(SELECT 1, 2)", 2),
        ("SELECT 1, 2 UNION ALL SELECT 3, 4", 2),
        ("SELECT * FROM t", None),
        ("SELECT t.*, 1 AS a FROM t", None),
        ("SELECT * EXCLUDE (a) FROM t", None),
        ("SELECT (t.c).* FROM t", None),
        ("SELECT COLUMNS('a.*') FROM t", None),
        ("SELECT 1 AS a UNION ALL SELECT * FROM t", None),
        ("SELECT 1 AS a UNION ALL BY NAME SELECT 2 AS b", 2),
        ("SELECT 1 AS a UNION ALL BY NAME SELECT 2 AS A", 1),
        ("SELECT 1 AS a UNION ALL BY NAME SELECT 2 AS b UNION ALL BY NAME SELECT 3 AS a", 2),
        ("SELECT 1 AS a UNION ALL BY NAME SELECT 2 AS b UNION ALL SELECT 3, 4", 2),
        (BY_LETTER, 1),
        (ACCENT, 2),
        ('SELECT 1 AS "XÉ" UNION ALL BY NAME SELECT 2 AS "xÉ"', 1),
        ('SELECT 1 AS "Київ" UNION ALL BY NAME SELECT 2 AS "київ"', 2),
        ('SELECT 1 AS "\u212a" UNION ALL BY NAME SELECT 2 AS "k"', 2),  # the Kelvin sign
        ("SELECT 1 AS a UNION ALL BY NAME SELECT * FROM t", None),
        ("SELECT 1 UNION ALL BY NAME SELECT 2 AS b", None),
        ("SELECT 1 UNION ALL SELECT 2, 3", None),
        ("VALUES (1, 2), (3, 4)", 2),
        (STRUCT, None),
        ("SELECT UNNEST(t.a) AS a FROM t", None),
        ("SELECT UNNEST([1, 2]) AS a", 1),
        ("SELECT UNNEST('{1,2}'::INT[]) AS a", 1),
        ("SELECT UNNEST(t.a::STRUCT(b INT, c INT)) FROM t", None),
        ("SELECT UNNEST([1, 2], recursive := true) AS a", None),
        ("SELECT (SELECT MAX(u.x) FROM UNNEST(t.a) AS u(x)) AS a FROM t", 1),
        ("SELECT (SELECT * FROM (SELECT 1 AS a) AS q), 2", 2),
    ],
)
def test_the_width_of_a_query(sql: str, columns: int | None) -> None:
    assert compare.width(sqlglot.parse_one(sql)) == columns


def test_unnest_is_one_column_on_postgres() -> None:
    tree = sqlglot.parse_one("SELECT t.b, UNNEST(t.a) AS a FROM t")
    assert (compare.width(tree, "postgres"), compare.width(tree, "duckdb")) == (2, None)


@pytest.mark.parametrize("url", ["duckdb:///:memory:", "postgres"])
def test_values_that_are_one_in_the_common_type_are_counted_together(url: str) -> None:
    """Two integers a float cannot tell apart are the same beside floats (D-030), so the rows
    are counted in the common type of the two sides and not in the type of each."""
    if url == "postgres":
        url = os.environ.get("FACT_PG_DSN") or pytest.skip("needs FACT_PG_DSN")
        dialect = "postgres"
    else:
        pytest.importorskip("duckdb")
        dialect = "duckdb"
    big = "9007199254740992"
    whole = sqlglot.parse_one(rows(f"CAST({big} AS BIGINT)", "CAST(9007199254740993 AS BIGINT)"))
    floats = sqlglot.parse_one(rows(*[f"CAST({big} AS DOUBLE)"] * 2))
    left, right = (harness._fetch(url, compare.render(q, dialect)) for q in (whole, floats))
    assert left is not None and right is not None and compare.same_rows(left, right)
    query = compare.count_query(whole, floats, "same_rows", dialect)
    counts = harness._fetch(url, compare.render(query, dialect))
    assert counts == [(2, 2, 0, 0, 0)]


@pytest.mark.parametrize("dialect", ["sqlite", "duckdb", "postgres"])
def test_a_width_the_engine_does_not_give_fails_the_query(
    dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A form of SQL that ``width`` reads wrongly gives no count, so it decides nothing."""
    if dialect == "postgres":
        url = os.environ.get("FACT_PG_DSN") or pytest.skip("needs FACT_PG_DSN")
    else:
        pytest.importorskip("duckdb")
        url = "sqlite://" if dialect == "sqlite" else "duckdb:///:memory:"
    one, two, both = (sqlglot.parse_one(q) for q in (ONE, TWO, star(TWO)))

    def counts(mine: sqlglot.Expr, theirs: sqlglot.Expr) -> object:
        query = compare.count_query(mine, theirs, "same_rows", dialect)
        return harness._fetch(url, compare.render(query, dialect))

    assert counts(one, two) == [(1, 1)]
    monkeypatch.setattr(compare, "width", lambda tree, dialect: 2 if tree is two else 1)
    assert counts(both, two) is None
    assert counts(both, one) is None


# 'a', 'A', 'A' beside 'a', 'A', 'a' and beside the first in another order
PAIRS = (("'a'", "'A'"), ("'a'", "'a'"), ("'A'", "'a'"))


def test_a_text_is_compared_without_its_collation_on_postgres() -> None:
    dsn = os.environ.get("FACT_PG_DSN")
    if dsn is None:
        pytest.skip("needs FACT_PG_DSN")
    from sqlalchemy import create_engine, text

    sides = [rows(f"{first} COLLATE nocase", "'A'", second) for first, second in PAIRS]
    trees = [sqlglot.parse_one(side, dialect="postgres") for side in sides]
    engine = create_engine(dsn)
    with engine.connect() as conn:  # nothing is committed
        conn.execute(text("CREATE SCHEMA script_collation"))
        conn.execute(
            text(
                "CREATE COLLATION script_collation.nocase "
                "(provider = icu, locale = 'und-u-ks-level2', deterministic = false)"
            )
        )
        conn.execute(text("SET LOCAL search_path = script_collation, public"))

        def counts(mine: sqlglot.Expr, theirs: sqlglot.Expr) -> tuple[int, ...]:
            query = compare.count_query(mine, theirs, "same_rows", "postgres")
            return tuple(conn.execute(text(compare.render(query, "postgres"))).one())

        assert counts(trees[0], trees[1]) == (3, 3, 2, 2, 0)
        assert counts(trees[0], trees[2]) == (3, 3, 0, 0, 0)
    engine.dispose()
