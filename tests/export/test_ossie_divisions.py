"""Run the metrics of the draft Ossie export on the engine they are written for.

SQLite keeps the fraction of a division that an exact divisor follows. PostgreSQL keeps it in one
form, in which the text states each type; its other chains stay as they were, cut ones too.
"""

import math
import sqlite3
from dataclasses import replace
from fractions import Fraction
from math import prod

import psycopg
import pytest
import sqlglot
import yaml

from factmodel.equivalence import compare
from factmodel.export import ossie
from factmodel.model.loader import load_model
from factmodel.model.sql_text import sql_of
from tests import engines
from tests.export.test_export import LAYERS, ROOT

LAYER = LAYERS["chinook"]
Q, P, T = "invoice_line.Quantity", "invoice_line.UnitPrice", "invoice_line.TrackId"
D = f"CAST({P} AS DECIMAL(10, 2))"
INT = f"CAST({Q} AS INTEGER)"
CUT = {  # the value of the layer, and what PostgreSQL gives: it still cuts a division
    "f1": ("sum", f"{Q} / 2 / {D}", 1.2833333333333332, 1.0333333333333332),
    "f2": ("sum", f"{Q} / 2 / CAST({P} AS DOUBLE)", 1.2833333333333332, 1.0333333333333332),
    "f3": ("sum", f"{Q} / 2 / {T} / {D}", 0.6416666666666666, 0),
    "f4": ("none", f"SUM({Q}) / COUNT({P}) / CAST(MAX({P}) AS DECIMAL(10, 2))", 0.4666666666, 0.4),
    "f5": ("sum", f"{Q} / 2 / {D} / 3", 0.42777777777777776, 0.34444444444444444),
    "f6": ("sum", f"{Q} * 1 / 2 / {D}", 1.2833333333333332, 1.0333333333333332),
    "f7": ("sum", f"CASE WHEN {Q} / 2 / {D} > 0.6 THEN 1 ELSE 0 END", 1, 0),
}
KEPT = {
    "c1": ("sum", f"({Q} / 2) / {D}", 1.2833333333333332),
    "c2": ("sum", f"{Q} / 2", 3.5),
    "c3": ("sum", f"{Q} / 2 / {P}", 1.2833333333333332),
    "c4": ("sum", f"{Q} / 2 / 1.5", 2.3333333333333335),
    "c5": ("sum", f"{Q} / {D} / 2", 1.2833333333333332),
    "c6": ("sum", f"{Q} / 2 * {D}", 11),
    "c7": ("none", f"SUM({Q}) / SUM(({Q} + {P} + {T}) / 3.0) / 13", 0.07023411371237458),
    "c8": ("sum", f"{Q} % 2", 1),
    "c9": ("sum", f"{Q} * {P} - {T}", 16),
}
FIRST = [
    9892, 9999, 9987, 9984, 9857, 9877, 9870, 9808, 9999, 9999,
    9994, 9891, 9962, 9928, 9989, 9942, 9908, 9988, 9994, 9956,
]  # fmt: skip
SECOND = [
    9823, 9824, 9894, 9802, 9974, 9988, 9916, 9973, 9956, 9914, 9892, 9983,
    9963, 9962, 9966, 9884, 9894, 9998, 9963, 9774, 9916, 9891, 9846,
]  # fmt: skip
# The last number is just above the exact quotient, so rounding at each division can pass it.
LONG = {
    21: (FIRST, 205, "DOUBLE", "5.491061673741293e-79"),
    24: (SECOND, 1, "DECIMAL(10, 2)", "0." + "0" * 87 + "122366000957280126"),
}
needs_postgres = pytest.mark.skipif(not engines.PG_DSN, reason="needs FACT_PG_DSN")


@pytest.fixture(scope="module", params=engines.ENGINES)
def engine(request: pytest.FixtureRequest) -> str:
    if request.param == "postgres" and not engines.PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    return request.param


def _metrics(engine: str, measures: dict[str, tuple[str, str]]) -> dict[str, str]:
    model = load_model(ROOT / "examples" / "chinook")
    sources = {k: s.model_copy(update={"engine": engine}) for k, s in model.sources.items()}
    layer = model.layers[LAYER]
    assert layer.measures
    revenue = next(m for m in layer.measures if m.id == "revenue")
    added = [
        revenue.model_copy(update={"id": name, "aggregation": aggregation, "expression": sql})
        for name, (aggregation, sql) in measures.items()
    ]
    layer = layer.model_copy(update={"measures": [*layer.measures, *added]})
    changed = replace(model, sources=sources, layers={LAYER: layer})
    out = ossie.export(changed, LAYER, "0.2.0.dev0")
    assert not any("division" in warning for warning in out.warnings)
    metrics = {}
    for metric in yaml.safe_load(out.files[f"{LAYER}.ossie.yaml"])["metrics"]:
        (entry,) = metric["expression"]["dialects"]
        assert entry["dialect"] == engine
        metrics[metric["name"]] = entry["expression"]
    assert set(metrics) == {m.id for m in layer.measures or []}
    return {name: metrics[name] for name in measures}


