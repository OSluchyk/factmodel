"""The check that a reference may drop rows (D-034), judged by SQLite on a grid of texts.

Every text reads the keys of some entities of the Chinook layer over a FROM clause that joins a
run of the chain invoice - invoice_line - track - genre, on the seeded rows in an in-process
SQLite file. Each join is written one of three ways: ``JOIN ... ON``, a condition in ``WHERE``,
or ``LEFT JOIN ... ON``. The engine judges a text: it drops rows when the same keys, read over
the entities the text reads and the joins between them alone, give a row the text does not.
The check is held to that verdict: every text that drops rows is flagged, and no text without a
join to an entity it does not read is flagged. The check reads the counts of whole tables, so it
also flags texts whose own rows lose nothing (a track no one bought is left out, and no genre
with it); the grid counts them. Besides the built shapes, the grid holds forms written by hand
(``WRITTEN``), each with its verdict: the forms the check misses are the ones the page names
(docs/guarantees.md). The grid has a test of its own verdict: a check that flags no text and
one that flags every text both fail it.
"""

import importlib.util
import itertools
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from factmodel.equivalence import compare
from factmodel.equivalence import trace as tracing
from factmodel.model.loader import Model, load_model
from factmodel.model.types import Layer

ROOT = Path(__file__).resolve().parents[2]
CHINOOK = ROOT / "examples" / "chinook"
LAYER = "customer-purchases"
CHAIN = ("i", "l", "t", "g")
TABLE = {"i": "invoice", "l": "invoice_line", "t": "track", "g": "genre"}
KEY = {"i": "InvoiceId", "l": "InvoiceLineId", "t": "TrackId", "g": "GenreId"}
ON = {
    ("i", "l"): "l.InvoiceId = i.InvoiceId",
    ("l", "t"): "l.TrackId = t.TrackId",
    ("t", "g"): "t.GenreId = g.GenreId",
}
WAYS = ("on", "where", "left")
Check = Callable[[str], bool]


@dataclass(frozen=True)
class Text:
    sql: str
    # the same keys over the entities the text reads and the joins between them alone
    kept: str
    # a join reaches an entity the text does not read, nor any entity behind it
    hangs: bool


def _condition(a: str, b: str) -> str:
    return ON[(a, b)] if (a, b) in ON else ON[(b, a)]


def texts() -> Iterator[Text]:
    for low in range(len(CHAIN)):
        for high in range(low + 1, len(CHAIN)):
            run = CHAIN[low : high + 1]
            for start in range(len(run)):
                # from the start to the low end, then to the high end
                order = [(run[k], run[k + 1]) for k in range(start - 1, -1, -1)]
                order += [(run[k], run[k - 1]) for k in range(start + 1, len(run))]
                for ways in itertools.product(WAYS, repeat=len(order)):
                    for size in range(1, len(run) + 1):
                        for read in itertools.combinations(run, size):
                            yield _text(run[start], order, ways, read)


def _text(
    start: str, order: list[tuple[str, str]], ways: tuple[str, ...], read: tuple[str, ...]
) -> Text:
    keys = ", ".join(f"{a}.{KEY[a]}" for a in read)
    source = f"{TABLE[start]} AS {start}"
    where = []
    first, last = CHAIN.index(read[0]), CHAIN.index(read[-1])
    hangs = False
    for (added, known), way in zip(order, ways, strict=True):
        condition = _condition(added, known)
        if way == "where":
            source += f", {TABLE[added]} AS {added}"
            where.append(condition)
        else:
            side = "LEFT JOIN" if way == "left" else "JOIN"
            source += f" {side} {TABLE[added]} AS {added} ON {condition}"
        at = (CHAIN.index(added), CHAIN.index(known))
        hangs = hangs or min(at) < first or max(at) > last
    sql = f"SELECT DISTINCT {keys} FROM {source}" + (
        f" WHERE {' AND '.join(where)}" if where else ""
    )
    needed = CHAIN[first : last + 1]
    kept = f"SELECT DISTINCT {keys} FROM {TABLE[needed[0]]} AS {needed[0]}"
    for a, b in itertools.pairwise(needed):
        kept += f" JOIN {TABLE[b]} AS {b} ON {_condition(a, b)}"
    return Text(sql, kept, hangs)


@pytest.fixture(scope="module")
def grid(tmp_path_factory: pytest.TempPathFactory) -> tuple[Model, Layer, sqlite3.Connection]:
    tmp = tmp_path_factory.mktemp("dropped-grid")
    spec = importlib.util.spec_from_file_location("chinook_seed_dg", CHINOOK / "seed" / "seed.py")
    assert spec and spec.loader
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    seed.load_sqlite(tmp / "chinook.db")
    model = load_model(CHINOOK)
    return model, model.layers[LAYER], sqlite3.connect(tmp / "chinook.db")


