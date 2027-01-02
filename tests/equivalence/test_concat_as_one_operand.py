"""A ``CONCAT`` stays one operand of a tighter operator, and one path of a JSON extraction.

For SQLite, DuckDB and PostgreSQL sqlglot writes ``CONCAT(a, b)`` as ``a || b``, without
parentheses. An engine then took the call apart where the operator around it binds tighter than
``||``: ``CONCAT(a, b) * 2`` was read as ``a || (b * 2)``.
"""

import os
import sqlite3
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import duckdb
import psycopg
import pytest

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
COLUMNS = "id INTEGER, i INTEGER, j INTEGER, s TEXT, t TEXT, k TEXT, js JSON, tz TEXT"
ROWS = """INSERT INTO item VALUES
    (1, 2, 5, 'a', 'b', 'a', '{"a": 4, "ab": 9}', '2024-01-01 00:00:00+00'),
    (2, 4, 1, 'B', 'c', 'b', '{"b": 5}', '2024-06-01 12:00:00+00')"""
Run = Callable[[str, str], list[Any]]
S_I = '"item"."s" || "item"."i"'
I_J = '"item"."i" || "item"."j"'
I_S = '"item"."i" || "item"."s"'


@pytest.fixture(scope="module")
def run() -> Iterator[Run]:
    """Run a text on an engine over the two rows: the values of its one column, with their types."""
    opened: dict[str, Any] = {}

    def connect(engine: str) -> Any:
        if engine == "sqlite":
            con: Any = sqlite3.connect(":memory:")
        elif engine == "duckdb":
            con = duckdb.connect()
        else:
            assert PG_DSN is not None
            con = psycopg.connect(PG_DSN, autocommit=True)
        kind = "TEMP TABLE" if engine == "postgres" else "TABLE"
        con.execute(f"CREATE {kind} item ({COLUMNS})")
        con.execute(ROWS)
        return con

    def values(engine: str, text: str) -> list[Any]:
        if engine not in opened:
            opened[engine] = connect(engine)
        return [row[0] for row in opened[engine].execute(text).fetchall()]

    yield values
    for con in opened.values():
        con.close()


def _written(sql: str, engine: str) -> str:
    if not sql.startswith("SELECT"):
        sql = f"SELECT {sql} AS v FROM item ORDER BY item.id"
    tree = compare.bind(sql, {})
    before = tree.sql()
    text = compare.render(tree, engine)
    assert tree.sql() == before
    return text


def _on(engine: str, *rest: Any, id: str) -> Any:
    marks = [pytest.mark.skipif(PG_DSN is None, reason="needs FACT_PG_DSN")]
    return pytest.param(engine, *rest, id=f"{id}-{engine}", marks=marks * (engine == "postgres"))


# the engine has no such operator for a text: what it is asked, and the text of the item
REFUSED = [
    _on("duckdb", "CONCAT(item.i, item.j) * 2", f"({I_J}) * 2", id="times"),
    _on("duckdb", "item.i - CONCAT(item.i, item.j)", f'"item"."i" - ({I_J})', id="minus"),
    _on("duckdb", "item.i & CONCAT(item.i, item.s)", f'"item"."i" & ({I_S})', id="bitwise-and"),
    _on("duckdb", "-CONCAT(item.i, item.j)", f"-({I_J})", id="sign"),
    _on("postgres", "CONCAT(item.s, item.i) * 2", f"({S_I}) * 2", id="times"),
    _on("postgres", "item.i & CONCAT(item.i, item.s)", f'"item"."i" & ({I_S})', id="bitwise-and"),
    _on("postgres", "item.i ^ CONCAT(item.i, item.s)", f'"item"."i" # ({I_S})', id="bitwise-xor"),
]


@pytest.mark.parametrize(("engine", "sql", "item"), REFUSED)
def test_an_engine_refuses_an_operator_it_has_not_for_a_text(
    run: Run, engine: str, sql: str, item: str
) -> None:
    text = _written(sql, engine)
    assert text.startswith(f'SELECT {item} AS "v" FROM "item"')
    with pytest.raises((duckdb.BinderException, psycopg.errors.UndefinedFunction)):
        run(engine, text)


