"""The check that a reference repeats rows (D-029), judged by SQLite on a grid of texts.

Every text is built from one measure and one FROM clause of the Chinook store, on its seeded
rows in an in-process SQLite file. The engine judges it: a text repeats when its answer differs
from the same aggregate over the rows of the grain, each once. The check is held to that
verdict: no flag on a text the engine calls right, and the texts it misses are the five forms
the page names (docs/guarantees.md). The grid has a test of its own verdict: a check that flags
every text and one that flags none both fail it.
"""

import importlib.util
import random
import shutil
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from factmodel.equivalence import compare
from factmodel.equivalence import trace as tracing
from factmodel.model.loader import Model, load_model
from factmodel.model.types import Layer

ROOT = Path(__file__).resolve().parents[2]

LAYER = """kind: layer
id: grid
purpose: Measures at four grains over every join of the store, to try the fan-out check.
consumer: grid-sql
status: draft
entities:
- {entity: invoice_line, current_row_rule: null}
- {entity: invoice, current_row_rule: null}
- {entity: customer, current_row_rule: null}
- {entity: track, current_row_rule: null}
- {entity: genre, current_row_rule: null}
- {entity: playlist_track, current_row_rule: null}
joins:
- invoice_line.to-invoice
- invoice_line.to-track
- invoice.to-customer
- track.to-genre
- playlist_track.to-track
measures:
"""
MEASURE = """- id: {id}
  meaning: A measure of the grid.
  expression: {expression}
  aggregation: {aggregation}
  grain: {{entity: {entity}, fields: [{key}]}}
  suppressed: not_applicable
"""
CONSUMER = """kind: consumer
id: grid-sql
meaning: Reads the grid layer.
layers: [grid]
corpus: {location: corpus, synthetic: true}
threshold: 0.9
interface: consumers/filter-sql/compile.py:compile
"""
ALIAS = {
    "i": "invoice",
    "l": "invoice_line",
    "c": "customer",
    "t": "track",
    "g": "genre",
    "p": "playlist_track",
}
KEY = {"i": "InvoiceId", "l": "InvoiceLineId", "c": "CustomerId", "t": "TrackId"}
# id, aggregation, the expression, the same over the alias {x}, the grain's alias, safe
MEASURES = [
    ("inv_total", "sum", "invoice.Total", "SUM({x}.Total)", "i", False),
    ("inv_count", "count", "invoice.InvoiceId", "COUNT({x}.InvoiceId)", "i", False),
    ("inv_avg", "avg", "invoice.Total", "AVG({x}.Total)", "i", False),
    (
        "inv_mean",
        "none",
        "SUM(invoice.Total) / COUNT(invoice.InvoiceId)",
        "SUM({x}.Total) / COUNT({x}.InvoiceId)",
        "i",
        False,
    ),
    (
        "inv_customers",
        "count_distinct",
        "invoice.CustomerId",
        "COUNT(DISTINCT {x}.CustomerId)",
        "i",
        True,
    ),
    ("inv_max", "max", "invoice.Total", "MAX({x}.Total)", "i", True),
    ("cust_count", "count", "customer.CustomerId", "COUNT({x}.CustomerId)", "c", False),
    ("line_qty", "sum", "invoice_line.Quantity", "SUM({x}.Quantity)", "l", False),
    ("track_ms", "sum", "track.Milliseconds", "SUM({x}.Milliseconds)", "t", False),
]
IL = "l.InvoiceId = i.InvoiceId"
# name, FROM clause (with WHERE), aliases it names as base tables
SHAPES = [
    ("alone-invoice", "invoice AS i", "i"),
    ("alone-line", "invoice_line AS l", "l"),
    (
        "up: invoice to customer",
        "invoice AS i JOIN customer AS c ON i.CustomerId = c.CustomerId",
        "ic",
    ),
    ("down: invoice to lines", f"invoice AS i JOIN invoice_line AS l ON {IL}", "il"),
    (
        "down, sides turned",
        "invoice_line AS l JOIN invoice AS i ON i.InvoiceId = l.InvoiceId",
        "il",
    ),
    ("down, LEFT JOIN", f"invoice AS i LEFT JOIN invoice_line AS l ON {IL}", "il"),
    (
        "down, a second condition in ON",
        f"invoice AS i JOIN invoice_line AS l ON {IL} AND l.Quantity > 0",
        "il",
    ),
    ("down, condition in WHERE", f"invoice AS i, invoice_line AS l WHERE {IL}", "il"),
    ("down, in parentheses", f"invoice AS i JOIN invoice_line AS l ON ({IL})", "il"),
    (
        "the consumer's four tables",
        f"invoice_line AS l JOIN invoice AS i ON {IL} JOIN track AS t ON l.TrackId = t.TrackId "
        "JOIN genre AS g ON t.GenreId = g.GenreId",
        "litg",
    ),
    (
        "lines, invoice, customer",
        f"invoice_line AS l JOIN invoice AS i ON {IL} JOIN customer AS c ON i.CustomerId = "
        "c.CustomerId",
        "lic",
    ),
    (
        "customer to invoices",
        "customer AS c JOIN invoice AS i ON i.CustomerId = c.CustomerId",
        "ci",
    ),
    (
        "two children of track",
        "track AS t JOIN invoice_line AS l ON l.TrackId = t.TrackId JOIN playlist_track AS p ON "
        "p.TrackId = t.TrackId",
        "tlp",
    ),
    (
        "lines made distinct first",
        "invoice AS i JOIN (SELECT DISTINCT InvoiceId FROM invoice_line) AS q ON q.InvoiceId = "
        "i.InvoiceId",
        "i",
    ),
    ("EXISTS", f"invoice AS i WHERE EXISTS (SELECT 1 FROM invoice_line AS l WHERE {IL})", "i"),
    ("IN", "invoice AS i WHERE i.InvoiceId IN (SELECT l.InvoiceId FROM invoice_line AS l)", "i"),
    (
        "a join by another column",
        "invoice AS i JOIN invoice_line AS l ON l.InvoiceLineId = i.InvoiceId",
        "il",
    ),
    (
        "a join by an inequality too",
        f"invoice AS i JOIN invoice_line AS l ON {IL} OR l.Quantity < 0",
        "il",
    ),
    (
        "lines through a derived table",
        "invoice AS i JOIN (SELECT InvoiceId FROM invoice_line) AS q ON q.InvoiceId = i.InvoiceId",
        "i",
    ),
]
GROUP = {"c": "c.Country", "g": "g.Name", "l": "l.TrackId"}
# texts written whole: name, measure, the text, the same aggregate over each grain row once
WHOLE = [
    (
        "aggregate in a scalar subquery",
        "inv_total",
        f"SELECT (SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL}) AS v",
        "SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId IN (SELECT InvoiceId FROM "
        "invoice_line)",
    ),
    (
        "aggregate in a derived table",
        "inv_total",
        "SELECT d.v FROM (SELECT SUM(i.Total) AS v FROM invoice AS i JOIN invoice_line AS l ON "
        f"{IL}) AS d",
        "SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId IN (SELECT InvoiceId FROM "
        "invoice_line)",
    ),
    (
        "summed first, then joined and summed again",
        "inv_total",
        "WITH s AS (SELECT i.InvoiceId AS id, SUM(i.Total) AS v FROM invoice AS i GROUP BY "
        "i.InvoiceId) "
        "SELECT SUM(s.v) FROM s JOIN invoice_line AS l ON l.InvoiceId = s.id",
        "SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId IN (SELECT InvoiceId FROM "
        "invoice_line)",
    ),
    (
        "COUNT(*) for a count measure",
        "inv_count",
        f"SELECT COUNT(*) FROM invoice AS i JOIN invoice_line AS l ON {IL}",
        "SELECT COUNT(z.InvoiceId) FROM invoice AS z WHERE z.InvoiceId IN (SELECT InvoiceId FROM "
        "invoice_line)",
    ),
    (
        "the invoice named twice",
        "inv_total",
        "SELECT SUM(i.Total) FROM invoice AS i JOIN invoice AS j ON j.InvoiceId = i.InvoiceId "
        f"JOIN invoice_line AS l ON {IL}",
        "SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId IN (SELECT InvoiceId FROM "
        "invoice_line)",
    ),
    (
        "joined above an aggregate that is right",
        "inv_total",
        "SELECT SUM(d.v) FROM (SELECT i.CustomerId AS c, SUM(i.Total) AS v FROM invoice AS i "
        "GROUP BY i.CustomerId) AS d "
        "JOIN customer AS c ON c.CustomerId = d.c",
        "SELECT SUM(z.Total) FROM invoice AS z",
    ),
]


