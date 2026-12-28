"""The script the owner runs gives each item the outcome of a local run, or an error that says
why it cannot: rows are compared with the number of times they occur, and a ``same_count`` item
by its two row counts alone. The whole way runs here: ``fact equivalence script``, the script on
SQLite, DuckDB and PostgreSQL, ``fact equivalence run --results`` beside a local run."""

import json
import os
import shutil
import subprocess
import sys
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
SHELL = """import json, sys
from sqlalchemy import create_engine, text
with create_engine(sys.argv[1]).connect() as conn:
    value = conn.exec_driver_sql(sys.stdin.read()).scalar_one()
    print(value if isinstance(value, str) else json.dumps(value))
"""


NULL = "CAST(NULL AS INTEGER)"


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
    "xw-cols-none": ("same_rows", ONE + NO_ROW, TWO + NO_ROW, "empty", ""),
}


def _model(tmp_path: Path, names: list[str]) -> Path:
    root = Path(shutil.copytree(EXAMPLE, tmp_path / "chinook"))
    shutil.rmtree(root / CORPUS)
    (root / CORPUS).mkdir()
    for name in names:
        mode, sql, reference, *_ = ITEMS[name]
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
    env = {**os.environ, "RUN_SQL": f"'{sys.executable}' -W ignore '{shell}' '{url}'"}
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
    url = _engine(tmp_path, dialect)
    root = _model(tmp_path, list(ITEMS))
    _source(root, dialect)
    monkeypatch.setenv("FACT_DSN_ENGINE", url)
    local, _ = _run(root)
    assert {k: v["outcome"] for k, v in local["items"].items()} == {
        name: item[3] for name, item in ITEMS.items()
    }
    owner, details = _run(root, "--results", str(_output(root, dialect, url)))
    assert {k: v["outcome"] for k, v in owner["items"].items()} == {
        name: "error" if item[4] else item[3] for name, item in ITEMS.items()
    }
    for name, item in ITEMS.items():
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


def _by_hand(root: Path, name: str, measurement: dict[str, int]) -> tuple[str, str]:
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


def test_the_script_prints_counts_only(tmp_path: Path) -> None:
    root = _model(tmp_path, list(ITEMS))
    counts = {
        key
        for line in _output(root, "sqlite", f"sqlite:///{tmp_path / 'x.db'}")
        .read_text(encoding="utf-8")
        .splitlines()[1:]
        for key, value in json.loads(line)["measurement"].items()
        if isinstance(value, int)
    }
    assert counts == {*harness.ROW_COUNTS, *harness.UNMATCHED, "reference_values"}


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
        ("SELECT 1 AS a UNION ALL BY NAME SELECT 2 AS b", None),
        ("VALUES (1, 2)", None),
    ],
)
def test_the_width_of_a_query(sql: str, columns: int | None) -> None:
    assert compare.width(sqlglot.parse_one(sql)) == columns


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
    counts = harness._fetch(url, compare.render(compare.count_query(whole, floats), dialect))
    assert counts == [(2, 2, 0, 0)]
