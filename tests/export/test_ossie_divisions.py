"""Run the expressions of the draft Ossie export on their named engines."""

from dataclasses import replace
from fractions import Fraction
from math import prod

import pytest
import yaml

from factmodel.equivalence import compare
from factmodel.export import ossie
from factmodel.model.loader import load_model
from tests import engines
from tests.export.test_export import LAYERS, ROOT

LAYER = LAYERS["chinook"]
Q, P, T = "invoice_line.Quantity", "invoice_line.UnitPrice", "invoice_line.TrackId"
D = f"CAST({P} AS DECIMAL(10, 2))"
LINES = (
    "(SELECT 2 AS Quantity, 3 AS UnitPrice, 2 AS TrackId "
    "UNION ALL SELECT 3, 2, 2 UNION ALL SELECT 2, 5, 2) AS invoice_line"
)
CHAINS = {
    "decimal_end": ("sum", f"{Q} / 2 / {D}"),
    "double_end": ("sum", f"{Q} / 2 / CAST({P} AS DOUBLE)"),
    "field_divisor": ("sum", f"{Q} / 2 / {T} / {D}"),
    "aggregates": ("none", f"SUM({Q}) / COUNT({P}) / CAST(MAX({P}) AS DECIMAL(10, 2))"),
    "one_more": ("sum", f"{Q} / 2 / {D} / 3"),
    "product": ("sum", f"{Q} * 1 / 2 / {D}"),
    "condition": ("sum", f"CASE WHEN {Q} / 2 / {D} > 0.6 THEN 1 ELSE 0 END"),
    "negative": ("sum", f"-{Q} / 2 / {D}"),
    "null_divisor": ("sum", f"{Q} / NULLIF({T}, 2) / {D}"),
    "nested": ("sum", f"({Q} / 2 / {D}) * 3 / 2 / {D}"),
    "by_text": ("sum", f"{Q} / '2' / {D}"),
    "two_chains": ("sum", f"{Q} / 2 / {D} * 3 - {P} / {T} / CAST(2 AS DOUBLE)"),
}
CONTROLS = {
    "in_parentheses": ("sum", f"({Q} / 2) / {D}"),
    "once": ("sum", f"{Q} / 2"),
    "plain": ("sum", f"{Q} / 2 / {P}"),
    "literal": ("sum", f"{Q} / 2 / 1.5"),
    "cast_first": ("sum", f"{Q} / {D} / 2"),
    "times": ("sum", f"{Q} / 2 * {D}"),
    "wage": ("none", f"SUM({Q}) / SUM(({Q} + {P} + {T}) / 3.0) / 13"),
    "remainder": ("sum", f"{Q} % 2"),
    "difference": ("sum", f"{Q} * {P} - {T}"),
}
# Both thresholds are just above the exact value. Rounding at each division can
# put the result above the threshold. Comparing tiny numbers by D-030 alone misses zero.
# fmt: off
LONG = [
    (
        [9892, 9999, 9987, 9984, 9857, 9877, 9870, 9808, 9999, 9999,
         9994, 9891, 9962, 9928, 9989, 9942, 9908, 9988, 9994, 9956],
        205,
        "DOUBLE",
        "5.491061673741293e-79",
    ),
    (
        [9823, 9824, 9894, 9802, 9974, 9988, 9916, 9973, 9956, 9914, 9892, 9983,
         9963, 9962, 9966, 9884, 9894, 9998, 9963, 9774, 9916, 9891, 9846],
        1,
        "DECIMAL(10, 2)",
        "0." + "0" * 87 + "122366000957280126",
    ),
]
# fmt: on


@pytest.fixture(scope="module", params=engines.ENGINES)
def engine(request: pytest.FixtureRequest) -> str:
    if request.param == "postgres" and not engines.PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    return request.param


def _metrics(engine: str, expressions: dict[str, tuple[str, str]]) -> dict[str, str]:
    model = load_model(ROOT / "examples" / "chinook")
    sources = {k: s.model_copy(update={"engine": engine}) for k, s in model.sources.items()}
    layer = model.layers[LAYER]
    assert layer.measures
    revenue = next(m for m in layer.measures if m.id == "revenue")
    measures = list(layer.measures)
    for name, (aggregation, sql) in expressions.items():
        changes = {"id": name, "aggregation": aggregation, "expression": sql}
        measures.append(revenue.model_copy(update=changes))
    layer = layer.model_copy(update={"measures": measures})
    result = ossie.export(
        replace(model, sources=sources, layers={LAYER: layer}), LAYER, "0.2.0.dev0"
    )
    doc = yaml.safe_load(result.files[f"{LAYER}.ossie.yaml"])
    metrics = {}
    for metric in doc["metrics"]:
        (entry,) = metric["expression"]["dialects"]
        assert entry["dialect"] == engine
        metrics[metric["name"]] = entry["expression"]
    assert set(metrics) == {m.id for m in measures}
    return metrics


