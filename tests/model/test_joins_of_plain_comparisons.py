"""Which joins are built from plain comparisons alone (D-089).

``source_rows`` of a ``join_match`` probe can leave out a source row without a value in a field
the join compares. A join built from the closed list gives such a row no partner. One node
outside the list makes the join another one, whatever it does to such a row. The last tests hold
the list against the rows, in SQLite.
"""

import itertools
import logging
import os
import random
import sqlite3

import psycopg
import pytest
import sqlglot
from pydantic import TypeAdapter, ValidationError
from sqlglot import exp

from factmodel.model import joins
from factmodel.model.types import Entity, FieldAddress, Slug
from factmodel.probes import build, generate
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _link

PG_DSN = os.environ.get("FACT_PG_DSN")
SEAT = ("id", "holder_id", "until", "kind")
CARD = ("card_id", "holder_id", "issued", "fee")
BY_HOLDER = "seat.holder_id = card.holder_id"
TO_SEAT = "seat.holder_id = seat.id"


def _and(*conditions: str) -> list[str]:
    return [f"{BY_HOLDER} AND {condition}" for condition in conditions]


PLAIN = [
    BY_HOLDER,
    "card.holder_id = seat.holder_id AND seat.until <> card.issued AND seat.kind <= card.fee",
    f"({BY_HOLDER}) AND (seat.until >= card.issued)",
    f"(({BY_HOLDER})) and ((seat.until) > (card.issued))",
    f"({BY_HOLDER} AND seat.kind = 7) AND (1 = 1 AND (seat.kind < card.fee))",
    "seat.until > card.issued",
    "seat.holder_id=card.holder_id",
    *_and(
        "seat.kind = card.fee",
        "seat.until > card.issued",
        "seat.until != card.issued",
        "seat.kind = 7",
        "card.fee > 0 AND seat.kind <> -7",
        "seat.kind = -7 AND card.fee > 0 AND seat.kind <> 'a.b'",
        "seat.kind == 7 AND 7e0 = seat.kind AND seat.until > .5 AND seat.kind <> +8",
        "1 = 1",
        "seat.until <> 'it''s'",
        "seat.kind = seat.until",
        "seat.kind <> 7.0",
        "seat.kind = 7.0",  # the gate refuses it before this rule: a side of the equality form
        "seat.kind = card.order AND seat.size$1 = card._size",
        "seat.kind = card.顧客・番号",
        "seat.kind = card.größe AND seat.kind = card.gro\u0308ße AND seat.नाम = 7",
        "seat.KIND = 7",  # whether a field is declared is not asked
        # the parser drops a plus sign, a space and a comment
        "seat.kind = (-7)",
        "seat.kind = - 7",
        "seat.kind = -+8",
        "seat.kind = +card.fee",
        "seat.kind = +'8'",
        "seat.kind = 7 /* c */",
        "seat.kind = 7 -- c",
        "seat.kind = 7;",
        "seat.kind = 7;;",
    ),
    f"{BY_HOLDER};",
    " AND ".join([BY_HOLDER] * 1500),
]
OTHER = [
    f"{BY_HOLDER} OR seat.until = card.issued",
    "COALESCE(seat.holder_id,0) = card.holder_id",
    "COALESCE(seat.holder_id, 0) = card.holder_id",
    "seat.holder_id IS NOT DISTINCT FROM card.holder_id",
    "seat.holder_id <=> card.holder_id",
    "CAST(seat.holder_id AS TEXT) = card.holder_id",
    "seat.holder_id IN (card.holder_id, card.card_id)",
    *_and(
        "TRUE",
        "seat.until IS NULL",
        "seat.until IS NOT NULL",
        "COALESCE(card.fee, 0) > 0 AND (seat.kind = 7 OR seat.kind = 8)",
        "(seat.until IS NULL OR seat.until > card.issued)",
        "seat.until >= card.issued AND (card.fee IS NULL OR seat.until < card.fee)",
        # a comparison is no operand of another
        "seat.until > card.issued > card.fee",
        "(seat.until > card.issued) > card.fee",
        "(seat.until = 50 AND seat.kind = 8) = (card.fee = 0)",
        "(seat.kind = 7) = (card.fee = 10)",
        "NOT seat.until < card.issued",
        "seat.until BETWEEN card.issued AND card.fee",
        "seat.until + 1 > card.issued",
        "seat.kind IN (7)",
        "7",
        "seat.kind",
        # a function, with or without a schema, a cast, a key of a map
        "abs(seat.kind) = 7",
        "main.abs(seat.kind) = 7",
        "main.abs(card.fee) > 0",
        "main.abs(-7) = 7",
        "main.abs(seat.kind) = card.fee",
        "pg_catalog.abs(seat.kind) > 0",
        "CAST(seat.kind AS pg_catalog.int4) = 7",
        "card.normalize(seat.kind) = 7",
        "CAST(seat.kind AS card.shortcode) = 7",
        "MAP{-1: 0, 3: 7}['3'] = seat.kind",
        "MAP{1: 0, 3: 7}['3'] = seat.kind",
        "MAP{seat.kind: 1}[7] = 1",
        "(seat.card).level > 1",
        "card['issued'].abs() > 1",
        # values that are no number and no quoted text
        "seat.kind = TRUE",
        "seat.kind = NULL",
        "seat.until = DATE '2020-01-01'",
        "seat.kind = 7::int",
        "seat.kind = -(7)",
        "seat.kind = - -7",
        "seat.kind = -'7'",
        "seat.kind = -card.fee",
        "seat.kind = 1_000",
        "seat.kind = 0x1F",
        "seat.kind = N'a'",
        "seat.kind = 'a' 'b'",
        "seat.kind = :p",
        "seat.kind = @v",
        "seat.kind = ?",
        "(seat.kind, seat.until) = (card.fee, card.issued)",
        "seat.kind = ANY(card.fee)",
        "seat.kind = (SELECT 7)",
        # a name that is not exactly a field of an end
        "db.seat.kind = 7",
        "seat.kind = other.x",
        "Seat.kind = 7",
        "kind = 7",
        "seat.kind = seat.*",
        "seat.@kind = 7",
        "seat.'kind' = 7",
        "seat.5 = 7",
    ),
    "SEAT.holder_id = card.holder_id",
    "seat.a.b = card.holder_id",
    "seat.card.b = card.holder_id",
    "a.seat.holder_id = card.holder_id",
    '"seat"."holder_id" = card.holder_id',
    'seat."holder_id" = card.holder_id',
    '"seat".holder_id = card.holder_id',
    "`seat`.`holder_id` = card.holder_id",
    "seat.`holder_id` = card.holder_id",
    "[seat].[holder_id] = card.holder_id",
    "seat.[holder_id] = card.holder_id",
    # a field whose declared name is no plain word, which the equality form takes
    "seat.unit-1 = card.holder_id",
    "seat.Quantity/2 = card.holder_id",
    "seat.pct(90) = card.holder_id",
    "seat.select = card.holder_id",
    # no condition, several statements, and texts that do not read
    "1 = 1",
    f"{BY_HOLDER};;",
    f"{BY_HOLDER}; {BY_HOLDER}",
    f"{BY_HOLDER} x",
    f"{BY_HOLDER}, seat.kind = 7",
    f"{BY_HOLDER} AND",
    f"{BY_HOLDER} AND (((",
    f"{BY_HOLDER} AND seat.kind = 'a",
    "(" * 400 + BY_HOLDER + ")" * 400,
    f"SELECT 1 WHERE {BY_HOLDER}",
    "",
]
# a self-reference
PLAIN_TO_ITSELF = [
    TO_SEAT,
    f"{TO_SEAT} AND seat.until > seat.kind",
    f"{TO_SEAT} AND seat.kind = 7",
    f"{TO_SEAT} AND 7 = seat.kind",
    f"{TO_SEAT} AND 1 = 2",
]
OTHER_TO_ITSELF = [
    f"{TO_SEAT} AND main.isfinite(seat.until)",
    f"{TO_SEAT} AND NOT main.isnan(seat.until)",
    f"{TO_SEAT} AND main.isfinite(1)",
    f"{TO_SEAT} AND (seat.until IS NULL OR seat.kind = 7)",
    f"{TO_SEAT} AND seat.kind IN (7, 8)",
]


