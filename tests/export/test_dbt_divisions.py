"""A division in the dbt export keeps its fraction, as it does in the layer (#235).

In a layer ``a / b`` keeps the fraction. PostgreSQL drops it between two whole numbers, so the text
of the export has to hold a form that does not. Here the exported text of a measure, a formula and
a filter runs as SQL over whole numbers, and its number is compared with that of the layer and
with the value beside the expression.
"""

import copy
import os
import re
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
import yaml

from factmodel.equivalence import compare, harness
from factmodel.export import dbt
from factmodel.model.loader import Model, load_model
from tests.export.test_dbt_joins import _copy, _notes, _parse
from tests.export.test_export import LAYERS

LINES = (
    "(SELECT 1 AS InvoiceLineId, 2 AS Quantity, 3 AS UnitPrice UNION ALL SELECT 2, 3, 2 "
    "UNION ALL SELECT 3, 2, 5) AS invoice_line"
)
Q, P = "invoice_line.Quantity", "invoice_line.UnitPrice"
UNITS, LINES_N = f"SUM({Q})", "COUNT(invoice_line.InvoiceLineId)"
MEASURES = {
    "per_price": (f"{Q} / {P}", 2.566667),
    "per_half_price": (f"{Q} / ({P} / 2)", 5.133333),
    "twice_divided": (f"{Q} / {P} / 2", 1.283333),
    "after_a_product": (f"10 - {Q} * {P} / 4", 24.5),
    "dear_lines": (f"CASE WHEN {Q} / {P} > 0.5 THEN 1 ELSE 0 END", 2),
    "rounded_up": (f"CEIL({Q} / {P} * 3)", 9),  # 10 with NUMERIC
    "rounded_down": (f"FLOOR(({Q} - 1) / {P} * {P})", 4),  # 3 with NUMERIC
    "large": (f"{Q} / {P} * 10000000000", 25666666666.666664),
    "in_its_own_type": (f"CAST({Q} AS DECIMAL(10, 2)) / {P}", 2.566667),
    "in_parentheses": (f"({Q} / {P}) / CAST(2 AS DECIMAL)", 1.283333),
    "cast_in_parentheses": (f"{Q} / {P} / (CAST(2 AS DECIMAL))", 1.283333),
    "cast_first": (f"{Q} / CAST({P} AS DECIMAL) / 2", 1.283333),
    "cast_in_the_divisor": (f"{Q} / ({P} / CAST(4 AS DECIMAL))", 10.266667),
    "times_a_cast": (f"{Q} / {P} * CAST(2 AS DECIMAL)", 5.133333),
    "rounded": (f"ROUND(CAST({Q} / {P} AS DECIMAL(38, 15)), 2)", 2.57),
    "rounded_after_more": (f"ROUND((CAST({Q} / 12 * 1.5 AS DECIMAL(38, 15))), 2)", 0.88),
    "rounded_to_whole": (f"ROUND({Q} / {P})", 3),
    "by_quotes": (f"{Q} / '2.5'", 2.8),  # 2.333333 where DuckDB reads '2.5' as a whole number
    "safely": (f"SAFE_DIVIDE({Q} + 1, {P})", 3.6),
}
FORMULAS = {
    "units_per_line": (f"{UNITS} / {LINES_N}", 2.333333, ["units", "lines_n"]),
    "revenue_per_avg": (
        f"SUM({P} * {Q}) / ({UNITS} / {LINES_N})",
        9.428571,
        ["revenue", "units", "lines_n"],
    ),
    "units_rounded_down": (f"FLOOR({UNITS} / {LINES_N} * 3)", 7, ["units", "lines_n"]),
    "units_by_quotes": (f"{UNITS} / '4.5'", 1.555556, ["units"]),
    "rounded_ratio": (
        f"ROUND(CAST({UNITS} / {LINES_N} AS DECIMAL(38, 15)), 2)",
        2.33,
        ["units", "lines_n"],
    ),
    "of_a_ratio": (f"SUM({Q} / {P}) / {LINES_N}", 0.8555556, ["per_price", "lines_n"]),
}
DEAR = f"{Q} / {P} > 0.5"
FILTERS = {
    DEAR: 5,
    f"{Q} / ({P} / 2) > 1.5": 3,
    f"{Q}/{P} > 0.5 -- not 1/2": 5,
    f"CEIL({Q} / {P} * 3) > 2": 3,  # 5 with NUMERIC
    f"CAST({Q} AS DECIMAL(10, 2)) / {P} > 0.5 AND {Q} / {P} < 1": 2,
    f"{Q} / '2.5' > 1 AND {Q} / ('1000') < 1": 3,
    # what stands beside a division keeps its text: a neutral text of these does not run
    f"CAST({Q} / {P} AS DOUBLE PRECISION) > 0.5": 5,
    f"ROUND(CAST({Q} / {P} AS DECIMAL(18, 6)), 2) > 0.5 AND STRPOS('a/b', '/') = 2": 5,
    f"CAST({Q} / {P} AS REAL) > 0.5 AND CURRENT_TIMESTAMP > '2000-01-01'": 5,
    f"SUBSTRING(CAST({Q} / {P} AS TEXT) FROM 1 FOR 3) = '1.5'": 3,
    f"{P} > 2 AND '1/2' <> '/' AND {Q} / {P} > 0.5": 2,
}
ENGINES = [
    "duckdb",
    pytest.param(
        "postgres",
        marks=pytest.mark.skipif("FACT_PG_DSN" not in os.environ, reason="needs FACT_PG_DSN"),
    ),
]


