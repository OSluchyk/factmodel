"""``fact propose joins`` names a table that may hold a row per version by its dates (D-059):
for one identifier the next row starts where the row before it ends."""

import datetime as dt
import importlib.util
import os
import uuid
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from factmodel import propose
from factmodel.adapters.sql import measure
from factmodel.io.yaml_strict import load
from tests.examples.test_chinook import _seed
from tests.propose.test_propose import _model, _propose

PG_DSN = os.environ.get("FACT_PG_DSN")

Row = tuple[Any, ...]


def _day(n: int) -> str:
    return (dt.date(2020, 1, 1) + dt.timedelta(days=n)).isoformat()


def _insert(table: str, rows: Sequence[Row]) -> str:
    def text(v: Any) -> str:
        return "NULL" if v is None else str(v) if isinstance(v, int) else f"'{v}'"

    values = ", ".join("(" + ", ".join(map(text, row)) + ")" for row in rows)
    return f"INSERT INTO {table} VALUES {values}"


def _chain(things: int, versions: int, step: int, gap: int, last: str | None) -> list[Row]:
    """(surrogate key, thing, start, end): ``versions`` rows for each thing, each ``step`` days
    from the next, whose end lies ``gap`` days before the next start."""
    rows: list[Row] = []
    for thing in range(1, things + 1):
        for v in range(versions):
            end = _day((v + 1) * step - gap) if v < versions - 1 else last
            rows.append((len(rows) + 1, thing, _day(v * step), end))
    return rows


HISTORY = "(sk INTEGER NOT NULL, thing INTEGER NOT NULL, since DATE, until DATE)"
MOMENTS = "(sk INTEGER NOT NULL, thing INTEGER NOT NULL, since TIMESTAMP, until TIMESTAMP)"


def _seconds(rows: Sequence[Row], end: str) -> list[Row]:
    """The rows with a time of day: a start at midnight, an end at the time given."""
    return [
        (sk, thing, f"{since} 00:00:00", until and f"{until} {end}")
        for sk, thing, since, until in rows
    ]


def _mixed() -> list[Row]:
    """Three things of three versions; of six ends four lie a day before the next start and
    two on it. No way holds for 90%."""
    rows = _chain(3, 3, 100, 1, None)
    return [
        (sk, thing, since, _day(100) if (sk, thing) in ((1, 1), (4, 2)) else until)
        for sk, thing, since, until in rows
    ]


def _mixed_moments() -> list[Row]:
    """Four things of three versions; of eight next rows four start on the end of the row
    before, and four a second after it."""
    on_the_end = _seconds(_chain(4, 3, 100, 0, None), "00:00:00")
    last_second = _seconds(_chain(4, 3, 100, 1, None), "23:59:59")
    return [(a if a[0] % 3 == 1 else b) for a, b in zip(on_the_end, last_second, strict=True)]


def _together() -> list[Row]:
    """Two rows of a thing start on one day, and only one of them ends where the next starts.
    The other ends later or is open, so it is read last, in whatever order they were loaded."""
    first = [
        [(_day(0), _day(10)), (_day(0), _day(50)), (_day(10), None)],
        [(_day(0), _day(50)), (_day(0), _day(10)), (_day(10), None)],
        [(_day(0), None), (_day(0), _day(10)), (_day(10), None)],
        [(_day(0), _day(10)), (_day(0), None), (_day(10), None)],
    ]
    rows = [(thing, *dates) for thing, many in enumerate(first, start=1) for dates in many]
    rows += [(thing + 4, *dates) for _, thing, *dates in _chain(192, 2, 9, 0, None)]
    return [(sk, *row) for sk, row in enumerate(rows, start=1)]


