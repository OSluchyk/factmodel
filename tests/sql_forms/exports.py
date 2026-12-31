"""An element of the shared set of SQL forms taken through ``fact export``: a model with one
entity is written for it, the dbt or the Ossie export writes its file, and the text the file holds
for the element runs as plain SQL over the rows of the case. MetricFlow is not run.

The rows stand under the name of the entity for Ossie, whose text names it, and under another one
for dbt, so a text for dbt that still names the entity does not run.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import TokenType, exp

from factmodel.equivalence import compare
from factmodel.export import Export, dbt, ossie
from factmodel.model.loader import load_model
from tests import engines
from tests.sql_forms import reader
from tests.sql_forms.reader import ENTITY, FORMULA, KEY, OWN, TIME, Element, Exported

VALUE, NAMED = f"{OWN}value", f"{OWN}named"  # the measure or formula, and the named concept
LAYER = "forms"
SOURCE = "rows"


@dataclass(frozen=True)
class Given:
    """What an export made of an element on an engine. ``why`` is the text of an exception."""

    state: str
    result: engines.Result | None = None
    why: str = ""

    def __str__(self) -> str:
        result = None if self.result is None else engines.write(self.result)
        return str(Exported(self.state, result)) + (f": {self.why}" if self.why else "")

    def is_as(self, engine: str, held: Exported) -> bool:
        if self.state != held.state or (self.result is None) != (held.result is None):
            return False
        if self.result is None or held.result is None:
            return True
        return engines.same(engine, held.result, self.result)


class _Fault(Exception):
    """The file is wrong in a way that no case may hold: one of ``reader.FAULTS``."""


def yaml_of(value: object) -> str:
    """The value as JSON, which is YAML but for a character outside the first plane or a control
    character. It does not go through the writer of factmodel, so what a case says is what the
    model holds."""
    text = json.dumps(value, ensure_ascii=False)
    return re.sub(r"[^\x20-\x7e]", lambda c: f"\\U{ord(c[0]):08X}", text)


# --- the model ---------------------------------------------------------------------------------


def _filter_id(element: Element, at: int) -> str:
    return NAMED if at == element.named else f"{OWN}filter_{at + 1}"


def _write_model(root: Path, element: Element) -> None:
    fields = [(KEY, "INTEGER"), (TIME, "DATE"), *element.columns]
    concepts = [
        {"id": _filter_id(element, at), "meaning": "A default filter.", "predicate": predicate}
        for at, predicate in enumerate(element.filters)
    ]
    layer_entity: dict[str, Any] = {"entity": ENTITY, "current_row_rule": None}
    if concepts:
        layer_entity["default_filters"] = [concept["id"] for concept in concepts]
    common: dict[str, Any] = {
        "grain": {"entity": ENTITY, "fields": [KEY]},
        "time": {"field": f"{ENTITY}.{TIME}", "granularity": "day"},
    }
    if element.applies is not None:
        common |= {"applies": NAMED, "suppressed": "exclude"}
        if element.named is None:
            concepts.append(
                {"id": NAMED, "meaning": "The named one.", "predicate": element.applies}
            )
    parts = [(VALUE, element.aggregation, element.expression)]
    if element.aggregation == FORMULA:
        helpers = enumerate(reader.helpers_of(element.expression), start=1)
        parts += [(f"{OWN}part_{number}", kind, text) for number, (kind, text) in helpers]
    measures = [
        {"id": name, "meaning": name, "expression": text, "aggregation": kind, **common}
        for name, kind, text in parts
    ]
    layer: dict[str, Any] = {
        "kind": "layer",
        "id": LAYER,
        "purpose": "One element.",
        "consumer": "reader",
        "status": "draft",
        "entities": [layer_entity],
        "measures": measures,
    }
    if concepts:
        layer["concepts"] = concepts
    files: dict[str, dict[str, Any]] = {
        "factmodel.yaml": {
            "kind": "model-config",
            "id": "sql-forms",
            "framework_version": "0.0.1",
            "profile": "statistics",
        },
        f"sources/{SOURCE}.yaml": {
            "kind": "source",
            "id": SOURCE,
            "title": "The rows of a case",
            "source_kind": "warehouse",
            "access_mode": "export_file",
            "engine": engines.SQLITE,  # the text of both exports is the same for the three
        },
        "evidence/shared.yaml": {
            "kind": "evidence",
            "records": [
                {
                    "id": "ev-rows",
                    "source": SOURCE,
                    "pin": "sqlite:rows@2026-11-01",
                    "quote": "The rows stand in the case.",
                    "status": "confirmed",
                    "read_on": "2026-11-01",
                }
            ],
        },
        f"physical/entities/{ENTITY}.yaml": {
            "kind": "entity",
            "id": ENTITY,
            "physical_name": ENTITY,
            "source": SOURCE,
            "grain": "One row of the case.",
            "class": "data",
            "status": "draft",
            "keys": {"primary": [KEY], "current_row_rule": None},
            "evidence": ["ev-rows"],
            "fields": [
                {"name": name, "type": kind, "nullable": True, "meaning": name}
                for name, kind in fields
            ],
        },
        f"semantic/{LAYER}/consumer.yaml": {
            "kind": "consumer",
            "id": "reader",
            "meaning": "Reads one element.",
            "layers": [LAYER],
        },
        f"semantic/{LAYER}/layer.yaml": layer,
    }
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml_of(content), encoding="utf-8")


def _export(root: Path, element: Element, target: Callable[..., Export]) -> Export | Exception:
    _write_model(root, element)
    model = load_model(root)
    try:
        return target(model, LAYER)
    except Exception as error:
        return error


def _notes(export: Export) -> list[str]:
    """The lines of the notes that speak of the element."""
    starts = (f"measure {VALUE}:", f"metric {VALUE}:")
    lines = [line for note in export.warnings for line in note.split("\n")]
    return [line for line in lines if line.startswith(starts)]


def _names_whole(line: str, name: str) -> bool:
    """Whether the line holds the id itself, and not only a longer one with it inside."""
    return re.search(rf"(?<![\w$.-]){re.escape(name)}(?![\w$-]|\.\w)", line) is not None


def _document(export: Export, name: str) -> Any:
    """The file as a reader of YAML 1.1 takes it, such as dbt: a bare ``no`` is a boolean there."""
    return yaml.safe_load(export.files[name])


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise _Fault(reader.NOT_TEXT)
    return value


# --- the file of dbt ---------------------------------------------------------------------------

_DIMENSION = re.compile(r"\{\{ Dimension\('([^']*)'\) \}\}")
_TEMPLATE = re.compile(r"\{[{%#]")
_AGG = {"sum": "SUM", "count": "COUNT", "average": "AVG", "min": "MIN", "max": "MAX"}


@dataclass(frozen=True)
class _DbtText:
    """What the file holds for the element: its text, for a formula also its ``expr`` and the
    aggregate of each metric it reads, its filter as it stands there, and that filter as SQL."""

    text: str
    formula: str | None
    calls: dict[str, str]
    filter: str | None
    condition: str | None


# a word behind one of these is a type or a part of another name, not a metric
_NO_METRIC_BEHIND = (TokenType.ALIAS, TokenType.DCOLON, TokenType.DOT)
_NO_METRIC_BEFORE = (TokenType.L_PAREN, TokenType.DOT)  # a function, or the name of a table


def _over_calls(formula: str, calls: dict[str, str]) -> str:
    """The formula with each metric it reads replaced by the aggregate of its measure. The rest of
    the text stays as it is.

    A word is judged by its letters and its neighbors, not by what sqlglot takes it for: a metric
    can have the name of a type, a statement or a function without parentheses, and one that
    stayed could read a column of the rows with the same name."""
    start = "SELECT "  # else some words at the start of a text are read as a statement
    text = start + formula
    tokens = sqlglot.tokenize(text)
    kinds = [token.token_type for token in tokens]
    parts, rest, at = [], [], len(start)
    for token, last, following in zip(tokens[1:], kinds[:-1], [*kinds[2:], None], strict=True):
        written = text[token.start : token.end + 1]
        name = written[1:-1] if written.startswith('"') else written.lower()
        if name in calls and last not in _NO_METRIC_BEHIND and following not in _NO_METRIC_BEFORE:
            parts += [text[at : token.start], calls[name]]
            rest += [text[at : token.start], "1"]
            at = token.end + 1
    if sqlglot.parse_one("".join([start, *rest, text[at:]])).find(exp.Column):
        raise _Fault(reader.UNKNOWN_METRIC)
    return "".join([*parts, text[at:]])


def _by_name(parts: list[Any]) -> dict[str, Any]:
    named = {part["name"]: part for part in parts}
    if len(named) != len(parts):
        raise _Fault(reader.ONE_NAME)
    return named


def _dbt_text(document: Any) -> _DbtText | None:
    """None where the file has no metric for the element."""
    metrics = _by_name(document["metrics"])
    found = [metric for metric in document["metrics"] if metric["label"] == VALUE]
    if not found:
        return None
    (metric,) = found
    (semantic,) = document["semantic_models"]
    measures = _by_name(semantic.get("measures", []))

    def call(simple: Any) -> str:
        assert simple["type"] == "simple", simple["type"]
        measure = measures.get(simple["type_params"]["measure"])
        if measure is None:
            raise _Fault(reader.UNKNOWN_MEASURE)
        assert "non_additive_dimension" not in measure, measure
        return f"{_AGG[measure['agg']]}({_text(measure['expr'])})"

    formula, calls = None, {}
    if metric["type"] == "simple":
        text, filters = call(metric), {metric.get("filter")}
    else:
        assert metric["type"] == "derived", metric["type"]
        inputs = metric["type_params"]["metrics"]
        # an alias or an offset, say, which the text here would not show
        assert all(set(one) <= {"name", "filter"} for one in inputs), inputs
        read = [one["name"] for one in inputs]
        if not set(read) <= set(metrics):
            raise _Fault(reader.UNKNOWN_METRIC)
        formula = _text(metric["type_params"]["expr"])
        calls = {name: call(metrics[name]) for name in read}
        text = _over_calls(formula, calls)
        filters = {metrics[name].get("filter") for name in read}
        # a filter of the formula, or of a metric only here, would hold beside those of the metrics
        filters |= {one["filter"] for one in (metric, *inputs) if "filter" in one}
    if len(filters) != 1:
        raise _Fault(reader.TWO_FILTERS)
    (written,) = filters
    if written is None:
        return _DbtText(text, formula, calls, None, None)
    written = _text(written)
    dimensions = {
        f"{semantic['name']}__{name}": _text(dimension["expr"])
        for name, dimension in _by_name(semantic.get("dimensions", [])).items()
    }
    if not set(_DIMENSION.findall(written)) <= set(dimensions):
        raise _Fault(reader.UNKNOWN_DIMENSION)
    condition = _DIMENSION.sub(lambda found: dimensions[found[1]], written)
    if _TEMPLATE.search(condition):
        raise _Fault(reader.TEMPLATE_MARK)
    return _DbtText(text, formula, calls, written, condition)


# --- the checks --------------------------------------------------------------------------------


def _rows_for(engine: str, element: Element) -> str:
    return sqlglot.parse_one(reader.rows_of(element)).sql(dialect=engine)


def _layer_result(engine: str, element: Element) -> engines.Result:
    """What path 1 gives for the element."""
    sql = compare.bind(reader.statement_of(element), {})
    return engines.run(engine, compare.render(sql, engine))


def _equal(engine: str, one: engines.Result, other: engines.Result) -> bool:
    return engines.same(engine, engines.write(one), other)


def _names_a_column(element: Element, formula: str) -> bool:
    """Whether the formula, beside its metrics, has the name of a column of the rows, a star as an
    argument or the word COLUMNS. sqlglot does not call each a column, not ``current_date``."""
    names = {KEY, *(name for name, _ in element.columns)}
    tokens = sqlglot.tokenize(f"SELECT {formula}")
    for last, token, following in zip(tokens, tokens[1:], [*tokens[2:], None], strict=False):
        word = token.text.lower()
        other = following is not None and following.token_type in _NO_METRIC_BEFORE
        if word in names and token.token_type != TokenType.STRING and not other:
            return True
        if word == "columns" or (word == "*" and last.token_type == TokenType.L_PAREN):
            return True
    return False


def _run_dbt(engine: str, element: Element, found: _DbtText) -> engines.Result:
    """The text over the rows of the case. A formula also runs over one row that holds its metrics
    and nothing else, as dbt runs it: where that gives another result, something in the formula
    read the rows of the case.

    An error is held to that only where the formula names a column: one with two faults can fail
    in another way there. The row holds the metrics in the order in which the formula reads them,
    for where two of them fail, the first one mostly gives the error."""
    rows = f"FROM ({_rows_for(engine, element)}) AS src"
    if found.condition is not None:
        rows += f" WHERE {found.condition}"
    result = engines.run(engine, f"SELECT {found.text} {rows}")
    if found.formula is None:
        return result
    columns = {name: f"{OWN}{number}" for number, name in enumerate(found.calls)}
    formula = _over_calls(found.formula, columns)
    if isinstance(result, engines.Failed) and not _names_a_column(element, formula):
        return result
    calls = {columns[name]: call for name, call in found.calls.items()}
    read = dict.fromkeys(re.findall(rf"{OWN}[0-9]+", formula))
    metrics = [f"{calls[column]} AS {column}" for column in read]
    # a formula that reads no metric needs one row too
    metrics = metrics or [f"COUNT(*) AS {OWN}none"]
    try:
        alone = engines.run(
            engine, f"SELECT {formula} FROM (SELECT {', '.join(metrics)} {rows}) AS src"
        )
        same = _equal(engine, alone, result)
    except engines.NotWritten:  # a date, say, which no case holds
        same = False
    if not same:
        raise _Fault(reader.UNKNOWN_METRIC)
    return result


def by_dbt(element: Element, engine: str, folder: Path) -> Given:
    export = _export(folder / "model", element, dbt.export)
    if isinstance(export, Exception):
        return Given(reader.EXPORT_FAILS, why=repr(export))
    notes = _notes(export)
    try:
        found = _dbt_text(_document(export, f"{LAYER}.yml"))
        if found is None:
            return Given(reader.LEFT_OUT if notes else reader.NO_NOTE)
        lost = [
            line
            for line in notes
            if line.startswith("metric ") and _names_whole(line, NAMED) and "is not applied" in line
        ]
        if not lost:
            if element.conditions and not _DIMENSION.search(found.filter or ""):
                raise _Fault(reader.NO_DIMENSION)
            return Given(reader.EXPORTED, _run_dbt(engine, element, found))
        bare = element.without_named()
        other = _export(folder / "bare", bare, dbt.export)
        if isinstance(other, Exception):
            return Given(reader.EXPORT_FAILS, why=f"without the named predicate: {other!r}")
        without = _dbt_text(_document(other, f"{LAYER}.yml"))
        if without is None or without.filter != found.filter:
            raise _Fault(reader.ANOTHER_FILTER)
        result = _run_dbt(engine, element, found)
        right = _equal(engine, _layer_result(engine, bare), result)
        return Given(reader.NOT_APPLIED, None if right else result)
    except _Fault as fault:
        return Given(str(fault))


def by_ossie(element: Element, engine: str, folder: Path) -> Given:
    export = _export(folder / "model", element, ossie.export)
    if isinstance(export, Exception):
        return Given(reader.EXPORT_FAILS, why=repr(export))
    (semantic,) = _document(export, f"{LAYER}.ossie.yaml")["semantic_model"]
    found = [metric for metric in semantic.get("metrics", []) if metric["name"] == VALUE]
    if not found:
        return Given(reader.LEFT_OUT if _notes(export) else reader.NO_NOTE)
    (metric,) = found
    texts = metric["expression"]["dialects"]
    if [text["dialect"] for text in texts] != ["ANSI_SQL"]:
        return Given(reader.OTHER_DIALECTS)
    rows = _rows_for(engine, element)
    text = texts[0]["expression"]
    if not isinstance(text, str):
        return Given(reader.NOT_TEXT)
    return Given(reader.EXPORTED, engines.run(engine, f"SELECT {text} FROM ({rows}) AS {ENTITY}"))


BY_TARGET = {reader.DBT: by_dbt, reader.OSSIE: by_ossie}
