"""Relationship joins: the equality form and boolean expressions (D-017).

The equality form is ``<entity>.<field> = <entity>.<field>``, joined with ``AND``; a field may
be a nested path. Any other join is a boolean SQL expression in sqlglot's neutral dialect,
in which every column is ``<entity>.<field>`` and exactly the source and the target occur.
For a self-reference the left operand of each top-level comparison is the source row and the
right operand the target row, as in the equality form.
"""

import logging
import re
from dataclasses import dataclass

import sqlglot
from sqlglot import Dialect, Token, TokenType, exp
from sqlglot.errors import ParseError, TokenError

from factmodel.model.same_code import joins_a_code_to_itself

_SIDE = r"[^\s=]+\.[^\s=]+"
EQUALITY = re.compile(rf"^{_SIDE} = {_SIDE}( AND {_SIDE} = {_SIDE})*$")
# what a literal or a call holds, a quote, a parenthesis or a number with a point, and a semicolon
_MORE = re.compile(r"['\"();]|(?<!\S)[-+]?\d+\.\d+(e[-+]?\d+)?(?!\S)", re.IGNORECASE)
# a side that is one field with a number in its name, such as pct(90)
_NUMBERED = re.compile(r"(?<!\S)\w+\.\w+\(\d+\)(?!\S)")

_ARROWS = {  # -> ->> #> #>> ?
    *(TokenType.ARROW, TokenType.DARROW, TokenType.HASH_ARROW, TokenType.DHASH_ARROW),
    TokenType.PLACEHOLDER,
}
# what sqlglot makes of them
_EXTRACTS = (
    *(exp.JSONExtract, exp.JSONExtractScalar, exp.JSONBExtract, exp.JSONBExtractScalar),
    exp.JSONBContainsTopKey,
)


class JoinError(ValueError):
    """A join that cannot be read."""


@dataclass(frozen=True)
class Join:
    text: str
    expression: bool
    # (entity, field address) of every column, in order of appearance
    columns: tuple[tuple[str, str], ...]
    # those read as one value: all but the direct arguments of a function (D-057)
    values: tuple[tuple[str, str], ...]

    @property
    def entities(self) -> set[str]:
        return {entity for entity, _ in self.columns}


def without_ending(text: str) -> str:
    """A join without its ending: the first semicolon after which no token but semicolons follows,
    and the rest of the text (white space and comments). A text of several statements stays as it
    is, and so does one with nothing before the semicolon, and one in the equality form, where a
    semicolon with no space before it is a part of a field.

    What is left may look like the equality form. ``parse`` takes the join for an expression all
    the same, so its filters, its first period and its keys are read as those of one."""
    return text if EQUALITY.match(text) else before_semicolons(text)


def before_semicolons(text: str) -> str:
    """The text before the first semicolon after which no token but semicolons follows. A text of
    several statements stays as it is, and so does one with nothing before the semicolon and one
    that does not tokenize."""
    if ";" not in text:
        return text
    try:
        tokens = sqlglot.tokenize(text)
    except TokenError:
        return text  # the parser says why
    ends = [token.start for token in tokens if token.token_type == TokenType.SEMICOLON]
    before = len(tokens) - len(ends)
    if not ends or not before or tokens[before].start != ends[0]:
        return text
    return text[: ends[0]].rstrip()


def comment_at_end(text: str) -> str:
    """The ending of a join where it holds a comment, else an empty text."""
    ending = text[len(without_ending(text)) :].strip()
    return ending if ending.replace(";", "").strip() else ""


def two_fields(conditions: list[exp.Expr]) -> tuple[tuple[str, str], ...] | None:
    """The (entity, field) of both sides where the conditions are one equality of two fields, a
    quoted name with its quotes. None for any other, and for one with a comment in it: the
    equality form holds none."""
    if len(conditions) != 1 or not isinstance(both := conditions[0], exp.EQ):
        return None
    if both.sql() != both.sql(comments=False):
        return None
    sides = (both.this, both.expression)
    if not all(isinstance(side, exp.Column) and side.table for side in sides):
        return None
    return tuple((side.args["table"].sql(), side.this.sql()) for side in sides)