# table -> (columns, rows). Each table is a case of its own; no table refers to another.
TABLES: dict[str, tuple[str, list[Row]]] = {
    # the end is the first day the version does not hold; the last version has no end
    "exclusive_end": (HISTORY, _chain(4, 3, 100, 0, None)),
    # the end is the last day; the last version ends on a day that stands for "open"
    "inclusive_end": (HISTORY, _chain(4, 3, 100, 1, "9999-12-31")),
    # the end is the last second of a day
    "last_second": (MOMENTS, _seconds(_chain(4, 3, 100, 1, "9999-12-31"), "23:59:59")),
    # the end is the last tenth of a second of a day
    "last_fraction": (MOMENTS, _seconds(_chain(4, 3, 100, 1, None), "23:59:59.900")),
    "same_moment": (MOMENTS, _seconds(_chain(4, 3, 100, 0, None), "00:00:00")),
    # 200 rows, two of them without a start: 1% exactly. The rows left still follow
    "null_starts": (
        HISTORY,
        [
            (sk, thing, None if sk in (1, 4) else since, until)
            for sk, thing, since, until in _chain(100, 2, 100, 0, None)[:200]
        ],
    ),
    # 200 rows, three of them without a start
    "more_null_starts": (
        HISTORY,
        [
            (sk, thing, None if sk in (1, 3, 5) else since, until)
            for sk, thing, since, until in _chain(100, 2, 100, 0, None)
        ],
    ),
    "mixed_ends": (HISTORY, _mixed()),
    "mixed_moments": (MOMENTS, _mixed_moments()),
    "start_together": (HISTORY, _together()),
    # stays in a hospital: a start, an end, a key, no overlap; the next stay is months later
    "stay": (
        HISTORY,
        [
            (sk, t, since, _day((sk - 1) % 3 * 100 + 4))
            for sk, t, since, _ in _chain(4, 3, 100, 0, None)
        ],
    ),
    # every row starts and ends on one day, the next day has the next row
    "daily": (HISTORY, [(sk, t, since, since) for sk, t, since, _ in _chain(4, 30, 1, 0, None)]),
    # versions with an inclusive end, of 20 things; three of them last one day and end on it
    "one_day_versions": (
        HISTORY,
        [
            (sk, thing, _day(99) if sk in (1, 3, 5) else since, until)
            for sk, thing, since, until in _chain(20, 2, 100, 1, "9999-12-31")
        ],
    ),
    # a gap of two days, or an overlap of a day, is no way of its own
    "gap_of_two_days": (HISTORY, _chain(4, 3, 100, 2, None)),
    "overlap_of_a_day": (HISTORY, _chain(4, 3, 100, -1, None)),
    # one thing of 99 has a second row, and that row has no start: no row has a next row
    "no_row_left": (HISTORY, [*_chain(99, 1, 100, 0, "2020-03-01"), (100, 1, None, "2020-03-01")]),
    # nothing repeats, so no row has a next row
    "one_row_each": (HISTORY, _chain(12, 1, 100, 0, "2020-03-01")),
}


def _run(url: str, statements: Sequence[str]) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        for statement in statements:
            conn.exec_driver_sql(statement)
    engine.dispose()


