"""Read the shared set of SQL forms (``cases.yaml``), and refuse an entry that could go wrong in
silence: a statement or a result that YAML changed, an outcome nobody runs, a mark that marks
nothing.

A case is one entry. Its kind says which paths of factmodel take it:

- ``query``, one statement whose rows stand in the statement: ``render`` and ``script``, on the
  three engines;
- ``pair``, a consumer and a reference: ``script``, on the engines the case names;
- ``reference``, one statement that is read against a model of the set (``models.py``), and the
  finding it must get (``findings.py``): ``render`` and ``script``, on the engines of the model,
  and ``model``, at each place that reads the trace and says something of this model.

One case on one path on one engine, or at one place, is a check.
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
from tests.sql_forms import findings
from tests.sql_forms.findings import Finding
from tests.sql_forms.models import MODELS

RENDER, SCRIPT, MODEL = "render", "script", "model"
PATHS = (RENDER, SCRIPT)  # the paths that an entry of ``marks`` can name
OUTCOMES = ("pass", "fail", "error", "empty")
MODES = ("same_rows", "same_count")
SIDES = ("local", "script")


class Refused(Exception):
    """An entry of the file that is not a case."""


class Bare(str):
    """A text that stands in the file without quotes and in no block."""


@dataclass(frozen=True)
class Outcomes:
    """What ``fact equivalence`` says of an item: run here, and from the output of the script. Of
    a ``reference`` also the detail, when it is no pass."""

    local: str
    script: str

    def __str__(self) -> str:
        return f"local {self.local}, script {self.script}"


Held = str | Outcomes | findings.Lines


@dataclass(frozen=True)
class Mark:
    """A check that the code does not meet today: what it gives in place of what the case
    holds, and why."""

    gives: Held
    reason: str


@dataclass(frozen=True)
class Check:
    path: str
    engine: str  # on the path ``model`` the place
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
    model: str | None = None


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


def _check_writes(tree: exp.Expr, what: str) -> None:
    for node in tree.walk():
        if isinstance(node, _WRITES) or (
            isinstance(node, exp.CTE) and not isinstance(node.this, exp.Query | exp.Values)
        ):
            raise Refused(f"{what} writes, defines or runs a command")


def _check_nodes(tree: exp.Expr, what: str) -> None:
    _check_writes(tree, what)
    for node in tree.walk():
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


def _one_statement(value: object, what: str) -> tuple[str, list[TokenType], exp.Expr]:
    sql = _quoted(value, what)
    try:
        words = [token.token_type for token in sqlglot.tokenize(sql)]
        trees = sqlglot.parse(sql)
    except SqlglotError as error:
        raise Refused(f"{what} does not parse") from error
    if TokenType.SEMICOLON in words or len(trees) != 1 or trees[0] is None:
        raise Refused(f"{what} is not exactly one statement with no semicolon")
    return sql, words, trees[0]


def _check_as_it_runs(tree: exp.Expr, what: str, check: Callable[[exp.Expr, str], None]) -> None:
    """Check the tree, and what runs: not the text of the entry but one written from the tree,
    which can lack a part of it."""
    check(tree, what)
    try:
        check(sqlglot.parse_one(tree.sql()), what)
    except SqlglotError as error:
        raise Refused(f"{what} does not parse when it is written again") from error


def _statement(value: object, what: str) -> str:
    """One statement that returns rows, writes nothing and reads no table of a database. What
    this cannot place is refused. It does not see a function with a side effect."""
    sql, words, tree = _one_statement(value, what)
    if not isinstance(tree, exp.Select | exp.SetOperation | exp.Values):
        raise Refused(f"{what} is no SELECT, set operation or VALUES")
    # sqlglot reads TABLE <name> as a column with an alias. As a name the word stands behind a
    # point or AS; in quotes it is no such word
    before = zip([None, *words], words, strict=False)
    if any(b == TokenType.TABLE and a not in (TokenType.DOT, TokenType.ALIAS) for a, b in before):
        raise Refused(f"{what} has the word TABLE, which reads a table")
    _check_as_it_runs(tree, what, _check_nodes)
    return sql


def _reference(value: object, what: str) -> str:
    """One query, which is to read the tables of its model; the reader does not know them. A table
    that the engine does not find gives an error, which no reference holds as its result. As in
    ``_statement``, a function with a side effect is not seen, nor one that reads a file."""
    sql, _, tree = _one_statement(value, what)
    if not isinstance(tree, exp.Select | exp.SetOperation):
        raise Refused(f"{what} is no SELECT or set operation")
    _check_as_it_runs(tree, what, _check_writes)
    return sql


# --- an entry ----------------------------------------------------------------------------------


def _by_engine(
    value: object,
    what: str,
    read: Callable[[str, object, str], Held],
    on: tuple[str, ...] = engines.ENGINES,
) -> list[Any]:
    """A mapping with one value for each of the engines, in their order."""
    values = _keys(value, what, set(on))
    return [(engine, read(engine, values[engine], f"{what}.{engine}")) for engine in on]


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


def _gives(check: Check, value: object) -> Held:
    """What a mark says the code gives; for the outcomes it may name one of the two sides."""
    if isinstance(check.held, str):
        text = _result(check.engine, value, "gives")
        if engines.same(check.engine, text, engines.read(check.engine, check.held)):
            raise Refused("a mark gives what the case holds")
        return text
    assert isinstance(check.held, Outcomes)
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


def _finding(value: object, what: str) -> Finding:
    values = _keys(value, what, {"kind"}, {"text"})
    kind = _word(values["kind"], f"{what}.kind", findings.KINDS)
    _keys(value, what, {"kind"} if kind == findings.NONE else {"kind", "text"})
    if kind == findings.NONE:
        return Finding(kind)
    text = _quoted(values["text"], f"{what}.text")
    if not text.strip() or "\n" in text:
        raise Refused(f"{what}.text is not one line of text")
    return Finding(kind, text)


def _asked(name: str, model: str, finding: Finding) -> Iterator[Check]:
    """The checks whose answer follows from the finding, on the paths ``script`` and ``model``."""
    outcome = findings.outcome(finding)
    for engine in MODELS[model].engines:
        yield Check(SCRIPT, engine, Outcomes(outcome, outcome))
    for place in findings.PLACES:
        if place != findings.STATUS or MODELS[model].by_rule:
            yield Check(MODEL, place, findings.asks(finding, place, name))


def _checks_of(name: str, model: str, finding: Finding, mark: Any) -> list[Check]:
    """The checks of a finding. The mark names the finding that the code gives today; it marks
    each check for which the two findings ask different things."""
    checks = list(_asked(name, model, finding))
    if mark is None:
        return checks
    _keys(mark, "the mark", {"gives", "reason"})
    gives, reason = _finding(mark["gives"], "gives"), _sentence(mark["reason"], "a reason")
    if gives == finding:
        raise Refused("a mark gives what the case holds")
    return [
        check if check.held == given.held else replace(check, mark=Mark(given.held, reason))
        for check, given in zip(checks, _asked(name, model, gives), strict=True)
    ]


KINDS = ("query", "pair", "reference")
NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
COMMON = {"name", "kind", "about"}


def _case(entry: Any) -> Case:
    if not isinstance(entry, Mapping):
        raise Refused("it is no mapping")
    name = entry.get("name")
    # 64: the longest ID of a corpus item
    if not isinstance(name, str) or not NAME.fullmatch(name) or len(name) > 64:
        raise Refused("its name is not lower-case words joined by hyphens, 64 characters at most")
    checks: list[Check]
    model = None
    kind = _word(entry.get("kind"), "kind", KINDS)
    if kind == "query":
        _keys(entry, "it", COMMON | {"sql", "result", "outcome"}, {"marks"})
        consumer = reference = _statement(entry["sql"], "sql")
        mode, expect = "same_rows", None
        results = _by_engine(entry["result"], "result", _result)
        outcomes = _by_engine(entry["outcome"], "outcome", _same_outcome)
        checks = [Check(RENDER, engine, held) for engine, held in results]
        checks += [Check(SCRIPT, engine, held) for engine, held in outcomes]
    elif kind == "reference":
        _keys(entry, "it", COMMON | {"model", "sql", "result", "finding"}, {"mark"})
        model = _word(entry["model"], "model", tuple(MODELS))
        consumer = reference = _reference(entry["sql"], "sql")
        mode, expect = "same_rows", None
        results = _by_engine(entry["result"], "result", _result, MODELS[model].engines)
        if any(engines.failed(held) for _, held in results):
            # the trace can answer before the engine is asked, so no other check would see it
            raise Refused("result is an error: a reference runs on each engine of its model")
        checks = [Check(RENDER, engine, held) for engine, held in results]
        finding = _finding(entry["finding"], "finding")
        checks += _checks_of(name, model, finding, entry.get("mark"))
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
    return Case(name, consumer, reference, mode, expect, marked, model)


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


def read(text: str) -> tuple[list[Case], list[str]]:
    """The cases of the file, and what is wrong with each entry that is none."""
    try:
        root = YAML(typ="safe", pure=True).compose(text)
    except (YAMLError, RecursionError) as error:
        return [], [f"the file does not read: {error}"]
    if not isinstance(root, SequenceNode) or not root.value:
        return [], ["the file is no list of cases"]
    cases: dict[str, Case] = {}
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
        else:
            cases[case.name] = case
    return list(cases.values()), problems