def parse(text: str, what: str = "join") -> Join:
    """Read a join; raise JoinError when it is neither form. ``what`` names the text in the
    message: a join, a predicate or an expression, all read the same way, but for one thing: a side
    of a predicate or an expression may be a value or a call, as in ``<entity>.<field> = 'a.b'``.
    One line end after the equality form, which a YAML block (``predicate: |``) leaves there, is
    no part of its last field."""
    form = text.removesuffix("\n")
    if EQUALITY.fullmatch(form) and (what == "join" or not _has_more(form, what)):
        columns = []
        for condition in form.split(" AND "):
            for side in condition.split(" = "):
                entity, _, address = side.partition(".")
                columns.append((entity, address))
        return Join(text, False, tuple(columns), tuple(columns))
    return _expression(text, what)


def as_expression(text: str, what: str = "join") -> Join:
    """Read a text as an expression, also one that ``parse`` reads in the equality form;
    JoinError when it is none. The names in the equality form need not be SQL, and on some of them
    sqlglot fails in another way (``describe.x = a.y``) or logs a warning (``comment.x = a.y``)."""
    log = logging.getLogger("sqlglot")
    was, log.disabled = log.disabled, True
    try:
        return _expression(text, what)
    except JoinError:
        raise
    except Exception as error:
        raise JoinError(f"cannot parse {what}") from error
    finally:
        log.disabled = was


def _has_more(text: str, what: str) -> bool:
    """Whether a text in the equality form holds a literal or a call and reads as SQL. One that
    does not read, as beside a nested field, stays in the equality form."""
    if not _MORE.search(_NUMBERED.sub("", text)):
        return False
    try:
        _expression(text, what)
    except JoinError:
        return False
    return True


@dataclass(frozen=True)
class Predicate:
    """A predicate as an export writes it: the text of its condition, without the semicolons at
    its end and what follows them; where each column stands in that text (start, end, entity,
    field); and whether it is one condition, not several statements or a named value."""

    text: str
    places: tuple[tuple[int, int, str, str], ...]
    one: bool


def predicate(text: str) -> Predicate:
    """Read a predicate; the only place that knows both of its forms. The names in the equality
    form need not be SQL, so its columns are its sides. In the other form the parsed tree says
    what is a column: a function, a literal or a comment that reads like one is none, and quotes
    do not hide one."""
    if not parse(text, "predicate").expression:
        sides = []
        for side in re.finditer(_SIDE, text):
            entity, _, address = side[0].partition(".")
            sides.append((side.start(), side.end(), entity, address))
        return Predicate(text, tuple(sides), True)
    tokens = sqlglot.tokenize(text)
    while tokens[-1].token_type == TokenType.SEMICOLON:
        text = text[: tokens.pop().start].rstrip()
    several = any(token.token_type == TokenType.SEMICOLON for token in tokens)
    # a column is three tokens, its entity, the point and its field
    at = {token.start: i for i, token in enumerate(tokens)}
    tree = _tree(text, "predicate")
    places = set()  # the parser may give one column twice
    for col in tree.find_all(exp.Column):
        start = col.args["table"].meta["start"]
        places.add((start, tokens[at[start] + 2].end + 1, col.table, col.name))
    return Predicate(text, tuple(sorted(places)), not several and not isinstance(tree, exp.Alias))


def _expression(text: str, what: str) -> Join:
    tree = _tree(text, what)
    columns, values = [], []
    for col in tree.find_all(exp.Column):
        if not col.table or col.args.get("db") is not None:
            raise JoinError(f"column {col.sql()!r} must be <entity>.<field>")
        columns.append((col.table, col.name))
        if not _argument(col):
            values.append((col.table, col.name))
    if not columns:
        raise JoinError(f"the {what} names no column")
    return Join(text, True, tuple(columns), tuple(values))