Text = tuple[str, str, bool, str, str]  # name, measure, safe, text, truth


def texts():
    for name, source, aliases in SHAPES:
        for measure, _, _, agg, x, safe in MEASURES:
            if x not in aliases:
                continue
            keys = f"SELECT {x}.{KEY[x]} FROM {source}"
            yield (
                name,
                measure,
                safe,
                f"SELECT {agg.format(x=x)} AS v FROM {source}",
                f"SELECT {agg.format(x='z')} AS v FROM {ALIAS[x]} AS z WHERE z.{KEY[x]} IN "
                f"({keys})",
            )
            for other, key in GROUP.items():
                if other in aliases and other != x:
                    pairs = f"SELECT DISTINCT {key} AS k, {x}.{KEY[x]} AS pk FROM {source}"
                    yield (
                        f"{name}, by {key}",
                        measure,
                        safe,
                        f"SELECT {key} AS k, {agg.format(x=x)} AS v FROM {source} GROUP BY {key}",
                        f"SELECT q.k AS k, {agg.format(x='z')} AS v FROM {ALIAS[x]} AS z JOIN "
                        f"({pairs}) AS q ON q.pk = z.{KEY[x]} GROUP BY q.k",
                    )
    safe = {m: s for m, _, _, _, _, s in MEASURES}
    for name, measure, text, truth in WHOLE:
        yield name, measure, safe[measure], text, truth