@pytest.fixture(scope="module", params=["sqlite", "duckdb", "postgres"])
def database(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """The tables above on one engine: (engine, URL)."""
    name: str = request.param
    folder = tmp_path_factory.mktemp(name)
    schema = None
    if name == "sqlite":
        url = f"sqlite:///{folder / 'rows.db'}"
    elif name == "duckdb":
        if importlib.util.find_spec("duckdb_engine") is None:
            pytest.skip("extra [duckdb] not installed")
        url = f"duckdb:///{folder / 'rows.duckdb'}"
    else:
        if PG_DSN is None:
            pytest.skip("needs FACT_PG_DSN")
        schema = f"follow_{uuid.uuid4().hex[:8]}"
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
    statements = [f'CREATE SCHEMA "{schema}"'] * bool(schema)
    for table, (columns, rows) in TABLES.items():
        statements += [f"CREATE TABLE {table} {columns}", _insert(table, rows)]
    try:
        _run(url, statements)
        yield name, url
    finally:
        if schema:
            _run(url, [f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'])


def _classes(columns: str) -> dict[str, str]:
    parts = [c.split()[:2] for c in columns.strip("()").split(", ")]
    return {name: kind.lower() for name, kind in parts}


def _stats(session: propose.Session, table: str, columns: str) -> dict[str, propose.ColumnStats]:
    classes = _classes(columns)
    got = session.one("stats", propose.column_stats(table, list(classes)), [table])
    assert got is not None
    return {
        name: propose.ColumnStats(
            table,
            name,
            cls,
            int(got["row_count"]),
            int(got[f"non_null_{i}"]),
            int(got[f"distinct_{i}"]),
        )
        for i, (name, cls) in enumerate(classes.items())
    }


def _hint(database: tuple[str, str], table: str) -> propose.VersionsHint | None:
    engine, url = database
    session = propose.Session(run=lambda queries: measure(url, queries), dialect=engine)
    found = propose.rows_that_follow(session, table, _stats(session, table, TABLES[table][0]))
    assert session.failed == []
    return found


@pytest.mark.parametrize(
    ("table", "next_start", "adjacent", "transitions", "null_starts"),
    [
        ("exclusive_end", "at_end", 8, 8, 0),
        ("inclusive_end", "day_after_end", 8, 8, 0),
        ("last_second", "second_after_end", 8, 8, 0),
        ("same_moment", "at_end", 8, 8, 0),
        # the first row of thing 1 and the second of thing 2 have no start
        ("null_starts", "at_end", 98, 98, 2),
        ("last_fraction", "second_after_end", 8, 8, 0),
        # neither of the two rows that start together is followed by the next start
        ("start_together", "at_end", 192, 200, 0),
    ],
)
def test_the_three_engines_name_the_same_tables_with_the_same_counts(
    database: tuple[str, str],
    table: str,
    next_start: str,
    adjacent: int,
    transitions: int,
    null_starts: int,
) -> None:
    rows = TABLES[table][1]
    assert _hint(database, table) == propose.VersionsHint(
        object=table,
        fields=("thing",),
        start="since",
        end="until",
        next_start=next_start,
        transitions=transitions,
        adjacent=adjacent,
        row_count=len(rows),
        distinct=len({thing for _, thing, *_ in rows}),
        null_starts=null_starts,
        key_columns=("sk",),
    )


@pytest.mark.parametrize(
    "table",
    [
        "more_null_starts",
        "mixed_ends",
        "mixed_moments",
        "stay",
        "daily",
        "one_day_versions",
        "gap_of_two_days",
        "overlap_of_a_day",
        "no_row_left",
        "one_row_each",
    ],
)
def test_the_three_engines_leave_the_other_tables_unnamed(
    database: tuple[str, str], table: str
) -> None:
    assert _hint(database, table) is None


# SQLite keeps a date as the text that was loaded -----------------------------------------------


def _sqlite_hint(tmp_path: Path, columns: str, rows: Sequence[Row]) -> propose.VersionsHint | None:
    url = f"sqlite:///{tmp_path / 'text.db'}"
    _run(url, [f"CREATE TABLE history {columns}", _insert("history", rows)])
    session = propose.Session(run=lambda queries: measure(url, queries), dialect="sqlite")
    return propose.rows_that_follow(session, "history", _stats(session, "history", columns))


def test_sqlite_compares_dates_written_in_two_forms(tmp_path: Path) -> None:
    rows = [
        (sk, thing, f"{since}T00:00:00", until)
        for sk, thing, since, until in _chain(4, 3, 100, 1, None)
    ]
    found = _sqlite_hint(tmp_path, MOMENTS, rows)
    assert found is not None
    assert (found.next_start, found.adjacent, found.transitions) == ("day_after_end", 8, 8)


def test_sqlite_compares_what_it_reads_no_date_in_as_it_is(tmp_path: Path) -> None:
    # seconds since 1970, too large for a Julian day: the end is still the next start
    rows = [
        (sk, thing, 1_600_000_000 + sk, 1_600_000_001 + sk)
        for sk, thing, *_ in _chain(4, 3, 100, 0, None)
    ]
    found = _sqlite_hint(tmp_path, MOMENTS, rows)
    assert found is not None
    assert (found.next_start, found.adjacent, found.transitions) == ("at_end", 8, 8)


# The bounds and the choice, on counts written by hand ------------------------------------------


def _column(name: str, cls: str, rows: int, non_null: int, distinct: int) -> propose.ColumnStats:
    return propose.ColumnStats("t", name, cls, rows, non_null, distinct)


def _asked(
    columns: Sequence[propose.ColumnStats],
    before: Mapping[tuple[str, str], int] | None = None,
    counts: Mapping[tuple[str, str], Mapping[str, int]] | None = None,
    refused: str = "",
) -> tuple[propose.VersionsHint | None, list[str], list[str]]:
    """The hint over the counts given, the ids of the queries sent, and of the failed ones.

    ``before``: rows whose first date lies before the second, 0 for a pair not given.
    ``counts``: the answer for an identifier and a start."""
    dates = [c for c in columns if c.type_class in ("date", "timestamp") and c.non_null]
    ids: list[str] = []

    def run(queries: list[tuple[str, str]]) -> list[dict[str, Any]]:
        [(query, _)] = queries
        ids.append(query)
        if query == refused:
            return [{"probe": query, "error": "QUERY FAILED"}]
        if query == "before-t":
            pairs = [
                (s.field, e.field)
                for s in dates
                if (s.row_count - s.non_null) * 100 <= s.row_count
                for e in dates
                if s is not e and s.type_class == e.type_class
            ]
            got = {f"before_{i}": (before or {}).get(p, 0) for i, p in enumerate(pairs)}
            return [{"probe": query, "measurement": got}]
        _, _, identifier, start = query.split("-")
        return [{"probe": query, "measurement": dict((counts or {})[(identifier, start)])}]

    session = propose.Session(run=run, dialect="sqlite")
    found = propose.rows_that_follow(session, "t", {c.field: c for c in columns})
    return found, ids, session.failed


def _history(rows: int = 200, ids: int = 100, nulls: int = 0) -> list[propose.ColumnStats]:
    return [
        _column("id", "text", rows, rows, ids),
        _column("a", "date", rows, rows - nulls, 50),
        _column("b", "date", rows, rows, 50),
    ]


def test_the_share_is_a_bound_that_includes_its_own_value() -> None:
    for adjacent, named in ((90, True), (89, False)):
        counts = {("id", "a"): {"transitions": 100, "at_end_0": adjacent}}
        found, ids, _ = _asked(_history(), {("a", "b"): 200}, counts)
        assert (found is not None) is named
        assert ids == ["before-t", "next-t-id-a"]


def test_as_many_rows_before_their_end_as_the_share_asks_for_are_enough() -> None:
    counts = {("id", "a"): {"transitions": 100, "at_end_0": 90}}
    found, _, _ = _asked(_history(), {("a", "b"): 90}, counts)
    assert found is not None and found.adjacent == 90


def test_the_columns_that_are_a_key_on_their_own_are_shown() -> None:
    columns = [
        _column("sk", "integer", 200, 200, 200),
        _column("code", "text", 200, 200, 200),
        _column("old_code", "text", 200, 199, 199),  # unique, and null once
        _column("price", "decimal", 200, 200, 200),
        *_history(),
    ]
    counts = {("id", "a"): {"transitions": 100, "at_end_0": 100}}
    found, _, _ = _asked(columns, {("a", "b"): 200}, counts)
    assert found is not None and found.key_columns == ("sk", "code")


def test_each_way_is_counted_apart() -> None:
    both = {"transitions": 100, "at_end_0": 50, "day_after_end_0": 50}
    assert _asked(_history(), {("a", "b"): 200}, {("id", "a"): both})[0] is None
    one = {"transitions": 100, "at_end_0": 10, "day_after_end_0": 90}
    found, _, _ = _asked(_history(), {("a", "b"): 200}, {("id", "a"): one})
    assert found is not None
    assert (found.next_start, found.adjacent) == ("day_after_end", 90)


def test_the_share_of_null_starts_is_a_bound_that_includes_its_own_value() -> None:
    counts = {("id", "a"): {"transitions": 98, "at_end_0": 98}}
    before = {("a", "b"): 198}
    found, _, _ = _asked(_history(nulls=2), before, counts)
    assert found is not None and found.null_starts == 2
    found, ids, _ = _asked(_history(nulls=3), before, counts)
    # b has no null, so the pair is still asked for the other way round
    assert found is None and ids == ["before-t"]


def test_a_table_without_the_columns_costs_no_query() -> None:
    history = _history()
    assert _asked(history[:2])[1] == []  # one date
    assert _asked(history[1:])[1] == []  # no identifier
    for cls in ("decimal", "date", "time"):
        assert _asked([_column("id", cls, 200, 200, 100), *history[1:]])[0] is None, cls
    assert _asked([_column("id", "text", 200, 199, 100), *history[1:]])[1] == []  # a null
    assert _asked([_column("id", "text", 200, 200, 200), *history[1:]])[1] == []  # unique
    # a date and a timestamp are no pair, and neither is a date that is null on every row
    assert _asked([*history[:2], _column("b", "timestamp", 200, 200, 50)])[1] == []
    assert _asked([*history[:2], _column("b", "date", 200, 0, 0)])[1] == []


def test_no_query_is_sent_where_the_counts_leave_the_share_out_of_reach() -> None:
    # 100 rows have a next row, so 90 have to start before their end
    assert _asked(_history(), {("a", "b"): 89})[1] == ["before-t"]
    # an identifier of two values and two starts: at most two rows are followed
    few = [_column("id", "text", 200, 200, 2), _column("a", "date", 200, 200, 2), _history()[2]]
    assert _asked(few, {("a", "b"): 200})[1] == ["before-t"]


def test_a_table_whose_query_failed_is_not_named_and_the_query_is() -> None:
    before, counts = {("a", "b"): 200}, {("id", "a"): {"transitions": 100, "at_end_0": 100}}
    for refused in ("before-t", "next-t-id-a"):
        found, _, failed = _asked(_history(), before, counts, refused)
        assert found is None and failed == [refused]


def test_a_query_that_failed_for_one_identifier_leaves_the_others_to_speak() -> None:
    columns = [_column("batch", "text", 200, 200, 100), *_history()]
    counts = {("id", "a"): {"transitions": 100, "at_end_0": 100}}
    found, _, failed = _asked(columns, {("a", "b"): 200}, counts, "next-t-batch-a")
    assert found is not None and found.fields == ("id",)
    assert failed == ["next-t-batch-a"]


def test_the_identifier_is_the_column_with_the_most_rows_that_are_followed() -> None:
    """One person may have two identifiers and one number: by the number more rows have a next
    row, and fewer of them are followed."""
    number = _column("number", "text", 200, 200, 98)
    batch = _column("batch", "text", 200, 200, 104)
    counts = {
        ("id", "a"): {"transitions": 100, "at_end_0": 99},
        ("number", "a"): {"transitions": 102, "at_end_0": 98},
        ("batch", "a"): {"transitions": 96, "at_end_0": 96},
    }
    history = _history()
    for columns in ([number, batch, *history], [*history, batch, number]):
        found, _, _ = _asked(columns, {("a", "b"): 200}, counts)
        assert found is not None and (found.fields, found.adjacent) == (("id",), 99)
    # on a tie the fewest that are not followed
    counts[("batch", "a")] = {"transitions": 99, "at_end_0": 99}
    found, _, _ = _asked([number, *history, batch], {("a", "b"): 200}, counts)
    assert found is not None and (found.fields, found.transitions) == (("batch",), 99)


def test_columns_the_counts_do_not_tell_apart_are_named_together() -> None:
    same = {"transitions": 100, "at_end_0": 100}
    counts = {("id", "a"): same, ("name", "a"): same}
    columns = [*_history(), _column("name", "text", 200, 200, 100)]
    found, _, _ = _asked(columns, {("a", "b"): 200}, counts)
    assert found is not None and found.fields == ("id", "name")


def test_the_best_pair_of_dates_is_taken_whatever_the_order_of_the_columns() -> None:
    history = _history()
    loaded = _column("loaded", "date", 200, 200, 50)
    before = {("a", "b"): 200, ("a", "loaded"): 200, ("loaded", "b"): 200}
    counts = {
        ("id", "a"): {"transitions": 100, "at_end_0": 100, "at_end_1": 96},
        ("id", "loaded"): {"transitions": 100, "at_end_0": 97},
    }
    found, _, _ = _asked([*history, loaded], before, counts)
    assert found is not None and (found.start, found.end, found.adjacent) == ("a", "b", 100)
    # the same table, its columns the other way round
    counts[("id", "a")] = {"transitions": 100, "at_end_0": 96, "at_end_1": 100}
    found, _, _ = _asked([loaded, *reversed(history)], before, counts)
    assert found is not None and (found.start, found.end, found.adjacent) == ("a", "b", 100)
    # equal counts: the name decides, not the position
    counts = {
        ("id", "a"): {"transitions": 100, "at_end_0": 100, "at_end_1": 100},
        ("id", "loaded"): {"transitions": 100, "at_end_0": 100},
    }
    for columns in ([*history, loaded], [loaded, *reversed(history)]):
        found, _, _ = _asked(columns, before, counts)
        assert found is not None and (found.start, found.end) == ("a", "b")


def test_the_day_is_taken_from_the_next_start_on_every_engine() -> None:
    """An open end such as 9999-12-31 has no day after it, and T-SQL has no interval."""
    forms = {
        "bigquery": "`r`.`n0` - INTERVAL 1 DAY = `r`.`e0`",
        "duckdb": """"r"."n0" - INTERVAL '1' DAY = "r"."e0\"""",
        "postgres": """"r"."n0" - INTERVAL '1 DAY' = "r"."e0\"""",
        "snowflake": """"r"."n0" - INTERVAL '1 DAY' = "r"."e0\"""",
        "sqlite": """STRFTIME('%Y-%m-%d %H:%M:%f', "r"."n0", '-1 day') = "r"."e0\"""",
        "tsql": "DATEADD(day, -1, [r].[n0]) = [r].[e0]",
    }
    for dialect, form in forms.items():
        query = propose.next_starts("t", "id", "a", ["b"], False, dialect)
        text = query.sql(dialect=dialect, identify=True)
        assert form in text and "SECOND" not in text.upper(), dialect  # a date has no second


# The command -----------------------------------------------------------------------------------


def _script(tables: Mapping[str, tuple[str, Sequence[Row]]]) -> str:
    return "\n".join(
        f"CREATE TABLE {name} {columns};\n{_insert(name, rows)};"
        for name, (columns, rows) in tables.items()
    )


def _joins(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = load(root / "drafts" / "shop" / "joins.yaml").data
    return data


def test_a_dimension_of_a_star_is_named_though_no_table_refers_to_its_identifier(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The facts hold the surrogate key. Two rows of the dimension have no start date."""
    dimension = [
        (sk, f"thing {thing}", None if sk in (1, 4) else since, until)
        for sk, thing, since, until in _chain(100, 2, 100, 1, None)
    ]
    sales = [(i, i % 200 + 1, _day(i % 90)) for i in range(400)]
    root = _model(
        tmp_path,
        monkeypatch,
        _script(
            {
                "dim_thing": (
                    "(thing_sk INTEGER NOT NULL, thing_id TEXT NOT NULL, since DATE, until DATE)",
                    dimension,
                ),
                "sale": (
                    "(s_no INTEGER NOT NULL, s_thing_sk INTEGER NOT NULL, s_day DATE NOT NULL)",
                    sales,
                ),
            }
        ),
    )
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    doc = _joins(root)
    assert doc["rows_per_version"] == [
        {
            "object": "dim_thing",
            "fields": ["thing_id"],
            "start": "since",
            "end": "until",
            "next_start": "day_after_end",
            "transitions": 98,
            "adjacent": 98,
            "row_count": 200,
            "distinct": 100,
            "null_starts": 2,
            "key_columns": ["thing_sk"],
        }
    ]
    assert "targets_that_repeat" not in doc
    assert (
        "  dim_thing may hold a row per version: thing_id repeats (100 values in 200 rows), and "
        "in the order of since 98 of 98 next rows start the day after the until of the row "
        "before; 2 rows without since left out; if so, state keys.versions and keys.version_of "
        "on the entity and join by the date; other periods that follow each other give the same "
        "counts"
    ) in done.output.splitlines()


@pytest.mark.parametrize("referred", [499, 0])
def test_a_history_is_named_however_few_of_its_identifiers_are_referred_to(
    tmp_path: Path, monkeypatch: Any, referred: int
) -> None:
    bills = [(i, i % referred + 1) for i in range(referred)] or [(1, 5000)]
    root = _model(
        tmp_path,
        monkeypatch,
        _script(
            {
                "person_version": (HISTORY, _chain(1000, 2, 100, 0, None)),
                "bill": ("(b_no INTEGER NOT NULL, b_person INTEGER NOT NULL)", bills),
            }
        ),
    )
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    doc = _joins(root)
    assert [(v["object"], v["fields"]) for v in doc["rows_per_version"]] == [
        ("person_version", ["thing"])
    ]


def test_an_inclusion_in_any_of_the_identifiers_named_together_is_listed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A thing has a number and a code, and the counts do not tell them apart. One table holds
    the number, the other the code."""
    history = [
        (sk, thing, f"code {thing}", since, until)
        for sk, thing, since, until in _chain(100, 2, 100, 0, None)
    ]
    columns = (
        "(sk INTEGER NOT NULL, thing INTEGER NOT NULL, code TEXT NOT NULL, since DATE, until DATE)"
    )
    numbers = [(1000 + i, i % 90 + 1) for i in range(300)]
    codes = [(5000 + i, f"code {i % 90 + 1}") for i in range(300)]
    root = _model(
        tmp_path,
        monkeypatch,
        _script(
            {
                "thing_version": (columns, history),
                "by_number": ("(n_no INTEGER NOT NULL, n_thing INTEGER NOT NULL)", numbers),
                "by_code": ("(c_no INTEGER NOT NULL, c_code TEXT NOT NULL)", codes),
            }
        ),
    )
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    doc = _joins(root)
    assert [v["fields"] for v in doc["rows_per_version"]] == [["thing", "code"]]
    listed = {
        (r["from"], *r["fields"], r["to"], *r["to_fields"], r["reason"])
        for r in doc["targets_that_repeat"]
    }
    assert listed >= {
        ("by_number", "n_thing", "thing_version", "thing", "row_per_version"),
        ("by_code", "c_code", "thing_version", "code", "row_per_version"),
    }


def test_a_table_of_events_is_not_named_by_its_attributes(tmp_path: Path, monkeypatch: Any) -> None:
    """Visits, one after the other all day, each with a start and an end that no other visit
    has: a flag, a kind or a batch repeats and is unique together with the start, and other
    tables hold the same few values."""
    visits: list[Row] = [
        (
            i,
            i * 7 % 40,
            f"{_day(i // 24)} {i % 24:02d}:00:00",
            f"{_day(i // 24)} {i % 24:02d}:{10 + i % 50}:00",
            i % 2,
            "abcd"[i % 4],
            i // 200,
        )
        for i in range(600)
    ]
    root = _model(
        tmp_path,
        monkeypatch,
        _script(
            {
                "visit": (
                    "(v_id INTEGER NOT NULL, v_person INTEGER NOT NULL, v_from TIMESTAMP NOT NULL, "
                    "v_to TIMESTAMP NOT NULL, v_flag INTEGER NOT NULL, v_kind TEXT NOT NULL, "
                    "v_batch INTEGER NOT NULL)",
                    visits,
                ),
                "task": (
                    "(t_no INTEGER NOT NULL, t_done INTEGER NOT NULL, t_kind TEXT NOT NULL)",
                    [(1000 + i, i % 2, "abcd"[i % 4]) for i in range(40)],
                ),
            }
        ),
    )
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    assert "row per version" not in done.output
    doc = _joins(root)
    assert "rows_per_version" not in doc and "targets_that_repeat" not in doc


def test_no_table_of_the_chinook_example_is_named(tmp_path: Path) -> None:
    """Under the rule before this one ``Employee`` was named by ``Country``: four values in
    six rows, unique together with the hire date, beside a birth date."""
    from factmodel.adapters.sql import SqlAdapter
    from factmodel.model.types import Source

    url = _seed().load_sqlite(tmp_path / "chinook.db")
    source = Source.model_validate(
        {
            "kind": "source",
            "id": "chinook",
            "title": "Chinook",
            "source_kind": "warehouse",
            "access_mode": "agent_read",
            "adapter": "sql",
            "engine": "sqlite",
            "location": "main",
            "dsn_env": "FACT_DSN_CHINOOK",
        }
    )
    snap = SqlAdapter().reflect(source, url, "2026-12-24")
    dates = {
        o.name: [f.name for f in o.fields if f.type_class in ("date", "timestamp")]
        for o in snap.objects
    }
    assert dates["Employee"] == ["BirthDate", "HireDate"]
    session = propose.Session(run=lambda queries: measure(url, queries), dialect="sqlite")
    propose.propose_joins(snap, session)
    assert session.failed == [] and session.versions == []
    assert "row_per_version" not in {r.reason for r in session.repeats}