def _rows(*rows: tuple[object, object, object]) -> str:
    """The table of the metrics: Quantity, UnitPrice and TrackId, each written as SQL."""
    lines = [f"SELECT {q} AS Quantity, {p} AS UnitPrice, {t} AS TrackId" for q, p, t in rows]
    return f"({' UNION ALL '.join(lines)}) AS invoice_line"


THREE = _rows((2, 3, 2), (3, 2, 2), (2, 5, 2))
ONE = _rows((4, 1, 3))


def _value(engine: str, expression: str, rows: str, aggregation: str = "none") -> object:
    """The one value of a metric with this expression, as its engine returns it."""
    metric = _metrics(engine, {"added": (aggregation, expression)})["added"]
    found = engines.run(engine, f"SELECT {metric} FROM {rows}")
    assert isinstance(found, list), (found, metric)
    ((value,),) = found
    return value


def _same(expected: object, actual: object) -> bool:
    return compare.same_rows([(expected,)], [(actual,)])


def _off(value: object, exact: Fraction) -> Fraction:
    return abs(Fraction(value) / exact - 1)  # type: ignore[arg-type]


# --- every engine ------------------------------------------------------------------------------


def test_the_chains_of_the_layer(engine: str) -> None:
    measures = {name: case[:2] for name, case in (CUT | KEPT).items()}
    metrics = _metrics(engine, measures)
    found = engines.run(engine, f"SELECT {', '.join(metrics.values())} FROM {THREE}")
    assert isinstance(found, list)
    wanted = [case[3] if engine == "postgres" else case[2] for case in CUT.values()]
    wanted += [case[2] for case in KEPT.values()]
    for name, expected, actual in zip(measures, wanted, found[0], strict=True):
        assert _same(expected, actual), name


@pytest.mark.parametrize("count", LONG)
@pytest.mark.parametrize("grouped", [False, True])
def test_a_long_chain_of_whole_divisors(engine: str, count: int, grouped: bool) -> None:
    divisors, last, kind, above = LONG[count]
    first, *others = divisors
    start = f"({Q} / {first})" if grouped else f"{Q} / {first}"
    chain = " / ".join([start, *map(str, others), f"CAST({last} AS {kind})"])
    rows = _rows((10001, 1, 1))
    value = _value(engine, chain, rows, "sum")
    flag = f"CASE WHEN {chain} > CAST('{above}' AS DOUBLE) THEN 1 ELSE 0 END"
    assert _value(engine, flag, rows, "sum") == 0
    if engine == "postgres" and not grouped:
        assert value == 0
    else:
        assert _off(value, Fraction(10001, prod(divisors) * last)) <= Fraction(1, 10**15)


# --- SQLite ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        (f"{Q} / {T} / CAST({P} AS DECIMAL) * 2 / {D}", 8 / 3),
        (f"{Q} / {T} / CAST({P} AS DECIMAL(10)) * 2 / CAST({P} AS DOUBLE)", 8 / 3),
        (f"{Q} / {T} / CAST({P} AS REAL) * 2 / {D}", 8 / 3),
        (f"{Q} / {T} / {D} * 2 / {D}", 8 / 3),
        (f"{Q} / {T} / CAST({P} AS NUMERIC(10, 2))", 4 / 3),
        (f"{Q} / {T} / CAST({P} AS DECIMAL(10, 0))", 4 / 3),
        (f"{Q} / {T} / CAST({P} AS DOUBLE PRECISION)", 4 / 3),
        (f"{Q} / {T} / (CAST({P} AS DOUBLE)) / CAST({P} AS REAL)", 4 / 3),
        (f"{Q} / {T} / TRY_CAST({P} AS DOUBLE)", 4 / 3),
        (f"-{Q} / {T} / {D}", -4 / 3),
        (f"COALESCE({Q}, 0) / NULLIF({T}, 0) / {D}", 4 / 3),
        (f"{Q} / NULLIF({T}, 3) / {D}", None),
        (f"{Q} / 0 / {D}", None),
        # BIGDECIMAL leaves a whole number in SQLite, so the next division can be cut too
        (f"{Q} / {T} / CAST(2 AS BIGDECIMAL) * 2 / 3 / {D}", 4 / 9),
        # no exact divisor follows: not in the scope of the repair
        (f"{Q} / {T} / CAST({P} AS DECIMAL)", 1),
        (f"{Q} / {T} / CAST({P} AS DECIMAL(10))", 1),
        (f"{Q} / {T} / CAST({P} AS REAL)", 1),
        (f"({Q} / {T} / CAST({P} AS REAL)) / {D}", 1),
        (f"COUNT(*) / 2 / {D}", 0.5),
        (f"SUM({Q}) OVER () / COUNT(*) OVER () / 3 / {D}", 4 / 3),
        (f"SUM(TOTAL_CHANGES() + {Q}) OVER () / {T} / {D}", 4 / 3),
        (f"INSTR('abcd', 'd') / {T} / {D}", 4 / 3),
    ],
)
def test_sqlite_keeps_a_fraction_before_an_exact_divisor(expression: str, expected: object) -> None:
    assert _same(expected, _value("sqlite", expression, ONE))