ZONE = "CAST(item.tz AS TIMESTAMPTZ) AT TIME ZONE CONCAT('Etc/GMT+', item.i)"
IN_ZONE = [datetime(2023, 12, 31, 22), datetime(2024, 6, 1, 8)]
PATH = "JSON_EXTRACT_SCALAR(item.js, CONCAT('$.', item.k))"
INNER = 'CONCAT(item.s, CONCAT(item.i, item.j)) COLLATE "C"'
VALUES = [
    _on("sqlite", "-CONCAT(item.i, item.j)", [-25, -41], id="sign"),
    _on("sqlite", "~CONCAT(item.i, item.j)", [-26, -42], id="bitwise-not"),
    _on("duckdb", "CONCAT(item.s, item.t)[1]", ["a", "B"], id="index"),
    _on("duckdb", 'CONCAT(item.s, item.i) COLLATE "C"', ["a2", "B4"], id="collate"),
    _on("postgres", 'CONCAT(item.s, item.i) COLLATE "C"', ["a2", "B4"], id="collate"),
    _on("duckdb", INNER, ["a25", "B41"], id="collate-of-two-calls"),
    _on("postgres", INNER, ["a25", "B41"], id="collate-of-two-calls"),
    _on("duckdb", ZONE, IN_ZONE, id="time-zone"),
    _on("postgres", ZONE, IN_ZONE, id="time-zone"),
    _on("sqlite", PATH, [4, 5], id="json-scalar"),
    _on("duckdb", PATH, ["4", "5"], id="json-scalar"),
    _on("sqlite", "JSON_EXTRACT(item.js, CONCAT('$.', item.k))", ["4", "5"], id="json"),
    _on(
        "sqlite",
        "JSON_EXTRACT_SCALAR(item.js, CONCAT('$', '.', item.k))",
        [4, 5],
        id="json-path-of-three",
    ),
    # a bare name before the arrow, inside a function: sqlglot reads a lambda, SQLite a JSON path
    _on("sqlite", "SELECT SUM(js -> CONCAT('$.', k)) AS v FROM item", [9], id="arrow-in-a-sum"),
    _on("sqlite", "COALESCE(js -> CONCAT('$', '.', k), 'z')", ["4", "5"], id="arrow-of-three"),
    _on("sqlite", "UPPER(js -> CONCAT('$.', k) || 'x')", ["4X", "5X"], id="arrow-then-a-join"),
    _on("sqlite", "IIF(js -> CONCAT('$.', k) = '4', 1, 0)", [1, 0], id="arrow-then-equal"),
    _on("sqlite", "IIF(js -> CONCAT('$.', k) = '4' AND i > 0, 1, 0)", [1, 0], id="arrow-then-and"),
    _on("sqlite", "IIF(js -> CONCAT('$.', k) = '4' OR i > 3, 1, 0)", [1, 1], id="arrow-then-or"),
    _on("sqlite", "IIF(js -> CONCAT('$.', k) IN ('4'), 1, 0)", [1, 0], id="arrow-then-in"),
    _on("sqlite", "UPPER(js -> CONCAT('$.', k) ->> '$')", ["4", "5"], id="arrow-then-arrow"),
    _on(
        "sqlite",
        "IIF(js -> CONCAT('$.', k) BETWEEN '4' AND '4', 1, 0)",
        [1, 0],
        id="arrow-then-between",
    ),
    _on(
        "sqlite",
        "item.s || -CONCAT(item.i, item.s)",
        ["a-2", "B-4"],
        id="sign-in-a-text-join",
    ),
    _on(
        "sqlite",
        "SELECT ROW_NUMBER() OVER (ORDER BY -CONCAT(item.i, item.j)) AS v"
        " FROM item ORDER BY item.id",
        [2, 1],
        id="order-of-a-window",
    ),
]


