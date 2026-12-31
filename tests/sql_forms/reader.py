"""Read the shared set of SQL forms (``cases.yaml``), and refuse an entry that could go wrong in
silence: a statement or a result that YAML changed, an outcome nobody runs, a mark that marks
nothing.

A case is one entry. Its kind says which paths of factmodel take it:

- ``query``, one statement whose rows stand in the statement: ``render`` and ``script``, on the
  three engines;
- ``pair``, a consumer and a reference: ``script``, on the engines the case names;
- ``element``, a measure, a formula or a predicate of a layer over the columns and rows of one
  entity: ``render`` and ``script`` as a query, with the statement of ``statement_of``, and the
  two exports, ``dbt`` on PostgreSQL and DuckDB and ``ossie`` on the three engines. An Ossie
  metric has no filter, so ``ossie`` takes only an element with none.
- ``condition``, a join or a current-row rule in a place of a model that ``test_sql_forms.py``
  builds: the steps of ``STEPS`` that the parts of the entry name, on no engine.

One case on one path on one engine is a check, and so is one ``condition`` on one step.
"""

import re
from collections.abc import Callable, Iterator, Mapping, Set
from dataclasses import dataclass, replace
from typing import Any

import sqlglot
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from sqlglot import TokenType, exp
from sqlglot.errors import SqlglotError

from tests import engines

RENDER, SCRIPT, DBT, OSSIE = "render", "script", "dbt", "ossie"
PATHS = (RENDER, SCRIPT, DBT, OSSIE)
EXPORT_ENGINES = {DBT: (engines.POSTGRES, engines.DUCKDB), OSSIE: engines.ENGINES}
OUTCOMES = ("pass", "fail", "error", "empty")
MODES = ("same_rows", "same_count")
SIDES = ("local", "script")

# What an export makes of an element: its text is in the file, the file has no metric for it and a
# note says so, or the metric is there and a note says that the named predicate is not applied.
EXPORTED, LEFT_OUT, NOT_APPLIED = "exported", "left out", "not applied"
# What an export may never give, whatever the case holds. Only a mark names one.
FAULTS = (
    EXPORT_FAILS := "the export fails",
    NO_NOTE := "left out with no note",
    UNKNOWN_DIMENSION := "the filter names a dimension that the file does not have",
    UNKNOWN_METRIC := "the formula reads more than metrics that it lists and the file has",
    UNKNOWN_MEASURE := "a metric reads a measure that the file does not have",
    ONE_NAME := "a metric or a measure or a dimension stands twice in the file",
    NOT_TEXT := "an expression of the file is read as another value than a text",
    TWO_FILTERS := "the filters of the formula and of the metrics it reads are not one",
    TEMPLATE_MARK := "a template mark is left in the filter",
    NO_DIMENSION := "the filter names no dimension",
    ANOTHER_FILTER
    := "the filter is not the one that the export writes without the named predicate",
    OTHER_DIALECTS := "the text is not under ANSI_SQL alone",
)

MODELS = ("chinook", "measured-shop", "hierarchy")
GENERATE = "generate"
BEFORE, AFTER = "citations-before", "citations-after"
EXPORTS = {"export-dbt": "dbt", "export-ossie": "ossie"}
STEPS = (GENERATE, BEFORE, AFTER, *EXPORTS)
PASS, ERROR = "pass", "error"


class Refused(Exception):
    """An entry of the file that is not a case."""


class Bare(str):
    """A text that stands in the file without quotes and in no block."""


@dataclass(frozen=True)
class Outcomes:
    """What ``fact equivalence`` says of an item: run here, and from the output of the script."""

    local: str
    script: str

    def __str__(self) -> str:
        return f"local {self.local}, script {self.script}"


@dataclass(frozen=True)
class Exported:
    """What an export makes of an element: a state or a fault, and the result of the text where
    the case or a mark holds one."""

    state: str
    result: str | None = None

    def __str__(self) -> str:
        if self.result is None:
            return self.state
        return self.result if self.state == EXPORTED else f"{self.state}, gives {self.result}"


