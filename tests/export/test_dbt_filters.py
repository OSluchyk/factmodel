"""The filter of a metric in the dbt export keeps the rows that every default filter keeps (#236).

The filters are applied to rows in DuckDB, each by itself and as the export joins them.
"""

import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml

from factmodel.export import dbt
from tests.export.test_dbt_joins import _copy, _parse
from tests.export.test_export import LAYERS

DEAR = "invoice_line.Quantity > 4 OR invoice_line.UnitPrice > 3"
LATE = "invoice_line.InvoiceId > 3"
ROWS = "SELECT * FROM range(1, 7) a(Quantity), range(1, 7) b(UnitPrice), range(1, 7) c(InvoiceId)"


def _filter(tmp_path: Path, predicates: list[str]) -> str:
    """The filter of the metric ``revenue`` of Chinook under these default filters."""

    def layer(data: dict[str, Any]) -> None:
        ids = [f"rule-{i}" for i in range(len(predicates))]
        for name, predicate in zip(ids, predicates, strict=True):
            concept = {"id": name, "meaning": "x", "predicate": predicate, "required": True}
            data["concepts"].append(concept)
        (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        line["default_filters"] = ids

    result = dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])
    _parse(result, "chinook", tmp_path)
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    text: str = next(m["filter"] for m in doc["metrics"] if m["name"] == "revenue")
    return re.sub(r"{{ Dimension\('invoice_line__(\w+)'\) }}", r"invoice_line.\1", text)


def _kept(condition: str) -> set[tuple[int, ...]]:
    sql = f"SELECT * FROM ({ROWS}) invoice_line WHERE ({condition}\n)"
    return set(duckdb.execute(sql).fetchall())


@pytest.mark.parametrize(
    "predicates",
    [
        [DEAR, LATE],  # 37 for 22 in MetricFlow
        [LATE, DEAR],
        [DEAR, "invoice_line.InvoiceId > 3 OR invoice_line.Quantity = 1", "NOT " + DEAR],
        [f"{DEAR} -- a dear line", LATE],  # the comment took the next filter with it
        [LATE, f"{DEAR} -- a dear line"],
        [f"{DEAR} /* a dear line */", LATE],
        ["invoice_line.Quantity BETWEEN 2 AND 4", LATE],
    ],
)
def test_a_metric_keeps_the_rows_that_every_filter_keeps(
    tmp_path: Path, predicates: list[str]
) -> None:
    every = set.intersection(*(_kept(p) for p in predicates))
    assert 0 < len(every) < 216
    assert _kept(_filter(tmp_path, predicates)) == every


@pytest.mark.parametrize("predicate", [DEAR, LATE, f"{DEAR} -- a dear line"])
def test_one_filter_keeps_its_text(tmp_path: Path, predicate: str) -> None:
    text = _filter(tmp_path, [predicate])
    assert text.lower() == predicate.lower()


def test_several_filters_have_parentheses_each(tmp_path: Path) -> None:
    assert _filter(tmp_path, [DEAR, LATE]).lower() == f"({DEAR}) AND ({LATE})".lower()
