"""Export a layer as dbt semantic models and metrics (MetricFlow YAML).

Pinned to dbt-core 1.12 (validated with ``dbt parse`` in the tests when dbt-core is
installed). One semantic model per layer entity: a primary entity on its key, an entity at both
ends of each equality join the layer lists (``_Ends``), categorical dimensions for the fields
its concepts use, a time dimension from a measure's ``time``, and the layer's measures. Every
measure becomes a simple metric; a required predicate concept that the measure must apply
becomes the metric's filter, and so does the concept the measure names under ``applies``
(D-071), but for one with Jinja braces or of several statements, which a note names. An entity with
a current-row rule is read through a dbt model that keeps the rows of the rule (D-061), and one
whose rows a join picks through a dbt model that makes the join, where MetricFlow cannot make it
(D-069), see ``_tables``. A formula measure (aggregation ``none``) becomes a derived metric when
every aggregate in it is an exported measure of the same entity with the same filters. A chain of
divisions that ends in a cast to a decimal type is not exported, nor is a division rounded to a
number of digits (``_no_text``). Evidence status, hazards and the layer status travel in
``config.meta``.

The name of a field stands in the ``expr`` of a dimension and an entity as it is where it is plain,
and else in the quotes of the dialect of its source: ``unit-code`` is ``"unit-code"``. A name is
plain when it does not start with a digit ``0`` to ``9`` or ``$``, and its ASCII characters are
letters, digits, ``_`` and ``$`` only. So a plain name has no quotes also where the engine needs
them: where it reserves the word (``order``), or does not take ``$`` or a character outside ASCII
in a name without quotes. Quote such a column in the file by hand. A side of a join that is an
expression is SQL already: a plain name keeps the quotes it has there, and what is more than a name,
as ``info['genre']``, stays as it is (``_column``).

The project must hold a MetricFlow time spine model (dbt project infrastructure, not part of
a layer). Round-trip notes (what MetricFlow cannot hold, reported as warnings): a time field
that is not a date; a measure whose
aggregation is ``none`` (a formula over aggregates, or a value read at its grain); an
expression join; a distinct rule; a required concept on a field with no fixed value (the
consumer fixes it per query, for example QCEW ``level``); concept value vocabularies; the
layer's ``untested`` entries (D-023).

MetricFlow never joins to a foreign entity: it blocks a primary-, unique- or foreign-to-foreign
join as a fan-out, and joins to a primary or unique entity from any of the three
(https://docs.getdbt.com/docs/build/join-logic, read 2026-12-19). It does not check that the
column of a primary or unique entity holds no value twice. So a column the model knows to repeat,
or that no key declares, is written as a foreign entity, with a note that says why (D-058).
The key of a thing in a table with several rows for one is unique only where it is measured that
the rows of the current-row rule hold it once (D-061). For a foreign entity MetricFlow refuses
the join that would repeat the rows of a measure's grain (D-029).
"""

import re
from collections.abc import Set
from dataclasses import dataclass, replace
from typing import Any

import sqlglot
from sqlglot import Token, TokenType, exp
from sqlglot.errors import ParseError
from sqlglot.parser import Parser

from factmodel import probes, status, vocabulary
from factmodel.adapters.types import type_class
from factmodel.core import fan_out, roles
from factmodel.equivalence.unmet import conjuncts
from factmodel.export import (
    Export,
    entities_in,
    export_of,
    source_dialect,
    status_of,
    unqualified,
)
from factmodel.model import joins
from factmodel.model.loader import Model
from factmodel.model.sql_text import group_join_xor, sql_of
from factmodel.model.types import Concept, Entity, Keys, Layer, Measure, Relationship
from factmodel.probes import build, intake
from factmodel.repo import dump_export_yaml

AGG = {
    "sum": "sum",
    "count": "count",
    "count_distinct": "count_distinct",
    "avg": "average",
    "min": "min",
    "max": "max",
}


Column = tuple[str, str]  # (entity ID, field, or the expression of a key of several fields)

# The names dbt allows, and the words it keeps for itself: the time granularities and two names
# of its own (dbt-semantic-interfaces, validations/unique_valid_name.py)
ALLOWED = re.compile(r"[a-z]((?!__)[a-z0-9_])*[a-z0-9]")
GRANULARITIES = "nanosecond microsecond millisecond second minute hour day week month quarter year"
RESERVED = {*GRANULARITIES.split(), "metric_time", "mf_internal_uuid"}
NO_ALIAS = "a table in its subquery has no alias, and here dbt needs one"
# 1 in double precision on PostgreSQL, and a whole number of the smallest type on DuckDB (see
# _with_fractions)
ONE = "SIGN(1)"
DECIMALS = exp.DataType.REAL_TYPES - exp.DataType.FLOAT_TYPES - {exp.DType.UDOUBLE}
# What stands after the divisor of a division: each operator that binds no closer than a division,
# and what closes the place it stands in
AFTER_A_DIVISOR = {
    *(Parser.FACTOR.keys() | Parser.TERM.keys() | Parser.BITWISE.keys() | Parser.COMPARISON.keys()),
    *(Parser.EQUALITY.keys() | Parser.CONJUNCTION.keys() | Parser.DISJUNCTION.keys()),
    *Parser.RANGE_PARSERS.keys(),
    *(TokenType.DPIPE, TokenType.DQMARK, TokenType.NOT, TokenType.ISNULL, TokenType.NOTNULL),
    *(TokenType.COMMA, TokenType.WHEN, TokenType.THEN, TokenType.ELSE, TokenType.ESCAPE),
    *(TokenType.ALIAS, TokenType.FROM, TokenType.USING, TokenType.FORMAT, TokenType.COLON),
    *(TokenType.ORDER_BY, TokenType.LIMIT, TokenType.ASC, TokenType.DESC),
    *(TokenType.ROWS, TokenType.RANGE),
}
OPENS = {TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE, TokenType.CASE}
CLOSES = {TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE, TokenType.END}
NO_END = (
    "the export does not find where a divisor in it ends, and PostgreSQL would drop the fraction; "
    "write parentheses around each division and around its divisor"
)
# A name that the export writes without quotes. A word that an engine reserves is one too: the
# export does not know which words those are.
PLAIN = re.compile(r"(?![0-9$])[A-Za-z0-9_$\u0080-\U0010ffff]+")
JINJA = re.compile(r"\{[{%#]")
BRACES = "dbt would read its braces as Jinja"
NOT_ONE = "it is not one condition"
REF = re.compile(r"\{\{ ref\('(\w+)'\) \}\}")


