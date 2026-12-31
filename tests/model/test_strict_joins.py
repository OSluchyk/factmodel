"""Which joins are known to give no partner to a source row without a value (D-080).

``source_rows`` of a ``join_match`` probe leaves out a source row without a value in a field the
join compares. The form of the text says whether such a row can still find a partner: it cannot
when each condition that reads both ends is one comparison of a field with a field. The last tests
hold that against the rows, in SQLite.
"""

import itertools
import sqlite3

import duckdb
import pytest

from factmodel.model import joins
from factmodel.model.types import Entity
from factmodel.probes import build, generate
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _link

SEAT = ("id", "holder_id", "until", "kind")
CARD = ("card_id", "holder_id", "issued", "fee")
NESTED = {("seat", f) for f in ("card", "info", "cards", "map")}
FIELDS = (
    NESTED
    | {("seat", "5"), ("card", "5")}
    | {("seat", f) for f in SEAT}
    | {("card", f) for f in CARD}
)
BY_HOLDER = "seat.holder_id = card.holder_id"
TO_SEAT = "seat.holder_id = seat.id"

STRICT = [
    BY_HOLDER,
    f"{BY_HOLDER} AND seat.kind = card.fee",
    f"{BY_HOLDER} AND seat.until > card.issued",
    "card.holder_id = seat.holder_id AND seat.until <> card.issued AND seat.kind <= card.fee",
    f"({BY_HOLDER}) AND (seat.until >= card.issued)",
    f"(({BY_HOLDER})) and ((seat.until) > (card.issued))",
    f"{BY_HOLDER} AND TRUE",
    f"{BY_HOLDER} AND 1 = 1",
    f"{BY_HOLDER} AND seat.until IS NULL",
    f"{BY_HOLDER} AND COALESCE(card.fee, 0) > 0 AND (seat.kind = 7 OR seat.kind = 8)",
    "seat.holder_id=card.holder_id",
    f"({BY_HOLDER})",
    f"{BY_HOLDER};",
    f"{BY_HOLDER} AND seat.until != card.issued AND seat.kind < card.fee /* the fee */",
    '"seat"."holder_id" = card.holder_id',
    "seat.until > card.issued",
    f"{BY_HOLDER} AND seat.kind > 7.5 AND seat.until > .5 AND card.fee <> 'a.b' /* c.d */",
    f"{BY_HOLDER} AND seat.kind BETWEEN 1 AND 9 AND COALESCE(card.fee, card.issued) > 1e3",
    f"{BY_HOLDER} AND seat.kind BETWEEN.5 AND.7 AND CASE WHEN seat.id = 1 THEN.5 END > 0",
    # a function or a type with its schema, in a condition of one end or of none
    f"{BY_HOLDER} AND main.abs(seat.kind) = 7",
    f"{BY_HOLDER} AND main.abs(card.fee) > 0",
    f"{BY_HOLDER} AND main.abs(-7) = 7",
    f"{BY_HOLDER} AND (tools.f(seat.until) IS NULL OR db.tools.f(seat.kind, 'card.fee') > .5)",
    f"{BY_HOLDER} AND CAST(seat.kind AS pg_catalog.int4) = 7",
    f"{BY_HOLDER} AND seat.pct(90) > 1 AND card.pct(90) > 1",
    f"{BY_HOLDER} AND seat.5 > card.5",
    # the name of an end that is a field, a key or a variable
    f"{BY_HOLDER} AND (seat.card).level > 1",
    f"{BY_HOLDER} AND (seat.info).card.level > 1",
    f"{BY_HOLDER} AND (seat.card).abs() = 7",
    f"{BY_HOLDER} AND seat.card.abs() = 7",
    f"{BY_HOLDER} AND main.f(seat.kind).card = 1",
    f"{BY_HOLDER} AND {{'card': {{'x': seat.kind}}}}.card.x = 7",
    f"{BY_HOLDER} AND list_filter(seat.cards, card -> card.level > 1)",
    f"{BY_HOLDER} AND list_filter(seat.cards, x -> x.card.level > 1)",
    f"{BY_HOLDER} AND f(seat.cards, card -> f(card.a, x -> x > card.level))",
    f"{BY_HOLDER} AND CAST(seat.info AS STRUCT(card INT)).card = 7",
    f"{BY_HOLDER} AND CAST(seat.info AS STRUCT(card INT)).card.abs() = 7",
    f"{BY_HOLDER} AND (seat.info::card).issued > 1",
    f"{BY_HOLDER} AND (seat.info::public.card).issued > 1",
    f"{BY_HOLDER} AND 'card'.upper() = 'CARD'",
    f"{BY_HOLDER} AND main.card(seat.kind) = 7",
    f"{BY_HOLDER} AND {{x: seat.kind}}.x = 7 AND {{card: seat.kind}}.card = 7",
    f"{BY_HOLDER} AND seat.map = 7 AND 'MAP' <> '{{'",
    f"{BY_HOLDER} AND MAP([seat.kind], [1])[7] = 1",
    f"{BY_HOLDER} AND MAP{{',': seat.kind, '{{': [seat.id, 1], 'n': ','}}[','] = 7",
    f"{BY_HOLDER} AND MAP{{'k': seat.kind, 7: f(seat.id, 1)}}['k'] = 7 AND MAP{{}} IS NOT NULL",
    f"{BY_HOLDER} AND MAP{{'k': {{x: seat.kind, y: 1}}}}['k'].x = 7 AND {{x: seat.kind}}.x = 7",
    f".5 < seat.kind AND {BY_HOLDER} AND seat.kind <> 'card'",
    f"{BY_HOLDER} AND seat.5 = 1 AND seat.kind>.5 AND card.fee IN (.5,.7)",
]
NOT_STRICT = [
    f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > card.issued)",
    f"{BY_HOLDER} OR seat.until = card.issued",
    f"{BY_HOLDER} AND seat.until >= card.issued AND (card.fee IS NULL OR seat.until < card.fee)",
    f"{BY_HOLDER} AND seat.until > card.issued > card.fee",
    f"{BY_HOLDER} AND seat.until IS NOT NULL = card.issued IS NOT NULL",
    "COALESCE(seat.holder_id,0) = card.holder_id",
    "COALESCE(seat.holder_id, 0) = card.holder_id",
    "seat.holder_id = COALESCE(card.holder_id,0)",
    "seat.holder_id+0 = card.holder_id",
    "seat.holder_id IS NOT DISTINCT FROM card.holder_id",
    "seat.holder_id IS DISTINCT FROM card.holder_id",
    "seat.holder_id <=> card.holder_id",
    f"{BY_HOLDER} AND NOT seat.until < card.issued",
    f"NOT NOT {BY_HOLDER}",
    f"{BY_HOLDER} AND seat.until BETWEEN card.issued AND card.fee",
    f"{BY_HOLDER} AND seat.until + 1 > card.issued",
    f"{BY_HOLDER} AND seat.until > -card.issued",
    "CAST(seat.holder_id AS TEXT) = card.holder_id",
    "seat.holder_id::TEXT = card.holder_id",
    "seat.holder_id IN (card.holder_id, card.card_id)",
    "seat.holder_id = ANY(card.holder_id)",
    "CASE WHEN seat.until IS NULL THEN TRUE ELSE seat.holder_id = card.holder_id END",
    f"({BY_HOLDER}) IS NOT FALSE",
    f"{BY_HOLDER} AS q",
    # nothing compared, a third entity, a field that is missing, a nested field beside a range
    "seat.kind = 7 AND card.fee = 10",
    "seat.kind = seat.id",
    f"{BY_HOLDER} AND other.id = 1",
    f"{BY_HOLDER} AND seat.gone > card.issued",
    "seat.gone = card.holder_id",
    f"{BY_HOLDER} AND seat.period.until > card.issued",
    # a function with its schema that compares the ends
    f"{BY_HOLDER} AND main.abs(seat.kind) = card.fee",
    f"{BY_HOLDER} AND main.abs(seat.kind) = main.abs(card.fee)",
    f"{BY_HOLDER} AND main.least(seat.until, card.issued) = 1",
    f"{BY_HOLDER} AND CAST(seat.kind AS pg_catalog.int4) = card.fee",
    # a field with a number in its name is a call to the parser
    f"{BY_HOLDER} AND (seat.pct(90) IS NULL OR seat.pct(90) > card.issued)",
    f"{BY_HOLDER} AND (SEAT.pct(90) IS NULL OR SEAT.pct(90) > card.issued)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > CARD.pct(90))",
    f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > main.card.pct(90))",
    f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > (card).pct(90))",
    f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > card.5(1))",
    f"{BY_HOLDER} AND seat.5 = 1 AND (seat.until IS NULL OR seat.until > card.pct(90))",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{card.5: 1}}[seat.until] = 1)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{CARD .5: 1}}[seat.until] = 1)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{card.issued: 1}}[seat.until] = 1)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR list_filter(seat.cards, x -> x > card.pct(1)))",
    # the parser drops the name of an end
    f"{BY_HOLDER} AND MAP{{seat.kind: 1}}[7] = 1",
    f"{BY_HOLDER} AND {{'a': 1}}.a = 1 AND (seat.until IS NULL OR @card.issued = 10)",
    f'{BY_HOLDER} AND (seat.until IS NULL OR @"CARD".issued = 10)',
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{(card).issued: 1}} = MAP{{10: 1}})",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{card['issued'].abs(): 1}} = MAP{{10: 1}})",
    f"{BY_HOLDER} AND (seat.until IS NULL OR map {{card['issued']: 1}} IS NULL)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{issued: 1}} = MAP{{10: 1}})",
    f"{BY_HOLDER} AND {{'id': 1}}.id = 1"
    " AND (seat.until IS NULL OR MAP{(card).id: 1} = MAP{10: 1})",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{'a': 1, card['id']: 1}} = MAP{{10: 1}})",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{'a': MAP{{card['id']: 1}}}} IS NULL)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{'a' || card['id']: 1}} IS NULL)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{'a': [1, 2], card['id']: 1}} IS NULL)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{'a': f(1), card['id']: 1}} IS NULL)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{'a': {{x: 1}}, card['id']: 1}} IS NULL)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{1: ')', card['id']: ']'}} IS NULL)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR MAP{{1: '}}', card['id']: '('}} IS NULL)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > main.CARD.pct(90))",
    # a schema with the name of an end
    f"{BY_HOLDER} AND card.f(seat.until) = 7",
    f"{BY_HOLDER} AND CAST(seat.kind AS card.t) = 7",
    f"{BY_HOLDER} AND seat.until > card.issued (+)",
    # not read
    "",
    "-- a comment",
    "(((",
    f"{BY_HOLDER} AND",
    f"{BY_HOLDER} AND seat.until > 'x",
    "SELECT 1",
    "seat.holder_id",
    "no join",
]