@pytest.fixture(scope="module")
def written(engine: str) -> dict[str, str]:
    return _metrics(engine, CHAINS | CONTROLS)


@pytest.mark.parametrize("name", CHAINS | CONTROLS)
def test_export_matches_the_layer(engine: str, written: dict[str, str], name: str) -> None:
    aggregation, expression = (CHAINS | CONTROLS)[name]
    sql = f"SUM({expression})" if aggregation == "sum" else expression
    layer = compare.render(compare.bind(f"SELECT {sql} FROM {LINES}", {}), "duckdb")
    expected = engines.run("duckdb", layer)
    actual = engines.run(engine, f"SELECT {written[name]} FROM {LINES}")
    assert isinstance(actual, list) and isinstance(expected, list)
    assert compare.same_rows(expected, actual)
    if name == "condition":
        assert actual == [(1,)]
    if name == "decimal_end":
        grouped = engines.run(engine, f"SELECT {written['in_parentheses']} FROM {LINES}")
        assert isinstance(grouped, list) and compare.same_rows(actual, grouped)


@pytest.mark.parametrize(("divisors", "last", "kind", "threshold"), LONG)
def test_long_chain(engine: str, divisors: list[int], last: int, kind: str, threshold: str) -> None:
    chain = Q + " / " + " / ".join(map(str, divisors)) + f" / CAST({last} AS {kind})"
    written = _metrics(
        engine,
        {
            "ratio": ("sum", chain),
            "above": (
                "sum",
                f"CASE WHEN {chain} > CAST('{threshold}' AS DOUBLE) THEN 1 ELSE 0 END",
            ),
        },
    )
    rows = engines.run(
        engine,
        f"SELECT {written['ratio']}, {written['above']} "
        "FROM (SELECT 10001 AS Quantity) AS invoice_line",
    )
    assert isinstance(rows, list)
    ((value, above),) = rows
    assert above == 0
    exact = Fraction(10001, prod(divisors) * last)
    assert abs(Fraction(value) / exact - 1) <= Fraction(1, 10**15)


@pytest.mark.parametrize("extra", ["", " / 1" * 9])
def test_two_real_fields_keep_their_precision(engine: str, extra: str) -> None:
    written = _metrics(
        engine,
        {
            "above": (
                "sum",
                f"CASE WHEN {Q} / {T}{extra} / {D} > CAST(333.33334 AS DOUBLE) THEN 1 ELSE 0 END",
            )
        },
    )
    rows = engines.run(
        engine,
        f"SELECT {written['above']} FROM (SELECT CAST(1000 AS REAL) AS Quantity, "
        "CAST(3 AS REAL) AS TrackId, 1 AS UnitPrice) AS invoice_line",
    )
    assert rows == [(0 if engine == "sqlite" else 1,)]


def test_postgres_keeps_the_signatures_of_round_and_remainder() -> None:
    if not engines.PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    written = _metrics(
        "postgres",
        {"rounded": ("sum", f"ROUND({Q} / 2 / {D}, 2)"), "modulo": ("sum", f"({Q} / 2 / {D}) % 2")},
    )
    rows = engines.run("postgres", f"SELECT {written['rounded']}, {written['modulo']} FROM {LINES}")
    assert isinstance(rows, list) and compare.same_rows(rows, [(1.28, 1.2833333333333332)])


def test_sqlite_bigdecimal_can_still_hold_a_whole_number() -> None:
    written = _metrics("sqlite", {"by_price": ("sum", f"CAST({Q} AS BIGDECIMAL) / 2 / {D}")})
    rows = engines.run("sqlite", f"SELECT {written['by_price']} FROM {LINES}")
    assert isinstance(rows, list) and compare.same_rows(rows, [(1.2833333333333332,)])


@pytest.mark.parametrize("extra", ["", " / 1" * 8])
def test_postgres_divides_two_money_fields_in_their_own_type(extra: str) -> None:
    if not engines.PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    written = _metrics("postgres", {"ratio": ("sum", f"{Q} / {T}{extra} / {D}")})
    rows = engines.run(
        "postgres",
        f"SELECT {written['ratio']} FROM (SELECT CAST(5 AS MONEY) AS Quantity, "
        "CAST(2 AS MONEY) AS TrackId, 1 AS UnitPrice) AS invoice_line",
    )
    assert rows == [(2.5,)]