# a path with an operation in an argument: the elements it names, with that argument read first
LIST = "JSON_EXTRACT_SCALAR('[1,2,3,4,5,6]', {})"
OPERATIONS: dict[str, tuple[str, list[int]]] = {
    "sum": ("CONCAT('$[', item.i + 1, ']')", [4, 6]),
    "mod": ("CONCAT('$[', MOD(item.i, 3), ']')", [3, 2]),
    "remainder": ("CONCAT('$[', item.i % 3, ']')", [3, 2]),
    "bitwise": ("CONCAT('$[', item.i & 3, ']')", [3, 1]),
    "call-in-the-call": ("CONCAT('$[', CONCAT(item.i + 1, ']'))", [4, 6]),
    "join-in-the-call": ("CONCAT('$[', (item.i) || ']')", [3, 5]),
    "join-with-a-mod": ("CONCAT('$[', MOD(item.i, 3) || ']')", [3, 2]),
    "one-argument-call": ("CONCAT('$[', CONCAT(item.i + 1), ']')", [4, 6]),
    "greatest-of-one": ("CONCAT('$[', GREATEST(item.i + 1), ']')", [4, 6]),
    "join-in-a-function": ("CONCAT('$[', LENGTH(CONCAT('a', item.i % 3 + 9)), ']')", [4, 4]),
    "join-in-a-case": (
        "CONCAT('$[', CASE WHEN CONCAT('a', item.i > 2) IN ('a0', 'afalse')"
        " THEN 1 ELSE 2 END, ']')",
        [2, 3],
    ),
    "join-in-parentheses": ("CONCAT('$[', ('' || MOD(item.i, 3)), ']')", [3, 2]),
    "mod-in-a-product": ("CONCAT('$[', 2 * MOD(item.i, 3), ']')", [5, 3]),
    "sum-in-a-call-of-one": ("CONCAT('$[', CONCAT(item.i + 1) - 2, ']')", [2, 4]),
    "two-cases": (
        "CONCAT('$[', CASE WHEN item.i = 2 THEN 1 ELSE 2 END"
        " + CASE WHEN item.i = 2 THEN 1 ELSE 2 END, ']')",
        [3, 5],
    ),
    "bracket-in-a-literal": ("CONCAT('$[', LENGTH('((') % item.i, ']')", [1, 3]),
}
VALUES += [
    _on("sqlite", LIST.format(path), values, id=f"path-{name}")
    for name, (path, values) in OPERATIONS.items()
]
VALUES += [
    _on("duckdb", LIST.format(path), [str(value) for value in values], id=f"path-{name}")
    for name, (path, values) in OPERATIONS.items()
]
VALUES += [
    _on("sqlite", f"-{PATH}", [-4, -5], id="sign-of-an-extraction"),
    _on(
        "sqlite",
        "-JSON_EXTRACT_SCALAR(JSON_EXTRACT(item.js, CONCAT('$.', item.k)), '$')",
        [-4, -5],
        id="sign-of-two-extractions",
    ),
    _on("sqlite", "-CONCAT('1', LENGTH(CONCAT(item.i, item.j) & 7))", [-11, -11], id="left-of-and"),
    # right before: the first operand after an arrow is a path, and JSON OBJECT is no operand
    _on(
        "sqlite",
        "CONCAT('1', IIF(js -> '$.a' = '4' AND i > 0, 1, 0)) + 1",
        [12, 11],
        id="arrow-in-the-call",
    ),
    _on(
        "sqlite",
        "CONCAT('1', COALESCE(js -> '$.a' ->> '$' || 'x', 'z')) COLLATE NOCASE",
        ["14x", "1z"],
        id="arrow-and-a-join-in-the-call",
    ),
    _on(
        "postgres",
        "CONCAT(item.s, CASE WHEN '{}' IS JSON OBJECT THEN 'y' ELSE 'n' END) COLLATE \"C\"",
        ["ay", "By"],
        id="is-json-object-in-the-call",
    ),
    _on("sqlite", "-CONCAT(item.i - 1, item.j)", [-15, -31], id="difference-in-the-call"),
    _on("sqlite", "-CONCAT(item.i * 2, item.j)", [-45, -81], id="product-in-the-call"),
    _on("sqlite", "-CONCAT(item.i / 2.0, item.j)", [-1.05, -2.01], id="quotient-in-the-call"),
    _on("sqlite", "-CONCAT('-', item.i & 3)", [2, 0], id="bitwise-in-the-call"),
    _on("sqlite", "100 / CONCAT(item.s, item.i > 2)", [None, None], id="comparison-in-the-call"),
]
for _engine in ("duckdb", "postgres"):
    VALUES += [
        _on(
            _engine,
            'CONCAT(item.s, MOD(item.i, 3), item.i > 2) COLLATE "C"',
            ["a2false", "B1true"],
            id="comparison-in-the-call",
        )
    ]


@pytest.mark.parametrize(("engine", "sql", "expected"), VALUES)
def test_the_call_is_one_operand(run: Run, engine: str, sql: str, expected: list[Any]) -> None:
    got = run(engine, _written(sql, engine))
    assert got == expected
    assert [type(value) for value in got] == [type(value) for value in expected]


# each place of the call that gets parentheses
PLACES = [
    *(f"{{}} {sign} 2" for sign in ("+", "-", "*", "/", "%", "DIV")),
    *(f"2 {sign} {{}}" for sign in ("+", "-", "*", "/", "%", "DIV", "&", "|", "<<", ">>", "^")),
    "MOD({}, 2)",
    "MOD(2, {})",
    "-{}",
    "~{}",
    "{}[1]",
    "{}[1:2]",
    '{} COLLATE "C"',
    "item.tz AT TIME ZONE {}",
]
PATHS = [
    "JSON_EXTRACT(item.js, {})",
    "JSON_EXTRACT_SCALAR(item.js, {})",
    "JSON_EXTRACT_PATH_TEXT(item.js, {})",
    "item.js -> {}",
    "item.js ->> {}",
]