def _argument(col: exp.Column) -> bool:
    """Whether the column is itself an argument of a function. sqlglot types ``AND``, ``OR``,
    ``CASE`` and each ``WHEN`` of it as functions too; they are none here."""
    parent = col.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    if isinstance(parent, exp.If) and isinstance(parent.parent, exp.Case):
        return False  # a WHEN; the function IF(...) has no CASE above it
    return isinstance(parent, exp.Func) and not isinstance(parent, exp.Connector | exp.Case)


def _tree(text: str, what: str = "join") -> exp.Expr:
    """The tree of a text, of a join without its ending; JoinError when it does not tokenize or
    does not parse. A join and a predicate keep the columns left of an arrow (``with_columns``).
    A measure expression does not yet: its export reads the text by itself, and would write such
    a column with its entity id."""
    if what == "join":
        text = without_ending(text)
    try:
        tree = sqlglot.parse_one(text)
    except ParseError as error:
        raise JoinError(f"cannot parse {what}: {error.errors[0]['description']}") from error
    except TokenError as error:
        raise JoinError(f"cannot parse {what}: {error}") from error
    if isinstance(tree, exp.Select | exp.Subquery) or tree.find(exp.Select):
        what_it_is = "a condition" if what in ("join", "predicate") else "an expression"
        raise JoinError(f"a {what} is {what_it_is}, not a query")
    return with_columns(text, tree) if what in ("join", "predicate") else tree


def with_columns(text: str, tree: exp.Expr, always: bool = False) -> exp.Expr:
    """The tree of a text with the columns that stand left of a JSON arrow before a call.

    sqlglot reads ``a.f -> ABS(0)`` as it reads the call ``a.f.ABS(0)``: it takes every column left
    of the operator for the name of a schema, so no column is left there. It counts more than a
    call as one: also ``CASE``, an array and a second arrow. Here these columns are put back, and
    the right operand gets parentheses, ``a.f -> (ABS(0))``, with which sqlglot keeps them when it
    reads the tree again as text. A text that loses no column keeps its tree, or gets these
    parentheses too where they are wanted ``always``."""
    if not any(_is_before_a_call(node) for node in tree.find_all(*_EXTRACTS)):
        return tree
    columns = {_start(column.parts[0]): column for column in _columns_of(text, tree)}
    whole, lost = exp.Paren(this=tree.copy()), False
    for name in list(whole.find_all(exp.Identifier)):
        if isinstance(name.parent, exp.Column) or _before_a_point(name):
            continue
        column = columns.get(_start(name))
        if column is None and _is_a_word_beside_an_arrow(name):
            column = exp.Column(this=name.copy())
        if column is None:
            continue
        node: exp.Expr = name
        for _ in column.parts[1:]:  # the name of a schema is a.b.c, read from the left
            assert isinstance(node.parent, exp.Dot)
            node = node.parent
        node.replace(column.copy())
        lost = True
    if not lost and not always:
        return tree
    for node in list(whole.find_all(*_EXTRACTS)):
        if _is_before_a_call(node):
            node.set("expression", exp.Paren(this=node.expression))
    read: exp.Expr = whole.this
    return read


def _before_a_point(name: exp.Expr) -> bool:
    """Whether a call after a point takes what holds the name for its schema: ``a.f.foo()``."""
    node = name
    while (parent := node.parent) is not None:
        is_schema = isinstance(parent, exp.Dot) and node is parent.this
        if is_schema and isinstance(parent.expression, exp.Func | exp.Window):
            return True
        node = parent
    return False