@pytest.mark.parametrize("text", PLAIN)
def test_a_join_of_plain_comparisons(text: str) -> None:
    assert joins.plain_comparisons(text, "seat", "card")


@pytest.mark.parametrize("text", OTHER)
def test_one_node_outside_the_list_makes_it_another_join(text: str) -> None:
    assert not joins.plain_comparisons(text, "seat", "card")


@pytest.mark.parametrize("text", [*PLAIN_TO_ITSELF, *OTHER_TO_ITSELF])
def test_a_self_reference_is_read_by_the_same_list(text: str) -> None:
    assert joins.plain_comparisons(text, "seat", "seat") is (text in PLAIN_TO_ITSELF)


@pytest.mark.parametrize(
    "text",
    [
        "seat.holder_id = card.holder_id--legacy",
        "card.holder_id--legacy = seat.holder_id",
        "seat.holder_id = card.holder_id/*old*/",
        "seat.holder_id = card.holder_id{#old#}",
        f"{BY_HOLDER} AND seat.kind = card.fee--old",
        f"{BY_HOLDER}--old AND seat.kind = card.fee",
        "seat.holder_id = card.::",
        "seat.holder_id = card.`",
        "seat.holder_id = card.$",
        "seat.holder_id = card.$a",
    ],
)
def test_a_field_the_equality_form_reads_and_sql_does_not(text: str) -> None:
    """The equality form takes ``holder_id--legacy`` for the name of the field, and so does the
    probe; to the SQL parser its end is a comment."""
    assert not joins.parse(text).expression
    assert not joins.plain_comparisons(text, "seat", "card")