@pytest.mark.parametrize("engine", ["sqlite", "duckdb", "postgres"])
@pytest.mark.parametrize("place", PLACES + PATHS)
def test_each_place_has_the_text_of_the_written_join(place: str, engine: str) -> None:
    """The text is the one of ``(a || b)`` written by the author. PostgreSQL gets no parentheses
    around a path: sqlglot writes an operator there that reads a key."""
    if engine == "postgres" and place in PATHS:
        assert f"({S_I})" not in _written(place.format("CONCAT(item.s, item.i)"), engine)
        return
    text = _written(place.format("CONCAT(item.s, item.i)"), engine)
    assert text == _written(place.format("(item.s || item.i)"), engine)
    assert f"({S_I})" in text


# a call in another place, and || written by the author: the text of the item, the same on every
# engine it runs on, and its values (None: the engine refuses it, as before)
KEPT: dict[str, tuple[str, str, dict[str, list[Any] | None]]] = {
    "comparison": (
        "CONCAT(item.s, item.i) = 'a2'",
        f"{S_I} = 'a2'",
        {"sqlite": [1, 0], "duckdb": [True, False], "postgres": [True, False]},
    ),
    "function": (
        "LENGTH(CONCAT(item.s, item.i))",
        f"LENGTH({S_I})",
        {"sqlite": [2, 2], "duckdb": [2, 2], "postgres": [2, 2]},
    ),
    "text-join": (
        "item.s || CONCAT(item.i, item.j)",
        f'{S_I} || "item"."j"',
        {"sqlite": ["a25", "B41"], "duckdb": ["a25", "B41"], "postgres": ["a25", "B41"]},
    ),
    "call-in-a-call": (
        "CONCAT(item.s, CONCAT(item.i, item.j))",
        f'{S_I} || "item"."j"',
        {"sqlite": ["a25", "B41"], "duckdb": ["a25", "B41"], "postgres": ["a25", "B41"]},
    ),
    "parentheses-of-the-author": (
        "item.i + (CONCAT(item.s, item.i))",
        f'"item"."i" + ({S_I})',
        {"sqlite": [2, 4], "duckdb": None, "postgres": None},
    ),
    "null-in-a-comparison": (
        "CONCAT(item.s, NULLIF(item.t, 'b')) = 'Bc'",
        '"item"."s" || NULLIF("item"."t", \'b\') = \'Bc\'',
        {"sqlite": [None, 1], "duckdb": [None, True], "postgres": [None, True]},
    ),
    "second-in-the-body-of-an-arrow": (
        "UPPER(js -> '$' || CONCAT(item.i, item.j))",
        f"UPPER(\"js\" -> '$' || {I_J})",
        {"sqlite": ['{"A":4,"AB":9}25', '{"B":5}41']},
    ),
    "function-after-an-arrow": (
        "UPPER(js -> POWER(CONCAT('1', item.i), 2))",
        'UPPER("js" -> POWER(\'1\' || "item"."i", 2))',
        {"sqlite": [None, None]},
    ),
    "literals-side-by-side": (
        "-'1' '2'",
        "-'1' || '2'",
        {"sqlite": ["-12", "-12"], "duckdb": None},
    ),
    "json-value": (
        "JSON_EXTRACT_SCALAR(CONCAT('{\"a\": ', item.i, '}'), '$.a')",
        "'{\"a\": ' || \"item\".\"i\" || '}' ->> '$.a'",
        {"sqlite": [2, 4], "duckdb": ["2", "4"]},
    ),
    "tighter-operator-in-a-text-join": (
        "item.s || item.i * 2",
        f"{S_I} * 2",
        {"duckdb": ["a4", "B8"], "postgres": ["a4", "B8"]},
    ),
}
WS = (
    "-CASE WHEN '' IS NULL OR '1' IS NULL OR \"item\".\"i\" IS NULL THEN NULL"
    " ELSE CONCAT_WS('', '1', \"item\".\"i\") END"
)
KEPT["concat-ws"] = (
    "-CONCAT_WS('', '1', item.i)",
    WS,
    {"sqlite": [-12, -14], "duckdb": None, "postgres": None},
)


@pytest.mark.parametrize(
    ("engine", "name"), [_on(engine, name, id=name) for name in KEPT for engine in KEPT[name][2]]
)
def test_every_other_form_keeps_its_text(run: Run, engine: str, name: str) -> None:
    sql, item, values = KEPT[name]
    text = _written(sql, engine)
    assert text.startswith(f'SELECT {item} AS "v" FROM "item"')
    expected = values[engine]
    if expected is None:
        with pytest.raises((sqlite3.Error, duckdb.Error, psycopg.Error)):
            run(engine, text)
    else:
        assert run(engine, text) == expected