def _is_a_word_beside_an_arrow(name: exp.Expr) -> bool:
    """Whether an operand of an arrow is a name that sqlglot reads as a column only there, as
    ``ARRAY`` in ``a.f -> ARRAY[1]``. The name of a lambda is none."""
    parent = name.parent
    if not isinstance(parent, _EXTRACTS):
        return False
    while (parent := parent.parent) is not None:
        if isinstance(parent, exp.Lambda) and name.name in {e.name for e in parent.expressions}:
            return False
    return True


def _is_before_a_call(node: exp.Expr) -> bool:
    return isinstance(node.expression, exp.Func | exp.Window)


def _start(name: exp.Expr) -> int | None:
    """Where a name starts in the text."""
    return name.meta.get("start")


def _columns_of(text: str, tree: exp.Expr) -> list[exp.Column]:
    """The columns of a text, also those left of an arrow: those of the text with a plus in the
    place of each arrow. It may group the text in another way, but each column stays where it is,
    and only its place counts. Where the grammar takes a column with its arrows and no sum, as for
    a key of ``JSON_OBJECT`` or after ``IS NULL``, the arrow stays and gets a minus behind it:
    ``-ABS(0)`` is no call. The arrow of a lambda stays: it says which names are no columns."""
    tokens = sqlglot.tokenize(text)
    ends = {node.expressions[-1].meta.get("end") for node in tree.find_all(exp.Lambda)}
    arrows = []
    for i, token in enumerate(tokens):
        if token.token_type not in _ARROWS:
            continue
        before = i - 1
        while before > 0 and tokens[before].token_type == TokenType.R_PAREN:
            before -= 1  # (x, y) -> ...
        if tokens[before].end not in ends:
            arrows.append(i)
    plus, minus = Token(TokenType.PLUS, "+"), Token(TokenType.DASH, "-")
    instead = {i: [plus] for i in arrows}
    read = _parsed_with(instead, tokens, text)
    if read is None:  # one by one: a question mark that is a value is no arrow and stays
        instead = {}
        for i in arrows:
            for one in ([plus], [tokens[i], minus]):
                if (found := _parsed_with(instead | {i: one}, tokens, text)) is not None:
                    instead, read = instead | {i: one}, found
                    break
    return list((read or tree).find_all(exp.Column))


def _parsed_with(
    instead: dict[int, list[Token]], tokens: list[Token], text: str
) -> exp.Expr | None:
    """The tree of the tokens with others in the place of some; None when they do not parse."""
    given = [one for i, token in enumerate(tokens) for one in instead.get(i, [token])]
    try:
        found = [tree for tree in Dialect().parser().parse(given, text) if tree is not None]
    except ParseError:
        return None
    return exp.Block(expressions=found)


def _conjuncts(tree: exp.Expr) -> list[exp.Expr]:
    if isinstance(tree, exp.And):
        return [*_conjuncts(tree.this), *_conjuncts(tree.expression)]
    if isinstance(tree, exp.Paren):
        return _conjuncts(tree.this)
    return [tree]


def _requalify(node: exp.Expr, alias: str) -> exp.Expr:
    node = node.copy()
    for col in node.find_all(exp.Column):
        col.set("table", exp.to_identifier(alias))
    return node


@dataclass(frozen=True)
class Parts:
    """The top-level conjuncts of an expression join, sorted by which ends they read.

    ``pairs`` are equalities with the source on one side and the target on the other, as
    (source operand, target operand); ``source_filters`` and ``target_filters`` read one end
    only; ``other`` compares the ends in any other way. Columns keep their entity qualifiers.
    """

    pairs: tuple[tuple[exp.Expr, exp.Expr], ...]
    source_filters: tuple[exp.Expr, ...]
    target_filters: tuple[exp.Expr, ...]
    other: tuple[exp.Expr, ...]


def _comparison(part: exp.Expr) -> exp.Binary:
    """The comparison a self-reference conjunct is, under any NOT (``x IS NOT NULL``)."""
    inner = part
    while isinstance(inner, exp.Not | exp.Paren):
        inner = inner.this
    if not isinstance(inner, exp.Binary):
        raise JoinError("a self-reference join is a conjunction of comparisons")
    return inner