GROUPS = _rows((4, 1, 3), (5, 1, 3), (7, 2, 4), ("NULL", 1, 3))
M = f"CAST(MAX({P}) AS DOUBLE)"


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        (f"SUM(SUM({Q}) / COUNT({Q}) / 1 / 1 / 1 / {M}) OVER ()", [8, 8]),
        (f"RANK() OVER (ORDER BY SUM({Q}) / COUNT({Q}) / 1 / 1 / 1 / {M})", [2, 1]),
        (f"SUM({Q}) / COUNT({Q}) / 1 / 1 / 1 / {M} + SUM(SUM({Q})) OVER ()", [20.5, 19.5]),
        (
            f"SUM(SUM(CASE WHEN {Q} / 2 > 2 THEN 1 ELSE 0 END) / COUNT({Q}) / {M}) OVER ()",
            [1, 1],
        ),
        (f"TOTAL(1) / COUNT({Q}) / {M}", [1.5, 0.5]),
        (f"COUNT(*) / 2 / 1 / 1 / 1 / {M}", [1.5, 0.25]),
        (f"SUM({Q}) / COUNT(*) / ABS(MAX({T})) / {M}", [1, 0.875]),
        (f"SUM(1) * 3 / ABS(MAX({T})) / 1 / 1 / {M}", [3, 0.375]),
        (f"{P} * 7 / 2 / 1 / 1 / CAST(1 AS DOUBLE)", [3.5, 7]),
        (f"JSON_ARRAY_LENGTH(JSON_GROUP_ARRAY(1)) / MAX({T}) / {M}", [1, 0.125]),
        (f"COALESCE(COUNT(*) / COUNT({Q}) / {M}, 0) / 2 / {M}", [0.75, 0.125]),
        (f"CASE WHEN COUNT(*) / 2 / {M} > 1.2 THEN 3 ELSE 1 END / 2 / {M}", [1.5, 0.25]),
        (f"SUM(SUM({Q} / 2 / {D})) OVER () / 2 / {M}", [3.125, 1.5625]),
        (f"ABS(COUNT(*)) / 2 / {M}", [1.5, 0.25]),
        (f"ABS(COUNT(*) FILTER (WHERE 1 = 1)) / MAX({T}) / {M}", [1, 0.125]),
        (f"ABS(TOTAL(1)) / MAX({T}) / {M}", [1, 0.125]),
    ],
)
def test_sqlite_divides_aggregates_and_windows_of_a_group(
    expression: str, expected: list[float]
) -> None:
    metric = _metrics("sqlite", {"added": ("none", expression)})["added"]
    query = f"SELECT {P}, {metric} FROM {GROUPS} GROUP BY {P} ORDER BY {P}"
    found = engines.run("sqlite", query)
    assert isinstance(found, list), (found, metric)
    assert compare.same_rows(list(zip((1, 2), expected, strict=True)), found), metric


@pytest.mark.parametrize("value", ["'4'", "4.0", "'4.0'"])
def test_sqlite_reads_the_type_of_each_row(value: str) -> None:
    for dividend in (Q, f"UNICODE(CHAR({Q}))"):
        assert _same(4 / 3, _value("sqlite", f"{dividend} / {T} / {D}", _rows((value, 1, 3))))


