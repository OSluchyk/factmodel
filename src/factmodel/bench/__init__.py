"""``fact bench``: how often an answer source writes SQL that returns the rows of a corpus
reference, with the schema alone and with the layer beside it.

It is outside the deterministic core, like the equivalence harness, and the core does not
import it.

An answer source is asked each question of the layer's bench file ``runs`` times per arm.
Its SQL runs on a local engine and its rows are compared with the rows of the corpus
reference by ``compare.same_rows``, the comparison of the harness. No model is called here:
a source replays recorded answers, compiles with the layer's consumer, or runs a command the
user names (``agents.py``).
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel import lookup, repo
from factmodel.equivalence import compare, harness
from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.comments import uncommented
from factmodel.equivalence.corpus import CorpusItem
from factmodel.model.loader import Model

FOLDER = "bench"  # at the root of a model, a folder per layer; a release allowlist refuses it
QUESTIONS = "questions.json"
RESULTS = "results"
ANSWERS = "answers"
ARMS = ("schema", "layer")  # what the source is given: the snapshot, or the snapshot and the layer
CONSUMER = "consumer"  # the name of the layer's own consumer among the models asked
VERDICTS = ("stable_pass", "flaky", "stable_fail", "error")
CHARS_PER_TOKEN = 4  # a rough size of a prompt when the source reports no token count

INSTRUCTION = (
    "You write one SQL query that answers a question about a database.\n"
    "Dialect: {dialect}. Write one SELECT statement and nothing that changes data.\n"
    'Answer with one JSON object and nothing else: {{"sql": "<the query>"}}.'
)


class BenchError(ValueError):
    """A bench that cannot run."""


@dataclass(frozen=True)
class Ask:
    """One question put to an answer source."""

    model: str
    arm: str
    item: str
    run: int
    prompt: str


@dataclass(frozen=True)
class Answer:
    """What a source gave: SQL, or None when it gave none, and the tokens it reports."""

    sql: str | None
    input_tokens: int | None = None
    output_tokens: int | None = None


Source = Callable[[Ask], Answer]


def tokens(value: object) -> int | None:
    """A token count a source reported: a whole number that is not negative, else none."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


@dataclass
class Cell:
    """One model on one arm: the outcome of every run of every item."""

    model: str
    arm: str
    outcomes: dict[str, list[str]] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    reported: bool = True  # False when a token count is an estimate from the size of the text

    def verdicts(self) -> dict[str, str]:
        return {item: verdict(runs) for item, runs in self.outcomes.items()}

    def count(self, name: str) -> int:
        return sum(1 for v in self.verdicts().values() if v == name)


def verdict(runs: list[str]) -> str:
    """The verdict of an item from its runs: every run passed, none did, or some did. An item
    with a run that could not be judged is an error, so a failure of the engine or of the
    source is never counted as a wrong answer."""
    if "error" in runs:
        return "error"
    passed = runs.count("pass")
    return "stable_pass" if passed == len(runs) else "flaky" if passed else "stable_fail"


def folder(base: Path, layer_id: str) -> Path:
    """Where the files of a layer's bench are: ``bench/<layer>/`` under the root of the model.
    Not under ``semantic/``, which a release exports: a result holds the snapshot as text and
    the answers hold SQL a model wrote, and neither is for a release."""
    return base / FOLDER / layer_id


def questions(root: Path, layer_id: str) -> dict[str, str]:
    """The question of each corpus item, as a person asks it: ``bench/<layer>/questions.json``,
    a JSON object of item id to text. It is not part of the corpus contract. JSON, because the
    loader reads every YAML file of a model as a file of a known kind."""
    path = folder(root, layer_id) / QUESTIONS
    if not path.is_file():
        raise BenchError(f"{path} does not exist: write one question per corpus item")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as error:
        raise BenchError(f"{path}: not JSON a question can be read from") from error
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise BenchError(f"{path}: expected a JSON object of corpus item id to question text")
    return {str(k): v.strip() for k, v in data.items()}


def schema_text(root: Path, source_id: str) -> str:
    """The latest snapshot of the source as text: one line per object, with its keys."""
    snap = repo.read_snapshot(repo.latest_snapshot(root, source_id))
    lines = []
    for obj in snap.objects:
        fields = ", ".join(f"{f.name} {f.type}" for f in obj.fields)
        lines.append(f"{obj.object_type} {obj.name}({fields})")
        for c in obj.constraints or []:
            ref = c.references
            to = f" -> {ref.object}({', '.join(ref.fields)})" if ref else ""
            lines.append(f"  {c.constraint_type}: {', '.join(c.fields)}{to}")
    return "\n".join(lines)


