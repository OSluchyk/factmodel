"""The columns of a view, judged by the engine: the second grid.

A view over plain tables, its select list built from a pool of items in several shapes of query.
The engine says whether the text is valid and which columns the view has; no answer is written by
hand. The reader is right when it gives those names and says nothing. It is a finding when the
names differ and nothing says so, when the view is said though it is read right, and when the
reader ends with any error but its own.

With ``FACT_NAME_GRID=1`` every pair of items and 600 triples run in every shape; without it
every item alone, the pairs of the items sqlglot is known to lose, and a sample of the rest.
DuckDB and SQLite run in process, PostgreSQL when ``FACT_PG_DSN`` is set.
"""

import itertools
import random
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

import factmodel.adapters.git as git
from factmodel.adapters.base import AdapterError
from tests.adapters.helpers import PG_DSN
from tests.adapters.test_names_grid import WHOLE

Ask = Callable[[str], list[str] | None]
# three columns that sqlglot, not the engine, may take for syntax
SETUP = """CREATE TABLE t (a integer, b integer, c varchar(9), d date, "fetch" integer,
  "lateral" integer, "any" integer);
CREATE TABLE u (a integer, e integer);
"""
AT = SETUP.count("\n") + 1  # the line of the view

PLAIN = [
    *("a", "t.a", "b AS bb", "c cc", "t.b bb2", "a + b AS s", "a + b", "-a AS neg", "t.*", "*"),
    *("a b", "b AS a", 'b AS "A"', "fetch", "lateral", "any", "t.fetch", "t.any"),
    *("coalesce(a, b, 0) AS co", "CASE WHEN a > b THEN 1 ELSE 2 END AS cs", "a % 2 AS md"),
    *("CAST(a AS numeric(10,2)) AS cn", "a::numeric(10,2) AS pc", "cast(d AS varchar(10)) AS dv"),
    *("ARRAY[a, b] AS arr", "[a, b] AS lst", "{'x': a, 'y': b} AS st", "(a, b) AS rw"),
    *("(SELECT max(e) FROM u) AS sub", "EXTRACT(year FROM d) AS yr"),
    *("a IS DISTINCT FROM b AS df", "a IS NOT DISTINCT FROM b AS nd", "NOT a = b AS nt"),
    *("'x, y' AS str", '"a" AS qa', 'a AS "x,y"', 'd AS "from"', "c || ', ' || c AS cat"),
    *("a < b AS lt", "c > 'm' AS gt", "a < b", "a BETWEEN 1 AND 2 AS bt", "a IN (1, 2, 3) AS inn"),
    *("substring(c FROM 1 FOR 2) AS sb", "trim(both ' ' from c) AS tm"),
    *("position('x' IN c) AS ps", "row_number() OVER (PARTITION BY a, b ORDER BY c) AS rn"),
]
ALIASES = [
    *("limit", "window", "union", "where", "order", "group", "having", "into", "except"),
    *("intersect", "select", "qualify", "first", "last", "any", "lateral", "describe", "type"),
    *("key", "index", "view", "distinct", "from", "fetch", "values"),
]
CONSTANTS = ["1 AS one", "'x, y' AS str", "NULL AS nul", "TRUE AS tr", "current_date AS cd"]
POOL = [*PLAIN, *CONSTANTS, *(f"a AS {word}" for word in ALIASES)]
# what sqlglot may lose, and the aliases that end a list read without care
HARD = ["fetch", "lateral", "any", "b AS a", "a AS from", "a AS fetch", "a AS values"]
SHAPES = [
    "AS SELECT {i} FROM t",
    "AS SELECT DISTINCT {i} FROM t",
    "AS SELECT ALL {i} FROM t",
    "AS SELECT {i} FROM t WHERE a > 0 ORDER BY 1 LIMIT 5",
    "AS WITH q AS (SELECT * FROM t) SELECT {i} FROM q AS t",
    "AS SELECT {i} FROM t UNION ALL SELECT {i} FROM t",
    "AS (SELECT {i} FROM t)",
    "AS SELECT {i}, FROM t",
    "({l}) AS SELECT {i} FROM t",
]
# queries with no FROM, where the word after the list is all that ends it
BARE = [
    "AS SELECT {i} UNION ALL VALUES {v}, {v}",
    "AS SELECT {i} EXCEPT VALUES {v}, {v}",
    "AS SELECT {i} INTERSECT VALUES {v}, {v}",
    "AS SELECT {i} ORDER BY 1, 1",
    "AS SELECT {i} GROUP BY 1, 1",
    "AS SELECT {i} LIMIT 1, 2",
    "AS SELECT {i} WINDOW w1 AS (ORDER BY 1), w2 AS (ORDER BY 1)",
]


def _views() -> Iterator[str]:
    """The texts of the views, after their name."""
    rng = random.Random(60)
    pairs = list(itertools.combinations(POOL, 2))
    lists: list[tuple[str, ...]] = [(item,) for item in POOL]
    for shape in SHAPES:
        sample = [*itertools.permutations(HARD, 2), *rng.sample(pairs, 60)]
        more = pairs if WHOLE else sample
        threes = rng.sample(list(itertools.combinations(POOL, 3)), 600 if WHOLE else 10)
        for items in (*lists, *more, *threes):
            yield _text(shape, items)
    for shape in BARE:
        for n in (1, 2, 3):
            for items in itertools.combinations(CONSTANTS, n):
                yield _text(shape, items)