@pytest.mark.parametrize("target", ["2026--cards", "card--old", "card-set", "7", "7e5"])
def test_a_target_whose_id_sql_reads_as_something_else(target: str) -> None:
    for text in (
        f"seat.holder_id = {target}.holder_id",
        f"{target}.holder_id = seat.holder_id",
        f"seat.holder_id = {target}.0",
        f"seat.holder_id = {target}.holder_id AND seat.kind = {target}.fee",
        "seat.kind = 7",  # a draft that does not read the target yet
    ):
        assert not joins.plain_comparisons(text, "seat", target), text
        # the same entity as the source
        assert not joins.plain_comparisons(text.replace("seat.", "card."), target, "card"), text
    assert not joins.plain_comparisons(f"{target}.a = {target}.b", target, target)


def test_an_expression_reads_a_field_without_its_comment_mark() -> None:
    """``issued--old`` is no name there, so the join is one of the field ``issued``."""
    text = f"{BY_HOLDER} AND seat.until > card.issued--old"
    assert ("card", "issued") in joins.parse(text).columns
    assert joins.plain_comparisons(text, "seat", "card")


def test_a_plain_equality_names_the_fields_that_its_probe_reads() -> None:
    """Random names that a model allows: where the join is plain, the tree holds each field as
    the equality form reads it, but for a semicolon at its end."""
    slug, address = TypeAdapter(Slug), TypeAdapter(FieldAddress)
    rnd = random.Random(90)
    marks = [*"ab7-+;()'\"`[]{}@$:%|#_", "--", "/*", "*/", "{#", "#}", "::", "e5", "select"]
    plain = 0
    for _ in range(4000):
        entity = "".join(rnd.choices(["a", "7", "-", "--", "e5", "card", "select"], k=2))
        field = "".join(rnd.choices(marks, k=rnd.randint(1, 3)))
        try:
            slug.validate_python(entity)
            address.validate_python(field)
        except ValidationError:
            continue
        text = f"seat.holder_id = {entity}.{field}"
        if joins.plain_comparisons(text, "seat", entity):
            read = {(c.table, c.name) for c in sqlglot.parse_one(text).find_all(exp.Column)}
            assert read == {("seat", "holder_id"), (entity, field.removesuffix(";"))}, text
            plain += 1
    assert plain > 20


@pytest.mark.parametrize("name", ["seat-x", "5seat", "select"])
def test_a_name_that_is_no_plain_word_has_no_such_join(name: str) -> None:
    """As the ID of an entity and as a field, on either side."""
    for field, source in ((f"{name}.holder_id", name), (f"seat.{name}", "seat")):
        for text in (f"{field} = card.holder_id", f"card.holder_id = {field}"):
            assert not joins.plain_comparisons(text, source, "card"), text
            assert not joins.plain_comparisons(f"({text}) AND 1 = 1", source, "card"), text