def contexts(root: Path, model: Model, layer_id: str, source_id: str) -> dict[str, str]:
    """What each arm is given. The arms differ in one thing: the layer."""
    schema = "Schema:\n" + schema_text(root, source_id)
    layer = "Semantic layer (use it):\n" + "\n".join(lookup.layer(model, layer_id))
    return {"schema": schema, "layer": schema + "\n\n" + layer}


def columns(reference: str) -> list[str]:
    """The output columns of the reference, so that the question can name them: the comparison
    is by position, and a right answer with its columns in another order would fail."""
    tree = sqlglot.parse_one(uncommented(reference))
    return [c.alias_or_name for c in tree.selects] if isinstance(tree, exp.Query) else []


def prompt(context: str, question: str, reference: str, dialect: str) -> str:
    names = columns(reference)
    shape = f"\nReturn exactly these columns, in this order: {', '.join(names)}." if names else ""
    return f"{INSTRUCTION.format(dialect=dialect)}\n\n{context}\n\nQuestion: {question}{shape}"


def reads_only(sql: str, dialect: str) -> bool:
    """Whether the text parses as one query with no statement that writes."""
    return _read_query(sql, dialect) is not None


def _one_query(sql: str, dialect: str) -> exp.Query | None:
    try:
        trees = sqlglot.parse(sql, dialect=dialect)
    except Exception:  # text sqlglot cannot parse
        return None
    if len(trees) != 1 or not isinstance(trees[0], exp.Query):
        return None
    changes = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Command)
    return None if any(trees[0].find_all(*changes)) else trees[0]


def _read_query(sql: str, dialect: str) -> str | None:
    """Read ordinary comments as spaces, using the source's rules for where they end."""
    try:
        query = uncommented(sql, dialect=dialect) if dialect in ("sqlite", "duckdb") else sql
    except Exception:  # no reliable token boundaries
        return None
    tree = _one_query(query, dialect)
    if tree is None:
        return None
    # A SELECT can name a write target, even inside another query. A CTE body
    # can also be a statement. Do not admit either by removing a comment.
    writes = (
        exp.Into, exp.Copy, exp.Alter, exp.TruncateTable, exp.LoadData, exp.Refresh,
        exp.Attach, exp.Detach, exp.Pragma, exp.Analyze, exp.Comment, exp.Grant, exp.Revoke,
        exp.Install, exp.Cache, exp.Uncache, exp.Kill, exp.Set, exp.Use, exp.Execute,
        exp.Transaction, exp.Commit, exp.Rollback,
    )  # fmt: skip
    if query != sql and tree.find(*writes):
        return None
    return query


def consumer_source(root: Path, s: harness.Setup, dialect: str) -> Source:
    """The layer's own consumer as an answer source: the upper bracket, and a check of the
    scorer (it must pass what the accepted equivalence run passes)."""
    fn = harness.load_compile(root, s.consumer)
    by_id = {i.id: i for i in s.items}

    def answer(ask: Ask) -> Answer:
        try:
            sql = fn(dict(by_id[ask.item].request), s.layer)
            return Answer(compare.render(compare.bind(sql, s.tables), dialect))
        except Exception:  # a consumer that cannot answer gives no SQL
            return Answer(None)

    return answer


# str.splitlines ends a line at these and str.strip takes them off, but JSON allows them
# inside a text or nowhere
NOT_BLANK = frozenset("\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")


def recorded_source(path: Path) -> Source:
    """Answers kept in a JSON Lines file, one object per answer with ``model``, ``arm``,
    ``item``, ``run`` and ``sql``, and ``input_tokens`` and ``output_tokens`` when the source
    reported them. A question with no recorded answer gets none."""
    kept: dict[tuple[str, str, str, int], Answer] = {}
    try:
        # read_text turns CR LF and CR into a line feed; nothing else ends a line
        lines = path.read_text(encoding="utf-8").split("\n")
    except UnicodeDecodeError as error:
        raise BenchError(f"{path}: not UTF-8 text, so not a file of kept answers") from error
    except OSError as error:
        why = f" ({error.strerror})" if error.strerror else ""
        raise BenchError(f"{path}: the file of kept answers cannot be opened{why}") from error
    for number, line in enumerate(lines, 1):
        if not line.strip() and NOT_BLANK.isdisjoint(line):
            continue
        try:
            row = json.loads(line)
            key = (str(row["model"]), str(row["arm"]), str(row["item"]), int(row["run"]))
            sql = row.get("sql")
            given, written = tokens(row.get("input_tokens")), tokens(row.get("output_tokens"))
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            raise BenchError(
                f"{path}, line {number}: not an answer (a JSON object with model, arm, item, run)"
            ) from error
        kept[key] = Answer(sql if isinstance(sql, str) else None, given, written)
    return lambda ask: kept.get((ask.model, ask.arm, ask.item, ask.run), Answer(None))