@pytest.mark.parametrize("text", STRICT)
def test_plain_comparisons_of_fields_are_strict(text: str) -> None:
    assert joins.strict(text, "seat", "card", FIELDS) is True


@pytest.mark.parametrize("text", NOT_STRICT)
def test_every_other_join_is_not(text: str) -> None:
    assert joins.strict(text, "seat", "card", FIELDS) is False


@pytest.mark.parametrize(
    ("text", "strict"),
    [
        (TO_SEAT, True),
        (f"{TO_SEAT} AND seat.until > seat.kind", True),
        (f"{TO_SEAT} AND seat.kind = 7", True),
        (f"{TO_SEAT} AND (seat.until IS NULL OR seat.kind = 7)", False),
        (f"{TO_SEAT} AND seat.kind IN (7, 8)", False),
        (f"{TO_SEAT} AND NOT seat.until > seat.kind", False),
        ("COALESCE(seat.holder_id,0) = seat.id", False),
        (f"{TO_SEAT} AND main.abs(seat.kind) = 7", True),
        (f"{TO_SEAT} AND (seat.card).level > 1", True),
        (f"{TO_SEAT} AND (seat.info).flag", True),
        (f"{TO_SEAT} AND seat.kind = ABS(7)", True),
        (f"{TO_SEAT} AND main.is_open(seat.kind)", False),
        (f"{TO_SEAT} AND NOT main.is_open(seat.kind)", False),
        (f"{TO_SEAT} AND is_open(seat.kind)", False),
        (f"{TO_SEAT} AND seat.pct(90) > 1", True),
        (f"{TO_SEAT} AND main.abs(seat.kind) = seat.kind", False),
        (f"{TO_SEAT} AND seat.pct(90) > seat.kind", False),
        ("seat.kind = 7 AND 8 = seat.kind", False),
    ],
)
def test_a_self_reference_is_read_by_its_operands(text: str, strict: bool) -> None:
    assert joins.strict(text, "seat", "seat", FIELDS) is strict