Row = tuple[str, str, str]  # measure ID, aggregation, expression


def _model(tmp_path: Path, predicate: str | None = None, more: Sequence[Row] = ()) -> Model:
    """Chinook with the measures and the formulas, with others, and with a default filter."""

    def layer(data: dict[str, Any]) -> None:
        revenue = next(m for m in data["measures"] if m["id"] == "revenue")
        rows = [("units", "sum", Q), ("lines_n", "count", "invoice_line.InvoiceLineId")]
        rows += [(name, "sum", text) for name, (text, _) in MEASURES.items()]
        rows += [(name, "none", text) for name, (text, _, _) in FORMULAS.items()]
        rows += more
        for name, aggregation, text in rows:
            measure = copy.deepcopy(revenue) | {"id": name, "meaning": name}
            data["measures"].append(measure | {"aggregation": aggregation, "expression": text})
        if predicate is not None:
            concept = {"id": "dear", "meaning": "x", "required": True, "predicate": predicate}
            data["concepts"].append(concept)
            (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
            line["default_filters"] = ["dear"]

    return _copy(tmp_path, "chinook", layer=layer)


def _dear(predicate: str, applied: bool) -> Callable[[dict[str, Any]], None]:
    """A concept that ``tracks_bought`` alone names under ``applies``, or a default filter."""

    def layer(data: dict[str, Any]) -> None:
        data["concepts"].append({"id": "dear", "meaning": "x", "predicate": predicate})
        if applied:
            next(m for m in data["measures"] if m["id"] == "tracks_bought")["applies"] = "dear"
        else:
            (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
            line["default_filters"] = ["dear"]

    return layer


def _file(model: Model) -> dict[str, Any]:
    result = dbt.export(model, LAYERS["chinook"])
    for name in (*MEASURES, *FORMULAS):
        assert _notes(result, f"measure {name}:") == []
    doc: dict[str, Any] = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    return doc


def _measures(doc: dict[str, Any]) -> dict[str, str]:
    """The aggregate that MetricFlow computes for each measure of the invoice line."""
    (line,) = [sm for sm in doc["semantic_models"] if sm["name"] == "invoice_line"]
    return {m["name"]: f"{m['agg'].upper()}({m['expr']})" for m in line["measures"]}


def _metrics(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {m["name"]: m for m in doc["metrics"]}


def _run(engine: str, sql: str) -> list[tuple[Any, ...]]:
    if engine == "duckdb":
        return duckdb.execute(sql).fetchall()
    rows = harness._fetch(os.environ["FACT_PG_DSN"], sql)
    assert rows is not None, sql
    return rows


def _same(engine: str, exported: str, layer: str, value: float) -> None:
    """The exported text as it is, the layer as the harness runs it, and the value, by D-030."""
    right = _run(engine, compare.render(compare.bind(layer, {}), engine))
    assert compare.same_rows(_run(engine, exported), right)
    assert float(right[0][0]) == pytest.approx(value, abs=1e-6)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", MEASURES)
def test_a_measure_gives_the_number_of_the_layer(tmp_path: Path, name: str, engine: str) -> None:
    text, value = MEASURES[name]
    exported = _measures(_file(_model(tmp_path)))[name]
    _same(engine, f"SELECT {exported} FROM {LINES}", f"SELECT SUM({text}) FROM {LINES}", value)


@pytest.mark.parametrize("engine", ENGINES)
def test_a_chain_that_ends_in_a_float_keeps_its_fraction(tmp_path: Path, engine: str) -> None:
    # on PostgreSQL the layer loses the fraction of the first division, so this is that of DuckDB
    doc = _file(_model(tmp_path, more=[("chain", "sum", f"{Q} / {P} / CAST(2 AS FLOAT)")]))
    ((value,),) = _run(engine, f"SELECT {_measures(doc)['chain']} FROM {LINES}")
    assert float(value) == pytest.approx(1.283333, abs=1e-6)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", FORMULAS)
def test_a_formula_gives_the_number_of_the_layer(tmp_path: Path, name: str, engine: str) -> None:
    text, value, reads = FORMULAS[name]
    doc = _file(_model(tmp_path))
    params, measures = _metrics(doc)[name]["type_params"], _measures(doc)
    assert [m["name"] for m in params["metrics"]] == reads
    inner = ", ".join(f"{measures[metric]} AS {metric}" for metric in reads)
    exported = f"SELECT {params['expr']} FROM (SELECT {inner} FROM {LINES}) AS metrics"
    _same(engine, exported, f"SELECT {text} FROM {LINES}", value)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("predicate", FILTERS)
def test_a_filter_keeps_the_rows_of_the_layer(tmp_path: Path, predicate: str, engine: str) -> None:
    text = _metrics(_file(_model(tmp_path, predicate)))["units"]["filter"]
    kept = re.sub(r"{{ Dimension\('invoice_line__(\w+)'\) }}", r"invoice_line.\1", text)
    assert "Dimension" in text
    sql = f"SELECT SUM({Q}) FROM {LINES} WHERE "
    _same(engine, f"{sql}{kept}", f"{sql}{predicate}", FILTERS[predicate])


# DuckDB runs these in single precision where the price is a REAL. A 1 in double precision would
# give another number, whatever function the price stands in.
SINGLES = [
    f"FLOOR(GREATEST({P}, 0) / 100 * 100)",
    f"FLOOR(ROUND({P}) / 100 * 100)",
    f"FLOOR({P} / 0.1)",
    f"GREATEST({P}, 0) / 3",
    f"GREATEST(0, {P}) / {P}",
    f"{Q} / {P}",
    f"{Q} / GREATEST({P}, 0) / 3",
    f"{P} * 2 / 100",
    f"ABS(-{P}) / {P} / 3",
    f"{P} / ({P} + 0.3)",
    f"GREATEST(CAST({Q} AS FLOAT), 0) / 7",
    f"CASE WHEN {P} > 1 THEN 1 ELSE 2 END / {Q}",
]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("text", SINGLES)
def test_single_precision_stays_as_the_layer_has_it(tmp_path: Path, text: str, engine: str) -> None:
    def price(data: dict[str, Any]) -> None:
        next(f for f in data["fields"] if f["name"] == "UnitPrice")["type"] = "REAL"

    prices = (29, 0.7, 123456.78, 1.1, 100)
    values = ", ".join(f"({q}, {p})" for q, p in zip((29, 3, 7, 1, 57), prices, strict=True))
    lines = (
        f"(SELECT q AS Quantity, CAST(p AS REAL) AS UnitPrice FROM (VALUES {values}) AS v(q, p))"
    )
    lines += " AS invoice_line"

    def of_the_layer(sql: str) -> list[tuple[Any, ...]]:
        return _run(engine, compare.render(compare.bind(sql, {}), engine))

    # a limit just under a value of the layer, so a number that is a little less drops its row
    (first,) = of_the_layer(f"SELECT {text} FROM {lines} WHERE {P} = 29")[0]
    predicate = f"{text} > {float(first) - abs(float(first)) * 1e-9!r}"

    def layer(data: dict[str, Any]) -> None:
        concept = {"id": "dear", "meaning": "x", "required": True, "predicate": predicate}
        data["concepts"].append(concept)
        (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        line["default_filters"] = ["dear"]
        next(m for m in data["measures"] if m["id"] == "revenue")["expression"] = text

    model = _copy(tmp_path, "chinook", layer=layer, invoice_line=price)
    result = dbt.export(model, LAYERS["chinook"])
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    exported = _measures(doc)["revenue"].removeprefix("SUM")
    rows = _run(engine, f"SELECT {P}, {exported} FROM {lines}")
    assert compare.same_rows(rows, of_the_layer(f"SELECT {P}, {text} FROM {lines}"))
    kept = re.sub(r"{{ Dimension\('\w+__(\w+)'\) }}", r"\1", _metrics(doc)["revenue"]["filter"])
    rows = _run(engine, f"SELECT {P} FROM {lines} WHERE {kept}")
    assert compare.same_rows(rows, of_the_layer(f"SELECT {P} FROM {lines} WHERE {predicate}"))


PAGE = Path(__file__).parents[2] / "docs/exporters/round-trip-notes.md"
TO_CENTS = "CAST(CAST(price AS DECIMAL(18, 2)) / quantity AS DECIMAL(38, 10))"
WIDE = [
    "price / quantity",
    "CAST(price AS DOUBLE) / quantity",
    "CAST(price AS DECIMAL(18, 4)) / quantity",
    "CAST(price AS DECIMAL(18, 4)) / CAST(quantity AS DECIMAL(18, 4))",
    "price / CAST(quantity AS DECIMAL(18, 4))",
    *[TO_CENTS] * 3,
    TO_CENTS.replace("(18, 2)", "(18, 4)"),
    TO_CENTS.replace("DECIMAL(18, 2)", "DOUBLE"),
]


def _wide(root: Path, text: str, price: str, quantity: str, limit: str = "28.5") -> list[Any]:
    """The number of a text of the page in the layer and in the export, each with whether a
    filter over the limit keeps the row, for a REAL and a UHUGEINT on DuckDB."""
    text = re.sub(r"\bprice\b", P, re.sub(r"\bquantity\b", Q, text))
    doc = _file(_model(root, f"{text} > {limit}", [("wide", "sum", text)]))
    kept = re.sub(r"{{ Dimension\('\w+__(\w+)'\) }}", r"\1", _metrics(doc)["wide"]["filter"])
    columns = f"CAST({price} AS REAL) AS UnitPrice, CAST({quantity} AS UHUGEINT) AS Quantity"
    rows = f"FROM (SELECT {columns}) AS invoice_line"
    layer = f"SELECT SUM({text}), COUNT(CASE WHEN {text} > {limit} THEN 1 END) {rows}"
    export = f"SELECT {_measures(doc)['wide']}, COUNT(CASE WHEN {kept} THEN 1 END) {rows}"
    layer = compare.render(compare.bind(layer, {}), "duckdb")
    return [*_run("duckdb", layer), *_run("duckdb", export)]


def test_the_page_states_the_numbers_of_a_real_by_a_uhugeint(tmp_path: Path) -> None:
    # the numbers and the forms of the section are read from the page (#349)
    page = PAGE.read_text(encoding="utf-8")
    section = page.split("### A REAL divided by a UHUGEINT on DuckDB\n")[1].split("\n## ")[0]
    row = r"^\| ([\d.]+) \| (\d+) \| `(.+)` \| (\d+) \| (\d+) \| (\d+) \|$"
    stated = re.findall(row, section, re.MULTILINE)
    assert [text for _, _, text, *_ in stated] == [f"FLOOR({text} * 100)" for text in WIDE]
    numbers = {}
    for at, (price, quantity, text, exact, layer, export) in enumerate(stated):
        assert int(exact) == Decimal(price) * 100 // int(quantity), text
        found = _wide(tmp_path / str(at), text, price, quantity)
        assert [value for value, _ in found] == [int(layer), int(export)], (price, quantity, text)
        numbers[price, quantity, text] = found

    ((text, limit, price, quantity),) = re.findall(
        r"filter `(.+) > ([\d.]+)` keeps the row of (\d+) and (\d+) in the layer and drops it in "
        r"the export",
        section,
    )
    found = _wide(tmp_path / "filter", text, price, quantity, limit)
    assert [kept for _, kept in found] == [1, 0]
    assert (price, quantity, text) in numbers

    (same,) = re.findall(r"one number on both sides\*\*, write `(.+?)` in the layer", section)
    ((price, quantity, value),) = re.findall(r"For (\d+) and (\d+) both then give (\d+)", section)
    found = _wide(tmp_path / "same", text.replace("price / quantity", same), price, quantity, limit)
    assert found == [(int(value), 0), (int(value), 0)]

    (safe,) = re.findall(r"and the quotient too: `(.+?)`\. ", section)
    assert safe == TO_CENTS
    (decimals,) = re.findall(r"here (\d+) for cents", section)
    assert f"CAST(price AS DECIMAL(18, {decimals}))" in safe
    (cents,) = re.findall(r"a price such as ([\d.]+) or ([\d.]+) has as a `REAL`", section)
    for price, quantity in (("29", "100"), *((price, "1") for price in cents)):
        (layer, _), (export, _) = numbers[price, quantity, f"FLOOR({safe} * 100)"]
        assert layer == export == Decimal(price) * 100 // int(quantity)
    (zero,) = re.findall(r"A quantity of (\d+) stops this form with an error", section)
    with pytest.raises(duckdb.ConversionException):
        _wide(tmp_path / "zero", safe, "29", zero)
    (divisor,) = re.findall(r"with `(.+?)` the result is NULL", section)
    guarded = safe.replace("quantity", divisor)
    assert _wide(tmp_path / "null", guarded, "29", zero) == [(None, 0), (None, 0)]


ONE_AND = "(SIGN(1) * {})".format


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("a / b / c > 1", f"a / {ONE_AND('b')} / {ONE_AND('c')} > 1"),
        ("a/b>1", f"a/{ONE_AND('b')}>1"),
        ("a / -b * c > 1", f"a / {ONE_AND('-b')} * c > 1"),
        ("a / b::INT + 1 > 1", f"a / {ONE_AND('b::INT')} + 1 > 1"),
        ("a / b NOT IN (1, 2)", f"a / {ONE_AND('b')} NOT IN (1, 2)"),
        ("a / b BETWEEN 1 AND 2", f"a / {ONE_AND('b')} BETWEEN 1 AND 2"),
        ("a / t.end IS NULL", f"a / {ONE_AND('t.end')} IS NULL"),
        ("f(a / b, 'x / y') > 1", f"f(a / {ONE_AND('b')}, 'x / y') > 1"),
        ("a / f(b, c)[1] = 1 OR d", f"a / {ONE_AND('f(b, c)[1]')} = 1 OR d"),
        ("a / b /* c / d */ > 1 -- e / f", f"a / {ONE_AND('b')} /* c / d */ > 1 -- e / f"),
        (
            "a / CASE WHEN b > 1 THEN c / 2 ELSE 3 END > 1",
            f"a / {ONE_AND(f'CASE WHEN b > 1 THEN c / {ONE_AND(2)} ELSE 3 END')} > 1",
        ),
        ("a / CAST(b AS DECIMAL) > c / d", f"a / CAST(b AS DECIMAL) > c / {ONE_AND('d')}"),
        ("CAST(a / b AS FLOAT8) > c", f"CAST(a / {ONE_AND('b')} AS FLOAT8) > c"),
        ("SUBSTRING(a / b FROM 1) > c", f"SUBSTRING(a / {ONE_AND('b')} FROM 1) > c"),
        ("'7' / '2' > c / '2'", "'7' / '2' > c * SIGN(1) / '2'"),
        ("a / (one0 * b) > c / one", f"a / {ONE_AND('(one0 * b)')} > c / {ONE_AND('one')}"),
        ("a / b / '2.5' > c", f"a / {ONE_AND('b')} * SIGN(1) / '2.5' > c"),
    ],
)
def test_the_rest_of_a_filter_keeps_its_text(text: str, written: str) -> None:
    assert dbt._text_with_fractions(text) == written


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    "name", ["factmodel_one", "FACTMODEL_ONE", "factmodel_one_", "sign", "one", "ONE0"]
)
def test_no_name_of_a_field_gets_in_the_way(tmp_path: Path, name: str, engine: str) -> None:
    # the export puts a word of its own into a filter while it reads it, and a field had that name
    _model(tmp_path, DEAR)
    for path in (tmp_path / "chinook").rglob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        path.write_text(re.sub(r"\bQuantity\b", name, text), encoding="utf-8")
    metrics = _metrics(_file(load_model(tmp_path / "chinook")))
    lines = LINES.replace("Quantity", name)
    for metric, value in (("revenue", 12), ("units", 5)):
        text = metrics[metric]["filter"]
        (dimension,) = set(re.findall(r"Dimension\('invoice_line__(\w+)'\)", text)) - {"unitprice"}
        assert dimension.endswith(name.lower().rstrip("_"))
        kept = text.replace(f"{{{{ Dimension('invoice_line__{dimension}') }}}}", name)
        kept = kept.replace("{{ Dimension('invoice_line__unitprice') }}", "UnitPrice")
        amount = f"{name} * UnitPrice" if metric == "revenue" else name
        assert _run(engine, f"SELECT SUM({amount}) FROM {lines} WHERE {kept}") == [(value,)]


def test_a_division_stays_where_it_is(tmp_path: Path) -> None:
    result = dbt.export(_model(tmp_path, DEAR), LAYERS["chinook"])
    _parse(result, "chinook", tmp_path)
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    measures, metrics = _measures(doc), _metrics(doc)
    assert measures["per_price"] == "SUM(Quantity / (SIGN(1) * UnitPrice))"
    assert measures["per_half_price"] == "SUM(Quantity / (SIGN(1) * (UnitPrice / (SIGN(1) * 2))))"
    formula = metrics["revenue_per_avg"]
    assert formula["type"] == "derived"
    assert formula["type_params"]["expr"] == "revenue / (SIGN(1) * (units / (SIGN(1) * lines_n)))"
    line = "{{{{ Dimension('invoice_line__{}') }}}}"
    dear = f"{line.format('quantity')} / (SIGN(1) * {line.format('unitprice')}) > 0.5"
    assert metrics["revenue"]["filter"] == dear


def test_the_text_does_not_depend_on_the_engine_of_the_source(tmp_path: Path) -> None:
    model = _model(tmp_path, DEAR, [("chain", "sum", f"{Q} / {P} / CAST(2 AS DECIMAL)")])
    source = model.entities["invoice_line"].source
    assert source is not None
    found = []
    for engine in ("postgres", "duckdb", "sqlite"):
        model.sources[source] = model.sources[source].model_copy(
            update={"engine": engine, "dialect": None}
        )
        doc = _file(model)
        filters = {name: m.get("filter") for name, m in _metrics(doc).items()}
        formulas = {name: m["type_params"].get("expr") for name, m in _metrics(doc).items()}
        notes = _notes(dbt.export(model, LAYERS["chinook"]), "measure chain:")
        found.append((_measures(doc), formulas, filters, notes))
    assert found[0] == found[1] == found[2]
    assert len(found[0][3]) == 1


@pytest.mark.parametrize(
    ("text", "written"),
    [
        (f"CAST({Q} AS DECIMAL) / {P}", "CAST(Quantity AS DECIMAL) / UnitPrice"),
        (f"{Q} DIV {P}", "CAST(Quantity / UnitPrice AS BIGINT)"),
        (f"{Q} % {P}", "Quantity % UnitPrice"),
        (f"{Q} * {P}", "Quantity * UnitPrice"),
    ],
)
def test_what_needs_no_other_form_keeps_its_text(tmp_path: Path, text: str, written: str) -> None:
    def layer(data: dict[str, Any]) -> None:
        next(m for m in data["measures"] if m["id"] == "revenue")["expression"] = text

    result = dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    assert _measures(doc)["revenue"] == f"SUM({written})"


CHAIN = f"{Q} / {P} / CAST(2 AS DECIMAL)"
WHY = (
    " divides the result of a division by a value cast to a decimal type, and for that form "
    "PostgreSQL and DuckDB can give the layer different numbers, so no text keeps its meaning on "
    "both"
)


@pytest.mark.parametrize(
    ("text", "chain"),
    [
        (CHAIN, CHAIN),
        (f"{Q} / {P} / {P}::NUMERIC(10, 2)", f"{Q} / {P} / CAST({P} AS DECIMAL(10, 2))"),
        (f"{Q} * 3 / {P} / CAST(2 AS DECIMAL)", f"{Q} * 3 / {P} / CAST(2 AS DECIMAL)"),
        (f"{CHAIN} / 3", CHAIN),
        (f"FLOOR(1 + {CHAIN} * 2)", CHAIN),
        (f"CASE WHEN {CHAIN} > 1 THEN 1 ELSE 0 END", CHAIN),
        (f"{Q} / {P} /* a rate */ / CAST(2 AS DECIMAL)", CHAIN),
    ],
)
def test_a_chain_that_ends_in_a_decimal_is_not_exported(
    tmp_path: Path, text: str, chain: str
) -> None:
    more = [("chain", "sum", text), ("ratio", "none", f"{UNITS} / {LINES_N} / {LINES_N}::DECIMAL")]
    more += [("over_chain", "none", f"SUM({text}) * 2")]
    result = dbt.export(_model(tmp_path, more=more), LAYERS["chinook"])
    assert _notes(result, "measure chain:") == [f"measure chain: not exported: {chain}{WHY}"]
    formula = "a formula, not exported: "
    assert _notes(result, "measure over_chain:") == [f"measure over_chain: {formula}{chain}{WHY}"]
    ratio = f"{UNITS} / {LINES_N} / CAST({LINES_N} AS DECIMAL)"
    assert _notes(result, "measure ratio:") == [f"measure ratio: {formula}{ratio}{WHY}"]
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    assert "chain" not in _measures(doc)
    kept = {"revenue", "tracks_bought", "customers_active", "units", "lines_n"}
    assert set(_metrics(doc)) == {*kept, *MEASURES, *FORMULAS}


def test_a_metric_with_such_a_filter_is_not_exported(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        predicates = {"dear": f"{CHAIN} > 0.3", "late": "invoice_line.InvoiceId > 3"}
        for name, predicate in predicates.items():
            concept = {"id": name, "meaning": "x", "required": True, "predicate": predicate}
            data["concepts"].append(concept)
        (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        line["default_filters"] = ["dear", "late"]
        revenue = next(m for m in data["measures"] if m["id"] == "revenue")
        rows = [("every_unit", "sum", Q, "include"), ("doubled", "none", f"{UNITS} * 2", "include")]
        rows += [("tripled", "none", f"SUM({P} * {Q}) * 3", revenue["suppressed"])]
        for name, aggregation, text, suppressed in rows:
            measure = copy.deepcopy(revenue) | {"id": name, "expression": text}
            measure |= {"aggregation": aggregation, "suppressed": suppressed}
            data["measures"].append(measure)

    result = dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])
    _parse(result, "chinook", tmp_path)
    metrics = _metrics(yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"]))
    # one that keeps the rows of the filter has none, so it stays with what reads it
    assert set(metrics) == {"customers_active", "every_unit", "doubled"}
    assert not any("filter" in m for m in metrics.values())
    assert _notes(result, "concept dear:") == [
        f"concept dear: not exported as a filter: {CHAIN}{WHY}"
    ]
    why = "it applies dear, which is not exported as a filter"
    for name in ("revenue", "tracks_bought"):
        assert _notes(result, f"metric {name}:") == [f"metric {name}: not exported: {why}"]
    assert _notes(result, "measure tripled:") == [
        f"measure tripled: a formula, not exported: {why}"
    ]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    ("text", "value"),
    [
        (f"CASE WHEN {Q} / {P} >= AVG({Q} / {P}) OVER () THEN {Q} ELSE 0 END", 3),
        (f"CASE WHEN ROW_NUMBER() OVER (ORDER BY {Q} / {P}) = 1 THEN {P} ELSE 0 END", 5),
        (f"({Q} / {P}) / SUM({Q} / {P}) OVER ()", 1),
    ],
)
def test_a_division_in_a_window_keeps_its_fraction(
    tmp_path: Path, text: str, value: float, engine: str
) -> None:
    # MetricFlow computes the measure of a joined or filtered metric in a subquery
    doc = _file(_model(tmp_path, more=[("windowed", "sum", text)]))
    exported = _measures(doc)["windowed"].removeprefix("SUM")
    sql = f"SELECT SUM(x) FROM (SELECT {{}} AS x FROM {LINES}) AS t"
    _same(engine, sql.format(exported), sql.format(text), value)


def test_a_sign_inside_a_function_reads_no_more(tmp_path: Path) -> None:
    more = [("signed", "sum", f"{Q} / POWER(~{P}, 2)")]
    doc = _file(_model(tmp_path, more=more))
    assert _measures(doc)["signed"] == "SUM(Quantity / (SIGN(1) * (POWER(~UnitPrice, 2))))"


PRICED = "ROUND(CAST({} AS DECIMAL(38, 15)), {})".format


@pytest.mark.parametrize(
    ("x", "digits"),
    [
        (f"{P} / 1.19", 2),
        (f"{P} / 12 * 1.5", 2),
        (f"100 * COALESCE({Q} / {P}, 0)", 0),
        (f"CASE WHEN {Q} / {P} > 1 THEN 1 ELSE 2 END", 1),
        (f"CAST({Q} / {P} AS DOUBLE)", 2),
        (f"CAST({Q} / {P} AS DECIMAL(38, 15)) * 2", 2),
    ],
)
def test_a_rounded_division_is_not_exported(tmp_path: Path, x: str, digits: int) -> None:
    text, ratio = f"ROUND({x}, {digits})", f"{UNITS} / {LINES_N}"
    more = [("price", "sum", f"1 + {text}"), ("over_price", "none", f"SUM(1 + {text}) * 2")]
    more += [
        ("ratio", "none", f"ROUND({ratio}, 2)"),
        ("total", "none", f"ROUND(SUM({Q} / {P}), 2)"),
    ]
    result = dbt.export(_model(tmp_path / "a", more=more), LAYERS["chinook"])
    why = (
        " rounds a division to a number of digits, and PostgreSQL has no such ROUND for double "
        "precision, in which the export divides. To keep it, write the cast in the layer: "
    )
    warning = (
        ". The cast can change how the value is rounded, in the layer as well as in the export"
    )
    note = f"{text}{why}{PRICED(x, digits)}{warning}"
    assert _notes(result, "measure price:") == [f"measure price: not exported: {note}"]
    formula = "a formula, not exported: "
    assert _notes(result, "measure over_price:") == [f"measure over_price: {formula}{note}"]
    note = f"ROUND({ratio}, 2){why}{PRICED(ratio, 2)}{warning}"
    assert _notes(result, "measure ratio:") == [f"measure ratio: {formula}{note}"]
    metrics = _metrics(yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"]))
    assert not {"price", "over_price", "ratio", "total"} & set(metrics)

    result = dbt.export(_model(tmp_path / "b", f"{text} > 0"), LAYERS["chinook"])
    metrics = _metrics(yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"]))
    assert set(metrics) == {"customers_active"}
    (note,) = _notes(result, "concept dear:")
    assert note.endswith(f"{PRICED(x, digits)}{warning}")

    # the form that the note advises is exported
    kept = PRICED(x, digits)
    result = dbt.export(
        _model(tmp_path / "c", f"{kept} > 0", [("price", "sum", kept)]), LAYERS["chinook"]
    )
    assert "price" in _metrics(yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"]))


QUALIFIED = "{}({} / {}, 2)".format


@pytest.mark.parametrize(
    "name",
    ["pg_catalog.round", 'pg_catalog."round"', "main.round", '"pg_catalog".ROUND', "db.main.round"],
)
def test_a_round_written_with_a_schema_is_left_out_like_round(tmp_path: Path, name: str) -> None:
    text = QUALIFIED(name, Q, P)
    advice = f"{name}(CAST({Q} / {P} AS DECIMAL(38, 15)), 2)"
    of_units = f"{QUALIFIED(name, UNITS, LINES_N)} * 2"
    more = [("price", "sum", text), ("over_price", "none", f"SUM({text}) * 2")]
    more += [("ratio", "none", of_units), ("kept", "sum", advice)]
    result = dbt.export(_model(tmp_path / "a", more=more), LAYERS["chinook"])
    why = " rounds a division to a number of digits, and PostgreSQL has no such ROUND"
    said = f"write the cast in the layer: {advice}. The cast can change how the value is rounded"
    for measure in ("price", "over_price"):
        (note,) = _notes(result, f"measure {measure}:")
        assert f"not exported: {text}{why}" in note
        assert said in note
    assert (
        f"not exported: {QUALIFIED(name, UNITS, LINES_N)}{why}"
        in _notes(result, "measure ratio:")[0]
    )
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    assert not {"price", "over_price", "ratio"} & set(_metrics(doc))
    assert _notes(result, "measure kept:") == []
    exported = f"{name}(CAST(Quantity / (SIGN(1) * UnitPrice) AS DECIMAL(38, 15)), 2)"
    assert _measures(doc)["kept"] == f"SUM({exported})"

    result = dbt.export(_model(tmp_path / "b", f"{text} > 0.3"), LAYERS["chinook"])
    metrics = _metrics(yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"]))
    assert set(metrics) == {"customers_active"}
    assert said in _notes(result, "concept dear:")[0]


def test_only_a_round_to_digits_is_left_out(tmp_path: Path) -> None:
    texts = {
        "whole": (f"pg_catalog.round({Q} / {P})", "round(Quantity / (SIGN(1) * UnitPrice))"),
        "cut": (f"pg_catalog.trunc({Q} / {P}, 2)", "trunc(Quantity / (SIGN(1) * UnitPrice), 2)"),
        "apart": (f"pg_catalog.round({Q}, 2) / {P}", "round(Quantity, 2) / (SIGN(1) * UnitPrice)"),
    }
    more = [(name, "sum", text) for name, (text, _) in texts.items()]
    measures = _measures(_file(_model(tmp_path, more=more)))
    for name, (_, written) in texts.items():
        assert measures[name] == f"SUM(pg_catalog.{written})"


@pytest.mark.parametrize("engine", ENGINES)
def test_the_concept_under_applies_keeps_the_fraction(tmp_path: Path, engine: str) -> None:
    model = _copy(tmp_path / "a", "chinook", layer=_dear(DEAR, True))
    metrics = _metrics(_file(model))
    text = metrics["tracks_bought"]["filter"]
    assert "filter" not in metrics["revenue"]
    kept = re.sub(r"{{ Dimension\('invoice_line__(\w+)'\) }}", r"invoice_line.\1", text)
    sql = f"SELECT SUM({Q}) FROM {LINES} WHERE "
    _same(engine, f"{sql}{kept}", f"{sql}{DEAR}", FILTERS[DEAR])

    for i, predicate in enumerate((f"{CHAIN} > 0.3", f"{QUALIFIED('main.round', Q, P)} > 0.3")):
        model = _copy(tmp_path / str(i), "chinook", layer=_dear(predicate, True))
        result = dbt.export(model, LAYERS["chinook"])
        metrics = _metrics(yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"]))
        assert set(metrics) == {"revenue", "customers_active"}
        assert len(_notes(result, "concept dear: not exported as a filter:")) == 1
        assert _notes(result, "metric tracks_bought: not exported:") == [
            "metric tracks_bought: not exported: it applies dear, which is not exported as a filter"
        ]


@pytest.mark.parametrize("applied", [False, True])
@pytest.mark.parametrize(
    ("predicate", "filtered"),
    [
        (f"{Q}+1 = {P};", "{q}+1 = {p}"),
        (f"{P} = {Q}-1; -- note", "{p} = {q}-1"),
        (f"-{Q} = {P} ;", "-{q} = {p}"),
        (f"{Q}/1.5::NUMERIC = {P};", "{q}/1.5::NUMERIC = {p}"),
        (f"{Q}/2 = {P};", "{q}/(SIGN(1) * 2) = {p}"),
        (f"{Q} = {P}", "{q} = {p}"),
        (f"{Q} / 2 = {P}", "{q} / (SIGN(1) * 2) = {p}"),
        (f"{Q}/2 = {P}", "{{{{ Dimension('invoice_line__quantity_2') }}}} = {p}"),
    ],
)
def test_a_semicolon_does_not_change_how_a_predicate_is_read(
    tmp_path: Path, predicate: str, filtered: str, applied: bool
) -> None:
    """Without it the first ones would be equalities of two fields, one named ``Quantity+1``. The
    last one is such an equality, so the model declares the field that it names."""

    def line(data: dict[str, Any]) -> None:
        if predicate == f"{Q}/2 = {P}":
            data["fields"].append(data["fields"][-1] | {"name": "Quantity/2"})

    model = _copy(tmp_path, "chinook", layer=_dear(predicate, applied), invoice_line=line)
    metrics = _metrics(_file(model))
    q, p = (f"{{{{ Dimension('invoice_line__{name}') }}}}" for name in ("quantity", "unitprice"))
    assert metrics["tracks_bought"]["filter"] == filtered.format(q=q, p=p)


def test_a_division_in_a_filter_of_two_statements_is_not_rewritten(tmp_path: Path) -> None:
    """The filter is left out as it is not one condition, not for its division."""
    model = _copy(tmp_path, "chinook", layer=_dear(f"{Q} / {P} > 1; {Q} > 2", False))
    assert all("filter" not in metric for metric in _metrics(_file(model)).values())
    result = dbt.export(model, LAYERS["chinook"])
    assert "SIGN" not in result.files[f"{LAYERS['chinook']}.yml"]
    assert [w for w in result.warnings if "not exported as a filter" in w] == []
    assert len([w for w in result.warnings if "it is not one condition" in w]) == 2


@pytest.mark.parametrize(
    ("text", "advice"),
    [
        (f"ROUND(TRY_CAST({Q} / {P} AS DECIMAL(9, 4)), 2)", PRICED(f"{Q} / {P}", 2)),
        (f"ROUND(TRY_CAST({Q} / {P} AS INT), 2)", PRICED(f"TRY_CAST({Q} / {P} AS INT)", 2)),
        (
            f"ROUND(SAFE_DIVIDE({Q}, {P}), 2)",
            PRICED(f"CASE WHEN {P} <> 0 THEN {Q} / {P} ELSE NULL END", 2),
        ),
        (f"ROUND(ROUND({Q} / {P}, 2) * 2, 1)", PRICED(PRICED(f"{Q} / {P}", 2) + " * 2", 1)),
    ],
)
def test_the_advice_of_the_note_is_enough(tmp_path: Path, text: str, advice: str) -> None:
    notes = []
    for i, expression in enumerate((text, advice)):
        model = _model(tmp_path / str(i), more=[("price", "sum", expression)])
        notes.append(_notes(dbt.export(model, LAYERS["chinook"]), "measure price:"))
    assert f"write the cast in the layer: {advice}. The cast" in notes[0][0]
    assert notes[1] == []


def test_a_chain_inside_such_a_cast_is_not_exported(tmp_path: Path) -> None:
    more = [("price", "sum", PRICED(CHAIN, 2))]
    result = dbt.export(_model(tmp_path, more=more), LAYERS["chinook"])
    assert _notes(result, "measure price:") == [f"measure price: not exported: {CHAIN}{WHY}"]


@pytest.mark.parametrize("engine", ENGINES)
def test_the_cast_that_the_note_advises_can_change_the_rounded_number(engine: str) -> None:
    lines = "(SELECT CAST(14.50 AS DECIMAL(18, 2)) AS p) AS t"
    found = []
    for text in ("p / 100", "CAST(p / 100 AS DECIMAL(38, 15))"):
        sql = compare.render(compare.bind(f"SELECT ROUND({text}, 2) FROM {lines}", {}), engine)
        found.append(float(_run(engine, sql)[0][0]))
    assert found == [0.14 if engine == "duckdb" else 0.15, 0.15]


@pytest.mark.parametrize(
    ("text", "side"),
    [
        (f"{Q} / ~{P} + 1", f"~{P}"),
        (f"~{Q} / {P}", f"~{Q}"),
        (f"{Q} * ~{P} / 2", f"~{P}"),
        (f"{Q} / -~{P}", f"~{P}"),
        (f"{Q} / @2 + 1", "@2"),
    ],
)
def test_a_side_whose_sign_reads_more_is_not_exported(tmp_path: Path, text: str, side: str) -> None:
    more = [("signed", "sum", text)]
    result = dbt.export(_model(tmp_path / "c", more=more), LAYERS["chinook"])
    assert _notes(result, "measure signed:")[0].endswith(f"write ({side})")
    result = dbt.export(_model(tmp_path, f"{text} > 0"), LAYERS["chinook"])
    (note,) = _notes(result, "concept dear:")
    assert note.endswith(f"an engine can read more than that after its sign; write ({side})")
    apart = text.replace(side, f"({side})")
    result = dbt.export(_model(tmp_path / "b", f"{apart} > 0"), LAYERS["chinook"])
    assert _notes(result, "concept dear:") == []


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("SAFE_DIVIDE(a, b + 1)", "SAFE_DIVIDE(a, SIGN(1) * (b + 1))"),
        ("SAFE_DIVIDE(a + 1, '2.5')", "SAFE_DIVIDE((a + 1) * SIGN(1), '2.5')"),
    ],
)
def test_an_argument_of_safe_divide_is_closed(text: str, written: str) -> None:
    result = dbt._with_fractions(sqlglot.parse_one(text))
    values = "(SELECT 7 AS a, 3 AS b) AS t"
    found = duckdb.execute(
        f"SELECT {result.sql()}, {sqlglot.parse_one(written).sql()} FROM {values}"
    )
    row = found.fetchone()
    assert row is not None
    assert row[0] == row[1] == pytest.approx(1.75 if "b" in text else 3.2)


def test_a_filter_with_a_divisor_that_has_no_clear_end_is_not_exported(tmp_path: Path) -> None:
    result = dbt.export(_model(tmp_path, f"{Q} / NOT {P}"), LAYERS["chinook"])
    metrics = _metrics(yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"]))
    assert set(metrics) == {"customers_active"}
    assert _notes(result, "concept dear:") == [
        "concept dear: not exported as a filter: the export does not find where a divisor in it "
        "ends, and PostgreSQL would drop the fraction; write parentheses around each division and "
        "around its divisor"
    ]


def test_an_export_with_no_measure_left_is_read_by_dbt(tmp_path: Path) -> None:
    model = _model(tmp_path, f"{CHAIN} > 0.3")
    result = dbt.export(model, LAYERS["chinook"])
    _parse(result, "chinook", tmp_path)
    metrics = _metrics(yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"]))
    assert set(metrics) == {"customers_active"}