def test_sqlite_nests_chains_without_repeating_them() -> None:
    text = f"{Q} / {T} / {D}"
    for _ in range(9):
        text = f"{Q} / ({text} + 1) / {D}"
    assert _same(1.5643637986167918, _value("sqlite", text, ONE))
    assert _metrics("sqlite", {"added": ("none", text)})["added"].count(Q) == 11
    text = Q
    for _ in range(5):
        text = f"ABS({text}) / 2 / CAST(1 AS DOUBLE)"
    assert _value("sqlite", text, ONE) == 0.125
    assert _metrics("sqlite", {"added": ("none", text)})["added"].count(Q) == 1


@pytest.mark.parametrize(
    "dividend",
    [
        Q,
        f"ABS({Q})",
        f"UNICODE('a') * 0 + {Q}",
        f"SUM({Q})",
        f"SUM({Q}) OVER ()",
        f"SUM({Q}) FILTER (WHERE TOTAL_CHANGES() = 0)",
        f"SUM(CASE WHEN {' OR '.join(f'{Q} = {n}' for n in range(60))} THEN 0 ELSE {Q} END)",
        f"SUM(CASE WHEN {Q} / 2 > 1 THEN {Q} ELSE 0 END) OVER ()",
    ],
)
def test_sqlite_keeps_a_whole_quotient_exact(dividend: str) -> None:
    """A REAL holds 9007199254740993 as 9007199254740992, and its third is then another number."""
    rows, whole = _rows((9007199254740993, 1, 3)), 3002399751580331
    start = f"({dividend})" if "* 0 +" in dividend else dividend
    for more in ("", " / 1" * 4, " / CAST(9 / 9 AS INTEGER)"):
        chain = f"{start} / {T}{more} / {D}"
        assert _value("sqlite", chain, rows) == whole
        assert _value("sqlite", f"{chain} = {whole}", rows) == 1


@pytest.mark.parametrize(
    ("dividend", "divisor"),
    [
        (Q, "5"),
        (Q, T),
        (f"SUM({Q})", "5"),
        (f"SUM({Q}) OVER ()", "5"),
        (f"ABS({Q})", T),
    ],
)
def test_sqlite_is_precise_at_any_length(dividend: str, divisor: str) -> None:
    rows, last = _rows((10001, 1, 5)), " / CAST(5 AS DOUBLE)"
    value = _value("sqlite", dividend + f" / {divisor}" * 142 + last, rows)
    assert value and _off(value, Fraction(10001, 5**143)) <= Fraction(1, 10**15)
    if "SUM" in dividend:
        return  # only plain numbers side by side become one
    value = _value("sqlite", dividend + f" / {divisor}{last} * 3" * 40, rows)
    assert value and _off(value, Fraction(10001 * 3**40, 25**40)) <= Fraction(1, 10**15)


def test_sqlite_is_precise_when_the_first_quotient_is_whole() -> None:
    divisors = [
        9900, 9951, 9993, 9996, 9820, 9705, 9814, 9818, 9921, 9992, 9971, 9958, 9955, 9874
    ]  # fmt: skip
    chain = " / ".join([f"{Q} / 5 / CAST(5 AS DOUBLE)", *map(str, divisors), "CAST(1 AS DOUBLE)"])
    value = _value("sqlite", chain, _rows((10000, 1, 1)))
    assert _off(value, Fraction(400, prod(divisors))) <= Fraction(1, 10**15)


@pytest.mark.parametrize("start", [Q, f"SUM({Q})", f"SUM({Q}) * COUNT(*)", f"COUNT(*) * SUM({Q})"])
def test_sqlite_is_precise_in_a_long_product(start: str) -> None:
    """Each operation alone rounds, so that together they pass the limit."""
    numbers = [147, 241, 123, 133, 67, 251, 259, 3, 343, 235, 235, 297]
    chain, exact = start, Fraction(10001)
    for i, number in enumerate(numbers):
        chain += f" {'*' if i % 2 else '/'} {number}"
        exact = exact * number if i % 2 else exact / number
    value = _value("sqlite", f"{chain} / CAST(1 AS DOUBLE)", _rows((10001, 1, 1)))
    assert _off(value, exact) <= Fraction(1, 10**15)
    if start != Q:
        return  # only plain numbers side by side become one
    large = [9465452791437651, 10045214606561975, 9932832399021099, 15570244141468387,
             9637520038058719, 9039242104866631, 9643032293308587]  # fmt: skip
    chain = " / ".join([start, *(f"CAST({n} AS INTEGER)" for n in large), f"CAST({P} AS DOUBLE)"])
    value = _value("sqlite", chain, _rows((11744757097724041, 1, 1)))
    assert _off(value, Fraction(11744757097724041, prod(large))) <= Fraction(1, 10**15)