@pytest.mark.parametrize(
    ("quantity", "divisors", "cut"),
    [
        (7, [5, 5, 123, 9, 33, 111, 135, 63, 135, 65, 63, 133], "1.1042308042323720e-19"),
        (1, [447] * 76, "3.772491257264507e-202"),
    ],
)
def test_a_double_divisor_before_the_end_of_the_chain(
    engine: str, quantity: int, divisors: list[int], cut: str
) -> None:
    terms = list(map(str, divisors))
    terms[2] = f"CAST({terms[2]} AS DOUBLE)"
    chain = Q + " / " + " / ".join(terms)
    threshold = f"CAST('{cut}' AS DOUBLE)"
    written = _metrics(
        engine,
        {
            "ratio": ("sum", chain),
            "above": ("sum", f"CASE WHEN {chain} > {threshold} THEN 1 ELSE 0 END"),
        },
    )
    rows = engines.run(
        engine,
        f"SELECT {written['ratio']}, {written['above']} "
        f"FROM (SELECT {quantity} AS Quantity) AS invoice_line",
    )
    assert isinstance(rows, list)
    ((value, above),) = rows
    assert above == 0
    assert abs(Fraction(value) / Fraction(quantity, prod(divisors)) - 1) <= Fraction(1, 10**15)


def test_grouped_chains_do_not_repeat_the_inner_divisions() -> None:
    text = Q
    for _ in range(5):
        text = f"({text} / 2 / {D})"
    sql = _metrics("postgres", {"nested": ("sum", text)})["nested"]
    assert sql.count(Q) <= 3


def test_a_product_carries_the_first_fraction() -> None:
    text = Q + f" / 2 / {D} * 4" * 5
    sql = _metrics("postgres", {"product": ("sum", text)})["product"]
    assert sql.count(Q) <= 3


def test_postgres_reaches_the_last_cast_without_a_range_error() -> None:
    if not engines.PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    written = _metrics(
        "postgres",
        {
            "tiny": ("sum", f"{Q} / 2" + " / 9999" * 81 + " / CAST(1 AS DOUBLE)"),
            "large": ("sum", f"{Q} / 2 / 1e-310 / 1e300 / CAST(1 AS DOUBLE)"),
            "exponent": ("sum", f"{Q} / 2 / 1e170 / 1e170 / CAST(1 AS DOUBLE)"),
            "subnormal": ("sum", f"{Q} / 2 / 1e310 / CAST(1 AS DOUBLE)"),
            "middle": ("sum", f"{Q} / 2 / CAST('1e308' AS DOUBLE) / 100000000000000000"),
        },
    )
    for name, quantity, expected in [
        ("tiny", 2, 0.0),
        ("large", 2, 1e10),
        ("exponent", 1, 0.0),
        ("subnormal", 2, 1e-310),
        ("middle", 1, 0.0),
    ]:
        rows = engines.run(
            "postgres",
            f"SELECT {written[name]} FROM (SELECT {quantity} AS Quantity) AS invoice_line",
        )
        assert rows == [(expected,)]


def test_postgres_keeps_a_set_returning_operand_out_of_case() -> None:
    if not engines.PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    written = _metrics(
        "postgres",
        {
            "left_side": ("none", f"UNNEST(ARRAY[{Q}]) / 2 / {D}"),
            "right_side": ("none", f"{Q} / UNNEST(ARRAY[{T}]) / {D}"),
            "cast_side": ("none", f"{Q} / 2 / CAST(UNNEST(ARRAY[{P}]) AS DECIMAL(10, 2))"),
        },
    )
    for name in ("left_side", "right_side", "cast_side"):
        rows = engines.run(
            "postgres",
            f"SELECT {written[name]} FROM (SELECT 3 AS Quantity, "
            "2 AS UnitPrice, 2 AS TrackId) AS invoice_line",
        )
        assert rows == [(0.75,)]


def test_postgres_keeps_a_non_numeric_result_type() -> None:
    if not engines.PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    written = _metrics("postgres", {"part": ("none", f"{Q} / 2 / CAST(1 AS DOUBLE)")})
    for amount in ["CAST(10 AS MONEY)", "INTERVAL '3 days'"]:
        rows = engines.run(
            "postgres",
            f"SELECT {written['part']} = Quantity / 2 "
            f"FROM (SELECT {amount} AS Quantity) AS invoice_line",
        )
        assert rows == [(True,)]