@dataclass(frozen=True)
class Element:
    """SQL that stands inside a layer, over the fields of the entity ``item``. An element with
    neither a measure nor a formula counts ``item.id``. ``named`` is the place in ``filters`` of
    the predicate the measure names, where that is a default filter."""

    columns: tuple[tuple[str, str], ...]
    rows: tuple[tuple[str, ...], ...]
    aggregation: str = "count"
    expression: str = "item.id"
    filters: tuple[str, ...] = ()
    applies: str | None = None
    named: int | None = None

    @property
    def conditions(self) -> tuple[str, ...]:
        if self.applies is None or self.named is not None:
            return self.filters
        return (*self.filters, self.applies)

    def without_named(self) -> "Element":
        """The element with no named predicate, which is then no default filter either."""
        filters = tuple(f for at, f in enumerate(self.filters) if at != self.named)
        return replace(self, filters=filters, applies=None, named=None)


@dataclass(frozen=True)
class Generated:
    """What ``fact probe generate`` makes of a fact: the IDs of its probes, and the reasons for
    which it is skipped, in the order of the output. A reason that is None is not known yet."""

    probes: tuple[str, ...]
    skips: tuple[str | None, ...]

    def __str__(self) -> str:
        skips = [reason or "a reason not held" for reason in self.skips]
        return f"probes {', '.join(self.probes) or 'none'}; skips {'; '.join(skips) or 'none'}"

    @property
    def whole(self) -> bool:
        return None not in self.skips

    def met_by(self, given: object) -> bool:
        return (
            isinstance(given, Generated)
            and set(self.probes) == set(given.probes)
            and len(self.skips) == len(given.skips)
            and all(a in (None, b) for a, b in zip(self.skips, given.skips, strict=True))
        )


@dataclass(frozen=True)
class Findings:
    """What the stage ``evidence`` of the gate finds: a record and a code for each finding, and
    none when it passes. A code that is None is not known yet."""

    found: frozenset[tuple[str, str | None]]

    def __str__(self) -> str:
        found = sorted(f"{code or 'a code not held'} {record}" for record, code in self.found)
        return ", ".join(found) or PASS

    @property
    def whole(self) -> bool:
        return all(code is not None for _, code in self.found)

    def met_by(self, given: object) -> bool:
        if not isinstance(given, Findings) or len(self.found) != len(given.found):
            return False
        open_ones = sorted(record for record, _ in self.found - given.found)
        return all(code is None for _, code in self.found - given.found) and open_ones == sorted(
            record for record, _ in given.found - self.found
        )


Held = str | Outcomes | Exported | Generated | Findings


@dataclass(frozen=True)
class Mark:
    """A check that the code does not meet today: what it gives in place of what the case
    holds, and why."""

    gives: Held
    reason: str


@dataclass(frozen=True)
class Check:
    """``path`` is the step of a ``condition``, which has no ``engine``."""

    path: str
    engine: str
    held: Held
    mark: Mark | None = None


@dataclass(frozen=True)
class Case:
    name: str
    consumer: str
    reference: str
    mode: str
    expect: str | None
    checks: tuple[Check, ...]
    element: Element | None = None


@dataclass(frozen=True)
class Condition:
    """``place`` is ``<entity>.<key>`` for the join of that relationship, or ``<entity>`` for the
    current-row rule of that entity."""

    name: str
    model: str
    place: str
    text: str
    checks: tuple[Check, ...]

    @property
    def entity(self) -> str:
        return self.place.partition(".")[0]

    @property
    def key(self) -> str:
        """The key of the relationship; empty for a current-row rule."""
        return self.place.partition(".")[2]


# --- the parts of an entry ---------------------------------------------------------------------


def _keys(entry: object, what: str, needed: Set[str], optional: Set[str] = frozenset()) -> Any:
    if not isinstance(entry, Mapping):
        raise Refused(f"{what} is no mapping")
    if missing := sorted(needed - set(entry)):
        raise Refused(f"{what} lacks {', '.join(missing)}")
    if unknown := sorted(str(key) for key in set(entry) - needed - optional):
        raise Refused(f"{what} has the unknown key {', '.join(unknown)}")
    return entry