# the joins of the layer: child alias, parent alias, the two sides of the condition
JOINS = [
    ("l", "i", "l.InvoiceId", "i.InvoiceId"),
    ("l", "t", "l.TrackId", "t.TrackId"),
    ("i", "c", "i.CustomerId", "c.CustomerId"),
    ("t", "g", "t.GenreId", "g.GenreId"),
    ("p", "t", "p.TrackId", "t.TrackId"),
]


def random_texts(count, seed):
    """FROM clauses put together at random from the joins of the layer: which joins, from which
    table, INNER or LEFT, the sides of ON either way round, with or without a GROUP BY."""
    rng = random.Random(seed)
    made = 0
    while made < count:
        start = rng.choice("ilctgp")
        named, source, left = {start}, f"{ALIAS[start]} AS {start}", list(JOINS)
        # a LEFT JOIN gives a group of its own to rows with no grain row, which the judge's
        # "each grain row once" has no row for: grouped texts use inner joins only
        grouped = rng.random() < 0.4
        kinds = ["JOIN", "INNER JOIN"] if grouped else ["JOIN", "LEFT JOIN", "INNER JOIN"]
        for _ in range(rng.randint(0, 4)):
            near = [j for j in left if (j[0] in named) != (j[1] in named)]
            if not near:
                break
            child, parent, a, b = rng.choice(near)
            left.remove((child, parent, a, b))
            new = parent if child in named else child
            named.add(new)
            on = f"{a} = {b}" if rng.random() < 0.5 else f"{b} = {a}"
            if rng.random() < 0.2:
                on = f"({on})"
            source += f" {rng.choice(kinds)} {ALIAS[new]} AS {new} ON {on}"
        usable = [m for m in MEASURES if m[4] in named]
        if not usable:
            continue
        measure, _, _, agg, x, safe = rng.choice(usable)
        keys = [k for o, k in GROUP.items() if o in named and o != x]
        made += 1
        if keys and grouped:
            key = rng.choice(keys)
            pairs = f"SELECT DISTINCT {key} AS k, {x}.{KEY[x]} AS pk FROM {source}"
            yield (
                "random",
                measure,
                safe,
                f"SELECT {key} AS k, {agg.format(x=x)} AS v FROM {source} GROUP BY {key}",
                f"SELECT q.k AS k, {agg.format(x='z')} AS v FROM {ALIAS[x]} AS z JOIN ({pairs}) "
                f"AS q ON q.pk = z.{KEY[x]} GROUP BY q.k",
            )
        else:
            inner = f"SELECT {x}.{KEY[x]} FROM {source}"
            yield (
                "random",
                measure,
                safe,
                f"SELECT {agg.format(x=x)} AS v FROM {source}",
                f"SELECT {agg.format(x='z')} AS v FROM {ALIAS[x]} AS z WHERE z.{KEY[x]} IN "
                f"({inner})",
            )


# what the check gives for a text: the measures it names as repeated
Check = Callable[[str], set[str]]

# the six numbers of each row (brief of round 63, section 3), with no forms held beyond them
BUILT = {
    "repeats, flagged": 84,
    "missed": 15,
    "right": 54,
    "safe": 62,
    "false flag": 0,
    "safe flagged": 0,
}
RANDOM = {
    "repeats, flagged": 1779,
    "missed": 0,
    "right": 797,
    "safe": 424,
    "false flag": 0,
    "safe flagged": 0,
}
# the five forms the check does not flag: each missed text is one of them (the page names them)
FORMS = {
    "a join by an inequality too": "the join condition holds an OR",
    "lines through a derived table": "the many side comes through a derived table not made "
    "distinct",
    "summed first, then joined and summed again": "summed in a CTE, then joined and summed again",
    "COUNT(*) for a count measure": "COUNT(*) for a count measure",
    "the invoice named twice": "the entity named twice in one SELECT",
}