def test_a_field_may_have_the_name_of_an_end() -> None:
    fields = {("seat", "card"), ("card", "seat")}
    assert joins.strict("seat.card >= card.seat", "seat", "card", fields)
    assert joins.strict(f"{BY_HOLDER} AND seat.kind COLLATE card = 'a'", "seat", "card", FIELDS)


def test_the_equality_form_keeps_names_that_sql_reads_as_something_else() -> None:
    fields = {("work-order", "part.id"), ("part", "part-id")}
    text = "work-order.part.id = part.part-id"
    assert joins.strict(text, "work-order", "part", fields) is True


# --- the form against the rows ----------------------------------------------------------------


def _probe(text: str, kind: str, dialect: str = "sqlite") -> str:
    """The SQL of the probe ``fact probe generate`` writes for the join."""
    link = _link("to-card", "card", text, "one_to_one")
    entities = {
        "seat": Entity.model_validate(_entity("seat", list(SEAT), link)),
        "card": Entity.model_validate(_entity("card", list(CARD))),
    }
    docs, _ = generate(entities, {}, {"stats-db": dialect})
    (sql,) = [doc["sql"] for doc in docs if doc["probe_kind"] == kind]
    return str(sql)


def _tables(seat: str = "holder_id", card: str = "holder_id") -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.execute(f"CREATE TABLE seat (id, {seat}, until, kind)")
    db.execute(f"CREATE TABLE card (card_id, {card}, issued, fee)")
    return db


