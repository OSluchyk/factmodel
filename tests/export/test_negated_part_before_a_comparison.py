"""The exports keep the reading of a negated part before a comparison (D-019).

The neutral dialect reads ``x NOT IN (1) < y`` as ``(x NOT IN (1)) < y``. sqlglot writes that tree
as ``NOT x IN (1) < y``, which every engine reads as ``NOT (x IN (1) < y)``, so an exported measure
had another value. The cases F are such conditions, C2 is the one with the other meaning.
"""

import os
import re
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml

from factmodel.export import Export, dbt, ossie
from factmodel.model.loader import load_model
from tests.export.test_dbt_formulas import Row, _metric
from tests.export.test_dbt_formulas import _export as _export_chinook
from tests.export.test_dbt_joins import SEVERAL_ROWS, _copy, _field, _link
from tests.export.test_export import LAYERS

PG_DSN = os.environ.get("FACT_PG_DSN")
ENGINES = (
    "sqlite",
    "duckdb",
    pytest.param("postgres", marks=pytest.mark.skipif(not PG_DSN, reason="needs FACT_PG_DSN")),
)
N = "invoice_line.j NOT IN (0, 1)"
A = f"{N} < invoice_line.off"
B = "NOT invoice_line.j IN (0, 1) < invoice_line.off"
BETWEEN = "invoice_line.j NOT BETWEEN 0 AND 1 < invoice_line.off"
CASES = [
    pytest.param(A, 2, id="F1"),
    pytest.param(BETWEEN, 2, id="F8"),
    pytest.param(f"invoice_line.flag = {N} < invoice_line.off", 4, id="F23"),
    pytest.param(B, 8, id="C2"),
]
# ten rows: j is 0 for the first four and 5 for the others
ROWS = ", ".join(
    f"({i}, {0 if i <= 4 else 5}, {i in (3, 4, 7, 8, 9, 10)}, {i in (2, 4, 6, 8)})"
    for i in range(1, 11)
)


def _one(condition: str) -> str:
    return f"CASE WHEN {condition} THEN 1 ELSE 0 END"


def _sum(name: str, expression: str) -> Row:
    return (name, "invoice_line", "sum", expression, "not_applicable")


def _formula(name: str, expression: str) -> Row:
    return (name, "invoice_line", "none", expression, "not_applicable")


def _fields(entity: dict[str, Any]) -> None:
    for name, kind in {"j": "INTEGER", "k": "INTEGER", "flag": "BOOLEAN", "off": "BOOLEAN"}.items():
        entity["fields"].append(_field(name) | {"type": kind})


def _export(tmp_path: Path, *rows: Row) -> Export:
    return _export_chinook(tmp_path, *rows, invoice_line=_fields)


def _value(engine: str, expression: str) -> Any:
    """What an engine computes for an expression over the ten rows, by its own driver."""
    rows = f"WITH invoice_line (id, j, flag, off) AS (VALUES {ROWS})"
    query = f"{rows} SELECT {expression} FROM invoice_line"
    if engine == "sqlite":
        return sqlite3.connect(":memory:").execute(query).fetchone()[0]
    if engine == "duckdb":
        row = duckdb.connect().execute(query).fetchone()
        assert row is not None
        return row[0]
    import psycopg

    assert PG_DSN is not None
    with psycopg.connect(PG_DSN) as con:
        found = con.execute(query.encode()).fetchone()
    assert found is not None
    return found[0]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(("condition", "rows"), CASES)
def test_a_dbt_measure(condition: str, rows: int, engine: str, tmp_path: Path) -> None:
    result = _export(tmp_path, _sum("counted", _one(condition)))
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    (measure,) = [
        m for sm in doc["semantic_models"] for m in sm.get("measures", []) if m["name"] == "counted"
    ]
    assert _value(engine, f"SUM({measure['expr']})") == rows


@pytest.mark.parametrize("engine", ENGINES)
def test_f31_a_dbt_formula_with_the_form_outside_its_aggregates(
    engine: str, tmp_path: Path
) -> None:
    text = "SUM(invoice_line.k) NOT IN (0, 1) <= (SUM(invoice_line.j) > 3)"
    rows = [_sum("ksum", "invoice_line.k"), _sum("jsum", "invoice_line.j")]
    metric = _metric(_export(tmp_path, *rows, _formula("ratio", _one(text))))
    assert metric is not None, "F31"
    assert metric[1] == ["ksum", "jsum"]
    values = re.sub(r"\bjsum\b", "30", re.sub(r"\bksum\b", "10", metric[0]))
    assert _value(engine, values) == 1


@pytest.mark.parametrize("order", [("m_a", "m_b"), ("m_b", "m_a")], ids=["a-first", "b-first"])
@pytest.mark.parametrize(
    ("of", "condition"), [pytest.param("m_a", A, id="F33"), pytest.param("m_b", B, id="F34")]
)
def test_a_formula_names_the_measure_with_its_reading(
    of: str, condition: str, order: tuple[str, str], tmp_path: Path
) -> None:
    texts = {"m_a": A, "m_b": B}
    rows = [_sum(name, _one(texts[name])) for name in order]
    result = _export(tmp_path, *rows, _formula("ratio", f"SUM({_one(condition)})"))
    assert _metric(result) == (of, [of])


def test_f35_the_join_of_a_dbt_model_that_picks_rows(tmp_path: Path) -> None:
    def genre(doc: dict[str, Any]) -> None:
        doc["fields"].append(_field("valid_to"))
        doc["keys"] = SEVERAL_ROWS

    def layer(doc: dict[str, Any]) -> None:
        (item,) = [e for e in doc["entities"] if e["entity"] == "genre"]
        item |= {"rows": "picked_by_join", "current_row_rule": None}

    def track(doc: dict[str, Any]) -> None:
        join = "track.GenreId = genre.GenreId AND track.Milliseconds NOT IN (0) < track.UnitPrice"
        _link(doc, "to-genre")["join"] = join

    model = _copy(tmp_path, "chinook", genre=genre, layer=layer, track=track)
    text = dbt.export(model, LAYERS["chinook"]).files["genre_at_track.sql"]
    assert '(NOT "track"."Milliseconds" IN (0)) < "track"."UnitPrice"' in text, "F35"


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("version", ["0.1.1", "0.2.0.dev0"])
@pytest.mark.parametrize(
    ("row", "rows"),
    [
        pytest.param(_sum("counted", _one(A)), 2, id="F1"),
        pytest.param(_sum("counted", _one(BETWEEN)), 2, id="F8"),
        pytest.param(_formula("counted", f"SUM({_one(A)})"), 2, id="F32"),
        pytest.param(_sum("counted", _one(B)), 8, id="C2"),
    ],
)
def test_an_ossie_metric(row: Row, rows: int, version: str, engine: str, tmp_path: Path) -> None:
    """0.1.1 has one ANSI_SQL entry for the three engines, 0.2.0.dev0 one for each engine."""
    _export(tmp_path, row)
    path = tmp_path / "chinook" / "sources" / "chinook-sqlite.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(re.sub(r"(?m)^engine: .*$", f"engine: {engine}", text), encoding="utf-8")
    result = ossie.export(load_model(tmp_path / "chinook"), LAYERS["chinook"], version)
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.ossie.yaml"])
    doc = doc if "metrics" in doc else doc["semantic_model"][0]
    (metric,) = [m for m in doc["metrics"] if m["name"] == "counted"]
    entries = {e["dialect"]: e["expression"] for e in metric["expression"]["dialects"]}
    name = "ANSI_SQL" if version == "0.1.1" else engine
    assert _value(engine, entries[name]) == rows