@pytest.mark.parametrize("start", [f"SUM({Q})", f"SUM({Q}) OVER ()"])
def test_sqlite_leaves_a_long_division_of_a_real(start: str) -> None:
    operations = f"{start} / 7 * 3 / 11 / 13 / 17 / 19"
    for real in ("0.1", "1234.5", "7.3", "1e-7"):
        rows = _rows((real, 1, 1))
        plain = engines.run("sqlite", f"SELECT {operations} / 3.0 FROM {rows}")
        assert plain == [(_value("sqlite", f"{operations} / CAST(3 AS DOUBLE)", rows),)]


def test_sqlite_keeps_the_comments_of_a_chain() -> None:
    for start in (Q, f"SUM({Q}) OVER ()"):
        expression = f"{start} / 2 /* b */ / 3 /* c */ / {T} / 4 / 5 /* d */ / {D}"
        metric = _metrics("sqlite", {"added": ("none", expression)})["added"]
        assert all(f"/* {letter} */" in metric for letter in "bcd")


def test_sqlite_divides_large_and_mixed_operands_precisely() -> None:
    rows = _rows((9223372036854775807, 2.5, 4611686018427387905))
    chain = f"{Q} / {T} / {T} / {T} / {T} / {T} / CAST({P} AS DOUBLE)"
    exact = Fraction(2**63 - 1) / (2**62 + 1) ** 5 / Fraction(5, 2)
    assert _off(_value("sqlite", chain, rows), exact) <= Fraction(1, 10**15)
    # too large for the halves of a product: the plain division of SQLite
    value = _value("sqlite", f"{Q} / 2 / 1 / 1 / 1 / CAST(1e301 AS DOUBLE)", _rows((3, 1, 1)))
    assert _off(value, Fraction(15, 10**302)) <= Fraction(1, 10**15)
    rows = _rows((4, "1.45438769831842e+108", "9.27036067303076e+199"))
    assert _value("sqlite", f"{Q} / 3 / 1 / 1 / CAST(1 AS DOUBLE) * {T} * {P}", rows) == math.inf


@pytest.mark.parametrize("last", [P, f"({P})"])
def test_sqlite_reaches_the_smallest_numbers(last: str) -> None:
    chain = f"{Q} / 2 / CAST(1e200 AS DOUBLE) / {last}"
    value = _value("sqlite", chain, _rows((1, "1e100", 1)), "sum")
    assert _off(value, Fraction(5, 10**301)) <= Fraction(1, 10**15)
    smallest = _value("sqlite", chain, _rows((1, "1e120", 1)), "sum")
    assert smallest == float.fromhex("0x0.00000000003f4p-1022") != 0
    assert _value("sqlite", chain, _rows((1, "1e180", 1)), "sum") == 0


def test_sqlite_evaluates_an_operand_once() -> None:
    metrics = _metrics(
        "sqlite",
        {
            "both": ("sum", f"SEEN({Q}) / SEEN({T}) / CAST({P} AS DOUBLE)"),
            "total": ("none", f"SUM(SEEN({Q})) / COUNT(SEEN({T})) / 2 / CAST(MAX({P}) AS DOUBLE)"),
            "known": ("sum", f"ABS({Q}) / 3 / CAST({P} AS DOUBLE)"),
            "window": ("none", f"SUM(SEEN({Q})) OVER () / 2 / CAST({P} AS DOUBLE)"),
            "alone": ("sum", f"{Q} + SEEN(3) / 2 / CAST(1 AS DOUBLE)"),
        },
    )
    seen: list[int] = []
    connection = sqlite3.connect(":memory:")
    for name in ("SEEN", "ABS"):
        connection.create_function(name, 1, lambda value: seen.append(value) or value)
    counted = {}
    for name, metric in metrics.items():
        seen.clear()
        connection.execute(f"SELECT {metric} FROM {THREE}").fetchall()
        counted[name] = len(seen)
    connection.close()
    assert counted == {"both": 6, "total": 6, "known": 3, "window": 3, "alone": 3}


@pytest.mark.parametrize("flag", [f"{Q} / 3 / {D}", f"{Q} / {T} / {D}"])
def test_sqlite_leaves_a_real_division_as_it_was(flag: str) -> None:
    rows = _rows(("CAST(1000 AS REAL)", 1, "CAST(3 AS REAL)"))
    assert _value("sqlite", f"{flag} > CAST(333.33334 AS DOUBLE)", rows) == 0