def _rows(conn: sqlite3.Connection, model: Model, layer: Layer, sql: str) -> set[tuple]:
    tables = {e.entity: model.entities[e.entity].physical_name for e in layer.entities}
    return set(conn.execute(compare.render(compare.bind(sql, tables), "sqlite")).fetchall())


def judge(model: Model, layer: Layer, conn: sqlite3.Connection, check: Check) -> Counter[str]:
    """How the check does against the engine, text by text."""
    seen: Counter[str] = Counter()
    for text in texts():
        seen["texts"] += 1
        drops = bool(_rows(conn, model, layer, text.kept) - _rows(conn, model, layer, text.sql))
        flagged = check(text.sql)
        if not text.hangs:
            seen["no join to an unread entity"] += 1
            seen["no join to an unread entity, drops"] += drops
            seen["no join to an unread entity, flagged"] += flagged
        elif drops and flagged:
            seen["drops, flagged"] += 1
        elif drops:
            seen["drops, missed"] += 1
        elif flagged:
            seen["keeps its own rows, flagged"] += 1
        else:
            seen["keeps its rows, not flagged"] += 1
    return seen


WANT = {
    "texts": 2052,
    "no join to an unread entity": 558,
    "no join to an unread entity, drops": 0,
    "no join to an unread entity, flagged": 0,
    "drops, flagged": 820,
    "keeps its own rows, flagged": 123,
    "keeps its rows, not flagged": 551,
}


def _check(model: Model, layer: Layer) -> Check:
    return lambda sql: bool(tracing.trace(sql, layer, model).dropped)


def test_the_built_grid(grid: tuple[Model, Layer, sqlite3.Connection]) -> None:
    model, layer, conn = grid
    seen = judge(model, layer, conn, _check(model, layer))
    assert dict(seen) == WANT


@pytest.mark.parametrize("flags", ["none", "every"])
def test_the_grid_fails_a_check_that_flags_no_text_or_every_text(
    grid: tuple[Model, Layer, sqlite3.Connection], flags: str
) -> None:
    model, layer, conn = grid
    seen = judge(model, layer, conn, lambda sql: flags == "every")
    if flags == "none":
        assert seen["drops, missed"] > 0
    else:
        assert seen["no join to an unread entity, flagged"] > 0