def _text(shape: str, items: tuple[str, ...]) -> str:
    listed = ", ".join(f"l{k}" for k in range(len(items)))
    values = f"({', '.join(['NULL'] * len(items))})"
    text = shape.replace("{l}", listed).replace("{v}", values)
    return text.replace("{i}", ", ".join(items))


# --- the engines ----------------------------------------------------------------------------


@contextmanager
def _engine(dialect: str) -> Iterator[Ask]:
    """What answers with the columns of a view, or None when the engine refuses the text."""
    if dialect == "sqlite":
        lite = sqlite3.connect(":memory:")
        lite.executescript(SETUP)
        yield _asker(lite, sqlite3.Error, "PRAGMA table_info(vv)", 1)
        lite.close()
    elif dialect == "duckdb":
        import duckdb

        duck = duckdb.connect()
        duck.execute(SETUP)
        yield _asker(duck, duckdb.Error, "DESCRIBE vv", 0)
        duck.close()
    else:
        import psycopg

        assert PG_DSN is not None
        name = f"fact_views_{uuid.uuid4().hex}"
        with psycopg.connect(PG_DSN, autocommit=True) as server:
            server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
            try:
                with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                    conn.prepare_threshold = None  # the same text reads another view each time
                    conn.execute(SETUP)
                    columns = (
                        "SELECT attname FROM pg_attribute WHERE attrelid = 'vv'::regclass "
                        "AND attnum > 0 ORDER BY attnum"
                    )
                    yield _asker(conn, psycopg.Error, columns, 0)
            finally:
                server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]


def _asker(conn: Any, refusal: type[Exception], columns: str, at: int) -> Ask:
    def ask(view: str) -> list[str] | None:
        conn.execute("DROP VIEW IF EXISTS vv")
        try:
            conn.execute(view)
            # SQLite looks into the query of a view only when the view is used
            conn.execute("SELECT * FROM vv LIMIT 0")
            return [row[at] for row in conn.execute(columns).fetchall()]
        except refusal:
            return None

    return ask


# --- the reading ----------------------------------------------------------------------------


def _findings(dialect: str, views: Iterable[str], ask: Ask) -> tuple[int, list[str]]:
    """How many of the views the engine accepts, and what is wrong in the reading of them."""
    accepted, found = 0, []
    for rest in views:
        view = f"CREATE VIEW vv {rest}"
        truth = ask(view)
        if truth is None:
            continue
        accepted += 1
        unread: list[int] = []
        in_part: list[str] = []
        try:
            objects, _ = git.read_ddl(
                f"{SETUP}{view};\n", dialect, True, unread, None, None, in_part
            )
        except AdapterError:
            continue
        except Exception as error:
            found.append(f"error: {view}: {type(error).__name__}: {error}")
            continue
        held = next((o for o in objects if o["name"] == "vv"), None)
        names = None if held is None else [f["name"] for f in held["fields"]]
        said = "vv" in in_part or AT in unread
        right = names is not None and _folded(names) == _folded(truth)
        if right == said:
            what = "said though right" if right else "silent"
            found.append(f"{what}: {view}: the engine has {truth}, the reader {names}")
    return accepted, found


def _folded(names: list[str]) -> list[str]:
    return [name.lower() for name in names]


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite", "postgres"])
def test_the_columns_of_a_view_are_read_right_or_the_view_is_said(dialect: str) -> None:
    if dialect == "postgres" and not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    with _engine(dialect) as ask:
        accepted, found = _findings(dialect, _views(), ask)
    assert accepted > (5000 if WHOLE else 400)
    assert not found, "\n".join(found)


def test_the_grid_of_views_reports_what_is_wrong(monkeypatch: pytest.MonkeyPatch) -> None:
    real = git.read_ddl
    views = ["AS SELECT a, b FROM t", "AS SELECT nothing FROM t", "AS SELECT a + b FROM t"]

    def broken(how: str) -> Callable[..., Any]:
        def read(text: str, *args: Any) -> Any:
            objects, lines = real(text, *args)
            view = next(o for o in objects if o["name"] == "vv")
            if how == "silent":
                view["fields"] = view["fields"][:1]
            elif how == "renamed" and view["fields"]:  # as many names, one of them another
                view["fields"] = [*view["fields"][:-1], {**view["fields"][-1], "name": "zz"}]
            elif how == "swapped":  # the same names, in another order
                view["fields"] = view["fields"][::-1]
            elif how == "said":
                args[-1].append("vv")
            elif how == "error":
                raise TypeError("not the reader's own")
            return objects, lines

        return read

    with _engine("sqlite") as ask:
        assert _findings("sqlite", views, ask) == (2, [])  # SQLite refuses none but the second
        for how, what, count in (
            ("silent", "silent: CREATE VIEW vv AS SELECT a, b FROM t:", 1),
            ("renamed", "silent: CREATE VIEW vv AS SELECT a, b FROM t:", 1),
            ("swapped", "silent: CREATE VIEW vv AS SELECT a, b FROM t:", 1),
            ("said", "said though right: CREATE VIEW vv AS SELECT a, b FROM t:", 1),
            ("error", "error: CREATE VIEW vv AS SELECT a, b FROM t: TypeError:", 2),
        ):
            monkeypatch.setattr(git, "read_ddl", broken(how))
            _, found = _findings("sqlite", views, ask)
            assert len(found) == count and found[0].startswith(what), (how, found)