# --- PostgreSQL: the form that changes ---------------------------------------------------------


@needs_postgres
@pytest.mark.parametrize(
    ("divisor", "kind", "number", "expected"),
    [
        ("DECIMAL(10, 2)", "DECIMAL", "2", 1.2833333333333332),
        ("NUMERIC(10, 2)", "DECIMAL", "2", 1.2833333333333332),
        ("DECIMAL(10, 0)", "DECIMAL", "2", 1.2833333333333332),
        ("DOUBLE", "DOUBLE PRECISION", "2", 1.2833333333333332),
        ("DOUBLE PRECISION", "DOUBLE PRECISION", "2", 1.2833333333333332),
        ("DECIMAL(10, 2)", "DECIMAL", "0003", 0.8555555555555555),
        ("DECIMAL(10, 2)", "DECIMAL", "2147483647", 1.1951973046464212e-9),
    ],
)
def test_postgres_keeps_the_fraction_of_a_stated_integer(
    divisor: str, kind: str, number: str, expected: float
) -> None:
    expression = f"{INT} / {number} / CAST({P} AS {divisor})"
    metric = _metrics("postgres", {"added": ("sum", expression)})["added"]
    assert metric.startswith(f"SUM(CAST(CAST({Q} AS INT) AS {kind}) / {number} / CAST({P} AS ")
    assert _same(expected, _value("postgres", expression, THREE, "sum"))
    if number != "2147483647":
        assert _same(expected, _value("sqlite", expression, THREE, "sum"))


@pytest.mark.parametrize(("quantity", "expected"), [("-3", -1.5), ("NULL", None), ("4", 2)])
def test_a_stated_integer_of_one_row(engine: str, quantity: str, expected: object) -> None:
    for last in (D, f"CAST({P} AS DOUBLE)"):
        value = _value(engine, f"{INT} / 2 / {last}", _rows((quantity, 1, 1)), "sum")
        assert value == expected


@needs_postgres
def test_postgres_finds_a_field_in_any_case() -> None:
    expression = f"CAST(INVOICE_LINE.QUANTITY AS INTEGER) / 2 / {D}"
    assert _same(1.2833333333333332, _value("postgres", expression, THREE, "sum"))


@needs_postgres
def test_postgres_keeps_the_digits_of_a_numeric_sum() -> None:
    expression = f"{INT} / 2 / CAST({P} AS DECIMAL(10, 8))"
    for middle, expected in ((2, 1), (3, 1.5)):
        rows = _rows((2000000000, "1e-8", 1), (middle, 1, 1), (-2000000000, "1e-8", 1))
        assert _value("postgres", expression, rows, "sum") == expected
    for scale, price, expected in (
        (0, "1e400::numeric", Fraction(2, 10**400)),
        (400, "1e-400::numeric", Fraction(2 * 10**400)),
    ):
        expression = f"{INT} / 2 / CAST({P} AS DECIMAL(500, {scale}))"
        value = _value("postgres", expression, _rows((4, price, 1)), "sum")
        assert Fraction(value) == expected  # type: ignore[arg-type]


@needs_postgres
def test_postgres_keeps_the_range_of_a_double_sum() -> None:
    expression = f"{INT} / 2 / CAST({P} AS DOUBLE)"
    assert _value("postgres", expression, _rows((1, "1e308::float8", 1)), "sum") == 5e-309
    metric = _metrics("postgres", {"added": ("sum", expression)})["added"]
    too_large = _rows((1, "2e-309::float8", 1))
    in_the_sum = _rows(*[(q, "4e-309::float8", 1) for q in (1, 1, -1)])
    for rows in (too_large, in_the_sum):
        assert engines.run("postgres", f"SELECT {metric} FROM {rows}") == engines.Failed("22003")
    zero = engines.run("postgres", f"SELECT {metric} FROM {_rows((1, 0, 1))}")
    assert zero == engines.Failed("22012")