def recording(source: Source, path: Path) -> Source:
    """The same source, with every answer appended to ``path`` in the form ``recorded_source``
    reads, so a run that was paid for is scored again without a second call."""

    def answer(ask: Ask) -> Answer:
        got = source(ask)
        row = {"model": ask.model, "arm": ask.arm, "item": ask.item, "run": ask.run, "sql": got.sql}
        if got.input_tokens is not None:
            row["input_tokens"] = got.input_tokens
        if got.output_tokens is not None:
            row["output_tokens"] = got.output_tokens
        with path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")
        return got

    return answer


@dataclass
class Result:
    layer: str
    source: str
    dialect: str
    ran_on: str
    runs: int
    cells: list[Cell]
    scored: list[str]  # the items every cell was asked
    not_scored: dict[str, str]  # item -> why its reference is no measure of an answer
    contexts: dict[str, str]  # arm -> the text every question of the arm was asked with
    questions: dict[str, str]
    fingerprint: dict[str, Any]  # the layer, its entities and joins, the consumer, the corpus

    def incomplete(self) -> list[str]:
        """Cells that hold an item no run of which could be judged in full: ``model/arm``."""
        return [f"{c.model}/{c.arm}" for c in self.cells if c.count("error")]

    def cell(self, model: str, arm: str) -> Cell:
        return next(c for c in self.cells if c.model == model and c.arm == arm)

    def record(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "source": self.source,
            "dialect": self.dialect,
            "ran_on": self.ran_on,
            "runs": self.runs,
            "scored": self.scored,
            "not_scored": self.not_scored,
            "fingerprint": self.fingerprint,
            "contexts": self.contexts,
            "questions": {k: self.questions[k] for k in self.scored},
            "cells": [
                {
                    "model": c.model,
                    "arm": c.arm,
                    "counts": {v: c.count(v) for v in VERDICTS},
                    "input_tokens": c.input_tokens,
                    "output_tokens": c.output_tokens,
                    "tokens_reported": c.reported,
                    "items": {
                        k: {"verdict": verdict(v), "runs": v} for k, v in sorted(c.outcomes.items())
                    },
                }
                for c in self.cells
            ],
        }


def _reference(item: CorpusItem, s: harness.Setup, model: Model, url: str, dialect: str) -> Any:
    """The rows of a reference, or the reason the item is not scored: a reference the harness
    calls an error (it repeats or may drop rows, D-029, D-034), one that does not run, and one
    that read no row, on which any query that also reads none would pass (D-043)."""
    unsound = harness._unsound(item, tracing.trace(item.reference, s.layer, model))
    if unsound is not None:
        return unsound.detail
    if item.mode == "same_count":
        return "the item compares counts only, which does not prove an answer (D-021)"
    try:
        tree = compare.bind(item.reference, s.tables)
        rows = harness._fetch(url, compare.render(tree, dialect))
    except Exception:  # SQL sqlglot cannot parse
        rows = None
    if rows is None:
        return "the reference did not run"
    if not compare.holds_a_value(rows, compare.count_columns(tree)):
        return "the reference read no row"
    return rows


def judge(sql: str | None, reference: list[tuple[Any, ...]], url: str, dialect: str) -> str:
    """One answer against the rows of its reference: ``pass``, ``fail``, or ``error`` when
    there is no answer to compare (no SQL, SQL that is not one read-only query, a query the
    engine refuses)."""
    if sql is None or (query := _read_query(sql, dialect)) is None:
        return "error"
    if query == sql:
        rows = harness._fetch(url, sql)
    else:
        original = sql if _one_query(sql, dialect) is not None else None
        rows = harness._fetch_answer(url, query, original)
    if rows is None:
        return "error"
    return "pass" if compare.same_rows(rows, reference) else "fail"