@pytest.mark.parametrize("source", ["describe", "comment"])
def test_a_join_that_begins_with_the_word_of_a_statement(
    source: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Nothing is raised where sqlglot fails in another way than its own errors (``describe``),
    and nothing is logged where it takes the text for a command (``comment``)."""
    with caplog.at_level(logging.DEBUG, logger="sqlglot"):
        assert not joins.plain_comparisons(f"{source}.holder_id = card.holder_id", source, "card")
        assert joins.plain_comparisons(f"card.holder_id = {source}.holder_id", source, "card")
    assert caplog.records == []
    assert not logging.getLogger("sqlglot").disabled


# --- against the rows ------------------------------------------------------------------------

Row = tuple[int | None, ...]


def _probe(join: str, to: str) -> str | None:
    """The generated ``join_match`` probe; None for a join that gets none (D-076)."""
    docs = {
        "seat": _entity("seat", list(SEAT), _link("to", to, join, "one_to_one")),
        "card": _entity("card", list(CARD)),
    }
    entities = {name: Entity.model_validate(doc) for name, doc in docs.items()}
    made, _ = generate(entities, {}, {"stats-db": "sqlite"})
    return next((str(doc["sql"]) for doc in made if doc["probe_kind"] == "join_match"), None)


def _tables() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    for name, fields in (("seat", SEAT), ("card", CARD)):
        db.execute(f"CREATE TABLE {name} ({', '.join(f'{f} INTEGER' for f in fields)})")
    return db


def _fill(db: sqlite3.Connection, seats: list[Row], cards: list[Row]) -> None:
    for name, rows in (("seat", seats), ("card", cards)):
        db.execute(f"DELETE FROM {name}")
        db.executemany(f"INSERT INTO {name} VALUES (?, ?, ?, ?)", rows)


def _counted(db: sqlite3.Connection, probe: str) -> tuple[int, int]:
    """The matched source rows and target rows, as the record of the probe counts them."""
    found = dict(zip(build.JOIN_COUNTS, db.execute(probe).fetchone(), strict=True))
    return found["source_rows"] - found["orphans_left"], found["target_rows"] - found[
        "orphans_right"
    ]


def _partners(db: sqlite3.Connection, join: str, to: str) -> tuple[int, int]:
    """The source rows and the target rows that have a partner, by the join itself."""
    on = joins.condition(join, "seat", to, "s", "t").sql(dialect="sqlite")
    counts = [
        db.execute(
            f"SELECT COUNT(*) FROM {a} WHERE EXISTS (SELECT 1 FROM {b} WHERE {on})"
        ).fetchone()[0]
        for a, b in (("seat AS s", f"{to} AS t"), (f"{to} AS t", "seat AS s"))
    ]
    return counts[0], counts[1]


def _random_join(rnd: random.Random, to: str) -> str:
    fields = SEAT if to == "seat" else CARD
    parts = [f"seat.{rnd.choice(SEAT)} = {to}.{rnd.choice(fields)}"]
    for _ in range(rnd.randint(0, 3)):
        ends = [f"seat.{rnd.choice(SEAT)}", f"{to}.{rnd.choice(fields)}", rnd.choice("012"), "-1"]
        left, right = rnd.sample(ends, 2)
        parts.append(f"{left} {rnd.choice(['=', '<>', '<', '<=', '>', '>='])} {right}")
    rnd.shuffle(parts)
    return " AND ".join(parts)


@pytest.mark.parametrize("to", ["card", "seat"])
def test_the_counts_of_such_a_join_hold_every_row_with_a_partner(to: str) -> None:
    rnd = random.Random(89)
    db = _tables()
    compared = 0
    for _ in range(300):
        join = _random_join(rnd, to)
        assert joins.plain_comparisons(join, "seat", to), join
        if (probe := _probe(join, to)) is None:
            continue
        for _ in range(4):
            rows = [
                [tuple(rnd.choice((None, 0, 1, 1, 2)) for _ in range(4)) for _ in range(4)]
                for _ in range(2)
            ]
            _fill(db, rows[0], rows[1])
            assert _counted(db, probe) == _partners(db, join, to), (join, rows)
            compared += _partners(db, join, to) != (0, 0)
    assert compared > 200


@pytest.mark.parametrize(
    "join",
    [
        f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > card.issued)",
        "COALESCE(seat.holder_id, 0) = card.holder_id",
        "seat.holder_id IS NOT DISTINCT FROM card.holder_id",
        f"{BY_HOLDER} OR seat.until = card.issued",
        f"{BY_HOLDER} AND (seat.until = 1 AND seat.kind = 0) = (card.fee = 1)",
    ],
)
def test_the_counts_of_another_join_can_miss_a_row_with_a_partner(join: str) -> None:
    db, probe = _tables(), _probe(join, "card")
    assert probe is not None
    missed = 0
    values = (None, 0, 1)
    for seat in itertools.product((1,), values, values, values):
        for card in itertools.product((1,), values, values, values):
            _fill(db, [seat], [card])
            missed += _counted(db, probe)[0] < _partners(db, join, "card")[0]
    assert missed > 0


def test_equal_counts_can_mislead_where_the_engine_reads_the_text_differently() -> None:
    """SQLite ends a comment at its first mark, and FactModel reads one inside another. The text
    that runs has an ``OR`` that the tree does not hold."""
    text = f"{BY_HOLDER} AND seat.until > card.issued /* /* */ OR seat.until IS NULL -- */"
    assert joins.plain_comparisons(text, "seat", "card")
    db, probe = _tables(), _probe(text, "card")
    assert probe is not None
    _fill(db, [(1, 1, 50, 7), (2, 1, None, 7)], [(1, 1, 10, 10)])
    assert _counted(db, probe) == (1, 1)
    assert db.execute(f"SELECT COUNT(*) FROM seat JOIN card ON {text}").fetchone() == (2,)


@pytest.mark.skipif(PG_DSN is None, reason="FACT_PG_DSN is not set")
def test_equal_counts_can_mislead_for_a_composite_value() -> None:
    """PostgreSQL calls a composite value null when each part is, and still finds two of them
    equal: one of two cards meets two seats, and the counts are equal."""
    docs = {
        "seat": _entity(
            "seat", ["span"], _link("to", "card", "seat.span = card.span", "one_to_one")
        ),
        "card": _entity("card", ["span"]),
    }
    entities = {name: Entity.model_validate(doc) for name, doc in docs.items()}
    made, _ = generate(entities, {}, {"stats-db": "postgres"})
    (probe,) = [d["sql"] for d in made if d["probe_kind"] == "join_match"]
    with psycopg.connect(PG_DSN or "") as db:
        db.execute("CREATE TYPE pg_temp.span AS (a INTEGER, b INTEGER)")
        for name in ("seat", "card"):
            db.execute(f"CREATE TEMP TABLE {name} (span pg_temp.span)")
        db.execute("INSERT INTO seat VALUES (ROW(1, 1)), (ROW(1, 1)), (ROW(NULL, NULL))")
        db.execute("INSERT INTO card VALUES (ROW(1, 1)), (ROW(NULL, NULL))")
        found = dict(zip(build.JOIN_COUNTS, db.execute(probe).fetchone() or (), strict=True))
        assert found["source_rows"] - found["orphans_left"] == 2
        assert found["target_rows"] - found["orphans_right"] == 2
        met = db.execute("SELECT COUNT(*) FROM seat JOIN card ON seat.span = card.span")
        assert met.fetchone() == (3,)
        db.rollback()


def test_equal_counts_can_mislead_where_the_ends_compare_values_differently() -> None:
    """A text without regard to case on the source end only: two source rows and two target rows
    are matched, the ``fan_out`` probe finds one target row for each key, and each row meets two."""
    docs = {
        "seat": _entity(
            "seat", ["code"], _link("to", "card", "seat.code = card.code", "one_to_one")
        ),
        "card": _entity("card", ["code"]),
    }
    entities = {name: Entity.model_validate(doc) for name, doc in docs.items()}
    made, _ = generate(entities, {}, {"stats-db": "sqlite"})
    probes = {d["probe_kind"]: d["sql"] for d in made if d.get("fact") == "seat.to"}
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE seat (code TEXT COLLATE NOCASE)")
    db.execute("CREATE TABLE card (code TEXT)")
    for name in ("seat", "card"):
        db.executemany(f"INSERT INTO {name} VALUES (?)", [("a",), ("A",)])
    assert _counted(db, probes["join_match"]) == (2, 2)
    assert db.execute(probes["fan_out"]).fetchone()[0] == 1
    assert db.execute(
        "SELECT COUNT(*) FROM seat JOIN card ON seat.code = card.code"
    ).fetchone() == (4,)