@pytest.mark.parametrize(
    "engine", [_on(engine, id="null") for engine in ("sqlite", "duckdb", "postgres")]
)
def test_a_null_argument_still_makes_the_call_null(run: Run, engine: str) -> None:
    text = _written("CONCAT(item.s, NULLIF(item.t, 'b')) COLLATE \"C\"", engine)
    join = '"item"."s" || NULLIF("item"."t", \'b\')'
    grouped, plain = (
        f'SELECT {part} COLLATE "C" AS "v" FROM "item"' for part in (f"({join})", join)
    )
    assert text.startswith((grouped, plain))
    assert run(engine, text) == [None, "Bc"]


@pytest.mark.parametrize("engine", ["sqlite", "duckdb", "postgres"])
def test_a_call_in_another_place_keeps_its_text_beside_a_covered_one(engine: str) -> None:
    text = _written("CONCAT(item.s, CONCAT(item.i, item.j)) || -CONCAT(item.s, item.i)", engine)
    assert text.startswith(f'SELECT {S_I} || "item"."j" || -({S_I}) AS "v"')


@pytest.mark.parametrize(
    ("sql", "dialect", "item"),
    [
        ("-CONCAT(item.s)", "sqlite", '-"item"."s"'),
        (
            "LIST_TRANSFORM(xs, x -> CONCAT(x, 'a'))",
            "duckdb",
            """LIST_TRANSFORM("xs", "x" -> "x" || 'a')""",
        ),
        ("CONCAT(item.s, item.i) * 2", "redshift", f"{S_I} * 2"),
        ("CONCAT(item.i, item.j) & 7", "duckdb", f"{I_J} & 7"),
    ],
    ids=["one-argument", "lambda", "another-dialect", "left-of-a-bitwise-operator"],
)
def test_what_is_left_out_keeps_its_text(sql: str, dialect: str, item: str) -> None:
    assert _written(sql, dialect).startswith(f'SELECT {item} AS "v"')


@pytest.mark.parametrize("engine", ["sqlite", "duckdb", "postgres"])
def test_a_long_text_join_in_a_call_is_written(engine: str) -> None:
    chain = " || ".join(["item.s"] * 1500)
    assert _written(f"CONCAT('x', {chain}) COLLATE \"C\"", engine).count("||") == 1500


@pytest.mark.parametrize("engine", ["sqlite", "duckdb", "postgres"])
@pytest.mark.parametrize(
    ("argument", "item"),
    [
        (
            "CASE WHEN item.i = 2 AND NOT item.j > 1 + 2 * item.i THEN 1 ELSE 2 END",
            'CASE WHEN "item"."i" = 2 AND NOT "item"."j" > 1 + 2 * "item"."i" THEN 1 ELSE 2 END',
        ),
        (
            "COALESCE(item.i - 1 + 2 - 3, 0)",
            'COALESCE("item"."i" - 1 + 2 - 3, 0)',
        ),
        ("item.i > 2 AND item.j < 5", '("item"."i" > 2 AND "item"."j" < 5)'),
        ("item.i - 1 + 2 - 3", '("item"."i" - 1 + 2 - 3)'),
        ("COALESCE(MOD(item.i, 3) + 2, 0)", 'COALESCE(("item"."i" % 3) + 2, 0)'),
        ("COALESCE(-MOD(item.i, 3), 0)", 'COALESCE(-("item"."i" % 3), 0)'),
        ("COALESCE(CONCAT(item.i, item.s) & 7, 0)", f"COALESCE(({I_S}) & 7, 0)"),
    ],
    ids=[
        "conditions",
        "sum-in-a-function",
        "and",
        "sum",
        "mod-in-a-sum",
        "sign-of-a-mod",
        "left-of-and",
    ],
)
def test_only_what_loses_its_grouping_gets_parentheses(
    argument: str, item: str, engine: str
) -> None:
    text = _written(f'CONCAT(item.s, {argument}) COLLATE "C"', engine)
    assert text.startswith(f'SELECT ("item"."s" || {item}) COLLATE "C" AS "v"')


def test_a_json_path_on_postgres_keeps_its_text_inside_a_call() -> None:
    text = _written(f'CONCAT(item.s, LENGTH({PATH})) COLLATE "C"', "postgres")
    assert '\'$.\' || "item"."k"' in text and '(\'$.\' || "item"."k")' not in text