def _name(text: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", text.lower())


class _Sql(str):
    """A side of a join that is an expression, as SQL writes it: the name of a field, which may
    have quotes around it, or more than a name, as in ``info['genre']``. ``name`` is the field, and
    None for more than a name. It compares as its text."""

    name: str | None


def _column(model: Model, entity_id: str, field: str) -> str:
    """The text that reads a field, each segment of a nested path by itself: a plain name as it is,
    another in the quotes of the dialect of the source, since ``unit-code`` reads as unit minus
    code. Only such a name asks for the dialect, so an unknown one stops no other export. SQL that
    is more than a name stays as it is, and so do the quotes of a join around a plain name."""
    if isinstance(field, _Sql):
        if field.name is None or PLAIN.fullmatch(field.name):
            return str(field)
        field = field.name
    return ".".join(
        name
        if PLAIN.fullmatch(name)
        else exp.to_identifier(name, quoted=True).sql(source_dialect(model, entity_id))
        for name in field.split(".")
    )


def _allowed(name: str) -> bool:
    return ALLOWED.fullmatch(name) is not None and name not in RESERVED


def _folded(name: str) -> str:
    """A name with no two underscores together and none at its ends."""
    return re.sub("_+", "_", name).strip("_")


def _settle(
    elements: list[dict[str, Any]], prefix: str, what: str, taken: dict[str, str], out: Export
) -> None:
    """Rename each element whose name dbt does not allow or something else has, with a note.
    ``taken`` holds what has each name, and takes the names of the elements."""
    refused = []
    for element in elements:
        name = element["name"]
        if name in taken or not _allowed(name):
            refused.append((element, taken.get(name)))
        else:
            taken[name] = what
    for element, holder in refused:
        name = element["name"]
        new = _folded(f"{prefix}_{name}")
        while new in taken:
            new += "_2"
        taken[new] = what
        element["name"] = new
        why = f"{holder} has that name" if holder else "dbt does not allow that name"
        out.warnings.append(f"{name}, {what}: written as {new}, because {why}")


def _quoted(side: exp.Expr) -> bool:
    side = side.unnest()
    return isinstance(side, exp.Literal) and side.is_string


def _keeps_its_text(left: exp.Expr, right: exp.Expr) -> bool:
    """Whether a division needs no 1: a side is cast to a type with a fraction, and the layer then
    divides in that type. Nor has it one between two numbers in quotes, which DuckDB refuses."""
    if _quoted(left) and _quoted(right):
        return True
    return any(side.is_type(*exp.DataType.REAL_TYPES) for side in (left, right))


def _no_text(tree: exp.Expr) -> str | None:
    """Why no text keeps the expression on PostgreSQL and on DuckDB, or None."""
    return _of_two_numbers(tree) or _rounded(tree) or _loose(tree)


def _of_two_numbers(tree: exp.Expr) -> str | None:
    """A chain of divisions, ``a / b / CAST(c AS DECIMAL)``, for which the layer can have another
    number on PostgreSQL than on DuckDB. The note does not advise parentheses around ``a / b``:
    they can change the number on PostgreSQL."""
    for node in tree.find_all(exp.Div):
        if isinstance(node.this, exp.Div) and node.expression.is_type(*DECIMALS):
            return (
                f"{sql_of(node, comments=False)} divides the result of a division by a value cast "
                "to a decimal type, and for that form PostgreSQL and DuckDB can give the layer "
                "different numbers, so no text keeps its meaning on both"
            )
    return None


def _rounded_to_digits(node: exp.Expr) -> exp.Expr | None:
    """The x of ``ROUND(x, n)``, which sqlglot reads as a function it does not know where the name
    has a schema, as in ``pg_catalog.round(x, n)``."""
    x: exp.Expr | None = None
    if isinstance(node, exp.Round) and node.args.get("decimals") is not None:
        x = node.this
    elif isinstance(node, exp.Anonymous) and node.name.lower() == "round" and node.expressions[1:]:
        x = node.expressions[0]
    return x


def _without_a_cast(tree: exp.Expr) -> list[exp.Expr]:
    """The x of each ``ROUND(x, n)`` that holds a division and is no cast to a decimal type."""
    found = []
    for node in tree.find_all(exp.Round, exp.Anonymous):
        if (rounded := _rounded_to_digits(node)) is None:
            continue
        x = rounded.unnest()
        cast = type(x) is exp.Cast and x.is_type(*DECIMALS)  # PostgreSQL has no TRY_CAST
        if not cast and x.find(exp.Div, exp.SafeDivide):
            found.append(rounded)
    return found


def _rounded(tree: exp.Expr) -> str | None:
    """``ROUND(x, n)`` with a division in x. The export divides in double precision, for which
    PostgreSQL has no such ROUND; a quotient in NUMERIC can round to another number than that of the
    layer, and a cast that the export adds can do so on DuckDB. With a cast to a decimal type around
    all of x in the layer, the export has the number of the layer on each engine."""
    lost = _without_a_cast(tree)
    if not lost:
        return None
    node = lost[0].parent
    while node is not None and isinstance(node.parent, exp.Dot):  # the schema of the name
        node = node.parent
    assert node is not None
    kept = node.copy()
    for rounded in reversed(_without_a_cast(kept)):  # the inner ones first, before a copy
        x = rounded.unnest()
        x = x.this if isinstance(x, exp.TryCast) and x.is_type(*DECIMALS) else x
        rounded.replace(exp.Cast(this=x.copy(), to=exp.DataType.build("DECIMAL(38, 15)")))
    return (
        f"{sql_of(node, comments=False)} rounds a division to a number of digits, and PostgreSQL "
        "has no such ROUND for double precision, in which the export divides. To keep it, "
        f"write the cast in the layer: {sql_of(kept, comments=False)}. The cast can change how the "
        "value is rounded, in the layer as well as in the export"
    )


def _loose(tree: exp.Expr) -> str | None:
    """A ``~`` or ``@`` in a division with no parentheses around it. sqlglot reads ``a / ~b + 1`` as
    ``(a / ~b) + 1``, and PostgreSQL as ``a / ~(b + 1)``, as DuckDB does for ``~``, so a 1 beside b
    would regroup it. A function such as POWER(~b, 2) has parentheses of its own."""
    for sign in tree.find_all(exp.BitwiseNot, exp.Parameter):
        node = sign.parent
        while isinstance(node, exp.Binary | exp.Neg) and not isinstance(node, exp.Div | exp.Func):
            node = node.parent
        if isinstance(node, exp.Div):
            text = sign.sql(comments=False)
            return (
                f"{sql_of(node, comments=False)} has {text} in a division, and an engine can "
                f"read more than that after its sign; write ({text})"
            )
    return None


def _with_fractions(tree: exp.Expr) -> exp.Expr:
    """The expression with ``a / b`` as ``a / (SIGN(1) * b)``. In a layer a division keeps its
    fraction, and PostgreSQL drops it between two whole numbers. SIGN(1) is 1 in double precision
    there, so it divides in that, as the layer does; in NUMERIC, FLOOR(1 / 1.0 / 3 * 3) is 0 where
    the layer has 1. On DuckDB SIGN(1) is the smallest whole number and leaves a number its type
    (but UHUGEINT), so the division runs in the precision that it has in the layer. The 1 stands
    beside the divisor: beside the dividend of ``a / SIGN(1) / b`` it would make a double of a whole
    number that DuckDB divides by a REAL in single precision. Only a number in quotes has it before
    the slash, ``a * SIGN(1) / '2.5'``: it has no type of its own, and DuckDB would read it as the
    whole number that SIGN(1) is. ``DIV`` is another node, which this leaves alone."""
    tree = tree.copy()
    found = list(tree.find_all(exp.Div, exp.SafeDivide))
    for node in [n for n in found if not _keeps_its_text(n.this, n.expression)]:
        one, a, b = sqlglot.parse_one(ONE), node.this, node.expression
        # nothing has closed an argument of SAFE_DIVIDE
        if _quoted(b):
            safe = isinstance(node, exp.SafeDivide) and isinstance(a, exp.Binary)
            node.set("this", exp.Mul(this=exp.Paren(this=a) if safe else a, expression=one))
        else:
            by = exp.Paren(this=b) if isinstance(b, exp.Binary) else b
            node.set("expression", exp.Paren(this=exp.Mul(this=one, expression=by)))
    return tree


def _divisor(tokens: list[Token], slash: int) -> tuple[int, int]:
    """Where the text of the divisor after a slash starts and ends."""
    first = last = slash + 1
    while tokens[last].token_type in (TokenType.DASH, TokenType.PLUS):
        last += 1  # a sign
    depth = 0
    for at in range(last, len(tokens)):
        kind = tokens[at].token_type
        if tokens[at - 1].token_type != TokenType.DOT:  # a field may have the name of a keyword
            if depth == 0 and kind in AFTER_A_DIVISOR | CLOSES:
                break
            depth += (kind in OPENS) - (kind in CLOSES)
        last = at
    return tokens[first].start, tokens[last].end + 1


def _text_with_fractions(text: str) -> str | None:
    """``_with_fractions`` in the text as it is written, or None where the end of a divisor is not
    found. A filter goes into the file unparsed, and what sqlglot makes of its other parts is not
    sure to run where the filter did."""
    tokens = sqlglot.tokenize(text)
    slashes = [i for i, token in enumerate(tokens) if token.token_type == TokenType.SLASH]
    ends = [_divisor(tokens, i) for i in slashes]
    mark = "one"
    while mark in text.lower():  # no name in the text may be a mark
        mark += "_"

    def written(ones: dict[int, str], quoted: Set[int] = frozenset()) -> str:
        added = [(ends[i][0], 1, f"({one} * ") for i, one in ones.items()]
        added += [(ends[i][1], 0, ")") for i in ones]
        added += [(tokens[slashes[i]].start, 0, f"* {ONE} ") for i in quoted]
        parts, start = [], 0
        for at, _, what in sorted(added):
            parts += [text[start:at], what]
            start = at
        return "".join([*parts, text[start:]])

    # a mark in place of each 1 shows which division of the tree it stands in
    try:
        marked = written({i: f"{mark}{i}" for i in range(len(slashes))})
        tree = joins.with_columns(marked, sqlglot.parse_one(marked), always=True)
    except ParseError:
        return None
    ones, quoted = {}, set()
    for paren in list(tree.find_all(exp.Paren)):
        product, division = paren.this, paren.parent
        if not isinstance(product, exp.Mul) or not isinstance(division, exp.Div):
            continue
        if isinstance(product.this, exp.Column) and product.this.name.startswith(mark):
            at = int(product.this.name.removeprefix(mark))
            division.set("expression", product.expression)
            if _keeps_its_text(division.this, division.expression):
                continue
            if _quoted(division.expression):
                quoted.add(at)
            else:
                ones[at] = ONE
    # without the marks it is the tree of the text only where each divisor was found as it is read
    same = tree == joins.with_columns(text, sqlglot.parse_one(text), always=True)
    return written(ones, quoted) if same else None


def _condition(predicate: str) -> str:
    """The predicate with its divisions as the export writes them, or as it is where that changes
    nothing, so that it is read in one form: without its semicolon ``e.a+1 = e.b;`` would be an
    equality of two fields. ``_Refused`` when no text is sure to keep it. An equality of two
    fields stays as it is, for its names need not be SQL, and so does a predicate that is not one
    condition, which does not run in a filter."""
    read = joins.predicate(predicate)
    if not read.one or not joins.parse(predicate, "predicate").expression:
        return predicate
    if why := _no_text(sqlglot.parse_one(read.text)):
        raise _Refused(why)
    text = _text_with_fractions(read.text)
    if text is None:
        raise _Refused(NO_END)
    return predicate if text == read.text else text


def _filter(predicate: str, entity: str, name: str, fields: dict[Column, str]) -> str:
    """The predicate over the dimensions of the entity, whose semantic model has the name."""
    read = joins.predicate(_condition(predicate))
    text = read.text
    for start, end, owner, field in reversed(read.places):
        if owner != entity:
            continue
        dimension = f"{name}__{fields[name, field]}"
        text = text[:start] + "{{ Dimension('" + dimension + "') }}" + text[end:]
    return text


def _is_template(predicate: str) -> bool:
    """Whether dbt would read a part of the condition as Jinja: the text for a filter before a
    dimension takes the place of a column. A division with no sure form leaves no such text."""
    try:
        return JINJA.search(joins.predicate(_condition(predicate)).text) is not None
    except _Refused:
        return False


def _all_of(conditions: list[str]) -> str:
    """The condition that holds where each of them does. One alone keeps its text. Of several
    each has its own parentheses, and a line break ends the comment it may close with."""
    if len(conditions) == 1:
        return conditions[0]
    return " AND ".join(f"({c}\n)" if "--" in c else f"({c})" for c in conditions)


@dataclass(frozen=True)
class _Join:
    """A join of the layer that is one equality of two fields, read towards the end where a row
    of the other meets one row (``one_to_many`` is read from its target). ``ref`` is its name in
    the layer, and ``fact`` the key of its relationship, by which the model speaks of it."""

    ref: str
    fact: str
    rel: Relationship
    many: Column
    one: Column


@dataclass(frozen=True)
class _Table:
    """The dbt model through which the layer reads an entity, where it is not that of the entity:
    its name, its text, what it ``keeps`` and the current-row rule it applies. ``conditions``
    holds the conditions of the rule as a join writes them. ``picked`` stands where the text makes
    the join that picks the rows (D-069)."""

    name: str
    text: str
    keeps: str
    rule: str | None = None
    conditions: frozenset[str] = frozenset()
    picked: "_Picked | None" = None


@dataclass(frozen=True)
class _Picked:
    """The join ``fact`` that a dbt model makes: ``key`` is the column that holds, in each row,
    the key ``of`` the row that found it, and ``text`` reads that key in the file. It holds a value
    once where each probe of ``needs``, a kind and a fact, finds that: a key that repeats is no
    fault of the join, and ``fan_out`` does not see it."""

    fact: str
    key: str
    of: Column
    text: str
    needs: tuple[tuple[str, str], ...]


def _as_sql(columns: tuple[Column, ...], condition: exp.Expr) -> tuple[Column, ...]:
    """The two sides of a condition that stands in the join as SQL, each with the name it has. It
    only adds the names: whether the columns are fields of the layer is the caller's to say."""
    sides = (condition.this, condition.expression) if isinstance(condition, exp.EQ) else (None,) * 2
    found = []
    for (entity, text), side in zip(columns, sides, strict=True):
        field = _Sql(text)
        field.name = side.name if isinstance(side, exp.Column) else None
        found.append((entity, field))
    return tuple(found)


def _equality(
    whole: Model, model: Model, ref: str, read: dict[str, _Table]
) -> tuple[Column, ...] | None:
    """The two fields a join compares where it is one equality, else None. A condition beside it
    that the dbt model of an end applies says nothing more, so it is left out. A join that a dbt
    model makes is the equality of the key in that model. Only the join of ``whole``, as its file
    has it, says whether its sides are names or SQL: under the name of a role an expression can
    look like the equality form."""
    _, rel = model.relationships[ref]
    if not isinstance(rel.join, str):
        return None
    if (table := read.get(rel.targets[0])) is not None and table.picked is not None:
        return table.picked.of, (rel.targets[0], table.picked.key)
    parsed = joins.parse(rel.join)
    sql = None  # the condition that the two columns stand in, where it is SQL
    if parsed.expression:
        held = {condition for table in read.values() for condition in table.conditions}
        parts = conjuncts(sqlglot.parse_one(joins.without_ending(rel.join)))
        if rest := [part for part in parts if part.sql(comments=False) not in held]:
            sql = rest[0]
            if joins.comment_at_end(rel.join):  # the text could look like the equality form
                columns = joins.two_fields(rest)
                return None if columns is None else _as_sql(columns, sql)
            parsed = joins.parse(exp.and_(*rest).sql())
    else:
        written = whole.relationships[model.origin(ref)][1].join
        if isinstance(written, str) and joins.parse(written).expression:
            # a role changes the names of the entities only, and one such as ``in`` is no SQL
            sql = next(iter(conjuncts(sqlglot.parse_one(joins.without_ending(written)))))
    if parsed.expression or len(parsed.columns) != 2:
        return None
    return parsed.columns if sql is None else _as_sql(parsed.columns, sql)


def _joins(
    whole: Model, model: Model, layer: Layer, read: dict[str, _Table], out: Export
) -> list[_Join]:
    found = []
    for ref in layer.join_names:
        entity, rel = model.relationships[ref]
        columns = _equality(whole, model, ref, read)
        if columns is None:
            out.warnings.append(f"join {ref}: not a single-field equality; not exported")
            continue
        if rel.targets[0] == entity.id:
            out.warnings.append(f"join {ref}: joins the entity to itself; not exported")
            continue
        outside = {e for e, _ in columns} - {e.entity for e in layer.entities}
        if outside:
            what = f"{', '.join(sorted(outside))} is not in the layer; not exported"
            out.warnings.append(f"join {ref}: {what}")
            continue
        ends = sorted(columns, key=lambda column: column[0] != entity.id)
        many, one = reversed(ends) if rel.cardinality == "one_to_many" else ends
        found.append(_Join(ref, model.origin(ref), rel, many, one))
    return found


def _see(model: Model, ref: str) -> str:
    """The findings about a relationship that are not resolved."""
    about = [f for f in model.findings.values() if model.origin(ref) in (f.about or [])]
    ids = sorted(f.id for f in about if f.status != "resolved")
    return f", see {', '.join(ids)}" if ids else ""


def _measured(model: Model, kind: str, fact: str) -> list[str]:
    """What the probes of a kind found about a fact where a result is out of range, read as
    ``fact status`` reads it: the record that speaks for the probe as it is now."""
    treat = bool(model.config and model.config.treat_synthetic_as_representative)
    found = []
    for probe in model.probes.values():
        if (probe.probe_kind, probe.fact) != (kind, model.origin(fact)):
            continue
        records = [r for r in model.evidence.values() if r.probe == probe.id]
        record = probes.speaks(probes.results_of(probe, records, treat), treat)
        if record is None or record.measurement is None:
            continue
        measurement = dict(record.measurement)
        if intake.in_range(probe, measurement) is False:
            what = ", ".join(f"{k} {measurement.get(k)}" for k in probe.expected or {})
            found.append(f"probe {probe.id} measured {what}{_see(model, fact)}")
    return found


def _key(fields: list[str]) -> str:
    return " || '|' || ".join(fields)


def _one_text(columns: list[str], dialect: str | None) -> str:
    """The value of one column, or those of several as a text that no other values give. A bar in a
    value is doubled, so the one bar before a comma ends a value: ``_key`` gives one text for
    ``a, b|c`` and ``a|b, c``, and here two rows would each find what the other found."""
    if len(columns) == 1:
        return columns[0]
    text = exp.DataType.build("text").sql(dialect)
    return " || '|,' || ".join(f"replace(cast({c} as {text}), '|', '||')" for c in columns)


def _several(entity: Entity) -> str | None:
    """Why the table of an entity may hold several rows for one thing."""
    keys = entity.keys
    if keys.versions == "none" or (keys.versions is None and keys.current_row_rule is None):
        return None
    if keys.versions is None:
        return "keys.current_row_rule picks one of its rows"
    return f"keys.versions: {keys.versions}"


def _thing(entity: Entity) -> list[str] | None:
    """The key that names the thing, which the ``current_row_ties`` probe groups by. None where
    ``keys.unique`` has several keys and ``version_of`` is absent: their order says nothing."""
    keys = entity.keys
    if keys.version_of is None and len(keys.unique or []) > 1:
        return None
    return keys.version_of or (keys.unique or [keys.primary])[0]


def _others(entity: Entity) -> list[Column]:
    """The other fields that ``keys.unique`` lists. In a table with several rows for one thing
    such a field may be a key of the row, or another key of the thing, which repeats as well.
    The primary key is not among them: ``key_duplicates`` tests it on the whole table."""
    keys = [k for k in entity.keys.unique or [] if k not in (entity.keys.primary, _thing(entity))]
    return [(entity.id, k[0]) for k in keys if len(k) == 1]


def _otherwise(entity: Entity, field: str) -> str | None:
    """What to state in the model when the field does not repeat."""
    if entity.keys.versions is None:
        return f"when the table holds one row per {field}, state keys.versions: none"
    if _thing(entity) is None:
        return "keys.unique has several keys, so state the key of the thing, keys.version_of"
    if not entity.keys.version_of:
        return f"when {field} is not the key of the thing, state keys.version_of"
    return None


def _same_probe(model: Model, entity: Entity, kind: str, fact: str) -> bool:
    """Whether the model holds the probe of a fact of the entity as ``fact probe generate``
    writes it now. One written before may have tested another key, rule or join."""
    dialect = source_dialect(model, entity.id)
    if entity.source is None or dialect is None:
        return False
    ends = {t for rel in entity.relationships for t in rel.targets} & model.entities.keys()
    near = {e: model.entities[e] for e in sorted({entity.id, *ends})}
    docs, _ = probes.generate(near, model.sources, {entity.source: dialect}, known=model.entities)
    now = [
        sqlglot.parse_one(d["sql"], dialect=dialect)
        for d in docs
        if (d["probe_kind"], d["fact"]) == (kind, fact)
    ]
    held = [p for p in model.probes.values() if (p.probe_kind, p.fact) == (kind, fact)]
    return any(sqlglot.parse_one(p.sql, dialect=p.dialect) in now for p in held)


def _rules(whole: Model, model: Model, layer: Layer) -> dict[str, str]:
    """The word ``fact status`` has for the current-row rule of each entity the layer reads by
    one: ``measured``, ``out of range``, ``not run`` or another. What it calls ``measured`` counts
    only for the rule the layer states and for the probe as it is written now. The rule and its
    probe belong to the entity, so ``whole``, the model as its files are, answers for each role."""
    (found,) = [m for m in status.measurement(whole) if m.id == layer.id]
    measures = {e.id: e.measure for e in found.elements if e.kind == "current row rule"}
    said = {}
    for item in layer.entities:
        entity = whole.entities[model.origin(item.entity)]
        if not item.read_by_rule or entity.id not in measures:
            continue
        said[item.entity] = measures[entity.id]
        if measures[entity.id] != "measured":
            continue
        if item.current_row_rule not in (None, entity.keys.current_row_rule):
            said[item.entity] = "the layer states another rule than the entity"
        elif not _same_probe(whole, entity, "current_row_ties", entity.id):
            said[item.entity] = "measured by an older probe, run fact probe generate"
    return said


@dataclass
class _Doubt:
    """Why a field that ``keys.unique`` lists may hold a value more than once, and whether a
    measured count of its values ends the doubt. ``probes`` are those that end it together."""

    reasons: list[str]
    countable: bool = False
    probes: str = ""


def _missing(whole: Model, picked: _Picked) -> str:
    """The probes of a join in a dbt model with no result that ``fact status`` calls ``measured``
    for the probe as it is written now."""
    return " and ".join(
        f"the {kind} probe of {fact}"
        for kind, fact in picked.needs
        if fact not in status.measured(whole, kind)
        or not _same_probe(whole, whole.entities[fact.partition(".")[0]], kind, fact)
    )


def _repeating(
    whole: Model,
    model: Model,
    layer: Layer,
    tables: dict[str, _Table],
    links: list[_Join],
    rules: dict[str, str],
) -> tuple[dict[Column, list[str]], dict[Column, _Doubt]]:
    """Each column the model says holds a value more than once, with every reason, and each that
    may. The reasons speak of the whole table. The measured rule of an entity outweighs them for
    the key of the thing, which its probe tests. It also ends a doubt about another key, and so
    does the measured ``fan_out`` of a join to that key. No result ends a doubt where the model
    does not name the thing, or where the rule is known to leave several rows for one. The key in a
    dbt model that makes the join is in doubt until its probes are measured: the cardinality is a
    statement, and nothing else of the entity speaks of that key (D-069)."""
    known: dict[Column, list[str]] = {}
    doubted: dict[Column, _Doubt] = {}
    entities = [(model.entities[e.entity], e.picked_by_join) for e in layer.entities]
    for entity, picked in entities:
        if (table := tables.get(entity.id)) is not None and table.picked is not None:
            if missing := _missing(whole, table.picked):
                reason = f"{missing} {'are' if ' and ' in missing else 'is'} not measured"
                doubted[entity.id, table.picked.key] = _Doubt([reason], probes=missing)
            continue
        keys, thing, why = entity.keys, _thing(entity), _several(entity)
        ties = _measured(model, "current_row_ties", entity.id)
        if keys.expected is not None and keys.primary:
            expected = f"keys.expected.duplicate_keys: {keys.expected.duplicate_keys}"
            known[entity.id, _key(keys.primary)] = [expected]
        if thing is not None:
            reasons = [why] if why and (keys.version_of or thing != keys.primary) else []
            if reasons or ties:
                known.setdefault((entity.id, _key(thing)), []).extend([*reasons, *ties])
        # with a thing and a join that picks the rows, the model says what the join finds
        if (why and not (picked and thing)) or (ties and not thing):
            for column in _others(entity):
                reasons = [*([why] if why else []), *ties]
                doubted[column] = _Doubt(reasons, countable=thing is not None and not ties)
    for link in links:
        reasons, columns = [], [link.one]
        if link.rel.cardinality != "one_to_many":  # an older probe of one counts the many end
            reasons += _measured(model, "fan_out", link.ref)
        if (rows := link.rel.rows_with_more_than_one) is not None:
            reasons.append(f"{link.fact} states expected.repeated_rows: {rows}")
        if link.rel.cardinality == "many_to_many":
            reasons.append(f"{link.fact} is many_to_many{_see(model, link.ref)}")
            columns.append(link.many)
        for column in columns if reasons else []:
            known.setdefault(column, []).extend(reasons)
    for entity, _ in entities:
        thing = _thing(entity)
        if thing is not None and rules.get(entity.id) == "measured":
            known.pop((entity.id, _key(thing)), None)
            for column in _others(entity):
                doubted.pop(column, None)
    counted = status.measured(whole, "fan_out") if doubted else set()
    for link in links:
        if link.one in doubted and doubted[link.one].countable and link.fact in counted:
            source, _ = whole.relationships[link.fact]
            if _same_probe(whole, source, "fan_out", link.fact):
                del doubted[link.one]
    return known, doubted


class _Ends:
    """The MetricFlow entities of each semantic model of the layer (D-058). A join is a pair of
    entities of one name, and a name belongs to one column. The many end is ``foreign``. The
    other end is ``primary`` on the key of the entity and ``unique`` on another field that is a
    key by ``keys.unique``. It is ``foreign``, with a note, on a column the model says repeats
    or may repeat or that no key declares, and for a join of unknown cardinality, which has a
    name of its own so that it takes nothing from the other joins to a key. ``ids`` holds the
    name of each entity."""

    def __init__(
        self,
        whole: Model,
        model: Model,
        layer: Layer,
        tables: dict[str, _Table],
        ids: dict[str, str],
        out: Export,
    ) -> None:
        self.origin = model.origin
        self.tables = tables
        self.ids = ids
        self.out = out
        self.entities = {e.entity: model.entities[e.entity] for e in layer.entities}
        self.found: dict[str, list[dict[str, str]]] = {e: [] for e in self.entities}
        links = _joins(whole, model, layer, tables, out)
        self.rules = _rules(whole, model, layer)
        self.known, self.doubted = _repeating(whole, model, layer, tables, links, self.rules)
        measures = layer.measures or []
        self.taken = {*ids.values()} | {_name(m.id) for m in measures}
        self.taken |= {_name(f.address) for e in self.entities.values() for f in e.fields}
        self.taken |= {_period(m.time.field) for m in measures if m.time is not None}
        self.names: dict[tuple[Column, bool], str] = {}
        for entity_id, entity in self.entities.items():
            if entity.keys.primary:
                column = (entity_id, _key(entity.keys.primary))
                self.names[column, False] = ids[entity_id]
                repeats = column in self.known or column in self.doubted
                kind = "foreign" if repeats else "primary"
                self._add(column, ids[entity_id], kind)
        readers: dict[tuple[Column, bool], list[_Join]] = {
            (column, False): [] for column in self.known if (column, False) in self.names
        }
        for link in links:
            if (end := self._link(link)) is not None:
                readers.setdefault(end, []).append(link)
        for (column, unknown), read in readers.items():
            self._note(column, unknown, read)

    def _declared(self, column: Column) -> bool:
        """Whether a key of the entity is this one field."""
        keys = self.entities[column[0]].keys
        return [column[1]] in [keys.primary, keys.version_of, *(keys.unique or [])]

    def _add(self, column: Column, name: str, kind: str) -> bool:
        """False when the semantic model holds the name for another field already."""
        found = self.found[column[0]]
        held = next((e for e in found if e["name"] == name), None)
        if held is None:
            found.append({"name": name, "type": kind, "expr": column[1]})
        elif held["expr"] == column[1] and isinstance(column[1], _Sql):
            held["expr"] = column[1]  # one entity for both texts, and it reads the field of the SQL
        return held is None or held["expr"] == column[1]

    def _link(self, link: _Join) -> tuple[Column, bool] | None:
        """The end the join is written to; None when it is left out."""
        one = link.one
        safe = one not in self.known and one not in self.doubted and self._declared(one)
        unknown = safe and link.rel.cardinality == "unknown"
        name = self._named(one, unknown)
        if not self._add(link.many, name, "foreign"):
            what = f"{link.many[0]} already joins {one[0]} by another field; not exported"
            self.out.warnings.append(f"join {link.ref}: {what}")
            return None
        self._add(one, name, "unique" if safe and not unknown else "foreign")
        return one, unknown

    def _named(self, column: Column, unknown: bool) -> str:
        """The name of the joins to a column. No entity, field, measure or join to another
        column of the layer has it: MetricFlow joins two entities of one name."""
        if (column, unknown) not in self.names:
            name = f"{self.ids[column[0]]}_{_name(column[1])}" + ("_unknown" if unknown else "")
            if not _allowed(name):
                name = _folded(name)
            while name in self.taken:
                name += "_key"
            self.taken.add(name)
            self.names[column, unknown] = name
        return self.names[column, unknown]

    def _note(self, column: Column, unknown: bool, links: list[_Join]) -> None:
        entity_id, field = column
        entity, said = self.entities[entity_id], self.rules.get(entity_id)
        refs = ", ".join(sorted({link.fact for link in links}))
        table = self.tables.get(entity_id)
        remedy = f"model a table with one row per {field}, join to it"
        if table is not None and table.picked is not None:
            remedy = f"write {table.picked.fact} so that it finds one row at most, measure it"
        if column in self.known:
            reasons = "; ".join(sorted(set(self.known[column])))
            because = f"the model knows that it repeats ({reasons})"
        elif column in self.doubted:
            doubt = self.doubted[column]
            because = f"it may repeat ({'; '.join(sorted(set(doubt.reasons)))})"
            counted = {n.fact for n in links if n.rel.cardinality in ("many_to_one", "one_to_one")}
            if doubt.countable and counted:
                probe = f"the fan_out probe of {' or '.join(sorted(counted))}"
                remedy = f"take in a result of {probe}, which tests that it holds a value once,"
            if doubt.probes:
                remedy = f"take in a result of {doubt.probes}"
        elif unknown:
            because = f"the model does not say that it holds a value once ({refs} is unknown)"
            remedy = f"measure it, state the cardinality of {refs}"
        elif not self._declared(column):
            because = f"no key of {self.origin(entity_id)} says that it holds a value once"
            remedy = f"add {field} to keys.unique once that is measured"
        else:
            return
        text = (
            f"entity {entity_id}: {field} has type foreign on purpose, not primary or unique: "
            f"{because}"
        )
        if links:
            readers = " or ".join(sorted({link.many[0] for link in links}))
            text += (
                f". MetricFlow refuses a query that reads another field of {entity_id} through "
                f"{readers}; for that, {remedy} and export again"
            )
            thing = _thing(entity)
            tested = column in self.doubted or (column in self.known and thing == [field])
            if tested and thing is not None and said not in (None, "out of range"):
                text += (
                    "; or take in a result of the current_row_ties probe of "
                    f"{self.origin(entity_id)}, which tests that the current-row rule leaves one "
                    f"row per {', '.join(thing)} "
                    f"(now: {said})"
                )
            why = _several(entity)
            alone = why is not None and self.known.get(column) == [why]
            unnamed = why is not None and thing is None and column in _others(entity)
            if (alone or unnamed) and (otherwise := _otherwise(entity, field)):
                text += f"; {otherwise}"
        self.out.warnings.append(text)
        name = self.names[column, unknown]
        (end,) = [e for e in self.found[entity_id] if e["name"] == name]
        end["description"] = f"Foreign on purpose: {because}."


class _Refused(ValueError):
    """Why a current-row rule or a formula has no form in dbt that is sure to keep its meaning."""


def _outside(node: exp.Expr) -> bool:
    return node.find_ancestor(exp.Query) is None


def _beside(query: exp.Expr, select: exp.Select) -> bool:
    """Whether a query stands in the FROM or the WITH of another, where the tables of that one
    are seen by some engines and not by others. A LATERAL sees them."""
    node, beside = query, False
    while node is not select and node.parent is not None:
        if isinstance(node, exp.Lateral):
            return False
        in_from = isinstance(node.parent, exp.From) or (
            isinstance(node.parent, exp.Join) and node.arg_key == "this"
        )
        beside = beside or in_from or isinstance(node.parent, exp.With)
        node = node.parent
    return beside


def _in_a_subquery(column: exp.Column, name: str) -> bool:
    """Whether the owner of a column is a table of a subquery around it, nearest first, and so
    not the row the rule speaks of."""
    node: exp.Expr = column
    while (select := node.find_ancestor(exp.Select)) is not None:
        for table in select.find_all(exp.Table, exp.DerivedTable):
            if table.find_ancestor(exp.Select) is not select:
                continue
            if name in {n.lower() for n in (table.alias_or_name, *table.alias_column_names)}:
                if node is not column and _beside(node, select):
                    raise _Refused(f"it reads {name} in a subquery beside a table of that name")
                return True
        node = select
    return False


def _where(model: Model, entity: Entity, rule: str) -> tuple[str, str]:
    """The alias of the table and the condition of the dbt model that holds the rows of a rule.
    The condition is the rule as it is written, in the SQL of the source; only the name of a
    table that a subquery of it reads gives way to the dbt model of its entity. That name stays
    as the alias of the model, which would go by the ID of the entity and so could take the place
    of the row the rule speaks of."""
    dialect = source_dialect(model, entity.id)
    text = rule.strip().rstrip(";").rstrip()
    if JINJA.search(text):
        raise _Refused("dbt would read its braces as Jinja")
    try:
        tree = sqlglot.condition(text, dialect=dialect)
    except sqlglot.errors.SqlglotError as error:
        raise _Refused("it does not read as a condition") from error
    if isinstance(tree, exp.Block):
        raise _Refused("it holds several statements")
    columns = list(tree.find_all(exp.Column))
    if not columns:
        raise _Refused("it names no column")
    if any(_outside(n) for n in tree.find_all(exp.Window, exp.AggFunc)):
        raise _Refused("it needs several rows, and a condition reads one")
    if tree.find(exp.Placeholder, exp.Parameter):
        raise _Refused("it has a parameter")
    near = [e for e in model.entities.values() if e.source == entity.source]
    ids = {e.physical_name.lower(): e.id for e in [*near, entity]}
    given = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    if held := sorted(given & {name.rpartition(".")[2] for name in ids}):
        raise _Refused(f"its WITH gives the name of the table {held[0]} to another result")
    own = {}  # the names the rule gives its table
    for column in columns:
        owner = column.parts[0]
        name = owner.name.lower()
        if len(column.parts) == 1 or _in_a_subquery(column, name):
            continue
        if name in (entity.id, entity.physical_name.rpartition(".")[2].lower()):
            own[name] = " " + owner.sql(dialect)
        elif name not in {f.name.lower() for f in entity.fields}:  # a path of a nested field
            raise _Refused(f"it reads {owner.name}, which is not {entity.id}")
    if len(own) > 1:
        raise _Refused(f"it gives its table two names, {' and '.join(sorted(own))}")
    tables = [t for t in tree.find_all(exp.Table) if t.db or t.name.lower() not in given]
    for table in sorted(tables, key=lambda t: t.parts[0].meta.get("start", 0), reverse=True):
        read = ids.get(".".join(p.name for p in table.parts).lower())
        if read is None or not isinstance(table.this, exp.Identifier):  # else a function
            raise _Refused(f"it reads the table {table.sql(dialect)}, which is no entity here")
        start, end = table.parts[0].meta["start"], table.this.meta["end"] + 1
        if not table.alias and table.args.get("when"):  # AT (...) stands before the alias
            raise _Refused(NO_ALIAS)
        alias = "" if table.alias else " " + table.this.sql(dialect)
        text = text[:start] + "{{ ref('" + read + "') }}" + alias + text[end:]
        if alias:
            table.set("alias", exp.TableAlias(this=table.this.copy()))
        table.set("this", exp.to_identifier(f"ref_{read}"))
        table.set("db", None)
        table.set("catalog", None)
    if not _reads_as(REF.sub(r"ref_\1", text), tree, dialect):
        raise _Refused(NO_ALIAS)
    return "".join(own.values()), text


def _reads_as(text: str, tree: exp.Expr, dialect: str | None) -> bool:
    try:
        return sqlglot.condition(text, dialect=dialect) == tree
    except sqlglot.errors.SqlglotError:
        return False


def _conditions(entity: Entity, name: str, rule: str) -> frozenset[str]:
    """The conditions of a current-row rule as a join writes them, over the name the layer reads
    the entity by. One that a join cannot repeat, such as a nested field, is left out."""
    try:
        parts = list(conjuncts(sqlglot.parse_one(rule)))
    except sqlglot.errors.SqlglotError:
        return frozenset()
    own = {"", entity.id, entity.physical_name.rpartition(".")[2]}
    found = set()
    for part in parts:
        columns = list(part.find_all(exp.Column))
        if any(column.table not in own for column in columns):
            continue
        for column in columns:
            column.set("table", exp.to_identifier(name))
        found.add(part.sql(comments=False))
    return frozenset(found)


def _file(name: str, whole: Model, read: dict[str, _Table]) -> str:
    """The name of a dbt model that no entity and no other dbt model of the export has."""
    while name in whole.entities or name in {table.name for table in read.values()}:
        name += "_rows"
    return name


def _tables(
    whole: Model, model: Model, layer: Layer, asked: Layer, out: Export
) -> tuple[Model, Layer, dict[str, _Table]]:
    """The dbt model of each entity the layer reads by a current-row rule, in a role or through a
    join that picks its rows and that MetricFlow cannot make; dbt takes one semantic model for a
    dbt model, and two roles are two of them. An entity whose rows dbt cannot hold leaves the
    layer with its joins and measures: a number that reads it would count other rows than the
    layer says. ``asked`` is the layer as its file is. In the model that is returned the key of an
    entity is that of its dbt model."""
    read: dict[str, _Table] = {}
    refused: dict[str, str] = {}
    in_role = {e.role for e in asked.entities if e.role}
    for item in layer.entities:
        name, entity = item.entity, whole.entities[model.origin(item.entity)]
        # the gate holds a layer to the rule of the entity
        rule = (
            (item.current_row_rule or entity.keys.current_row_rule) if item.read_by_rule else None
        )
        if rule is None and name not in in_role:
            continue
        alias = where = ""
        if rule is not None:
            try:
                alias, condition = _where(whole, entity, rule)
            except _Refused as why:
                refused[name] = (
                    f"its current-row rule has no sure form in dbt, because {why}; write the rule "
                    f"as an SQL condition on one row of {entity.id}, or model a view that holds "
                    "its current rows"
                )
                continue
            where = f"where {condition}\n"
        file = _file(name if name in in_role else f"{entity.id}_current", whole, read)
        text = "select *\nfrom {{ ref('" + entity.id + "') }}" + f"{alias}\n{where}"
        said = _conditions(entity, name, rule) if rule is not None and in_role else frozenset()
        keeps = "every row" if rule is None else "the rows of the current-row rule"
        read[name] = _Table(file, text, keeps, rule, said)
    model = _pick(whole, model, layer, read, refused)
    ends = {ref: model.relationships[ref] for ref in layer.join_names}
    lost = [ref for ref, (one, rel) in ends.items() if {one.id, *rel.targets} & refused.keys()]
    for name, reason in refused.items():
        with_it = [
            f"join {r}" for r in sorted(lost) if name in {ends[r][0].id, *ends[r][1].targets}
        ]
        with_it += [f"measure {m.id}" for m in layer.measures or [] if m.grain.entity == name]
        with_it += [f"concept {c.id}" for c in layer.concepts or [] if name in _reads(c)]
        what = f"not exported, with {', '.join(with_it)}" if with_it else "not exported"
        out.left_out.append(f"entity {name}: {what}: {reason}")
    out.warnings += out.left_out
    kept = {
        "entities": [e for e in layer.entities if e.entity not in refused],
        "joins": [ref for ref in layer.join_names if ref not in lost],
        "measures": [m for m in layer.measures or [] if m.grain.entity not in refused],
    }
    return model, layer.model_copy(update=kept), read


def _pick(
    whole: Model, model: Model, layer: Layer, read: dict[str, _Table], refused: dict[str, str]
) -> Model:
    """Add to ``read`` the dbt model of each entity whose rows a join picks where MetricFlow cannot
    make that join, and to ``refused`` why there is none. The model comes back with the key that
    each of them has there."""
    picked = {
        item.entity: fan_out.joins_to(model, layer, item.entity)
        for item in layer.entities
        if item.picked_by_join
    }
    while picked:
        # a join from an entity that a join picks reads the rows picked, so that one goes first
        waits = {n: {model.relationships[r][0].id for r in by} for n, by in picked.items()}
        free = [name for name, sources in waits.items() if not sources & picked.keys()]
        name, passed = next(iter(free or picked)), set[str]()
        while not free and name not in passed:  # each waits, so the way back ends in a circle
            passed.add(name)
            name = min(waits[name] & picked.keys())
        by = picked.pop(name)
        if len(by) == 1 and _equality(whole, model, by[0], read) is not None:
            continue
        try:
            if not free and len(by) == 1:
                raise _Refused(f"{by[0]} comes from an entity whose rows are picked from {name}")
            table, key = _made(whole, model, layer, name, by, read, refused)
        except _Refused as why:
            refused[name] = str(why)
            continue
        read[name] = table
        keyed = model.entities[name].model_copy(update={"keys": Keys(primary=[key])})
        model = replace(model, entities={**model.entities, name: keyed})
    return model


def _made(
    whole: Model,
    model: Model,
    layer: Layer,
    name: str,
    by: list[str],
    read: dict[str, _Table],
    refused: dict[str, str],
) -> tuple[_Table, str]:
    """The dbt model of an entity whose rows a join picks, with that join made in it (D-069), and
    its key: the rows the join finds, each with the key of the row that found it. The join is
    written as the ``fan_out`` probe writes it, because that probe says whether a row finds one at
    most."""
    if not by:
        raise _Refused("no join of the layer picks its rows; add the one that does")
    if len(by) > 1:
        raise _Refused(f"{' and '.join(by)} pick its rows; leave one of them in the layer")
    (ref,) = by
    source, rel = model.relationships[ref]
    entity, keys, first = whole.entities[model.origin(name)], source.keys, read.get(source.id)
    carried = first.picked if first else None
    twice = [] if carried else _measured(model, "key_duplicates", source.id)
    assert isinstance(rel.join, str)  # layer_of refuses a layer with a set of targets
    if rel.cardinality not in ("many_to_one", "one_to_one"):
        raise _Refused(f"{ref} is {rel.cardinality}, and a join that picks rows finds one at most")
    if source.id not in {item.entity for item in layer.entities} - refused.keys():
        raise _Refused(f"{ref} picks its rows, and {source.id} is not exported")
    if source.source != entity.source:
        raise _Refused(f"{ref} picks its rows from another source than that of {source.id}")
    if not keys.primary or keys.expected is not None or twice:
        why = f"no key of {source.id} names one row of it{f' ({twice[0]})' if twice else ''}"
        raise _Refused(f"{ref} picks its rows, and {why}")
    parsed = joins.parse(rel.join)
    dialect = source_dialect(whole, entity.id)
    near, far = (exp.to_identifier(n, quoted=True).sql(dialect) for n in (source.id, name))
    if carried:
        value = f"{near}.{carried.key}"
    else:
        columns = [build.column(source.id, field) for field in keys.primary]
        value = _one_text([column.sql(dialect, identify=True) for column in columns], dialect)
    if parsed.expression:
        condition = joins.condition(rel.join, source.id, name, source.id, name)
        if condition.find(exp.Xor) and probes.groups_join_xor(
            rel, model.origin(source.id), entity.id, dialect
        ):
            group_join_xor(joins.parts(rel.join, source.id, name), condition)
    else:
        sides = [build.column(end, field) for end, field in parsed.columns]
        equal = zip(sides[::2], sides[1::2], strict=True)
        condition = exp.and_(*(exp.EQ(this=a, expression=b) for a, b in equal))
    on = sql_of(condition, dialect, identify=True)
    if JINJA.search(value + on):
        raise _Refused(f"{ref} picks its rows, and dbt would read its braces as Jinja")
    key, fields = f"key_of_{_name(source.id)}", {f.name.lower() for f in entity.fields}
    while key in fields:
        key += "_2"
    file = read[name].name if name in read else _file(f"{entity.id}_at_{source.id}", whole, read)
    text = (
        f"select {value} as {key}, {far}.*\n"
        f"from {{{{ ref('{first.name if first else source.id}') }}}} {near}\n"
        f"join {{{{ ref('{entity.id}') }}}} {far}\n  on {on}\n"
    )
    fact, of = model.origin(ref), (source.id, _one_text(keys.primary, dialect))
    written = _one_text([_column(model, source.id, field) for field in keys.primary], dialect)
    keeps = f"the row that {fact} finds for each row of {source.id}"
    before = carried.needs if carried else (("key_duplicates", model.origin(source.id)),)
    made = _Picked(fact, key, of, written, (*before, ("fan_out", fact)))
    return _Table(file, text, keeps, picked=made), key


def _reads(concept: Concept) -> set[str]:
    """The entities whose fields a concept reads."""
    fields = [*([concept.field] if concept.field else []), *(concept.distinct or [])]
    found = {field.partition(".")[0] for field in fields}
    if concept.predicate:
        found |= {entity for entity, _ in joins.parse(concept.predicate, "predicate").columns}
    return found


def _period(time_field: str) -> str:
    """The name of the time dimension on a field of a layer."""
    return _name(time_field.split(".", 1)[1]) + "_period"


def _entity_names(layer: Layer, out: Export) -> dict[str, str]:
    """The name of each entity of the layer in the file. MetricFlow joins entities by name, so no
    two have one."""
    entities = [{"id": e.entity, "name": _name(e.entity)} for e in layer.entities]
    _settle(entities, "entity", "an entity", {}, out)
    return {e["id"]: e["name"] for e in entities}


def _names(models: list[dict[str, Any]], out: Export) -> dict[Column, str]:
    """Settle the names of the measures and the dimensions of a file, and return the dimension
    of each (semantic model, field). dbt refuses the whole file when a name is an entity in one
    semantic model and a measure or a dimension in any of them, or a time dimension in one and a
    categorical one in another. An entity keeps the name it has: its joins and the names of its
    dimensions in a query depend on it."""
    taken = {e["name"]: "an entity" for sm in models for e in sm["entities"]}
    _settle([m for sm in models for m in sm["measures"]], "measure", "a measure", taken, out)
    fields: dict[Column, str] = {}
    for kind in ("time", "categorical"):
        given: dict[str, str] = {}
        for sm in models:
            held = dict(taken)
            dimensions = [d for d in sm["dimensions"] if d["type"] == kind]
            _settle(dimensions, sm["name"], f"a dimension of {sm['name']}", held, out)
            if kind == "time" and "defaults" in sm:
                sm["defaults"]["agg_time_dimension"] = dimensions[0]["name"]
            given |= held
            fields |= {(sm["name"], d["expr"]): d["name"] for d in dimensions}
        taken |= given
    return fields


def _write_columns(
    models: list[dict[str, Any]], ids: dict[str, str], model: Model, tables: dict[str, _Table]
) -> None:
    """Put the text that reads the column in each ``expr`` of an entity and a dimension. Until here
    it is the field as the model names it, or the key of several, by which the export finds the
    names, the types and the notes."""
    owners = {name: entity_id for entity_id, name in ids.items()}
    picked = [table.picked for table in tables.values() if table.picked is not None]
    for sm in models:
        entity = model.entities[owners[sm["name"]]]
        keys = {p.of[1]: p.text for p in picked if p.of[0] == entity.id}
        if entity.keys.primary:
            names = [_column(model, entity.id, field) for field in entity.keys.primary]
            keys[_key(entity.keys.primary)] = _key(names)
        for element in [*sm["entities"], *sm["dimensions"]]:
            text = element["expr"]
            element["expr"] = (
                keys[text]
                if text in keys and not isinstance(text, _Sql)
                else _column(model, entity.id, text)
            )


def export(model: Model, layer_id: str) -> Export:
    return export_of(model, layer_id, lambda asked: _export(model, asked))


def _without_semicolons(layer: Layer) -> Layer:
    """The layer with each measure expression as the text before the semicolons at its end, which
    would end the statement that it becomes a part of. One of several statements stays as it is."""
    measures = [
        m.model_copy(update={"expression": joins.before_semicolons(m.expression)})
        for m in layer.measures or []
    ]
    return layer.model_copy(update={"measures": measures})


def _export(whole: Model, asked: Layer) -> Export:
    model, layer = roles.view(whole, asked)  # below, a role is an entity of its own (D-063)
    layer = _without_semicolons(layer)
    out = Export()
    vocabulary.load()
    concepts = {c.id: c for c in layer.concepts or []}
    models: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    filters: dict[str, tuple[str, list[str]]] = {}  # measure ID -> its entity and predicates
    unwritten: dict[str, dict[str, str]] = {}  # measure ID -> default filters not held, and why
    written: dict[str, dict[str, Any]] = {}  # measure ID -> the measure in the file
    stated = layer.measures or []
    out.warnings += [
        f"concept {cid}: not exported as a filter: {NO_CONCEPT}"
        for item in layer.entities
        for cid in item.default_filters or []
        if cid not in concepts
    ]
    model, layer, tables = _tables(whole, model, layer, asked, out)
    ids = _entity_names(layer, out)
    ends = _Ends(whole, model, layer, tables, ids, out).found
    for item in layer.entities:
        entity = model.entities[item.entity]
        name = ids[entity.id]
        measures: dict[str, dict[str, Any]] = {}
        sm: dict[str, Any] = {
            "name": name,
            "description": entity.meaning or entity.grain,
            "model": f"ref('{entity.id}')",
            "config": {
                "meta": {
                    "factmodel_layer": layer.id,
                    "factmodel_layer_status": layer.status,
                    "factmodel_evidence_status": status_of(model, entity.id),
                    "factmodel_physical_name": entity.physical_name,
                }
            },
            "entities": ends[entity.id],
            "dimensions": [],
            "measures": [],
        }
        if ends[entity.id] and not any(e["type"] == "primary" for e in ends[entity.id]):
            # MetricFlow names a dimension after the primary entity of its semantic model
            sm["primary_entity"] = name
        used: set[str] = set()
        for concept in concepts.values():
            if concept.field and concept.field.startswith(f"{entity.id}."):
                used.add(concept.field.split(".", 1)[1])
                if concept.values:
                    out.warnings.append(
                        f"concept {concept.id}: value vocabulary kept only in the meaning"
                    )
            if concept.predicate:
                used |= {
                    f for _, _, e, f in joins.predicate(concept.predicate).places if e == entity.id
                }
            if concept.values_table is not None and item is layer.entities[0]:
                out.warnings.append(f"concept {concept.id}: a values table has no MetricFlow form")
            if concept.distinct and any(d.startswith(f"{entity.id}.") for d in concept.distinct):
                out.warnings.append(f"concept {concept.id}: a distinct rule has no MetricFlow form")
        time_dim = None
        for measure in layer.measures or []:
            if measure.grain.entity != entity.id or measure.time is None:
                continue
            time_field = measure.time.field.split(".", 1)[1]
            declared = next((f for f in entity.fields if f.name == time_field), None)
            if declared is not None and type_class(declared.type) not in ("date", "timestamp"):
                out.warnings.append(
                    f"time dimension {entity.id}.{time_field}: type {declared.type} is not a date;"
                    " MetricFlow needs an expression that yields one"
                )
            time_dim = _period(measure.time.field)
            sm["dimensions"].append(
                {
                    "name": time_dim,
                    "type": "time",
                    "expr": measure.time.field.split(".", 1)[1],
                    "type_params": {"time_granularity": measure.time.granularity},
                }
            )
            break
        for field in sorted(used):
            sm["dimensions"].append({"name": _name(field), "type": "categorical", "expr": field})
        for measure in layer.measures or []:
            if measure.grain.entity != entity.id:
                continue
            if item.picked_by_join:
                out.warnings.append(
                    f"measure {measure.id}: its grain is {entity.id}, whose rows a join picks, and "
                    "a metric reads every row of the table; not exported"
                )
                continue
            if measure.aggregation not in AGG:
                out.warnings.append(
                    f"measure {measure.id}: aggregation {measure.aggregation} has no MetricFlow"
                    " measure (a formula or a value read at its grain); not exported"
                )
                continue
            if entities_in(measure.expression) - {entity.id}:
                out.warnings.append(f"measure {measure.id}: reads several entities; not exported")
                continue
            tree = sqlglot.parse_one(measure.expression)
            if why := _no_text(tree):
                out.warnings.append(f"measure {measure.id}: not exported: {why}")
                continue
            if why := _lost_filter(layer, measure, out):
                out.warnings.append(f"metric {measure.id}: not exported: {why}")
                continue
            meta: dict[str, Any] = {"factmodel_suppressed": measure.suppressed or "not_stated"}
            if measure.hazards:
                meta["factmodel_hazards"] = list(measure.hazards)
            measures[measure.id] = {
                "name": _name(measure.id),
                "description": measure.meaning.strip(),
                "agg": AGG[measure.aggregation],
                "expr": unqualified(_with_fractions(tree)),
                "config": {"meta": meta},
            }
            metric: dict[str, Any] = {
                "name": _name(measure.id),
                "label": measure.id,
                "description": measure.meaning.strip(),
                "type": "simple",
                "type_params": {"measure": _name(measure.id)},
            }
            for item2 in layer.entities:
                if item2.entity != entity.id:
                    continue
                for cid in item2.default_filters or []:
                    known = concepts.get(cid)  # None for one that is no concept of the layer
                    if known is not None and known.required and not known.predicate:
                        out.warnings.append(
                            f"metric {measure.id}: required concept {cid} has no fixed value;"
                            " the query must set it"
                        )
            held, unwritten[measure.id] = _held(layer, measure)
            filters[measure.id] = (entity.id, held)
            metrics.append(metric)
        if measures:
            if time_dim is None:
                out.warnings.append(
                    f"semantic model {name}: no time dimension; measures not exported"
                )
                measures = {}
            else:
                sm["measures"] = list(measures.values())
                sm["defaults"] = {"agg_time_dimension": time_dim}
        if not sm["entities"]:
            out.warnings.append(f"semantic model {name}: no primary key; not exported")
            continue
        if (table := tables.get(entity.id)) is not None:
            sm["model"] = f"ref('{table.name}')"
            meta = sm["config"]["meta"]
            if (origin := model.origin(entity.id)) != entity.id:
                meta["factmodel_role_of"] = origin
            if table.rule is not None:
                meta["factmodel_current_row_rule"] = table.rule
            out.files[f"{table.name}.sql"] = table.text
            out.warnings.append(
                f"entity {entity.id}: read through the dbt model {table.name}, which keeps "
                f"{table.keeps}; add {table.name}.sql to the project"
            )
        written |= measures
        models.append(sm)
    metrics = [m for m in metrics if m["label"] in written]
    fields = _names(models, out)
    _write_columns(models, ids, model, tables)
    for measure in layer.measures or []:
        if measure.id in written:
            _note_not_applied(layer, measure, out)
            for cid, why in unwritten[measure.id].items():
                out.warnings.append(_without(measure, cid, why))
    for metric in metrics:
        metric["type_params"]["measure"] = written[metric["label"]]["name"]
        entity_id, predicates = filters[metric["label"]]
        if predicates:
            name = ids[entity_id]
            metric["filter"] = _all_of([_filter(p, entity_id, name, fields) for p in predicates])
    taken: dict[str, str] = {}  # a metric may have the name of an entity or a measure
    _settle(metrics, "metric", "a metric", taken, out)
    derived = _derived(model, layer, {m["label"]: m["name"] for m in metrics}, out)
    _settle(derived, "metric", "a metric", taken, out)
    metrics += derived
    exported = {m["label"] for m in metrics}
    for measure in stated:
        if measure.applies is not None and measure.id not in exported:
            out.warnings.append(
                f"metric {measure.id}: the predicate of {measure.applies} is not applied, because "
                "the metric is not exported"
            )
    for hazard in layer.hazards or []:
        found = model.hazards.get(hazard)
        if found is not None:
            out.warnings.append(
                f"hazard {hazard} ({found.title}) travels only in meta of the measures that name it"
            )
    for entry in layer.untested or []:
        out.warnings.append(
            f"untested {entry.kind} {entry.id}: MetricFlow has no place for the reason (D-023); "
            "not exported"
        )
    out.files[f"{layer.id}.yml"] = dump_export_yaml({"semantic_models": models, "metrics": metrics})
    out.warnings = sorted(set(out.warnings))
    return out


# what may stand in or around an aggregate call and changes what it reads
INSIDE = (exp.Distinct, exp.Order, exp.Limit, exp.HavingMax)
AROUND = (exp.WithinGroup, exp.IgnoreNulls, exp.RespectNulls)


NO_CONCEPT = "it is no concept of the layer"


def _default_filters(layer: Layer, measure: Measure) -> list[str]:
    """The default filters of the measure's entity, or none where it keeps suppressed rows."""
    if measure.suppressed == "include":
        return []
    filters = [e.default_filters or [] for e in layer.entities if e.entity == measure.grain.entity]
    return [cid for found in filters for cid in found]


def _absent(layer: Layer, measure: Measure) -> list[str]:
    """The default filters of the measure that are no concept of the layer. The gate refuses such
    a layer, and an export does not ask the gate."""
    known = {c.id for c in layer.concepts or []}
    return [cid for cid in _default_filters(layer, measure) if cid not in known]


def _applied(layer: Layer, measure: Measure) -> list[tuple[str, str]]:
    """The default filters that the measure applies, and the concept it names under ``applies``
    (D-071), each once with its condition. A concept that ``_not_applied`` gives a reason for is
    not among them, also when it is a default filter: the note speaks for the metric. Nor is one
    of ``_absent``, which has no condition."""
    if measure.suppressed == "include":
        return []
    concepts = {c.id: c for c in layer.concepts or []}
    ids = [cid for cid in _default_filters(layer, measure) if cid in concepts]
    if measure.applies is not None:
        if _not_applied(layer, measure) is None:
            ids.append(measure.applies)
        else:
            ids = [cid for cid in ids if cid != measure.applies]
    return [(cid, p) for cid in dict.fromkeys(ids) if (p := concepts[cid].predicate)]


def _predicates(layer: Layer, measure: Measure) -> list[str]:
    """The conditions of ``_applied``."""
    return [predicate for _, predicate in _applied(layer, measure)]


def _held(layer: Layer, measure: Measure) -> tuple[list[str], dict[str, str]]:
    """The conditions of ``_applied`` that the filter of the metric holds, and the concepts whose
    condition it does not hold, each with the reason."""
    held: list[str] = []
    lost: dict[str, str] = {}
    for cid, predicate in _applied(layer, measure):
        if _is_template(predicate):
            lost[cid] = BRACES
        elif not joins.predicate(predicate).one:
            lost[cid] = NOT_ONE
        else:
            held.append(predicate)
    return held, lost


def _no_template(layer: Layer, measure: Measure) -> list[str]:
    """The conditions of ``_applied`` but for those that dbt would read as Jinja."""
    return [p for p in _predicates(layer, measure) if not _is_template(p)]


def _lost_filter(layer: Layer, measure: Measure, out: Export) -> str | None:
    """Why the measure has no metric: a filter it applies has no sure form, or is no concept of
    the layer. Without the filter the metric would count other rows. The filter gets a note of its
    own; ``_export`` writes that of a filter that is no concept."""
    lost = _absent(layer, measure)
    for cid, predicate in _applied(layer, measure):
        try:
            _condition(predicate)
        except _Refused as why:
            out.warnings.append(f"concept {cid}: not exported as a filter: {why}")
            lost.append(cid)
    if not lost:
        return None
    be = "is" if len(lost) == 1 else "are"
    return f"it applies {' and '.join(lost)}, which {be} not exported as a filter"


def _not_applied(layer: Layer, measure: Measure) -> str | None:
    """Why the filter of a metric cannot hold the concept its measure names under ``applies``, or
    None when it holds it or the measure names none. The gate refuses each of these layers, and
    an export does not ask the gate."""
    if measure.applies is None:
        return None
    concept = next((c for c in layer.concepts or [] if c.id == measure.applies), None)
    if concept is None:
        return NO_CONCEPT
    if concept.predicate is None:
        return "it has no predicate"
    if others := sorted(_reads(concept) - {measure.grain.entity}):
        return f"it reads {', '.join(others)}, and the metric reads {measure.grain.entity} alone"
    if measure.suppressed == "include":
        return "suppressed: include keeps every row"
    if JINJA.search(concept.predicate):
        return BRACES
    if not joins.predicate(concept.predicate).one:
        return NOT_ONE
    return None


def _note_not_applied(layer: Layer, measure: Measure, out: Export) -> None:
    if (why := _not_applied(layer, measure)) is not None:
        out.warnings.append(_without(measure, str(measure.applies), why))


def _without(measure: Measure, concept: str, why: str) -> str:
    """The note on a metric whose filter does not hold the predicate of the concept."""
    return (
        f"metric {measure.id}: the predicate of {concept} is not applied, because {why}; "
        "the metric counts the rows it should leave out"
    )


def _call(node: exp.Expr) -> str:
    """The text of an aggregate call over the columns of one table, without its comments."""
    node = node.copy()
    for column in node.find_all(exp.Column):
        column.set("table", None)
    return sql_of(node, comments=False)


def _computed(measure: Measure) -> exp.Expr:
    """The aggregate call that a measure computes, as a formula writes it."""
    inner = sqlglot.parse_one(measure.expression)
    if measure.aggregation == "count_distinct":
        return exp.Count(this=exp.Distinct(expressions=[inner]))
    kinds = {"sum": exp.Sum, "count": exp.Count, "avg": exp.Avg, "min": exp.Min, "max": exp.Max}
    return kinds[measure.aggregation](this=inner)


def _no_measure(node: exp.Expr, entity: Entity) -> str:
    """Why no measure of the entity gives an aggregate, and what to write instead."""
    aggregate = sql_of(node, comments=False)
    if node.find(exp.Star) or not node.find(exp.Column):
        key = next((f for f in entity.keys.primary if "." not in f), "<field of the key>")
        return (
            f"a measure has to name a field, and {aggregate} names none; to count the rows, write "
            f"COUNT({entity.id}.{key}) in the formula and add a measure for it"
        )
    inner = node.this
    if isinstance(node, exp.Count) and isinstance(inner, exp.Distinct):
        inner = inner.expressions[0] if len(inner.expressions) == 1 else inner
    known = isinstance(node, exp.Sum | exp.Count | exp.Avg | exp.Min | exp.Max)
    if known and not (node.expressions or isinstance(inner, INSIDE) or inner.find(exp.AggFunc)):
        return f"no measure of {entity.id} gives {aggregate}; add one"
    return (
        f"a measure is the {', '.join(AGG)} of one expression, and {aggregate} is none of them; "
        "write the formula with those where they can say it, this export has no other form for it"
    )


def _over_metrics(
    entity: Entity,
    layer: Layer,
    measure: Measure,
    tree: exp.Expr,
    written: dict[str, str],
    out: Export,
) -> tuple[str, list[str]]:
    """A formula with each aggregate replaced by the metric that computes it, and those metrics.
    A metric computes an aggregate when its measure has the entity of the formula's grain, the
    same call and the same filters. ``_Refused`` when no derived metric is sure to keep the
    formula: one that reads two entities is computed over their joined rows, and a metric over
    the rows of its own table."""
    grain = entity.id
    if others := sorted(entities_in(measure.expression) - {grain}):
        named = " and ".join(others)
        raise _Refused(
            f"it reads {named} at the grain of {grain}, where a metric of {named} reads each row "
            f"of {named} once, also a row that meets no row of {grain} or several; bring the "
            f"field into the table of {grain} and write the formula over {grain} alone, or, where "
            "the data gives the same number both ways, write the derived metric by hand"
        )
    known: dict[str, list[Measure]] = {}
    for other in layer.measures or []:
        read = {other.grain.entity, *entities_in(other.expression)}
        if other.aggregation in AGG and read == {grain}:
            known.setdefault(_call(_computed(other)), []).append(other)
    filters = _predicates(layer, measure)
    used: list[exp.Column] = []

    def metric(node: exp.Expr) -> str:
        aggregate = sql_of(node, comments=False)
        same = known.get(_call(node), [])
        if not same:
            raise _Refused(_no_measure(node, entity))
        by_filter = [other for other in same if _predicates(layer, other) == filters]
        if not by_filter:
            # a condition that dbt reads as Jinja is in no filter, so it parts no rows here; one
            # that is not one condition counts, as the metrics that should have it count other rows
            held = _no_template(layer, measure)
            alike = [other for other in same if _no_template(layer, other) == held]
            near = (alike or same)[-1]
            differs = "does not match the formula" if alike else "keeps other rows"
            included = (near.suppressed == "include", measure.suppressed == "include")
            key = "applies" if included[0] == included[1] else "suppressed"
            wanted = "applies and the suppressed" if alike else key
            raise _Refused(
                f"the measure of {aggregate} {differs}, because its {key} is another; "
                f"add one with the {wanted} of the formula"
            )
        same = [other for other in by_filter if not _absent(layer, other)] or by_filter
        if _absent(layer, same[-1]):
            raise _Refused(
                f"measure {same[-1].id}, which gives {aggregate}, is not exported: "
                f"{_lost_filter(layer, same[-1], out)}"
            )
        if same[-1].id not in written:
            raise _Refused(
                f"measure {same[-1].id}, which gives {aggregate}, is not exported; the note on its "
                "semantic model says why"
            )
        return written[same[-1].id]

    def swap(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Window):
            raise _Refused(
                f"a derived metric cannot hold {sql_of(node, comments=False)}, because a window "
                "runs over the groups of a result and a metric gives one number for each; add a "
                "measure for the aggregate and write the window in the query that reads its metric"
            )
        if isinstance(node, exp.Filter):
            raise _Refused(
                f"a derived metric cannot hold {sql_of(node, comments=False)}; write the condition "
                "inside the aggregate, as in SUM(CASE WHEN ... THEN ... END), and add a measure "
                "for that aggregate"
            )
        if isinstance(node, exp.Star) and node.parent:  # in a function not known to aggregate
            raise _Refused(_no_measure(node.parent, entity))
        if not isinstance(node, (exp.AggFunc, *AROUND)):
            return node
        used.append(exp.column(metric(node)))
        return used[-1]

    formula = tree.transform(swap)
    for column in formula.find_all(exp.Column):
        if not any(column is one for one in used):
            raise _Refused(
                f"{column.sql()} stands outside the aggregates that a measure can give, and a "
                "metric gives one number for many rows; write it inside an aggregate, as in "
                f"MAX({column.sql()}), and add a measure for that aggregate"
            )
    return sql_of(_with_fractions(formula)), list(dict.fromkeys(m.name for m in used))


def _derived(
    model: Model, layer: Layer, written: dict[str, str], out: Export
) -> list[dict[str, Any]]:
    """A derived metric for each formula measure (aggregation none) whose aggregates are all
    exported measures. ``written`` holds the metric of each measure."""
    derived = []
    picked = {e.entity for e in layer.entities if e.picked_by_join}
    for measure in layer.measures or []:
        tree = sqlglot.parse_one(measure.expression)
        if measure.aggregation != "none" or tree.find(exp.AggFunc) is None:
            continue  # a value read at its grain keeps the note of the measure loop
        if measure.grain.entity in picked:
            continue
        out.warnings = [w for w in out.warnings if not w.startswith(f"measure {measure.id}:")]
        try:
            if why := _no_text(tree) or _lost_filter(layer, measure, out):
                raise _Refused(why)
            entity = model.entities[measure.grain.entity]
            formula, metrics = _over_metrics(entity, layer, measure, tree, written, out)
        except _Refused as refused:
            out.warnings.append(f"measure {measure.id}: a formula, not exported: {refused}")
            continue
        _note_not_applied(layer, measure, out)
        derived.append(
            {
                "name": _name(measure.id),
                "label": measure.id,
                "description": measure.meaning.strip(),
                "type": "derived",
                "type_params": {"expr": formula, "metrics": [{"name": n} for n in metrics]},
            }
        )
    return derived
