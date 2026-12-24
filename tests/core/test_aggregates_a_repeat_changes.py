"""Which aggregates of a formula a repeated row changes (D-029, item 2; D-060, item 10).

``fan_out.changed_by_a_repeat`` reads the text. Here DuckDB judges it: each aggregate is run on
five rows, and on the same rows with the first twice, the second three times and so on. The rule
says "changed" for exactly the aggregates whose value differs.
"""

import importlib.util

import pytest
import sqlglot
from sqlglot import exp

from factmodel.core.fan_out import changed_by_a_repeat

needs_duckdb = pytest.mark.skipif(
    importlib.util.find_spec("duckdb") is None, reason="duckdb not installed"
)
ROWS = "(VALUES (1, 10, TRUE, 'a'), (2, 20, FALSE, 'b'), (3, 40, TRUE, 'c'), (4, 80, FALSE, 'd')"
ROWS += ", (5, 160, TRUE, 'b')) AS t(k, x, flag, name)"
REPEATED = f"{ROWS} JOIN range(1, 7) AS r(n) ON r.n <= t.k + 1"

SAME = [
    "MIN(x)",
    "MAX(x)",
    "MIN_BY(name, x)",
    "MAX_BY(name, x)",
    "ANY_VALUE(1)",
    "BOOL_AND(flag)",
    "BOOL_OR(flag)",
    "APPROX_COUNT_DISTINCT(x)",
    "COUNT(DISTINCT x)",
    "SUM(DISTINCT x)",
    "AVG(DISTINCT x)",
    "STRING_AGG(DISTINCT name, ',' ORDER BY name)",
    "ARRAY_AGG(DISTINCT x ORDER BY x)",
    "MAX(x) FILTER (WHERE flag)",
    "MAX(x) - MIN(x)",
]
CHANGED = [
    "SUM(x)",
    "COUNT(x)",
    "COUNT(*)",
    "AVG(x)",
    "COUNT_IF(flag)",
    "MEDIAN(x)",
    "STDDEV(x)",
    "VAR_POP(x)",
    "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x)",
    "STRING_AGG(name, ',' ORDER BY name)",
    "ARRAY_AGG(x ORDER BY x)",
    "MAX_BY(name, x, 2)",
    "SUM(x) FILTER (WHERE flag)",
    "MAX(x) / SUM(x)",
]


def _changed(text: str) -> bool:
    nodes = sqlglot.parse_one(text).find_all(exp.AggFunc, exp.Anonymous)
    return any(changed_by_a_repeat(n) for n in nodes)


@needs_duckdb
@pytest.mark.parametrize("text", SAME + CHANGED)
def test_the_rule_says_what_the_engine_gives(text: str) -> None:
    import duckdb

    with duckdb.connect() as conn:
        once, again = (
            conn.execute(f"SELECT {text} FROM {source}").fetchall() for source in (ROWS, REPEATED)
        )
    assert (once != again) is (text in CHANGED)
    assert _changed(text) is (text in CHANGED)


@pytest.mark.parametrize(
    ("text", "changed"),
    [
        ("TOTAL(x)", True),
        ("total(x)", True),
        ("TOTAL(DISTINCT x)", False),
        ("LOGICAL_OR(flag)", False),
        ("LOGICAL_AND(flag)", False),
        ("ANY_VALUE(name)", False),
        ("HLL(x)", False),
        ("COUNT(DISTINCT x, name)", False),
        ("ARRAY_AGG(DISTINCT name ORDER BY name LIMIT 3)", False),
        ("STRING_AGG(DISTINCT name, ',') WITHIN GROUP (ORDER BY name)", False),
        ("STRING_AGG(name, ',') WITHIN GROUP (ORDER BY name)", True),
        ("COALESCE(x, 0)", False),
        # not known to the reader as an aggregate, so not seen: a limit D-060 names
        ("PRODUCT(x)", False),
        ("QUANTILE_CONT(x, 0.5)", False),
        ("OUR_OWN_SUM(x)", False),
    ],
)
def test_names_of_other_dialects(text: str, changed: bool) -> None:
    assert _changed(text) is changed