def _owner(node: exp.Expr) -> set[str]:
    return {col.table for col in node.find_all(exp.Column)}


def parts(text: str, source: str, target: str) -> Parts:
    """Split an expression join into its conjuncts (D-017).

    For a self-reference every conjunct must be a comparison, possibly negated: its left operand
    reads the source row and its right operand the target row; a comparison with columns on one
    side only is a filter on that end.
    """
    pairs: list[tuple[exp.Expr, exp.Expr]] = []
    sources: list[exp.Expr] = []
    targets: list[exp.Expr] = []
    other: list[exp.Expr] = []
    for part in _conjuncts(_tree(text)):
        if source == target:
            inner = _comparison(part)
            left, right = bool(_owner(inner.this)), bool(_owner(inner.expression))
            if left and right and isinstance(part, exp.EQ):
                pairs.append((part.this, part.expression))
            elif left and right:
                other.append(part)
            elif right:
                targets.append(part)
            else:
                sources.append(part)
            continue
        owners = _owner(part)
        if owners == {source}:
            sources.append(part)
        elif owners == {target}:
            targets.append(part)
        elif (
            isinstance(part, exp.EQ)
            and _owner(part.this) == {source}
            and _owner(part.expression) == {target}
        ):
            pairs.append((part.this, part.expression))
        elif (
            isinstance(part, exp.EQ)
            and _owner(part.this) == {target}
            and _owner(part.expression) == {source}
        ):
            pairs.append((part.expression, part.this))
        else:
            other.append(part)
    return Parts(tuple(pairs), tuple(sources), tuple(targets), tuple(other))


def nothing_compared(text: str, source: str, target: str) -> str | None:
    """What a join lacks when none of its conditions reads both ends, and what to write; None
    for any other join.

    Such a join holds filters of one end and constants alone (``a.kind = 0 AND b.kind = 0``):
    every row that passes on one end meets every row that passes on the other. A condition
    that reads both ends in any form compares them, an equality inside ``OR`` or a range too
    (D-054). JoinError when the join does not read."""
    parsed = parse(text)
    if source == target:
        if parsed.expression:
            split = parts(text, source, target)
            compared = bool(split.pairs or split.other)
        else:
            compared = True  # each condition holds the source row against the target row
        lacks = f"no condition of the join compares one row of {source} with another"
        write = "a field of the source row on the left and one of the target row on the right"
    else:
        if parsed.expression:
            read = [_owner(part) for part in _conjuncts(_tree(text))]
        elif parsed.entities <= {source, target}:
            ends = [entity for entity, _ in parsed.columns]
            read = [set(pair) for pair in zip(ends[::2], ends[1::2], strict=True)]
        else:
            return None  # a text of the equality form that names no entity on a side
        compared = any({source, target} <= entities for entities in read)
        lacks = f"no condition of the join compares {source} with {target}"
        write = "a field of each"
    if compared:
        return None
    return f"{lacks}; write one that reads {write}, such as {source}.<field> = {target}.<field>"


def not_one_field(text: str, source: str, target: str) -> str | None:
    """Why a hierarchy cannot be read over one field that holds the code of the child and of
    the parent, as a rollup reads it (D-020); None when it can.

    A rollup puts its grain field in the place of every column of the join. That is right only
    where the join computes the code of the parent from the code of the child, from one field of
    each end. JoinError when the join does not read."""
    parsed = parse(text)
    # a text of the equality form that names no entity on a side (``LOWER(a``) is read as SQL
    plain = not parsed.expression and parsed.entities <= {source, target}
    columns = parsed.columns
    if not plain:
        columns = tuple((col.table, col.name) for col in _tree(text).find_all(exp.Column))
    for entity in (source, target):
        fields = sorted({field for owner, field in columns if owner == entity})
        if len(fields) > 1:
            return (
                f"the hierarchy reads more than one field of {entity} ({', '.join(fields)}), so "
                "the one grain field of a rollup cannot stand for both the parent and the child"
            )
    # in the plain form each condition holds a field against a field
    if not plain and not joins_a_code_to_itself(condition(text, source, target, "c", "p")):
        return None
    return (
        "the hierarchy holds a code against itself once the one grain field of a rollup stands "
        "for both the parent and the child, so each parent would be compared with itself"
    )