def _word(value: object, what: str, words: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in words:
        raise Refused(f"{what} is {value!r}, not one of {', '.join(words)}")
    return str(value)


def _quoted(value: object, what: str) -> str:
    """A text that stands in quotes or as a block. A bare ``NULL`` or ``1.0`` is another value
    in YAML, and a bare text is cut at `` #``."""
    if not isinstance(value, str) or isinstance(value, Bare):
        raise Refused(f"{what} is {value!r}: write it in quotes or as a block")
    return value.removesuffix("\n")


_PRIVATE = re.compile(r"#\s*[0-9]|http|tracker", re.IGNORECASE)


def _sentence(value: object, what: str) -> str:
    text = _quoted(value, what).strip()
    if not text:
        raise Refused(f"{what} is empty")
    if found := _PRIVATE.search(text):
        raise Refused(f"{what} holds {found[0]!r}: say it in plain words, with no link or number")
    return text


def _result(engine: str, value: object, what: str) -> str:
    text = _quoted(value, what)
    try:
        engines.read(engine, text)
    except ValueError as error:
        raise Refused(f"{what} is not a written result: {error}") from error
    return text


# --- a statement -------------------------------------------------------------------------------

_WRITES = (exp.DDL, exp.DML, exp.Into, exp.Drop, exp.Alter, exp.Command)


_PLAIN_UNION = {"this", "expression", "distinct"}


def _ctes_seen_from(node: exp.Expr) -> set[str]:
    """The names of the CTEs that a table at this place can mean."""
    names: set[str] = set()
    passed: list[exp.Expr] = []  # the nodes from the place up to ``node``
    while (parent := node.parent) is not None:
        if isinstance(parent, exp.With):
            # inside a CTE: the ones before it. With RECURSIVE also itself, but only in the second
            # part of a plain UNION. Elsewhere, as behind BY NAME, the name is not known to be
            # the CTE: DuckDB can take it, and the name of a later CTE, for a table
            names |= {cte.alias for cte in parent.expressions[: node.index or 0]}
            union = node.this
            if (
                parent.recursive
                and isinstance(union, exp.Union)
                and {key for key, value in union.args.items() if value} <= _PLAIN_UNION
                and any(inner is union.expression for inner in passed)
            ):
                names.add(node.alias)
        elif isinstance(parent, exp.Query) and not isinstance(node, exp.With):
            names |= {cte.alias for cte in parent.ctes}
        passed.append(node)
        node = parent
    return names


# The engines do not agree on where the name of a CTE holds. A second guard behind the rule above:
# the name of a CTE is a plain word, so no path of a file, which DuckDB reads, and none of the
# system tables that hold rows in an empty database. The list leaves out what only a shell adds.
_CTE_NAME = re.compile(
    r"(?!pg_|sqlite_|duckdb_|pragma_|json_(each|tree)$|dbstat$)[a-z_][a-z0-9_]*", re.IGNORECASE
)


def _check_nodes(tree: exp.Expr, what: str) -> None:
    for node in tree.walk():
        if isinstance(node, _WRITES) or (
            isinstance(node, exp.CTE) and not isinstance(node.this, exp.Query | exp.Values)
        ):
            raise Refused(f"{what} writes, defines or runs a command")
        if isinstance(node, exp.In) and node.args.get("field") is not None:
            raise Refused(f"{what} has IN with a name behind it, which can be a table")
        if isinstance(node, exp.Lateral) and not isinstance(node.this, exp.Subquery | exp.Unnest):
            raise Refused(f"{what} has LATERAL before a name, which can be a table or a function")
        if isinstance(node, exp.Table) and (
            not isinstance(node.this, exp.Identifier)
            or node.args.get("db") is not None
            or node.name not in _ctes_seen_from(node)
        ):
            raise Refused(f"{what} reads {node.sql()}, which is not known to be a CTE of it")
        if isinstance(node, exp.CTE) and not _CTE_NAME.fullmatch(node.alias):
            raise Refused(
                f"{what} has a CTE whose name is no plain word or a system table: {node.alias}"
            )


def _statement(value: object, what: str) -> str:
    """One statement that returns rows, writes nothing and reads no table of a database. What
    this cannot place is refused. It does not see a function with a side effect."""
    sql = _quoted(value, what)
    try:
        words = [token.token_type for token in sqlglot.tokenize(sql)]
        trees = sqlglot.parse(sql)
    except SqlglotError as error:
        raise Refused(f"{what} does not parse") from error
    if TokenType.SEMICOLON in words or len(trees) != 1 or trees[0] is None:
        raise Refused(f"{what} is not exactly one statement with no semicolon")
    tree = trees[0]
    if not isinstance(tree, exp.Select | exp.SetOperation | exp.Values):
        raise Refused(f"{what} is no SELECT, set operation or VALUES")
    # sqlglot reads TABLE <name> as a column with an alias. As a name the word stands behind a
    # point or AS; in quotes it is no such word
    before = zip([None, *words], words, strict=False)
    if any(b == TokenType.TABLE and a not in (TokenType.DOT, TokenType.ALIAS) for a, b in before):
        raise Refused(f"{what} has the word TABLE, which reads a table")
    _check_nodes(tree, what)
    # what runs is not this text but one written from the tree, which can lack a part of it
    try:
        _check_nodes(sqlglot.parse_one(tree.sql()), what)
    except SqlglotError as error:
        raise Refused(f"{what} does not parse when it is written again") from error
    return sql


# --- an element --------------------------------------------------------------------------------

ENTITY = "item"
KEY, TIME = "id", "seen_on"  # the fields that the entity of every element has beside its columns
AGGREGATIONS = {"sum": "SUM", "count": "COUNT", "avg": "AVG", "min": "MIN", "max": "MAX"}
FORMULA = "none"  # the aggregation of a formula
OWN = "sqlform_"  # starts each id that the test gives a measure or a concept

_COLUMN = re.compile(r"[a-z][a-z0-9_]*")
_TYPE = re.compile(r"INTEGER|TEXT|REAL|DOUBLE|DECIMAL( *\( *[1-9][0-9]* *(, *[0-9]+ *)?\))?")
_LITERAL = re.compile(
    r"(?i:NULL)|'([^']|'')*'|([+-] *)?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?"
)


def rows_of(element: Element) -> str:
    """The rows as one query: the key, which counts them from 1, and the columns."""
    names = [(KEY, "INTEGER"), *element.columns]
    return " UNION ALL ".join(
        "SELECT "
        + ", ".join(
            f"CAST({value} AS {kind}) AS {name}"
            for (name, kind), value in zip(names, (str(number), *row), strict=True)
        )
        for number, row in enumerate(element.rows, start=1)
    )


def statement_of(element: Element) -> str:
    """What the element says in a layer, as one query over its rows."""
    text = element.expression
    if element.aggregation != FORMULA:
        text = f"{AGGREGATIONS[element.aggregation]}({text})"
    where = " AND ".join(f"({condition})" for condition in element.conditions)
    sql = f"SELECT {text} FROM ({rows_of(element)}) AS {ENTITY}"
    return f"{sql} WHERE {where}" if where else sql


def _list(value: object, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise Refused(f"{what} is no list")
    return value


def _not_own(text: str, what: str) -> str:
    if OWN in text.lower():
        raise Refused(f"{what} holds {OWN!r}, which starts the ids of the test")
    return text


def _columns(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, Mapping):
        raise Refused("columns is no mapping of names to types")
    for name, kind in value.items():
        if not _COLUMN.fullmatch(name) or name in (KEY, TIME):
            raise Refused(f"the column {name!r} is no lower-case name, or the entity has it")
        if not isinstance(kind, str) or not _TYPE.fullmatch(kind):
            raise Refused(f"the type of {name} is {kind!r}, which the set does not have")
        _not_own(name, "the name of a column")
    return tuple((name, str(kind)) for name, kind in value.items())


def _rows(value: object, width: int) -> tuple[tuple[str, ...], ...]:
    rows = []
    for number, row in enumerate(_list(value, "rows"), start=1):
        what = f"row {number}"
        cells = [_quoted(cell, f"a value of {what}") for cell in _list(row, what)]
        if len(cells) != width:
            raise Refused(f"{what} has {len(cells)} values for {width} columns")
        for cell in cells:
            if not _LITERAL.fullmatch(_not_own(cell, what)):
                raise Refused(f"{what} has {cell!r}, which is no number, text in quotes or NULL")
        rows.append(tuple(cells))
    if not rows:
        raise Refused("it has no row")
    return tuple(rows)


# what sqlglot reads as one expression, but not as a condition: what may stand around a call
_AROUND = (exp.Filter, exp.WithinGroup, exp.IgnoreNulls, exp.RespectNulls, exp.AtTimeZone)


def is_expression(tree: object) -> bool:
    """Whether the tree itself is one value: not a query, a list, a star or an alias. A query
    inside it is for ``_statement`` to judge."""
    return isinstance(tree, (exp.Condition, exp.Interval, *_AROUND))


def _expression(value: object, what: str, columns: Set[str]) -> str:
    """One expression over the fields of the entity, each written with the name of the entity."""
    sql = _not_own(_quoted(value, what), what)
    try:
        tokens = sqlglot.tokenize(sql)
        trees = sqlglot.parse(sql)
    except SqlglotError as error:
        raise Refused(f"{what} does not parse") from error
    if any(token.comments for token in tokens) or not tokens:
        raise Refused(f"{what} is empty or has a comment")
    tree = trees[0]
    if (
        len(trees) != 1
        or not is_expression(tree)
        or any(token.token_type == TokenType.SEMICOLON for token in tokens)
    ):
        raise Refused(f"{what} is not one expression")
    fields = list(tree.find_all(exp.Column))
    for field in fields:
        if field.table != ENTITY or field.args.get("db") or field.name not in columns:
            raise Refused(f"{what} reads {field.sql()}, which is no {ENTITY}.<column> of the case")
    if not fields:
        raise Refused(f"{what} reads no field")
    return sql


def helpers_of(formula: str) -> list[tuple[str, str]]:
    """The measures that stand beside a formula in the model, for a derived metric of dbt reads
    the metrics of such measures: one for each SUM, COUNT, AVG, MIN or MAX of one argument that
    names a field and has no DISTINCT. Each holds the argument as sqlglot writes it. For some forms
    that text does not read back as the same expression, ``a DIV b`` is one, and the check could
    blame the export for it: such a formula is refused."""
    found = []
    for call in sqlglot.parse_one(formula).find_all(exp.AggFunc):
        kind, argument = type(call).__name__.lower(), call.this
        if (
            kind not in AGGREGATIONS
            or call.expressions
            or isinstance(argument, exp.Distinct)
            or argument is None  # COUNT()
            or not argument.find(exp.Column)
        ):
            continue
        text = argument.sql()
        try:
            again = sqlglot.parse_one(text)
        except SqlglotError:
            again = None
        if again != argument:
            raise Refused(
                f"sqlglot writes what stands in an aggregate of the formula as {text}, "
                "which does not read back as the same expression"
            )
        found.append((kind, text))
    return found


def _element(entry: Any) -> Element:
    columns = _columns(entry["columns"])
    fields = {KEY, *(name for name, _ in columns)}
    rows = _rows(entry["rows"], len(columns))
    aggregation, expression = "count", f"{ENTITY}.{KEY}"
    if "measure" in entry and "formula" in entry:
        raise Refused("it has a measure and a formula")
    if "measure" in entry:
        measure = _keys(entry["measure"], "measure", {"aggregation", "expression"})
        words = tuple(AGGREGATIONS)
        aggregation = _word(measure["aggregation"], "the aggregation", words)
        expression = _expression(measure["expression"], "the expression", fields)
    elif "formula" in entry:
        aggregation, expression = FORMULA, _expression(entry["formula"], "the formula", fields)
        helpers_of(expression)
    filters = tuple(
        _expression(one, f"default filter {number}", fields)
        for number, one in enumerate(_list(entry.get("default_filters", []), "default_filters"), 1)
    )
    applies, named = entry.get("applies"), None
    if isinstance(applies, Mapping):
        place = _keys(applies, "applies", {"default_filter"})["default_filter"]
        places = tuple(str(number) for number in range(1, len(filters) + 1))
        named = places.index(_word(place, "the default filter that applies names", places))
        applies = filters[named]
    elif "applies" in entry:
        applies = _expression(applies, "applies", fields)
    return Element(columns, rows, aggregation, expression, filters, applies, named)


def _states(value: object, element: Element, results: list[Any]) -> Iterator[Check]:
    """The checks of the two exports."""
    takes = (DBT,) if element.conditions else (DBT, OSSIE)
    states = _keys(value, "export", set(takes))
    for target in takes:
        words: tuple[str, ...] = (EXPORTED, LEFT_OUT)
        if target == DBT and element.applies is not None:
            words = (*words, NOT_APPLIED)
        state = _word(states[target], f"export.{target}", words)
        for engine, result in results:
            if engine in EXPORT_ENGINES[target]:
                yield Check(target, engine, Exported(state, result if state == EXPORTED else None))


# --- an entry ----------------------------------------------------------------------------------


def _by_engine(value: object, what: str, read: Callable[[str, object, str], Held]) -> list[Any]:
    """A mapping with one value for each of the three engines, in their order."""
    values = _keys(value, what, set(engines.ENGINES))
    return [
        (engine, read(engine, values[engine], f"{what}.{engine}")) for engine in engines.ENGINES
    ]


def _same_outcome(_: str, value: object, what: str) -> Outcomes:
    outcome = _word(value, what, OUTCOMES)
    return Outcomes(outcome, outcome)


def _pair_outcomes(value: object) -> Iterator[tuple[str, Outcomes]]:
    values = _keys(value, "outcomes", set(), set(engines.ENGINES))
    if not values:
        raise Refused("outcomes names no engine")
    for engine, both in values.items():
        what = f"outcomes.{engine}"
        _keys(both, what, set(SIDES))
        held = Outcomes(*(_word(both[side], f"{what}.{side}", OUTCOMES) for side in SIDES))
        if held.script not in (held.local, "error"):
            raise Refused(f"{what}: the script gives the local outcome or error, not {held.script}")
        yield engine, held


def _gives_exported(check: Check, held: Exported, value: object) -> Exported:
    """A state or a fault, or the result of the text on the engine. ``not applied, gives <result>``
    is the text of a metric without the named predicate that gives another number than the layer
    does without it."""
    word = str(value)
    if word in (LEFT_OUT, NOT_APPLIED, *FAULTS):
        gives = Exported(word)
    elif word.startswith(start := f"{NOT_APPLIED}, gives "):
        text = _quoted(value, "gives").removeprefix(start)
        return Exported(NOT_APPLIED, _result(check.engine, text, "gives"))
    else:
        gives = Exported(EXPORTED, _result(check.engine, value, "gives"))
    if gives.state == held.state and (
        gives.result is None
        or held.result is None
        or engines.same(check.engine, gives.result, engines.read(check.engine, held.result))
    ):
        raise Refused("a mark gives what the case holds")
    return gives


def _gives(check: Check, value: object) -> Held:
    """What a mark says the code gives; for the outcomes it may name one of the two sides."""
    if isinstance(check.held, str):
        text = _result(check.engine, value, "gives")
        if engines.same(check.engine, text, engines.read(check.engine, check.held)):
            raise Refused("a mark gives what the case holds")
        return text
    if isinstance(check.held, Exported):
        return _gives_exported(check, check.held, value)
    sides = _keys(value, "gives", set(), set(SIDES))
    named = {side: _word(sides[side], f"gives.{side}", OUTCOMES) for side in sides}
    gives = replace(check.held, **named)
    if gives == check.held:
        raise Refused("a mark gives what the case holds")
    return gives


def _marked(checks: list[Check], marks: object) -> tuple[Check, ...]:
    if not isinstance(marks, list):
        raise Refused("marks is no list")
    for entry in marks:
        _keys(entry, "a mark", {"path", "engine", "gives", "reason"})
        path = _word(entry["path"], "the path of a mark", PATHS)
        engine = _word(entry["engine"], "the engine of a mark", engines.ENGINES)
        at = [i for i, c in enumerate(checks) if (c.path, c.engine) == (path, engine)]
        if not at:
            raise Refused(f"a mark names {path} on {engine}, which this case has not")
        check = checks[at[0]]
        if check.mark is not None:
            raise Refused(f"two marks name {path} on {engine}")
        mark = Mark(_gives(check, entry["gives"]), _sentence(entry["reason"], "a reason"))
        checks[at[0]] = replace(check, mark=mark)
    return tuple(checks)


# --- a condition -------------------------------------------------------------------------------

_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
_RECORD = re.compile(r"ev-[a-z0-9_-]+")
_CODE = re.compile(r"[a-z][a-z0-9_]*")
_PLACE = re.compile(rf"{_ID.pattern}(\.{_ID.pattern})?")


def _name_like(value: object, what: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Refused(f"{what} is {value!r}, which is no such name")
    return str(value)


def _condition_text(value: object) -> str:
    """One line with something in it and no semicolon; the set takes no other text."""
    text = _quoted(value, "condition")
    if not text.strip() or text.splitlines() != [text] or ";" in text:
        raise Refused("condition is empty, has more than one line or holds a semicolon")
    return text


def _line(value: object, what: str) -> str:
    text = _quoted(value, what)
    if not text.strip():
        raise Refused(f"{what} is empty")
    return text


def _generated(value: object, what: str) -> Generated:
    parts = _keys(value, what, {"probes", "skips"})
    probes = [_name_like(one, "a probe", _ID) for one in _list(parts["probes"], f"{what}.probes")]
    if len(set(probes)) != len(probes):
        raise Refused(f"{what}.probes names a probe twice")
    skips = []
    for one in _list(parts["skips"], f"{what}.skips"):
        _keys(one, "a skip", set(), {"reason"})
        skips.append(_line(one["reason"], "the reason of a skip") if "reason" in one else None)
    return Generated(tuple(sorted(probes)), tuple(skips))


def _findings(value: object, what: str) -> Findings:
    if isinstance(value, str):
        _word(value, what, (PASS,))
        return Findings(frozenset())
    found = []
    for one in _list(value, what):
        _keys(one, "a finding", {"record"}, {"code"})
        code = _name_like(one["code"], "a code", _CODE) if "code" in one else None
        found.append((_name_like(one["record"], "a record", _RECORD), code))
    if not found or len(set(found)) != len(found):
        raise Refused(f"{what} names no finding, or one twice")
    return Findings(frozenset(found))


def _exported(value: object, what: str) -> str:
    """One of the two words, or the note with which the target leaves the join out."""
    return str(value) if value in (EXPORTED, ERROR) else _line(value, what)


def _held_by(step: str) -> Callable[[object, str], Held]:
    if step == GENERATE:
        return _generated
    return _findings if step in (BEFORE, AFTER) else _exported


def _condition_marks(checks: dict[str, Check], marks: object) -> None:
    for entry in _list(marks, "marks"):
        _keys(entry, "a mark", {"step", "gives", "reason"})
        step = _word(entry["step"], "the step of a mark", STEPS)
        if step not in checks:
            raise Refused(f"a mark names {step}, which this case has not")
        check = checks[step]
        if check.mark is not None:
            raise Refused(f"two marks name {step}")
        gives = _held_by(step)(entry["gives"], "gives")
        if not isinstance(gives, str) and not gives.whole:
            raise Refused("a mark gives a finding without a code or a skip without a reason")
        if meets(check.held, gives):
            raise Refused("a mark gives what the case holds")
        checks[step] = replace(check, mark=Mark(gives, _sentence(entry["reason"], "a reason")))


def meets(held: Held, given: object) -> bool:
    """Whether what a step gives is what the case, or a mark, holds for it."""
    return held.met_by(given) if isinstance(held, Generated | Findings) else held == given


def _condition(name: str, entry: Any) -> Condition:
    needed = {"model", "place", "condition", "generate"}
    _keys(entry, "it", COMMON | needed, {"citations", "export", "marks"})
    parts = {GENERATE: entry["generate"]}
    if "citations" in entry:
        citations = _keys(entry["citations"], "citations", {"before", "after"})
        parts |= {BEFORE: citations["before"], AFTER: citations["after"]}
    if "export" in entry:
        export = _keys(entry["export"], "export", set(EXPORTS.values()))
        parts |= {step: export[target] for step, target in EXPORTS.items()}
    checks = {step: Check(step, "", _held_by(step)(part, step)) for step, part in parts.items()}
    _sentence(entry["about"], "about")
    _condition_marks(checks, entry.get("marks", []))
    for step, check in checks.items():
        if (
            check.mark is None
            and isinstance(check.held, Generated | Findings)
            and not check.held.whole
        ):
            raise Refused(f"{step} lacks a code or a reason, and only a marked check may")
    model = _word(entry["model"], "model", MODELS)
    place = _name_like(entry["place"], "place", _PLACE)
    return Condition(name, model, place, _condition_text(entry["condition"]), (*checks.values(),))


NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
COMMON = {"name", "kind", "about"}
PARTS = {"measure", "formula", "default_filters", "applies"}


def _case(entry: Any) -> Case | Condition:
    if not isinstance(entry, Mapping):
        raise Refused("it is no mapping")
    name = entry.get("name")
    # 64: the longest ID of a corpus item
    if not isinstance(name, str) or not NAME.fullmatch(name) or len(name) > 64:
        raise Refused("its name is not lower-case words joined by hyphens, 64 characters at most")
    checks: list[Check]
    element = None
    kind = _word(entry.get("kind"), "kind", ("query", "pair", "element", "condition"))
    if kind == "condition":
        return _condition(str(name), entry)
    if kind != "pair":
        if kind == "query":
            _keys(entry, "it", COMMON | {"sql", "result", "outcome"}, {"marks"})
            consumer = reference = _statement(entry["sql"], "sql")
        else:
            needed = {"columns", "rows", "result", "outcome", "export"}
            _keys(entry, "it", COMMON | needed, PARTS | {"marks"})
            element = _element(entry)
            consumer = reference = _statement(statement_of(element), "the statement of it")
        mode, expect = "same_rows", None
        results = _by_engine(entry["result"], "result", _result)
        outcomes = _by_engine(entry["outcome"], "outcome", _same_outcome)
        checks = [Check(RENDER, engine, held) for engine, held in results]
        checks += [Check(SCRIPT, engine, held) for engine, held in outcomes]
        if element is not None:
            checks += _states(entry["export"], element, results)
    else:
        needed = {"consumer", "reference", "mode", "outcomes"}
        _keys(entry, "it", COMMON | needed, {"expect", "marks"})
        consumer = _statement(entry["consumer"], "consumer")
        reference = _statement(entry["reference"], "reference")
        mode = _word(entry["mode"], "mode", MODES)
        expect = _word(entry["expect"], "expect", ("empty",)) if "expect" in entry else None
        checks = [Check(SCRIPT, engine, held) for engine, held in _pair_outcomes(entry["outcomes"])]
    _sentence(entry["about"], "about")
    marked = _marked(checks, entry.get("marks", []))
    return Case(str(name), consumer, reference, mode, expect, marked, element)


_TAGS = {ScalarNode: "str", SequenceNode: "seq", MappingNode: "map"}


def _value(node: Node) -> Any:
    """The value of a YAML node as it stands in the file: nothing becomes a number, a date or
    NULL, and a text without quotes is ``Bare``."""
    bare = isinstance(node, ScalarNode) and not node.style
    if not bare and node.tag != f"tag:yaml.org,2002:{_TAGS[type(node)]}":
        raise Refused(f"it has the tag {node.tag}")
    if isinstance(node, ScalarNode):
        return Bare(node.value) if bare else node.value
    if isinstance(node, SequenceNode):
        return [_value(item) for item in node.value]
    pairs = [(_value(key), _value(value)) for key, value in node.value]
    keys = [key for key, _ in pairs]
    if not all(isinstance(key, str) for key in keys) or len(set(keys)) != len(keys):
        raise Refused("a key stands twice or is no text")
    return dict(pairs)


def _name(node: Node) -> str:
    """The name of an entry for a message, also when the entry is not one."""
    pairs = node.value if isinstance(node, MappingNode) else []
    names = [value.value for key, value in pairs if key.value == "name"]
    return str(names[0]) if names and isinstance(names[0], str) else "no name"


def read(text: str) -> tuple[list[Case | Condition], list[str]]:
    """The cases of the file, and what is wrong with each entry that is none."""
    try:
        root = YAML(typ="safe", pure=True).compose(text)
    except (YAMLError, RecursionError, ValueError) as error:  # ValueError: "\U00110000"
        return [], [f"the file does not read: {error}"]
    if not isinstance(root, SequenceNode) or not root.value:
        return [], ["the file is no list of cases"]
    cases: dict[str, Case | Condition] = {}
    problems = []
    for number, node in enumerate(root.value, start=1):
        try:
            case = _case(_value(node))
            if case.name in cases:
                raise Refused("another entry has this name")
        except Refused as error:
            problems.append(f"entry {number} ({_name(node)}): {error}")
        except RecursionError:
            problems.append(f"entry {number} ({_name(node)}): it is nested too deep")
        except Exception as error:  # sqlglot fails on some texts with an error of Python
            problems.append(f"entry {number} ({_name(node)}): it does not read: {error!r}")
        else:
            cases[case.name] = case
    return list(cases.values()), problems