# --- PostgreSQL: what stays --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("aggregation", "expression"),
    [
        ("sum", f"{Q} / 2 / {D}"),
        ("sum", f"CAST({Q} AS BIGINT) / 2 / {D}"),
        ("sum", f"CAST({Q} AS SMALLINT) / 2 / {D}"),
        ("sum", f"TRY_CAST({Q} AS INTEGER) / 2 / {D}"),
        ("sum", f"CAST({Q} + 1 AS INTEGER) / 2 / {D}"),
        ("sum", f"{INT} / {T} / {D}"),
        ("sum", f"{INT} / 0 / {D}"),
        ("sum", f"{INT} / -2 / {D}"),
        ("sum", f"{INT} / 2147483648 / {D}"),
        ("sum", f"{INT} / '2' / {D}"),
        ("sum", f"{INT} / 2 / CAST({P} AS DECIMAL)"),
        ("sum", f"{INT} / 2 / CAST({P} AS DECIMAL(10))"),
        ("sum", f"{INT} / 2 / CAST({P} AS REAL)"),
        ("sum", f"{INT} / 2 / CAST(2 AS DOUBLE)"),
        ("sum", f"{INT} / 2 / {D} / 3"),
        ("sum", f"{INT} * 1 / 2 / {D}"),
        ("sum", f"({INT}) / 2 / {D}"),
        ("sum", f"CAST(track.Quantity AS INTEGER) / 2 / {D}"),
        ("sum", f"CASE WHEN {INT} / 2 / {D} > 0.6 THEN 1 ELSE 0 END"),
        ("avg", f"{INT} / 2 / {D}"),
        ("none", f"SUM({INT} / 2 / {D})"),
        ("none", f"{INT} / 2 / {D}"),
    ],
)
def test_postgres_keeps_the_text_of_every_other_form(aggregation: str, expression: str) -> None:
    if "track." in expression:
        tree = sqlglot.parse_one(f"SUM({expression})")
        model = load_model(ROOT / "examples" / "chinook")
        write = ossie._keeps_fractions(model, ["invoice_line"], "sum")
        assert write(tree, "postgres") is tree
        return
    plain = ossie.AGGREGATE[aggregation].format(expression)
    metric = _metrics("postgres", {"added": (aggregation, expression)})["added"]
    assert metric == sql_of(sqlglot.parse_one(plain), "postgres")


def test_the_default_version_keeps_its_text() -> None:
    model = load_model(ROOT / "examples" / "chinook")
    layer = model.layers[LAYER]
    assert layer.measures
    measure = layer.measures[0].model_copy(
        update={"aggregation": "sum", "expression": f"{Q} / 2 / {D}"}
    )
    changed = replace(model, layers={LAYER: layer.model_copy(update={"measures": [measure]})})
    (metric,) = yaml.safe_load(ossie.export(changed, LAYER).files[f"{LAYER}.ossie.yaml"])[
        "semantic_model"
    ][0]["metrics"]
    (entry,) = metric["expression"]["dialects"]
    assert entry == {"dialect": "ANSI_SQL", "expression": f"SUM({Q} / 2 / {D})"}


@pytest.mark.parametrize("aggregation", ["sum", "none"])
def test_duckdb_keeps_its_text(aggregation: str) -> None:
    expression = f"{INT} / 2 / {D}"
    metric = _metrics("duckdb", {"added": (aggregation, expression)})["added"]
    plain = ossie.AGGREGATE[aggregation].format(expression)
    assert metric == sql_of(sqlglot.parse_one(plain), "duckdb")


def _nine_times() -> str:
    text = f"{Q} / {T} / {D}"
    for _ in range(9):
        text = f"{Q} / ({text} + 1) / {D}"
    return text


def _halved_five_times() -> str:
    text = Q
    for _ in range(5):
        text = f"ABS({text}) / 2 / CAST(1 AS DOUBLE)"
    return text


def _with_gcd(count: int) -> str:
    divisors, last, kind, _ = LONG[count]
    return " / ".join([f"GCD({Q}, {Q})", *map(str, divisors), f"CAST({last} AS {kind})"])


REAL_ROW = ("1000::real", 1, "3::real")
MONEY_ROW = ("2::money", 1, "3::integer")
E200, E180 = "CAST(1e200 AS DOUBLE)", "CAST(1e180 AS DOUBLE)"