def _hidden(text: str) -> int:
    """Over every pair of one seat and one card with small values: how often the seat has a
    partner that the probe does not count."""
    sql, db = _probe(text, "join_match"), _tables()
    met = f"SELECT COUNT(*) FROM seat WHERE EXISTS (SELECT 1 FROM card WHERE {text})"
    values = (None, 0, 7)
    hidden = 0
    for seat in itertools.product(values, repeat=3):
        for card in itertools.product(values, repeat=3):
            db.execute("DELETE FROM seat")
            db.execute("DELETE FROM card")
            db.execute("INSERT INTO seat VALUES (1, ?, ?, ?)", seat)
            db.execute("INSERT INTO card VALUES (1, ?, ?, ?)", card)
            counts = dict(zip(build.JOIN_COUNTS, db.execute(sql).fetchone(), strict=True))
            matched = counts["source_rows"] - counts["orphans_left"]
            hidden += db.execute(met).fetchone()[0] != matched
    db.close()
    return hidden


@pytest.mark.parametrize("text", [t for t in STRICT[:10] if "TRUE" not in t])
def test_the_counts_of_a_strict_join_hold_every_row_with_a_partner(text: str) -> None:
    assert _hidden(text) == 0


@pytest.mark.parametrize("text", [NOT_STRICT[0], NOT_STRICT[1], NOT_STRICT[6], NOT_STRICT[9]])
def test_the_counts_of_another_join_can_leave_one_out(text: str) -> None:
    assert _hidden(text) > 0


@pytest.mark.parametrize(
    "condition",
    ["main.abs(seat.kind) = 7", "main.abs(card.fee) > 0", "main.abs(-7) = 7", "abs(seat.kind) = 7"],
)
def test_a_function_with_its_schema_on_one_end_is_strict(condition: str) -> None:
    """In DuckDB, whose functions stand in the schema ``main``: one seat of two has a holder."""
    text = f"{BY_HOLDER} AND {condition}"
    db = duckdb.connect()
    db.execute("CREATE TABLE seat (id INT, holder_id INT, until INT, kind INT)")
    db.execute("CREATE TABLE card (card_id INT, holder_id INT, issued INT, fee INT)")
    db.execute("INSERT INTO seat VALUES (1, 1, 50, 7), (2, NULL, 60, 7)")
    db.execute("INSERT INTO card VALUES (1, 1, 10, 7)")
    assert db.execute(_probe(text, "join_match", "duckdb")).fetchone() == (1, 0, 0, 1)
    assert joins.strict(text, "seat", "card", FIELDS)
    db.close()


@pytest.mark.parametrize(
    "text", [BY_HOLDER, "card.holder_id = seat.holder_id AND seat.until > card.issued"]
)
def test_equal_counts_can_mislead_where_the_ends_compare_values_differently(text: str) -> None:
    """The seat ignores case and the card does not. ``fan_out`` groups the cards of the first
    join and the seats of the second by their own values: the counts are equal, ``max_fan_out``
    is 1, and a card meets more than one seat."""
    db = _tables("holder_id TEXT COLLATE NOCASE", "holder_id TEXT")
    if text == BY_HOLDER:
        seats, cards = ["a", "A"], ["a", "A"]
    else:
        seats, cards = ["A", "A", "a"], ["A", "a", "a"]
    db.executemany("INSERT INTO seat VALUES (1, ?, 5, 7)", [(k,) for k in seats])
    db.executemany("INSERT INTO card VALUES (1, ?, 1, 10)", [(k,) for k in cards])
    match, fan = (db.execute(_probe(text, kind)).fetchone() for kind in ("join_match", "fan_out"))
    assert match == (len(seats), 0, 0, len(cards)) and len(seats) == len(cards)
    assert fan[0] == 1
    met = f"SELECT COUNT(*) FROM seat JOIN card ON {text} GROUP BY card.rowid"
    assert max(n for (n,) in db.execute(met)) > 1
    db.close()