LINES = "SELECT DISTINCT l.InvoiceLineId FROM invoice_line AS l"
TRACKS = "SELECT DISTINCT t.TrackId FROM track AS t"
TO_TRACK = "JOIN track AS t ON l.TrackId = t.TrackId"
# name -> (the text, the same keys over what it reads alone, whether the check flags it). The
# engine says of each that it drops rows.
WRITTEN: dict[str, tuple[str, str, bool]] = {
    "the genre always joined": (
        f"{LINES} {TO_TRACK} JOIN genre AS g ON g.GenreId = t.GenreId",
        LINES,
        True,
    ),
    "an inner join after a LEFT JOIN": (
        f"{LINES} LEFT {TO_TRACK} JOIN genre AS g ON t.GenreId = g.GenreId",
        LINES,
        True,
    ),
    "through a CTE that passes the table on": (
        f"WITH g AS (SELECT * FROM genre) {LINES} {TO_TRACK} JOIN g ON g.GenreId = t.GenreId",
        LINES,
        True,
    ),
    "in a subquery of EXISTS": (
        "SELECT DISTINCT i.InvoiceId FROM invoice AS i WHERE EXISTS (SELECT l.InvoiceLineId "
        f"FROM invoice_line AS l {TO_TRACK} JOIN genre AS g ON g.GenreId = t.GenreId "
        "WHERE l.InvoiceId = i.InvoiceId AND l.Quantity > 0)",
        "SELECT DISTINCT i.InvoiceId FROM invoice AS i WHERE EXISTS (SELECT l.InvoiceLineId "
        "FROM invoice_line AS l WHERE l.InvoiceId = i.InvoiceId AND l.Quantity > 0)",
        True,
    ),
    "a LEFT JOIN written from the entity that is not read": (
        "SELECT DISTINCT t.TrackId FROM genre AS g LEFT JOIN track AS t ON t.GenreId = g.GenreId "
        "WHERE t.TrackId IS NOT NULL",
        TRACKS,
        True,
    ),
    "tracks that were bought, said by a join": (
        f"{TRACKS} JOIN invoice_line AS l ON l.TrackId = t.TrackId",
        TRACKS,
        True,
    ),
    "USING": (
        "SELECT DISTINCT t.TrackId FROM track AS t JOIN genre AS g USING (GenreId)",
        TRACKS,
        True,
    ),
    "the condition in a LEFT JOIN and again in WHERE": (
        f"{TRACKS} LEFT JOIN genre AS g ON t.GenreId = g.GenreId WHERE t.GenreId = g.GenreId",
        TRACKS,
        True,
    ),
    "a field of the joined entity read in ORDER BY alone": (
        f"{LINES} {TO_TRACK} JOIN genre AS g ON g.GenreId = t.GenreId ORDER BY g.Name",
        LINES,
        True,
    ),
    # the forms the check does not evaluate
    "SELECT * over the join, read by an outer query": (
        f"WITH base AS (SELECT * FROM invoice_line AS l {TO_TRACK} JOIN genre AS g "
        "ON g.GenreId = t.GenreId) SELECT DISTINCT base.InvoiceLineId FROM base",
        LINES,
        False,
    ),
    "a join in parentheses": (
        f"{LINES} JOIN (track AS t JOIN genre AS g ON t.GenreId = g.GenreId) "
        "ON l.TrackId = t.TrackId",
        LINES,
        False,
    ),
    "a field of the joined entity read in a filter no one asked for": (
        f"{LINES} {TO_TRACK} JOIN genre AS g ON g.GenreId = t.GenreId WHERE g.Name IS NOT NULL",
        LINES,
        False,
    ),
    "a RIGHT JOIN": (
        "SELECT DISTINCT t.TrackId FROM genre AS g RIGHT JOIN track AS t ON t.GenreId = "
        "g.GenreId JOIN genre AS g2 ON g2.GenreId = t.GenreId",
        TRACKS,
        False,
    ),
    "a derived table that does more than pass the table on": (
        f"{TRACKS} JOIN (SELECT DISTINCT GenreId FROM genre) AS g ON g.GenreId = t.GenreId",
        TRACKS,
        False,
    ),
    "a condition that is not the declared one": (
        f"{TRACKS} JOIN genre AS g ON t.GenreId BETWEEN g.GenreId AND g.GenreId",
        TRACKS,
        False,
    ),
    "the entity named twice": (
        f"{TRACKS} JOIN genre AS g ON g.GenreId = t.GenreId "
        "JOIN genre AS h ON h.GenreId = t.GenreId",
        TRACKS,
        False,
    ),
    "an aggregate over no column": (
        "SELECT COUNT(*), MAX(l.InvoiceLineId) FROM invoice_line AS l "
        f"{TO_TRACK} JOIN genre AS g ON g.GenreId = t.GenreId",
        "SELECT COUNT(*), MAX(l.InvoiceLineId) FROM invoice_line AS l",
        False,
    ),
}
MISSED = [name for name, (_, _, flagged) in WRITTEN.items() if not flagged]


@pytest.mark.parametrize("name", WRITTEN)
def test_each_written_form_has_its_verdict(
    grid: tuple[Model, Layer, sqlite3.Connection], name: str
) -> None:
    model, layer, conn = grid
    sql, kept, flagged = WRITTEN[name]
    assert _rows(conn, model, layer, kept) - _rows(conn, model, layer, sql), "the engine: drops"
    assert _check(model, layer)(sql) is flagged


def test_the_page_names_the_forms_and_numbers_of_the_grid() -> None:
    page = (ROOT / "docs" / "guarantees.md").read_text(encoding="utf-8")
    record = next((ROOT / "decisions").glob("D-034-*.md")).read_text(encoding="utf-8")
    for text in (page, record):
        for form in (
            "reads a field of the joined entity",
            "`RIGHT` or `FULL` join",
            "a derived table or CTE that does more than read one table row for row",
            "not written as the layer declares it",
            "the entity is named twice",
            "a join in parentheses",
            "a SELECT that reads `*` over the join",
            "an aggregate over no column, such as `COUNT(*)`",
        ):
            assert form in text, form
    assert len(MISSED) == 8
    numbers = (
        f"{WANT['texts']:,} built texts",
        f"{WANT['drops, flagged']} that drop rows are flagged and none is missed",
        f"{WANT['keeps its own rows, flagged']} are flagged though their own rows lose nothing",
    )
    for number in numbers:
        assert number in record, number
    flagged = len(WRITTEN) - len(MISSED)
    written = f"{len(WRITTEN)} forms written by hand"
    assert f"{written}, each of which the engine says drops rows: {flagged} are flagged" in record
    assert f"and {len(MISSED)} are missed" in record
