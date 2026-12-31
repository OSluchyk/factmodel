"""Which joins are known to give no partner to a source row without a value (D-080).

``source_rows`` of a ``join_match`` probe leaves out a source row without a value in a field the
join compares. The form of the text says whether such a row can still find a partner: it cannot
when each condition that reads both ends is one comparison of a field with a field. The last tests
hold that against the rows, in SQLite.
"""

import itertools
import sqlite3

import pytest

from factmodel.model import joins
from factmodel.model.types import Entity
from factmodel.probes import build, generate
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _link

SEAT = ("id", "holder_id", "until", "kind")
CARD = ("card_id", "holder_id", "issued", "fee")
FIELDS = {("seat", f) for f in SEAT} | {("card", f) for f in CARD}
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
    # a field with a number in its name is a call to the parser
    f"{BY_HOLDER} AND (seat.pct(90) IS NULL OR seat.pct(90) > card.issued)",
    f"{BY_HOLDER} AND (SEAT.pct(90) IS NULL OR SEAT.pct(90) > card.issued)",
    f"{BY_HOLDER} AND (seat.until IS NULL OR seat.until > CARD.pct(90))",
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
        ("seat.kind = 7 AND 8 = seat.kind", False),
    ],
)
def test_a_self_reference_is_read_by_its_operands(text: str, strict: bool) -> None:
    assert joins.strict(text, "seat", "seat", FIELDS) is strict


def test_a_condition_of_one_end_may_call_a_field_and_a_field_may_have_the_name_of_an_end() -> None:
    assert joins.strict(f"{BY_HOLDER} AND seat.pct(90) > 1 AND seat.id > 0", "seat", "card", FIELDS)
    fields = {("seat", "card"), ("card", "seat")}
    assert joins.strict("seat.card >= card.seat", "seat", "card", fields)
    named = f"{BY_HOLDER} AND seat.kind COLLATE card = 'a' AND tools.f(seat.until) = 1"
    assert joins.strict(named, "seat", "card", FIELDS)
    text = f"{TO_SEAT} AND seat.pct(90) IS NULL"
    assert not joins.strict(text, "seat", "seat", FIELDS)


def test_the_equality_form_keeps_names_that_sql_reads_as_something_else() -> None:
    fields = {("work-order", "part.id"), ("part", "part-id")}
    text = "work-order.part.id = part.part-id"
    assert joins.strict(text, "work-order", "part", fields) is True


# --- the form against the rows ----------------------------------------------------------------


def _hidden(text: str) -> int:
    """Over every pair of one seat and one card with small values: how often the seat has a
    partner that the probe of ``fact probe generate`` does not count."""
    link = _link("to-card", "card", text, "one_to_one")
    entities = {
        "seat": Entity.model_validate(_entity("seat", list(SEAT), link)),
        "card": Entity.model_validate(_entity("card", list(CARD))),
    }
    docs, _ = generate(entities, {}, {"stats-db": "sqlite"})
    (sql,) = [doc["sql"] for doc in docs if doc["probe_kind"] == "join_match"]
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE seat (id, holder_id, until, kind)")
    db.execute("CREATE TABLE card (card_id, holder_id, issued, fee)")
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


def test_equal_counts_can_mislead_where_the_ends_compare_values_differently() -> None:
    """A source without regard to case meets targets ``a`` and ``A``, which ``fan_out`` counts
    apart: 2 and 2 are matched, ``max_fan_out`` is 1, and each target row meets two."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE s (k TEXT COLLATE NOCASE)")
    db.execute("CREATE TABLE t (k TEXT)")
    db.execute("INSERT INTO s VALUES ('a'), ('A')")
    db.execute("INSERT INTO t VALUES ('a'), ('A')")
    match = build.join_match("s", "t", [("k", "k")]).sql(dialect="sqlite")
    assert dict(zip(build.JOIN_COUNTS, db.execute(match).fetchone(), strict=True)) == {
        "source_rows": 2,
        "orphans_left": 0,
        "orphans_right": 0,
        "target_rows": 2,
    }
    assert db.execute(build.fan_out("t", ["k"]).sql(dialect="sqlite")).fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM s JOIN t ON s.k = t.k").fetchone()[0] == 4
    db.close()
