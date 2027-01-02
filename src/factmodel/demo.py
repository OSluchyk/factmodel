"""``fact demo``: three questions on the Chinook example, each written two ways.

The first SQL of a pair is one the schema allows. The second is what the layer gives: its
measure, the grain of that measure, its concepts. Both run on a SQLite file the command
seeds with synthetic rows (D-011), so the numbers are the same on every machine. Nothing
here is typed in: each number is read from the file, and each line on the model from the
model: the joins from its relationships, the measures from the layer, the reasons from the
cardinality, the aggregation and the meaning the model records.

The output fits 100 columns: each clause of a query on a line of its own, each line on the
model wrapped. It needs no extra: the file is read with ``sqlite3`` of the standard library.
"""

import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

import sqlglot
from sqlglot import exp

from factmodel import resources
from factmodel.equivalence import compare
from factmodel.equivalence.unmet import conjuncts
from factmodel.model import joins
from factmodel.model.loader import Model, ModelLoadError, load_model

LAYER = "customer-purchases"
YEAR = 2024
WIDTH = 100
# the label of the first SQL of each pair; never "what an agent writes": nobody measured that
ALLOWED = "SQL the schema allows"
LAYERED = "SQL from the layer"
CLAUSE = re.compile(r" (?=(?:FROM|JOIN|WHERE) )")


class DemoError(ValueError):
    """The demo cannot be built here."""


@dataclass(frozen=True)
class Question:
    text: str
    allowed: str
    layered: str
    why: str  # filled from the model: what it holds that tells the two apart
    rows: tuple[tuple[str, str], ...] = ()  # (sentence with {}, query): a count on these rows


def _condition(model: Model, ref: str) -> str:
    """The join condition of a relationship, as the model writes it."""
    join = model.relationships[ref][1].join
    if not isinstance(join, str):
        raise DemoError(f"the relationship {ref} has no join written as SQL")
    return join


def _join(model: Model, ref: str) -> str:
    """``JOIN <target> ON <condition>`` of a relationship."""
    return f"JOIN {model.relationships[ref][1].to} ON {_condition(model, ref)}"


def _column(model: Model, ref: str) -> str:
    """The column of the source entity that a relationship's join holds against the target.

    A join may hold filters beside that comparison, so only the conditions that read both ends
    count, if there is one. A column that sqlglot does not see, left of a JSON arrow before a
    call, counts only where no other column is found."""
    source, relationship = model.relationships[ref]
    join = _condition(model, ref)
    tree = sqlglot.parse_one(join)
    seen = list(conjuncts(tree))
    read = list(conjuncts(joins.with_columns(join, tree)))
    both = [
        i
        for i, part in enumerate(read)
        if {source.id, relationship.to} <= {c.table for c in part.find_all(exp.Column)}
    ]
    for parts in (seen, read):
        found = {
            column.name
            for i in both or range(len(parts))
            for column in parts[i].find_all(exp.Column)
            if column.table == source.id
        }
        if len(found) == 1:
            return f"{source.id}.{found.pop()}"
    raise DemoError(f"the join of {ref} does not compare one column of {source.id}")


