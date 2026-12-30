"""``SAFE_DIVIDE`` in a default filter of the dbt export.

PostgreSQL and DuckDB have no function of that name. The filter goes into the file as it is
written, so the call has to become the ``CASE`` that it stands for. Here the exported filter runs
as SQL over whole numbers, one divisor of them zero, and is compared with the layer and with the
sums beside the predicate.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel.equivalence import compare
from factmodel.export import dbt
from tests.export.test_dbt_divisions import ENGINES, P, Q, _run
from tests.export.test_dbt_joins import _copy
from tests.export.test_export import LAYERS

LINES = (
    "(SELECT 1 AS InvoiceLineId, 2 AS Quantity, 3 AS UnitPrice UNION ALL SELECT 2, 3, 2 "
    "UNION ALL SELECT 3, 2, 5 UNION ALL SELECT 4, 4, 0) AS invoice_line"
)
DEAR = f"SAFE_DIVIDE({Q}, {P}) > 0.5"
GROUPED = f"SAFE_DIVIDE({Q} + 1, {P} - 2) > 0.5"
# the predicate, SUM(Quantity) and SUM(Quantity * UnitPrice) of the rows it keeps
FILTERS: dict[str, tuple[int, int]] = {
    DEAR: (5, 12),
    GROUPED: (4, 16),
    f"safe_divide ( {Q}, {P} ) > 0.5": (5, 12),
    f"NOT SAFE_DIVIDE({Q}, {P}) > 0.5": (2, 10),
    f"SAFE_DIVIDE({Q}, {P}) IS NULL": (4, 0),
    f"1 - SAFE_DIVIDE({Q}, {P}) * 2 < 0": (5, 12),
    f"SAFE_DIVIDE(SAFE_DIVIDE({Q}, {P}), SAFE_DIVIDE({P}, {Q})) > 0.2": (5, 12),
    f"SAFE_DIVIDE({Q}, {P}) > 0.5 AND SAFE_DIVIDE({P}, {Q}) > 1": (2, 6),
    f"SAFE_DIVIDE(COALESCE({Q}, 0), GREATEST({P}, 1)) > 1": (7, 6),
    f"SAFE_DIVIDE({Q} / 2, {P}) > 0.25": (5, 12),
    f"SAFE_DIVIDE(CAST({Q} AS DECIMAL(10, 2)), {P}) > 0.5": (5, 12),
    f"SAFE_DIVIDE({Q}, -- the units, sold\n {P} -- the price\n) > 0.5": (5, 12),
    f"SAFE_DIVIDE(CAST({Q} AS DECIMAL(10, 2)) -- the units\n, {P}) > 0.5": (5, 12),
    f"SAFE_DIVIDE(CASE WHEN {Q} > 2 THEN {Q} ELSE 0 END, {P}) > 0.5": (3, 6),
    f"10 / SAFE_DIVIDE({Q}, {P}) > 10": (4, 16),
    f"SAFE_DIVIDE({Q}, '2') > 1": (7, 6),
    f'"SAFE_DIVIDE"({Q}, {P}) > 0.5;': (5, 12),
    f"SAFE_DIVIDE({Q}, {P})IS NULL": (4, 0),
    f'{Q} > 0 AND"SAFE_DIVIDE"({Q}, {P}) IS NOT NULL': (7, 22),
    f"SAFE_DIVIDE({Q}, .5) > 5": (7, 6),
    f"""SAFE_DIVIDE({Q}, {P}) > 0.5 AND CAST('{{"a": "x"}}' AS JSON) ->> 'a' = 'x'""": (5, 12),
    f"SAFE_DIVIDE({Q}, {P}) > 0.5 AND CAST({Q} AS NUMERIC) > 2": (3, 6),
    f"SAFE_DIVIDE({Q}, {P}) > 0.5 AND [4, 5, 6][{Q}] IS NOT NULL".replace(
        "[4, 5, 6]", "(ARRAY[4, 5, 6])"
    ): (5, 12),
    f"SAFE_DIVIDE({Q}, {P},) > 0.5": (5, 12),
    f"SAFE_DIVIDE({Q}, {P}) > 0.5 AND 'SAFE_DIVIDE(1, 2)' <> ','": (5, 12),
}


def _exported(tmp_path: Path, predicate: str) -> tuple[dict[str, str], str]:
    """The filter of each metric that has one, under a default filter of Chinook, and the notes."""

    def layer(data: dict[str, Any]) -> None:
        concept = {"id": "dear", "meaning": "x", "required": True, "predicate": predicate}
        data["concepts"].append(concept)
        (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        line["default_filters"] = ["dear"]

    result = dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    return {m["name"]: m["filter"] for m in doc["metrics"] if "filter" in m}, "\n".join(
        result.warnings
    )


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("predicate", FILTERS)
def test_the_filter_keeps_the_rows_of_the_layer(
    tmp_path: Path, predicate: str, engine: str
) -> None:
    filters, notes = _exported(tmp_path, predicate)
    assert set(filters) == {"revenue", "tracks_bought"}
    assert notes == ""
    sql = f"SELECT SUM({Q}), SUM({Q} * {P}) FROM {LINES} WHERE "
    layer = _run(engine, compare.render(compare.bind(f"{sql}{predicate}", {}), engine))
    assert layer == [FILTERS[predicate]]
    for text in filters.values():
        assert "Dimension" in text
        kept = re.sub(r"{{ Dimension\('invoice_line__(\w+)'\) }}", r"invoice_line.\1", text)
        assert _run(engine, f"{sql}{kept}") == layer


@pytest.mark.parametrize(
    ("predicate", "written"),
    [
        (DEAR, "CASE WHEN {p} <> 0 THEN {q} / (SIGN(1) * {p}) ELSE NULL END > 0.5"),
        (
            GROUPED,
            "CASE WHEN ({p} - 2) <> 0 THEN ({q} + 1) / (SIGN(1) * ({p} - 2)) ELSE NULL END > 0.5",
        ),
        (
            f"SAFE_DIVIDE(CAST({Q} AS DECIMAL), {P}) > 0.5",
            "CASE WHEN {p} <> 0 THEN CAST({q} AS DECIMAL) / {p} ELSE NULL END > 0.5",
        ),
        (f"{Q}  <>  1 -- not SAFE_DIVIDE(1, 2)", "{q}  <>  1 -- not SAFE_DIVIDE(1, 2)"),
    ],
)
def test_only_the_call_gets_another_text(tmp_path: Path, predicate: str, written: str) -> None:
    line = "{{{{ Dimension('invoice_line__{}') }}}}"
    text = written.format(q=line.format("quantity"), p=line.format("unitprice"))
    assert _exported(tmp_path, predicate)[0] == {"revenue": text, "tracks_bought": text}


@pytest.mark.parametrize("second", [f"{P} ORDER BY {P}", f"{P}, /* none */"])
def test_a_call_whose_arguments_are_not_found_is_left_out_with_a_note(
    tmp_path: Path, second: str
) -> None:
    filters, notes = _exported(tmp_path, f"SAFE_DIVIDE({Q}, {second}) > 0.5")
    assert filters == {}
    assert "concept dear: not exported as a filter: the export does not find the two" in notes
    for metric in ("revenue", "tracks_bought"):
        assert f"metric {metric}: not exported: it applies dear, which is not exported" in notes


def test_a_function_of_a_schema_with_that_name_keeps_its_text(tmp_path: Path) -> None:
    text = f"dbo.SAFE_DIVIDE({Q}, {P}) > 0.5 AND SAFE_DIVIDE({Q}, {P}) > 0.5"
    filters, _ = _exported(tmp_path, text)
    assert set(filters) == {"revenue", "tracks_bought"}
    for kept in filters.values():
        assert kept.startswith("dbo.SAFE_DIVIDE({{ Dimension(")
        assert " AND CASE WHEN {{ Dimension(" in kept


@pytest.mark.parametrize(
    ("call", "written"),
    [
        (
            "SAFE_DIVIDE(e.end, e.case)",
            "CASE WHEN e.case <> 0 THEN e.end / (SIGN(1) * e.case) ELSE NULL END",
        ),
        (
            "SAFE_DIVIDE(CASE WHEN e.end > 1 THEN 1 ELSE 2 END, e.x)",
            "CASE WHEN e.x <> 0 THEN (CASE WHEN e.end > 1 THEN 1 ELSE 2 END) / (SIGN(1) * e.x) "
            "ELSE NULL END",
        ),
        (
            "e.row IS NOT NULL AND SAFE_DIVIDE(desc.x, kill.y)",
            "e.row IS NOT NULL AND CASE WHEN kill.y <> 0 THEN desc.x / (SIGN(1) * kill.y) "
            "ELSE NULL END",
        ),
        (
            "SAFE_DIVIDE((safe_divide.y + 1), e.safe_divide)",
            "CASE WHEN e.safe_divide <> 0 THEN (safe_divide.y + 1) / (SIGN(1) * e.safe_divide) "
            "ELSE NULL END",
        ),
    ],
)
def test_a_name_may_be_a_keyword(call: str, written: str) -> None:
    assert dbt._condition(f"{call} > 1") == f"{written} > 1"


@pytest.mark.parametrize(
    ("beside", "engine"),
    [
        (f"{Q} ^ 2 = 0", "PostgreSQL"),
        ("(ARRAY[1, 2])[1] = 2", "PostgreSQL"),
        (f"CONCAT('a', NULLIF({Q}, 2)) IS NOT NULL", "PostgreSQL"),
        (f"REGEXP_REPLACE('b1b', 'b', '') = CAST({Q} AS TEXT)", "PostgreSQL"),
        (f"{Q} = 2 IS FALSE", "PostgreSQL"),
        (f"(NULLIF({Q}, 2), 1) IS NOT NULL", "PostgreSQL"),
        (f"ROW(NULLIF({Q}, 2), 1) IS NOT NULL", "PostgreSQL"),
        ("""CAST('{"a": {"b": 2}}' AS JSON) ->> 'a.b' = '2'""", "PostgreSQL"),
        (f"{Q} DIV 2 = 1", "PostgreSQL"),
        ("REGEXP_EXTRACT('a1', '[a-z]([0-9])', 1) = '1'", "DuckDB"),
    ],
)
def test_a_filter_that_an_engine_reads_in_another_way_is_left_out(
    tmp_path: Path, beside: str, engine: str
) -> None:
    """With the call as it was the filter ran nowhere. Now it would run and keep other rows."""
    filters, notes = _exported(tmp_path, f"{DEAR} AND {beside}")
    assert filters == {}
    assert f"a filter: {engine} reads its text in another way than the layer" in notes