def run(
    root: Path,
    model: Model,
    layer_id: str,
    *,
    sources: dict[str, Source],
    url: str,
    source: str,
    dialect: str,
    ran_on: str,
    runs: int = 5,
    arms: tuple[str, ...] = ARMS,
) -> Result:
    """Ask every source every question ``runs`` times on each arm and judge each answer."""
    if runs < 1 or not sources:
        raise BenchError("a bench needs at least one answer source and one run")
    s = harness.setup(root, model, layer_id)
    asked = questions(root, layer_id)
    missing = [i.id for i in s.items if i.id not in asked]
    if missing:
        where = folder(root, layer_id) / QUESTIONS
        raise BenchError(f"no question for corpus item {', '.join(missing)} in {where}")
    given = contexts(root, model, layer_id, source)
    references: dict[str, list[tuple[Any, ...]]] = {}
    not_scored: dict[str, str] = {}
    for item in s.items:
        found = _reference(item, s, model, url, dialect)
        if isinstance(found, str):
            not_scored[item.id] = found
        else:
            references[item.id] = found
    if not references:
        raise BenchError("no corpus item can be scored: " + "; ".join(not_scored.values()))
    by_id = {i.id: i for i in s.items}
    cells = []
    for name, ask_source in sources.items():
        for arm in arms:
            cell = Cell(name, arm)
            for item_id, rows in references.items():
                text = prompt(given[arm], asked[item_id], by_id[item_id].reference, dialect)
                cell.outcomes[item_id] = []
                for n in range(1, runs + 1):
                    got = ask_source(Ask(name, arm, item_id, n, text))
                    cell.outcomes[item_id].append(judge(got.sql, rows, url, dialect))
                    cell.reported &= got.input_tokens is not None and got.output_tokens is not None
                    cell.input_tokens += got.input_tokens or len(text) // CHARS_PER_TOKEN
                    cell.output_tokens += got.output_tokens or len(got.sql or "") // CHARS_PER_TOKEN
            cells.append(cell)
    return Result(
        layer_id,
        source,
        dialect,
        ran_on,
        runs,
        cells,
        sorted(references),
        not_scored,
        {arm: given[arm] for arm in arms},
        asked,
        prints.fingerprint(root, model, layer_id, s.corpus),
    )


def result_path(base: Path, layer_id: str, source: str, ran_on: str) -> Path:
    return folder(base, layer_id) / RESULTS / f"{source}@{ran_on}.json"


def answers_path(base: Path, layer_id: str, source: str, ran_on: str) -> Path:
    return folder(base, layer_id) / ANSWERS / f"{source}@{ran_on}.jsonl"


def write(path: Path, result: Result) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result.record(), indent=2) + "\n", encoding="utf-8")


def same_everywhere(result: Result) -> list[str]:
    """Items every cell gave the same verdict: on these rows they tell no source from another.
    A question that a wrong reading also passes (a seed where it gives the same rows) is here."""
    return [
        i for i in result.scored if len({c.verdicts()[i] for c in result.cells}) == 1
    ]  # fmt: skip


def report(result: Result, *, cheap: str | None = None, frontier: str | None = None) -> str:
    """The text the command prints. With a cheap and a frontier model named, the first lines
    answer the first question: does the cheap model with the layer reach the frontier one."""
    total = len(result.scored)
    lines = [
        f"bench of layer {result.layer} on {result.source} ({result.dialect}), {result.ran_on}: "
        f"{total} items scored, {result.runs} runs each",
    ]

    def passed(model: str, arm: str) -> str:
        return f"{result.cell(model, arm).count('stable_pass')} of {total}"

    if cheap and frontier:
        lines += [
            "",
            "Can the cheap model with the layer replace the frontier model? (stable_pass)",
            f"  {cheap} with the layer:     {passed(cheap, 'layer')}",
            f"  {frontier} with the schema:  {passed(frontier, 'schema')}",
            f"  {frontier} with the layer:   {passed(frontier, 'layer')}",
        ]
    lines += ["", "model | arm | stable_pass | flaky | stable_fail | error | input tokens | output"]
    for c in result.cells:
        note = "" if c.reported else " (estimated)"
        counts = " | ".join(str(c.count(v)) for v in VERDICTS)
        lines.append(f"{c.model} | {c.arm} | {counts} | {c.input_tokens}{note} | {c.output_tokens}")
    for item, why in sorted(result.not_scored.items()):
        lines.append(f"not scored: {item}: {why}")
    same = same_everywhere(result)
    if len(result.cells) > 1 and same:
        lines.append(
            f"same verdict in every cell, so they tell no source apart here: {len(same)} of "
            f"{total} ({', '.join(same)})"
        )
    lines.append(
        "The references are the corpus of the layer: a pass says the answer returns the rows "
        "of the reference on this data, not that the reference is right."
    )
    return "\n".join(lines)