@needs_postgres
@pytest.mark.parametrize(
    ("expression", "row", "expected"),
    [
        (f"SUM({Q}) / MAX({T}) / CAST(MAX({P}) AS DECIMAL(10, 2)) > 333.33334", REAL_ROW, True),
        (f"MAX({Q}) / MAX({T}) / CAST(1 AS DOUBLE) > 333.33334", REAL_ROW, True),
        (f"{Q} / MAX({T}) OVER () / {D} > 333.33334", REAL_ROW, True),
        (f"{Q} / 2 / CAST(GENERATE_SUBSCRIPTS(ARRAY[{P}], 1) AS DOUBLE)", (4, 1, 3), 2),
        (f"{Q} / GENERATE_SUBSCRIPTS(ARRAY[{T}], 1) / {D}", (4, 1, 3), 4),
        (f"GENERATE_SUBSCRIPTS(ARRAY[{Q}], 1) / 1 / CAST({P} AS DOUBLE)", (4, 1, 3), 1),
        (f"SUM({Q}) / 2 / {E200} / {E180}", (1, 1, 1), 0),
        (f"{Q} / 2 / {E200} * 2 / {E180}", (1, 1, 1), 0),
        (f"MAX({Q}) / 2 / {E200} / MAX({P})", (1, "1e180::float8", 2), 0),
        (f"{Q} / (2 + 0 * CAST({T} / 2 AS INTEGER)) / {E200} / {P}", (1, "1e180::float8", 2), 0),
        (f"({Q} / {T} / {D}) = CAST('0.66' AS MONEY)", MONEY_ROW, True),
        (f"{Q} / {T} / {D}", ("2::money", 1, "3::money"), 2 / 3),
        (f"LENGTH(CAST({Q} / 2 / {D} AS TEXT))", (4, 1, 3), 18),
        (f"LENGTH(CAST({Q} / 2 / {D} / {D} AS TEXT))", (4, 1, 3), 18),
        (f"LENGTH(CAST({Q} / {T} / 2 / {D} AS TEXT))", (4, 1, 2), 22),
        (
            f"LENGTH(CAST(SUM({Q}) / 2 / CAST(MAX({P}) AS DECIMAL(10, 2))"
            " / CAST(1 AS DECIMAL(10, 2)) AS TEXT))",
            (4, 1, 3),
            18,
        ),
        (_with_gcd(21), ("10001::bigint", 1, 1), 0),
        (_with_gcd(24), ("10001::bigint", 1, 1), 0),
        (f"{Q} / {T} / CAST({P} AS DECIMAL) * 2 / {D}", (4, 1, 3), 2),
        (f"{Q} / {T} / CAST({P} AS DECIMAL(10)) * 2 / CAST({P} AS DOUBLE)", (4, 1, 3), 2),
        (f"{Q} / {T} / CAST({P} AS REAL) * 2 / {D}", (4, 1, 3), 2),
        (f"{Q} / {T} / {D} * 2 / {D}", (4, 1, 3), 2),
        (f"{Q} / {T} / CAST({P} AS NUMERIC(10, 2))", (4, 1, 3), 1),
        (f"{Q} / {T} / CAST({P} AS DECIMAL(10, 0))", (4, 1, 3), 1),
        (f"{Q} / {T} / CAST({P} AS DOUBLE PRECISION)", (4, 1, 3), 1),
        (_nine_times(), (4, 1, 3), 1.569125549584758),
        (_halved_five_times(), (4, 1, 3), 0.125),
        (f"SUM({Q} / 2 / {E200} / {P})", (1, "1e100::float8", 1), 0),
        (f"SUM({Q} / 2 / {E200} / {P})", (1, "1e120::float8", 1), 0),
        (f"SUM({Q} / 2 / {E200} / {P})", (1, "1e180::float8", 1), 0),
        (f"SUM({Q} / NULL / CAST(GCD({Q}, {P}) AS DOUBLE))", (4, 1, 3), None),
        (f"{Q} / NULL / CAST(UNNEST(ARRAY[{P}]) AS DOUBLE)", (4, 1, 3), None),
        (f"{Q} / NULL / CAST(1 AS DOUBLE)", ("2::money", 1, 3), None),
    ],
)
def test_postgres_keeps_its_own_operators(
    expression: str, row: tuple[object, object, object], expected: object
) -> None:
    assert _same(expected, _value("postgres", expression, _rows(row)))


@needs_postgres
def test_postgres_draws_a_random_number_once_per_row() -> None:
    drawn = f"SUM(CASE WHEN RAND() < 0.5 THEN 0 ELSE {Q} END / 2 / CAST(1 AS DOUBLE))"
    metric = _metrics("postgres", {"added": ("none", drawn)})["added"]
    rows = "(SELECT 2 AS Quantity FROM GENERATE_SERIES(1, 10000)) AS invoice_line"
    with psycopg.connect(engines.PG_DSN or "") as connection:
        found = []
        for query in (metric, "SUM(CASE WHEN RANDOM() < 0.5 THEN 0 ELSE 1 END)"):
            connection.execute("SELECT SETSEED(0.5)")
            total = connection.execute(f"SELECT {query} FROM {rows}").fetchone()
            found.append((total, connection.execute("SELECT RANDOM()").fetchone()))
    assert found[0] == found[1]
