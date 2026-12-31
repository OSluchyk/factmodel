"""The check that a reference repeats rows (D-029), judged by SQLite on a grid of texts.

Every text is built from one measure and one FROM clause of the Chinook store, on its seeded
rows in an in-process SQLite file. The engine judges it: a text repeats when its answer differs
from the same aggregate over the rows of the grain, each once. The check is held to that
verdict: no flag on a text the engine calls right, and the texts it misses are the forms the
page names (docs/guarantees.md). Besides the built shapes, the grid holds the forms an
analyst writes that a review found (``WRITTEN``), each with its verdict. The grid has a test of
its own verdict: a check that flags every text and one that flags none both fail it.
"""

import importlib.util
import itertools
import random
import shutil
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import sqlglot
from sqlglot.optimizer.scope import traverse_scope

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


ONCE = (
    "SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId IN (SELECT InvoiceId FROM "
    "invoice_line)"
)
# forms an analyst writes, found by reviews of 0.7.1 and 0.7.3: name, measure, text, truth. Each is
# caught, a form the page names (FORMS), or right and not flagged.
WRITTEN = [
    (
        "CASE inside the sum",
        "inv_total",
        f"SELECT SUM(CASE WHEN i.Total > 1 THEN i.Total ELSE 0 END) FROM invoice AS i JOIN "
        f"invoice_line AS l ON {IL}",
        "SELECT SUM(CASE WHEN z.Total > 1 THEN z.Total ELSE 0 END) FROM invoice AS z WHERE "
        "z.InvoiceId IN (SELECT InvoiceId FROM invoice_line)",
    ),
    (
        "CASE on another column",
        "inv_total",
        f"SELECT SUM(CASE WHEN i.CustomerId > 10 THEN i.Total ELSE 0 END) FROM invoice AS i JOIN "
        f"invoice_line AS l ON {IL}",
        "SELECT SUM(CASE WHEN z.CustomerId > 10 THEN z.Total ELSE 0 END) FROM invoice AS z WHERE "
        "z.InvoiceId IN (SELECT InvoiceId FROM invoice_line)",
    ),
    (
        "IIF inside the sum",
        "inv_total",
        f"SELECT SUM(IIF(i.CustomerId > 10, i.Total, 0)) FROM invoice AS i JOIN invoice_line AS l "
        f"ON {IL}",
        "SELECT SUM(IIF(z.CustomerId > 10, z.Total, 0)) FROM invoice AS z WHERE z.InvoiceId IN "
        "(SELECT InvoiceId FROM invoice_line)",
    ),
    (
        "TOTAL, SQLite's sum",
        "inv_total",
        f"SELECT TOTAL(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL}",
        ONCE,
    ),
    (
        "a CTE of the lines",
        "inv_total",
        "WITH x AS (SELECT InvoiceId FROM invoice_line) SELECT SUM(i.Total) FROM invoice AS i "
        "JOIN x ON x.InvoiceId = i.InvoiceId",
        ONCE,
    ),
    (
        "a CTE of the invoices",
        "inv_total",
        "WITH x AS (SELECT * FROM invoice) SELECT SUM(x.Total) FROM x JOIN invoice_line AS l ON "
        "l.InvoiceId = x.InvoiceId",
        ONCE,
    ),
    (
        "a cast in the join condition",
        "inv_total",
        "SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON CAST(l.InvoiceId AS "
        "INTEGER) = i.InvoiceId",
        ONCE,
    ),
    (
        "+ 0 in the join condition",
        "inv_total",
        "SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON l.InvoiceId = "
        "i.InvoiceId + 0",
        ONCE,
    ),
    (
        "a MIN of a column that is no key",
        "inv_total",
        f"SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL} WHERE l.TrackId IN "
        "(SELECT MIN(TrackId) FROM invoice_line GROUP BY InvoiceId)",
        "SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId IN (SELECT y.InvoiceId FROM "
        "invoice_line AS y WHERE y.TrackId IN (SELECT MIN(TrackId) FROM invoice_line GROUP BY "
        "InvoiceId))",
    ),
    (
        "lines grouped in a derived table",
        "inv_total",
        "SELECT SUM(i.Total) FROM invoice AS i JOIN (SELECT InvoiceId, TrackId FROM invoice_line "
        "GROUP BY InvoiceId, TrackId) AS q ON q.InvoiceId = i.InvoiceId",
        ONCE,
    ),
    (
        "one line of each invoice",
        "inv_total",
        f"SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL} WHERE "
        "l.InvoiceLineId IN (SELECT MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)",
        ONCE,
    ),
    (
        "the last line of each invoice, in ON",
        "inv_total",
        f"SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL} AND "
        "l.InvoiceLineId IN (SELECT MAX(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)",
        ONCE,
    ),
    (
        "the first line of each invoice, correlated",
        "inv_total",
        f"SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL} WHERE "
        "l.InvoiceLineId = (SELECT MIN(y.InvoiceLineId) FROM invoice_line AS y WHERE y.InvoiceId "
        "= i.InvoiceId)",
        ONCE,
    ),
    (
        "a correlated MIN of a column that is no key",
        "inv_total",
        f"SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL} WHERE l.TrackId = "
        "(SELECT MIN(y.TrackId) FROM invoice_line AS y WHERE y.InvoiceId = i.InvoiceId)",
        ONCE,
    ),
    (
        "lines numbered in a derived table",
        "inv_total",
        "SELECT SUM(i.Total) FROM invoice AS i JOIN (SELECT InvoiceId, ROW_NUMBER() OVER "
        "(PARTITION BY InvoiceId ORDER BY InvoiceLineId) AS n FROM invoice_line) AS q ON "
        "q.InvoiceId = i.InvoiceId WHERE q.n = 1",
        ONCE,
    ),
    (
        "the first line of each invoice, NOT EXISTS",
        "inv_total",
        f"SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL} WHERE NOT EXISTS "
        "(SELECT 1 FROM invoice_line AS y WHERE y.InvoiceId = l.InvoiceId AND y.InvoiceLineId < "
        "l.InvoiceLineId)",
        ONCE,
    ),
    (
        "one line of each track",
        "inv_total",
        f"SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL} WHERE "
        "l.InvoiceLineId IN (SELECT MIN(InvoiceLineId) FROM invoice_line GROUP BY TrackId)",
        "SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId IN (SELECT y.InvoiceId FROM "
        "invoice_line AS y WHERE y.InvoiceLineId IN (SELECT MIN(InvoiceLineId) FROM "
        "invoice_line GROUP BY TrackId))",
    ),
    (
        "the first line of each track, correlated",
        "inv_total",
        f"SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line AS l ON {IL} WHERE "
        "l.InvoiceLineId = (SELECT MIN(y.InvoiceLineId) FROM invoice_line AS y WHERE y.TrackId = "
        "l.TrackId)",
        "SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId IN (SELECT x.InvoiceId FROM "
        "invoice_line AS x WHERE x.InvoiceLineId = (SELECT MIN(y.InvoiceLineId) FROM "
        "invoice_line AS y WHERE y.TrackId = x.TrackId))",
    ),
    (
        "grouped by the line key",
        "inv_total",
        f"SELECT l.InvoiceLineId AS k, SUM(i.Total) AS v FROM invoice AS i JOIN invoice_line AS l "
        f"ON {IL} GROUP BY l.InvoiceLineId",
        "SELECT y.InvoiceLineId AS k, (SELECT SUM(z.Total) FROM invoice AS z WHERE z.InvoiceId = "
        "y.InvoiceId) AS v FROM invoice_line AS y",
    ),
    (
        "grouped by the line key, summed again",
        "inv_total",
        f"SELECT SUM(v) FROM (SELECT l.InvoiceLineId, SUM(i.Total) AS v FROM invoice AS i JOIN "
        f"invoice_line AS l ON {IL} GROUP BY l.InvoiceLineId)",
        ONCE,
    ),
    (
        "grouped by the line key, summed again by a bare name",
        "inv_total",
        f"SELECT SUM(v) FROM (SELECT l.InvoiceLineId, SUM(i.Total) AS v FROM invoice AS i JOIN "
        f"invoice_line AS l ON {IL} GROUP BY l.InvoiceLineId) AS g",
        ONCE,
    ),
    (
        "grouped by the line key, passed on, then summed",
        "inv_total",
        f"SELECT SUM(w) FROM (SELECT v AS w FROM (SELECT l.InvoiceLineId, SUM(i.Total) AS v FROM "
        f"invoice AS i JOIN invoice_line AS l ON {IL} GROUP BY l.InvoiceLineId) AS g) AS h",
        ONCE,
    ),
    (
        "grouped by the line key, another output summed",
        "inv_total",
        f"SELECT SUM(n) FROM (SELECT l.InvoiceLineId, COUNT(*) AS n, SUM(i.Total) AS v FROM "
        f"invoice AS i JOIN invoice_line AS l ON {IL} GROUP BY l.InvoiceLineId)",
        "SELECT COUNT(*) FROM invoice_line AS y JOIN invoice AS z ON z.InvoiceId = y.InvoiceId",
    ),
    (
        "lines grouped by their own key in a derived table",
        "inv_total",
        "SELECT SUM(i.Total) FROM invoice AS i JOIN (SELECT InvoiceLineId, InvoiceId FROM "
        "invoice_line GROUP BY InvoiceLineId) AS q ON q.InvoiceId = i.InvoiceId",
        ONCE,
    ),
    (
        "a UNION ALL of the lines in a CTE",
        "inv_total",
        "WITH q AS (SELECT InvoiceId FROM invoice_line UNION ALL SELECT InvoiceId FROM "
        "invoice_line) SELECT SUM(i.Total) FROM invoice AS i JOIN q ON q.InvoiceId = i.InvoiceId",
        ONCE,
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
    for name, measure, text, truth in WHOLE + WRITTEN:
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

# the six numbers of the built grid: the 215 texts of round 63 and the 25 written forms
BUILT = {
    "repeats, flagged": 103,
    "missed": 14,
    "right": 60,
    "safe": 62,
    "false flag": 1,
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
# the forms the check does not flag: each missed text is one of them (the page names them)
FORMS = {
    "a join by an inequality too": "the join condition holds an OR",
    "lines grouped in a derived table": "the many side comes through a derived table or CTE that "
    "does more than read one table row for row",
    "lines grouped by their own key in a derived table": "the many side comes through a derived "
    "table or CTE that does more than read one table row for row",
    "a UNION ALL of the lines in a CTE": "the many side comes through a derived table or CTE that "
    "does more than read one table row for row",
    "summed first, then joined and summed again": "summed in a CTE, then joined and summed again",
    "COUNT(*) for a count measure": "COUNT(*) for a count measure",
    "the invoice named twice": "the entity named twice in one SELECT",
}
# the right texts the check flags: each is a form the page names, answered by a finding
FALSE_FLAGS = {
    "the first line of each invoice, NOT EXISTS": "the many side kept to one row per key in "
    "another way than the two the check reads",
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
) -> tuple[Counter[str], dict[str, list[str]]]:
    """The six numbers, and the names of the texts under each."""
    tables = {e.entity: model.entities[e.entity].physical_name for e in layer.entities}
    seen: Counter[str] = Counter()
    names: dict[str, list[str]] = {}
    for name, measure, safe, text, truth in texts:
        flagged = measure in check(text)
        if safe:
            key = "safe flagged" if flagged else "safe"
            seen[key] += 1
            names.setdefault(key, []).append(name)
            continue
        wrong = _rows(conn, tables, text) != _rows(conn, tables, truth)
        key = {
            (True, True): "repeats, flagged",
            (True, False): "missed",
            (False, True): "false flag",
            (False, False): "right",
        }[(wrong, flagged)]
        seen[key] += 1
        names.setdefault(key, []).append(name)
    return seen, names


def verdict(seen: Counter[str], names: dict[str, list[str]], want: dict[str, int]) -> list[str]:
    """What fails the grid: a number that is not the one held, a flag on a safe aggregate or
    on a right text that is no form the page names, or a missed text that is none of the forms
    the page names."""
    problems = [f"{k}: {seen[k]}, not {n}" for k, n in want.items() if seen[k] != n]
    if seen["safe flagged"]:
        problems.append("a flag on a safe aggregate")
    named = [name for name in names.get("false flag", []) if name not in FALSE_FLAGS]
    if named:
        problems.append(f"flagged and right, and not a form the page names: {sorted(named)}")
    forms = [name for name in names.get("missed", []) if name.split(", by ")[0] not in FORMS]
    if forms:
        problems.append(f"missed, and not a form the page names: {sorted(set(forms))}")
    return problems


def test_the_built_grid(grid: tuple[Model, Layer, sqlite3.Connection]) -> None:
    model, layer, conn = grid
    seen, names = judge(model, layer, conn, texts(), _trace(model, layer))
    assert verdict(seen, names, BUILT) == []
    assert sum(seen.values()) == 240
    assert {name.split(", by ")[0] for name in names["missed"]} == set(FORMS)
    assert set(names["false flag"]) == set(FALSE_FLAGS)


# the verdict of each written form: caught, right and not flagged, or a form the page names
VERDICTS = {
    "CASE inside the sum": "repeats, flagged",
    "CASE on another column": "repeats, flagged",
    "IIF inside the sum": "repeats, flagged",
    "TOTAL, SQLite's sum": "repeats, flagged",
    "a CTE of the lines": "repeats, flagged",
    "a CTE of the invoices": "repeats, flagged",
    "a cast in the join condition": "repeats, flagged",
    "+ 0 in the join condition": "repeats, flagged",
    "a MIN of a column that is no key": "repeats, flagged",
    "lines grouped in a derived table": "missed",
    "one line of each invoice": "right",
    "the last line of each invoice, in ON": "right",
    "the first line of each invoice, correlated": "right",
    "a correlated MIN of a column that is no key": "repeats, flagged",
    "lines numbered in a derived table": "right",
    "the first line of each invoice, NOT EXISTS": "false flag",
    "one line of each track": "repeats, flagged",
    "the first line of each track, correlated": "repeats, flagged",
    "grouped by the line key": "right",
    "grouped by the line key, summed again": "repeats, flagged",
    "grouped by the line key, summed again by a bare name": "repeats, flagged",
    "grouped by the line key, passed on, then summed": "repeats, flagged",
    "grouped by the line key, another output summed": "right",
    "lines grouped by their own key in a derived table": "missed",
    "a UNION ALL of the lines in a CTE": "missed",
}


def test_each_written_form_has_its_verdict(grid: tuple[Model, Layer, sqlite3.Connection]) -> None:
    model, layer, conn = grid
    check = _trace(model, layer)
    assert list(VERDICTS) == [name for name, *_ in WRITTEN]
    for name, measure, text, truth in WRITTEN:
        seen, _ = judge(model, layer, conn, iter([(name, measure, False, text, truth)]), check)
        assert list(seen) == [VERDICTS[name]], name
        if VERDICTS[name] == "missed":
            assert name in FORMS
        if VERDICTS[name] == "false flag":
            assert name in FALSE_FLAGS


def test_three_thousand_random_from_clauses(grid: tuple[Model, Layer, sqlite3.Connection]) -> None:
    model, layer, conn = grid
    seen, names = judge(model, layer, conn, random_texts(3000, 63), _trace(model, layer))
    assert verdict(seen, names, RANDOM) == []


@pytest.mark.parametrize("flags", ["every text", "no text"])
def test_the_grid_fails_a_check_that_flags_every_text_or_none(
    grid: tuple[Model, Layer, sqlite3.Connection], flags: str
) -> None:
    model, layer, conn = grid
    names = {m for m, *_ in MEASURES}
    check: Check = (lambda _: names) if flags == "every text" else (lambda _: set())
    seen, names = judge(model, layer, conn, texts(), check)
    assert verdict(seen, names, BUILT) != []


# where the forms are said, in the words of each text
SAID = {
    "docs/guarantees.md": [
        "the join condition holds an `OR`",
        "the many side comes through a derived table or CTE that does more than read one table "
        "row for row",
        "the sum is made in a CTE and then joined",
        "a count is written `COUNT(*)`",
        "the entity is named twice",
        "for example with `NOT EXISTS`",
    ],
    "decisions/D-029-a-join-that-repeats-rows.md": [
        "an `OR` in the join condition",
        "the many side through a derived table or CTE that does more than read one table row "
        "for row",
        "a sum made in a CTE and then joined",
        "`COUNT(*)` for a count measure",
        "the grain entity named twice",
        "for example with `NOT EXISTS`",
    ],
    "spec/VOCABULARY.md": [
        "an `OR` in the join condition",
        "the many side through a derived table or CTE that does more than read one table row "
        "for row",
        "a sum in a CTE that is then joined",
        "`COUNT(*)` for a count measure",
        "the grain entity named twice",
        "for example with `NOT EXISTS`",
    ],
}


def test_the_page_d029_and_the_vocabulary_name_the_forms_and_numbers_of_the_grid() -> None:
    """Each text names five missed forms and one flagged right form, as many as the grid
    holds, and D-029 gives the grid's numbers."""
    assert len(set(FORMS.values())) == 5 and len(FALSE_FLAGS) == 1
    for path, phrases in SAID.items():
        text = " ".join((ROOT / path).read_text(encoding="utf-8").split())
        assert len(phrases) == len(set(FORMS.values())) + len(FALSE_FLAGS)
        for phrase in phrases:
            assert phrase in text, (path, phrase)
    d029 = " ".join(
        (ROOT / "decisions" / "D-029-a-join-that-repeats-rows.md")
        .read_text(encoding="utf-8")
        .split()
    )
    numbers = (
        f"{sum(BUILT.values())} built texts, {BUILT['repeats, flagged']} that repeat are flagged, "
        f"{BUILT['missed']} that repeat are missed (the five forms), {BUILT['right']} right and "
        f"{BUILT['safe']} safe aggregates are not flagged, {BUILT['false flag']} right text is "
        "flagged"
    )
    assert numbers in d029
    assert f"A grid of {sum(BUILT.values())} built texts" in d029
    # a GROUP BY of a key counts only while no outer query sums its groups again
    vocabulary = " ".join((ROOT / "spec" / "VOCABULARY.md").read_text(encoding="utf-8").split())
    assert "a key of that side whose aggregates no outer query adds up again" in vocabulary


# A join behind a query that passes columns on (D-079): FROM clause and conditions, in a CTE. ---
# The rows are of the test, so that each invoice a condition keeps has two lines or more unless
# the text itself keeps one: a text is right here only when it is right for every set of rows.

MIN_LINE = "SELECT MIN(InvoiceLineId) FROM invoice_line GROUP BY"
BEHIND_FROM = {
    "lines": f"invoice AS i JOIN invoice_line AS l ON {IL}",
    "lines, turned": f"invoice_line AS l JOIN invoice AS i ON {IL}",
    "lines, in WHERE": f"invoice AS i CROSS JOIN invoice_line AS l WHERE {IL}",
    "LEFT JOIN": f"invoice AS i LEFT JOIN invoice_line AS l ON {IL}",
    "RIGHT JOIN": f"invoice_line AS l RIGHT JOIN invoice AS i ON {IL}",
    "lines and tracks": f"invoice AS i JOIN invoice_line AS l ON {IL} JOIN track AS t ON "
    "t.TrackId = l.TrackId",
    "customer, invoices, lines": "customer AS c JOIN invoice AS i ON i.CustomerId = c.CustomerId "
    f"JOIN invoice_line AS l ON {IL}",
    "a line in ON": f"invoice AS i JOIN invoice_line AS l ON {IL} AND l.InvoiceLineId = 5",
    "a price in ON": f"invoice AS i JOIN invoice_line AS l ON {IL} AND l.UnitPrice > 1",
    "lines numbered": f"invoice AS i JOIN (SELECT *, ROW_NUMBER() OVER (PARTITION BY InvoiceId "
    f"ORDER BY InvoiceLineId) AS n FROM invoice_line) AS l ON {IL} AND l.n = 1",
    "a first line joined": f"invoice AS i JOIN invoice_line AS l ON {IL} JOIN (SELECT "
    "MIN(InvoiceLineId) AS k FROM invoice_line GROUP BY InvoiceId) AS f ON f.k = l.InvoiceLineId",
}
BEHIND_WHERE = [
    "1 = 1",
    "l.UnitPrice > 1",
    "l.Quantity = 0",
    "l.UnitPrice > 1 OR l.Quantity = 1",
    "l.TrackId IN (1, 2)",
    "i.BillingCountry = 'A'",
    "i.InvoiceId = 2",
    "i.InvoiceId <> 2 AND i.Total > 10",
    "l.InvoiceId = 2",
    "l.InvoiceLineId = 5",
    "l.InvoiceLineId IN (5, 6, 40)",
    "l.InvoiceLineId % 16 = 1",
    "l.InvoiceId IS NULL",
    "l.InvoiceId IS NULL OR l.UnitPrice > 1",
    "CASE WHEN l.InvoiceLineId % 16 = 1 THEN 1 ELSE 0 END = 1",
    "EXISTS (SELECT 1 FROM track AS z WHERE z.TrackId = l.TrackId)",
    f"l.InvoiceLineId IN ({MIN_LINE} InvoiceId)",
    f"l.InvoiceLineId IN ({MIN_LINE} InvoiceId, TrackId)",
    "NOT EXISTS (SELECT 1 FROM invoice_line AS z WHERE z.InvoiceId = l.InvoiceId AND "
    "z.InvoiceLineId < l.InvoiceLineId)",
]
# the outer query, and the group and the condition of its sum, over the names the CTE gives
BEHIND_SUM = [
    ("SELECT SUM(b) FROM x", "1", "1"),
    ("SELECT country, SUM(b) FROM x GROUP BY country", "country", "1"),
    ("SELECT id, SUM(b) FROM x GROUP BY id", "id", "1"),
    ("SELECT line, SUM(b) FROM x GROUP BY line", "line", "1"),
    ("SELECT SUM(b) FROM x WHERE price > 1", "1", "price > 1"),
    ("SELECT SUM(CASE WHEN line % 16 = 1 THEN b END) FROM x", "1", "line % 16 = 1"),
    ("SELECT SUM(b) FILTER (WHERE price = 2) FROM x", "1", "price = 2"),
    ("SELECT 'L' || line, SUM(b) FROM x GROUP BY 'L' || line", "line", "1"),
    ("SELECT price + 0, SUM(b) FROM x GROUP BY price + 0", "price", "1"),
    ("SELECT country, SUM(b) FROM x GROUP BY country HAVING SUM(b) > 60", "country", "1"),
    ("SELECT id, ROUND(SUM(b), 2) / COUNT(*) FROM x GROUP BY id", "id", "1"),
    ("SELECT id, SUM(b) / COUNT(DISTINCT id) FROM x GROUP BY id", "id", "1"),
    ("SELECT AVG(b) FROM x", "1", "1"),
    ("SELECT country, AVG(b) FROM x GROUP BY country", "country", "1"),
    ("SELECT id, AVG(b) FROM x GROUP BY id", "id", "1"),
]
# right, flagged, and named so in D-079
STAYS_STOPPED = [
    "SELECT SUM(b) * 0 FROM x",
    "SELECT SUM(b * 0) FROM x",
    "SELECT SUM(b) FROM x WHERE b = 0",
    "SELECT SUM(b) FROM x WHERE b BETWEEN 0 AND 0",
]
BEHIND = {"wrong, flagged": 464, "wrong, not flagged": 605, "right, not flagged": 1349}


def _many_lines() -> sqlite3.Connection:
    """Seven invoices with sixteen or twenty-four lines each: every pair of a track, a price and a
    quantity two or three times."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE customer (CustomerId);"
        "CREATE TABLE track (TrackId);"
        "CREATE TABLE invoice (InvoiceId, CustomerId, BillingCountry, Total);"
        "CREATE TABLE invoice_line (InvoiceLineId, InvoiceId, TrackId, UnitPrice, Quantity);"
        "INSERT INTO customer VALUES (1), (2), (3);"
        "INSERT INTO track VALUES (1), (2);"
        "INSERT INTO invoice VALUES (1, 1, 'A', 50), (2, 1, 'A', 50), (3, 2, 'A', 7), "
        "(4, 2, 'B', 50), (5, 3, 'B', 40), (6, 3, 'B', 40), (7, 3, 'C', 0);"
    )
    kinds = [
        kind
        for *kind, copy in itertools.product(range(1, 8), (1, 2), (1, 2), (0, 1), (1, 2, 3))
        if copy < 3 or kind[0] % 2
    ]
    lines = [(n, *kind) for n, kind in enumerate(kinds, 1)]
    conn.executemany("INSERT INTO invoice_line VALUES (?, ?, ?, ?, ?)", lines)
    return conn


def test_no_right_text_behind_a_cte_is_flagged(
    grid: tuple[Model, Layer, sqlite3.Connection],
) -> None:
    """The engine judges each text against the same sum over the rows of the grain, each once. A
    text that selects no row is not counted."""
    model, layer, _ = grid
    conn, check, seen = _many_lines(), _trace(model, layer), Counter[str]()
    columns = (
        "i.Total AS b, i.InvoiceId AS id, i.BillingCountry AS country, l.InvoiceLineId AS line, "
        "l.UnitPrice AS price"
    )
    flagged_right = []
    for (name, source), where in itertools.product(BEHIND_FROM.items(), BEHIND_WHERE):
        condition = f"{'AND' if ' WHERE ' in source else 'WHERE'} ({where})"
        inner = f"WITH x AS (SELECT {columns} FROM {source} {condition})"
        for outer, key, kept in BEHIND_SUM:
            text = f"{inner} {outer}"
            having = " HAVING " + outer.partition(" HAVING ")[2] if " HAVING " in outer else ""
            once = f"SELECT DISTINCT {key} AS k, id, b FROM x WHERE {kept}"
            fn = "AVG" if "AVG(" in outer else "SUM"
            answer = Counter(row[-1] for row in conn.execute(text))
            truth = Counter(
                row[0]
                for row in conn.execute(f"{inner} SELECT {fn}(b) FROM ({once}) GROUP BY k{having}")
            )
            if not truth or set(truth) == {None}:
                continue
            flagged = ("inv_avg" if fn == "AVG" else "inv_total") in check(text)
            right = answer == truth
            seen[f"{'right' if right else 'wrong'}, {'' if flagged else 'not '}flagged"] += 1
            if right and flagged:
                flagged_right.append((name, where, outer))
    assert flagged_right == []
    assert dict(seen) == BEHIND
    inner = f"WITH x AS (SELECT {columns} FROM {BEHIND_FROM['lines']})"
    for outer in STAYS_STOPPED:
        assert conn.execute(f"{inner} {outer}").fetchall() == [(0,)]
        assert "inv_total" in check(f"{inner} {outer}")
    (record,) = (ROOT / "decisions").glob("D-079-*.md")
    wrong, missed, right = BEHIND.values()
    said = f"{wrong} wrong ones are flagged, {missed} are missed, and none of the {right} right"
    assert said in record.read_text(encoding="utf-8")


def test_an_outer_sum_by_a_bare_name_is_read_on_sql_that_is_not_qualified() -> None:
    """When qualify fails the trace reads the SQL as written: a bare name in the outer query is a
    column of its one source, and with two sources it is not taken."""
    groups = (
        "(SELECT l.InvoiceLineId, SUM(i.Total) AS v FROM invoice AS i JOIN invoice_line AS l "
        f"ON {IL} GROUP BY l.InvoiceLineId) AS g"
    )
    for outer, summed in (
        (f"SELECT SUM(v) FROM {groups}", True),
        (f"SELECT SUM(g.v) FROM {groups} JOIN customer AS c ON c.CustomerId = 1", True),
        (f"SELECT SUM(v) FROM {groups} JOIN customer AS c ON c.CustomerId = 1", False),
    ):
        scopes = traverse_scope(sqlglot.parse_one(outer))
        inner = next(s for s in scopes if s.expression.args.get("group") is not None)
        assert tracing._summed_again(inner, scopes, frozenset({"v"})) is summed, outer