def condition(
    text: str, source: str, target: str, source_alias: str, target_alias: str
) -> exp.Expr:
    """The whole expression with entity ids replaced by table aliases."""
    if source != target:
        tree = _tree(text).copy()
        for col in tree.find_all(exp.Column):
            col.set(
                "table", exp.to_identifier(source_alias if col.table == source else target_alias)
            )
        return tree
    out = []
    for part in _conjuncts(_tree(text)):
        node = part.copy()
        inner = _comparison(node)
        inner.set("this", _requalify(inner.this, source_alias))
        inner.set("expression", _requalify(inner.expression, target_alias))
        out.append(node)
    return exp.and_(*out)


def equality(text: str, source: str, target: str, source_alias: str, target_alias: str) -> str:
    """The equality form with its two ends under other names. It takes an id with a hyphen and a
    nested field as they stand, which SQL reads as something else."""
    names = {source: source_alias, target: target_alias}
    out = []
    for part in text.split(" AND "):
        sides = []
        for alias, side in zip((source_alias, target_alias), part.split(" = "), strict=True):
            entity, _, field = side.partition(".")
            sides.append(f"{alias if source == target else names.get(entity, entity)}.{field}")
        out.append(" = ".join(sides))
    return " AND ".join(out)


def across(text: str, source: str, target: str, source_alias: str, target_alias: str) -> exp.Expr:
    """The expression without the conjuncts that read the source alone, with entity ids
    replaced by table aliases: what a source row, already filtered, is held against (D-051)."""
    out = []
    for part in _conjuncts(_tree(text)):
        node = part.copy()
        if source == target:
            inner = _comparison(node)
            if not _owner(inner.expression):
                continue
            inner.set("this", _requalify(inner.this, source_alias))
            inner.set("expression", _requalify(inner.expression, target_alias))
        else:
            if _owner(node) == {source}:
                continue
            for col in node.find_all(exp.Column):
                col.set(
                    "table",
                    exp.to_identifier(source_alias if col.table == source else target_alias),
                )
        out.append(node)
    return exp.and_(*out)


def source_fields(text: str, source: str, target: str) -> list[str]:
    """The source fields that the conjuncts ``across`` keeps read, sorted (D-051)."""
    found: set[str] = set()
    for part in _conjuncts(_tree(text)):
        if source == target:
            inner = _comparison(part)
            if _owner(inner.expression):
                found |= {col.name for col in inner.this.find_all(exp.Column)}
        elif _owner(part) != {source}:
            found |= {col.name for col in part.find_all(exp.Column) if col.table == source}
    return sorted(found)


def aliased(nodes: tuple[exp.Expr, ...], alias: str) -> list[exp.Expr]:
    return [_requalify(n, alias) for n in nodes]


def unique_right_side(text: str, source: str, target: str, keys: list[list[str]]) -> bool:
    """Whether a key of the target is exactly the target side of the join (D-017).

    Every conjunct that compares the two ends must be an equality whose target operand is a
    bare column of the target, and the set of those columns must equal one of ``keys``.
    Conjuncts that read one end only are filters and do not count.
    """
    split = parts(text, source, target)
    if not split.pairs or split.other:
        return False
    fields = []
    for _, right in split.pairs:
        if not isinstance(right, exp.Column):
            return False
        fields.append(right.name)
    return any(set(fields) == set(key) for key in keys if key)