@pytest.fixture(scope="module")
def grid(tmp_path_factory: pytest.TempPathFactory) -> tuple[Model, Layer, sqlite3.Connection]:
    tmp = tmp_path_factory.mktemp("grid")
    root = tmp / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    (root / "semantic" / "grid" / "corpus").mkdir(parents=True)
    body = LAYER + "".join(
        MEASURE.format(id=m, expression=e, aggregation=a, entity=ALIAS[x], key=KEY[x])
        for m, a, e, _, x, _ in MEASURES
    )
    (root / "semantic" / "grid" / "layer.yaml").write_text(body, encoding="utf-8")
    (root / "semantic" / "grid" / "consumer.yaml").write_text(CONSUMER, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("grid_seed", root / "seed" / "seed.py")
    assert spec and spec.loader
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    seed.load_sqlite(tmp / "chinook.db")
    model = load_model(root)
    return model, model.layers["grid"], sqlite3.connect(tmp / "chinook.db")


def _rows(conn: sqlite3.Connection, tables: dict[str, str], sql: str) -> Counter[tuple]:
    text = compare.render(compare.bind(sql, tables), "sqlite")
    return Counter(tuple(compare._cell(v) for v in row) for row in conn.execute(text).fetchall())


def _trace(model: Model, layer: Layer) -> Check:
    def check(text: str) -> set[str]:
        return {f.split(" over ")[0] for f in tracing.trace(text, layer, model).repeated}

    return check


def judge(
    model: Model, layer: Layer, conn: sqlite3.Connection, texts: Iterator[Text], check: Check
) -> tuple[Counter[str], list[str]]:
    """The six numbers, and the names of the texts the check misses."""
    tables = {e.entity: model.entities[e.entity].physical_name for e in layer.entities}
    seen: Counter[str] = Counter()
    missed = []
    for name, measure, safe, text, truth in texts:
        flagged = measure in check(text)
        if safe:
            seen["safe flagged" if flagged else "safe"] += 1
            continue
        wrong = _rows(conn, tables, text) != _rows(conn, tables, truth)
        key = {
            (True, True): "repeats, flagged",
            (True, False): "missed",
            (False, True): "false flag",
            (False, False): "right",
        }[(wrong, flagged)]
        seen[key] += 1
        if key == "missed":
            missed.append(name)
    return seen, missed


def verdict(seen: Counter[str], missed: list[str], want: dict[str, int]) -> list[str]:
    """What fails the grid: a number that is not the one held, a flag on a right text or on a
    safe aggregate, or a missed text that is none of the five forms."""
    problems = [f"{k}: {seen[k]}, not {n}" for k, n in want.items() if seen[k] != n]
    if seen["false flag"] or seen["safe flagged"]:
        problems.append("a flag on a text the engine calls right")
    forms = [name for name in missed if name.split(", by ")[0] not in FORMS]
    if forms:
        problems.append(f"missed, and not a form the page names: {sorted(set(forms))}")
    return problems


def test_the_built_grid(grid: tuple[Model, Layer, sqlite3.Connection]) -> None:
    model, layer, conn = grid
    seen, missed = judge(model, layer, conn, texts(), _trace(model, layer))
    assert verdict(seen, missed, BUILT) == []
    assert sum(seen.values()) == 215
    assert {name.split(", by ")[0] for name in missed} == set(FORMS)


def test_three_thousand_random_from_clauses(grid: tuple[Model, Layer, sqlite3.Connection]) -> None:
    model, layer, conn = grid
    seen, missed = judge(model, layer, conn, random_texts(3000, 63), _trace(model, layer))
    assert verdict(seen, missed, RANDOM) == []


@pytest.mark.parametrize("flags", ["every text", "no text"])
def test_the_grid_fails_a_check_that_flags_every_text_or_none(
    grid: tuple[Model, Layer, sqlite3.Connection], flags: str
) -> None:
    model, layer, conn = grid
    names = {m for m, *_ in MEASURES}
    check: Check = (lambda _: names) if flags == "every text" else (lambda _: set())
    seen, missed = judge(model, layer, conn, texts(), check)
    assert verdict(seen, missed, BUILT) != []