def questions(model: Model) -> list[Question]:
    layer = model.layers[LAYER]
    measures = {m.id: m for m in layer.measures or []}
    concepts = {c.id: c for c in layer.concepts or []}
    revenue, active = measures["revenue"], measures["customers_active"]
    to_invoice, to_track, to_genre = (
        "invoice_line.to-invoice",
        "invoice_line.to-track",
        ("track.to-genre"),
    )
    link = model.relationships[to_invoice][1]
    period = concepts["period"].field
    where = f"WHERE {period} >= '{YEAR}-01-01' AND {period} < '{YEAR + 1}-01-01'"
    lines = f"FROM invoice_line {_join(model, to_invoice)}"
    genres = f"{lines} {_join(model, to_track)} {_join(model, to_genre)}"
    no_genre = f"{_column(model, to_genre)} IS NULL"
    return [
        Question(
            f"What did customers pay in {YEAR}?",
            f"SELECT SUM(invoice.Total) {lines} {where}",
            f"SELECT SUM({revenue.expression}) {lines} {where}",
            f"{to_invoice} is {link.cardinality}: an invoice comes once for each of its "
            f"lines. The measure revenue is {revenue.aggregation} at the grain of "
            f"{revenue.grain.entity}.",
        ),
        Question(
            f"How many customers bought in {YEAR}?",
            f"SELECT COUNT({active.expression}) FROM invoice {where}",
            f"SELECT COUNT(DISTINCT {active.expression}) FROM invoice {where}",
            f"the measure customers_active is {active.aggregation} of {active.expression}: "
            f"{active.meaning.strip()}",
        ),
        Question(
            f"Do the genres add up to what customers paid in {YEAR}?",
            f"SELECT SUM({revenue.expression}) {genres} {where}",
            f"SELECT SUM({revenue.expression}) {lines} {where}",
            f"the concept genre. {concepts['genre'].meaning.strip()}",
            (
                (
                    "On these rows {} tracks have no genre",
                    f"SELECT COUNT(*) FROM track WHERE {no_genre}",
                ),
                (
                    f"{{}} lines of {YEAR} are lines of such tracks",
                    f"SELECT COUNT(*) {lines} {_join(model, to_track)} {where} AND {no_genre}",
                ),
            ),
        ),
    ]


def build(out: Path) -> tuple[Path, Path]:
    """Write the Chinook example under ``out`` and seed a SQLite file beside it."""
    shipped = resources.framework_file("examples", "chinook")
    if shipped is None:
        raise DemoError("this installation does not hold the Chinook example")
    root, db = out / "chinook", out / "chinook.db"
    if root.exists() or db.exists():
        raise DemoError(f"{out} already holds a demo; name another folder with --out")
    out.mkdir(parents=True, exist_ok=True)
    shutil.copytree(Path(str(shipped)), root, ignore=shutil.ignore_patterns("__pycache__", "out"))
    seeded = subprocess.run(
        [sys.executable, str(root / "seed" / "seed.py"), "sqlite", str(db)],
        capture_output=True,
        check=False,
    )
    if seeded.returncode != 0:
        raise DemoError("the seed script failed")
    return root, db


def _wrap(text: str, first: str, rest: str) -> list[str]:
    return textwrap.wrap(text, WIDTH, initial_indent=first, subsequent_indent=rest)


def run(out: Path) -> list[str]:
    root, db = build(out)
    try:
        model = load_model(root)
    except ModelLoadError as error:
        raise DemoError(f"the Chinook example does not load: {error}") from error
    tables = {
        e.entity: model.entities[e.entity].physical_name for e in model.layers[LAYER].entities
    }
    conn = sqlite3.connect(db)

    def answer(sql: str) -> str:
        value = conn.execute(compare.render(compare.bind(sql, tables), "sqlite")).fetchone()[0]
        return f"{value:,.2f}" if isinstance(value, float) else f"{value:,}"

    width = max(len(ALLOWED), len(LAYERED))
    lines = [f"The Chinook example on seeded rows (synthetic), in {out.as_posix()}", ""]
    for number, question in enumerate(questions(model), start=1):
        lines += [f"{number}. {question.text}", ""]
        for label, sql in ((ALLOWED, question.allowed), (LAYERED, question.layered)):
            lines.append(f"   {label:<{width}}  {answer(sql)}")
            lines += [f"     {clause}" for clause in CLAUSE.split(sql)]
            lines.append("")
        why = question.why
        if question.rows:
            why += " " + "; ".join(t.format(answer(q)) for t, q in question.rows) + "."
        lines += _wrap(f"What the model holds: {why}", "   ", "     ")
        lines.append("")
    conn.close()
    lines += [
        "Next:",
        f"  fact check --root {root.as_posix()}",
        f"  fact lookup --layer {LAYER} --root {root.as_posix()}",
    ]
    return lines
