"""Bind layer SQL to physical names, normalise it, and compare result sets."""

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, ROUND_HALF_EVEN, Context, Decimal
from string import ascii_lowercase, ascii_uppercase
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel.equivalence.by_role import cte_of, fresh_names
from factmodel.equivalence.comments import uncommented


def _means_a_cte(table: exp.Table) -> bool | None:
    """Whether the name of a table is a CTE of the query (``cte_of``), in a query with no second CTE
    of that name (``_two_ctes``). In the body of the CTE itself it is that CTE in the right part of
    a ``UNION`` that recurses. The answer is None where it is not decided: at another place of a
    body that recurses, in a chain that engines read in another order (``_ends_a_union``), and in
    the ``SEARCH`` or ``CYCLE`` words after a CTE, which are no part of a query."""
    if table.find_ancestor(exp.RecursiveWithSearch):
        return None
    found = cte_of(table)
    if found is None:
        return False
    if not _stands_in(table, found):
        return True
    body = found.this.unnest()
    if _is_plain_union(body):
        return True if _stands_in(table, body.expression) else None
    return None if _ends_a_union(body) else False


def _is_plain_union(body: exp.Expr) -> bool:
    """A ``UNION``, with or without ``ALL``. DuckDB does not recurse through ``UNION BY NAME``."""
    words = ("by_name", "side", "kind")
    return isinstance(body, exp.Union) and not any(body.args.get(word) for word in words)


def _ends_a_union(body: exp.Expr) -> bool:
    """Whether an ``INTERSECT`` ends a chain with a ``UNION``, as in ``a UNION b INTERSECT c``.
    SQLite reads a chain from left to right, as the tree has it. PostgreSQL and DuckDB read the
    ``INTERSECT`` first, so there the last operator of the body is another one."""
    if not isinstance(body, exp.Intersect):
        return False
    left = body.this
    while isinstance(left, exp.SetOperation):
        if isinstance(left, exp.Union):
            return True
        left = left.this
    return False


def _stands_in(node: exp.Expr, part: exp.Expr) -> bool:
    above = node.parent
    while above is not None and above is not part:
        above = above.parent
    return above is part


def _two_ctes(tree: exp.Expr, tables: Mapping[str, str]) -> bool:
    """Whether two CTEs of the query have the name of one entity. Engines do not agree in
    every such query which of them a name means."""
    named = [cte.alias for cte in tree.find_all(exp.CTE) if cte.alias in tables]
    return len(set(named)) < len(named)


def _near_ctes(tree: exp.Expr, tables: Mapping[str, str], read: set[str]) -> bool:
    """Whether an engine can take a CTE for the table of an entity where ``cte_of`` does not: the
    name of the CTE is not the entity id and differs only by case, or not at all, from a physical
    name of one part. ``read`` holds the ids that the query names."""
    ctes = {cte.alias for cte in tree.find_all(exp.CTE)}
    return any(
        name != entity and "." not in tables[entity] and name.lower() == tables[entity].lower()
        for entity in read
        for name in ctes
    )


_LOWER = str.maketrans(ascii_uppercase, ascii_lowercase)


def _is_a_name(node: exp.Identifier) -> bool:
    """The tree also holds the quoted name of a function or a parameter as an identifier. Those
    do not count."""
    return not isinstance(node.parent, exp.Anonymous | exp.Parameter)


def _two_cases(tree: exp.Expr) -> bool:
    """Whether two names of the query differ only by the case of the letters A to Z. The run writes
    each name in quotes, so PostgreSQL reads two names there, and SQLite and DuckDB one."""
    names = {name.this for name in tree.find_all(exp.Identifier) if _is_a_name(name)}
    return len({name.translate(_LOWER) for name in names}) < len(names)


def _unnamed_column(cte: exp.CTE) -> bool:
    """Whether a CTE has a column list, or its first select has an item with no alias that is no
    column and no star. Engines give such an item different names."""
    if cte.args["alias"].args.get("columns"):
        return True
    first = cte.this.unnest()
    while isinstance(first, exp.SetOperation):
        first = first.this.unnest()
    return isinstance(first, exp.Select) and any(
        not isinstance(item, exp.Alias | exp.Aliases | exp.Column | exp.Star)
        for item in first.expressions
    )


def _columns_depend(tree: exp.Expr, tables: Mapping[str, str]) -> bool:
    """Whether the text shows that engines can read another column by a name of the query: a name
    in two cases, a ``NATURAL JOIN``, or a CTE named like an entity with ``_unnamed_column``."""
    return (
        _two_cases(tree)
        or any(join.method == "NATURAL" for join in tree.find_all(exp.Join))
        or any(cte.alias in tables and _unnamed_column(cte) for cte in tree.find_all(exp.CTE))
    )


_WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Into)


def _only_table_uses(tree: exp.Expr, changed: set[str]) -> bool:
    """A difference in case may be between a CTE definition and its reads alone.
    Count a qualifier with its table, but no other column, alias or schema name."""
    for name in tree.find_all(exp.Identifier):
        if not _is_a_name(name) or name.name.translate(_LOWER) not in changed:
            continue
        parent = name.parent
        if isinstance(parent, exp.TableAlias) and parent.this is name:
            if isinstance(parent.parent, exp.CTE):
                continue
            if isinstance(parent.parent, exp.Table | exp.Subquery):
                source = parent.parent.unnest()
                if isinstance(source, exp.Table) and source.name == name.name:
                    continue
        if isinstance(parent, exp.Table) and parent.this is name and not parent.db:
            continue
        if isinstance(parent, exp.Column) and name.arg_key == "table" and not parent.db:
            continue
        return False
    return True


_Sources = dict[str, list[exp.Expr]]


def _has_source(column: exp.Column, sources: _Sources) -> bool:
    """Only match written qualifiers. An alias hides the original table name."""
    if column.args.get("table") is None:
        return True
    choices = sources.get(column.table, [])
    if column.db:
        choices = [
            t
            for t in choices
            if isinstance(t, exp.Table)
            and t.args.get("alias") is None
            and column.db == t.db
            and (not column.catalog or column.catalog == t.catalog)
        ]
    return len(choices) == 1


def _clear_expression(node: exp.Expr, sources: _Sources, sql: str) -> bool:
    """Walk scalar expressions and set operations iteratively. Each SELECT opens
    its own scope. Nothing from an arm is visible in the set's ORDER BY."""

    def opens_scope(item: exp.Expr) -> bool:
        return isinstance(item, exp.Select | exp.Subquery)

    for part in node.walk(prune=opens_scope):
        if isinstance(part, exp.Column) and not _has_source(part, sources):
            return False
        if opens_scope(part) and _sources(part, sources, sql) is None:
            return False
    return True


def _function_name(call: exp.Expr, sql: str) -> str | None:
    """A named table function exposes the spelling of the call, even when
    parsing it turned the function name into a built-in expression."""
    if isinstance(call, exp.Anonymous):
        return call.name
    if isinstance(call, exp.Unnest):
        return "unnest"
    if isinstance(call, exp.Func) and "start" in call.meta and "end" in call.meta:
        return sql[call.meta["start"] : call.meta["end"] + 1]
    return None


def _sources(
    node: exp.Expr, outer: _Sources, sql: str, left: _Sources | None = None
) -> _Sources | None:
    """Read FROM and JOIN in order. A derived SELECT cannot see siblings.
    Only lateral reads and table function arguments see the sources to the left."""
    local: _Sources = {}
    child: exp.Expr
    if isinstance(node, exp.SetOperation):
        return {} if _clear_expression(node, outer, sql) else None
    grouped_query = False
    if isinstance(node, exp.Subquery):
        inner = node.this
        while (
            isinstance(inner, exp.Subquery)
            and not inner.args.get("joins")
            and not inner.args.get("alias")
        ):
            inner = inner.this
        grouped_query = isinstance(inner, exp.Select | exp.SetOperation)
        inside = _sources(node.this, outer, sql, None if grouped_query else left)
        if inside is None:
            return None
        # Grouping does not hide the SELECT from its own ORDER BY.
        for child in node.iter_expressions():
            if child.arg_key not in ("this", "alias", "joins"):
                visible = outer if child.arg_key == "with_" else outer | inside
                if not _clear_expression(child, visible, sql):
                    return None
        local = inside
    elif not isinstance(node, exp.Select):
        visible = outer
        call = node.this if isinstance(node, exp.Table | exp.Lateral) else node
        if isinstance(node, exp.Lateral | exp.Unnest) or isinstance(call, exp.Func):
            visible = outer | (left or {})
        for child in node.iter_expressions():
            if child.arg_key != "joins" and not _clear_expression(child, visible, sql):
                return None
        name = (
            node.name
            if isinstance(node, exp.Table) and isinstance(call, exp.Identifier)
            else _function_name(call, sql)
        )
        if name is not None:
            local = {name: [node]}

    if isinstance(node.args.get("alias"), exp.TableAlias):
        local = {node.alias: [node]}
    elif grouped_query and left is not None:
        # An unaliased derived query has no name to introduce into its parent.
        local = {}

    # A comma starts a new join. Its ON cannot name an earlier comma item.
    preceding: set[str] = set()
    for part in node.iter_expressions():
        if not isinstance(part, exp.From | exp.Join):
            continue
        if isinstance(part, exp.Join) and part.args.keys() == {"this"}:
            preceding = set(local)
        earlier = local if isinstance(node, exp.Select) else (left or {}) | local
        added = _sources(part.this, outer, sql, earlier)
        if added is None:
            return None
        for name, entries in added.items():
            same = local.setdefault(name, [])
            if same and any(t.args.get("alias") is not None for t in same + entries):
                return None
            same.extend(entries)
        condition = part.args.get("on")
        if condition is not None:
            operands = {name: entries for name, entries in local.items() if name not in preceding}
            if not _clear_expression(condition, outer | operands, sql):
                return None

    if isinstance(node, exp.Select):
        for child in node.iter_expressions():
            if not isinstance(child, exp.From | exp.Join):
                visible = outer if child.arg_key == "with_" else outer | local
                if not _clear_expression(child, visible, sql):
                    return None
    return local


def _separate_ctes(tree: exp.Expr, tables: Mapping[str, str], sql: str) -> exp.Expr:
    """Give a CTE a private name if a physical table could hide it or its reads
    differ in case. Decide visibility before substituting any physical names.
    Try the spelling of the reads on a copy so any ambiguity keeps the whole
    original statement, including how its other entities are bound."""
    if not isinstance(tree, exp.Query) or not tree.find(exp.CTE) or tree.find(*_WRITES):
        return tree

    trial = tree.copy()
    definitions = list(trial.find_all(exp.CTE))
    ctes = {cte.alias.translate(_LOWER): cte for cte in definitions}
    entities = {entity.translate(_LOWER) for entity in tables}
    if len(ctes) != len(definitions) or len(entities) != len(tables):
        return tree

    reads = [
        table
        for table in trial.find_all(exp.Table)
        if table.args.get("db") is None and isinstance(table.this, exp.Identifier)
    ]
    physical = {tables[t.name] for t in reads if t.name in tables and "." not in tables[t.name]}
    collisions = ctes.keys() & {name.translate(_LOWER) for name in physical}
    spellings = {t.name.translate(_LOWER): t.name for t in reads}
    changed = {key for key in ctes.keys() & spellings.keys() if ctes[key].alias != spellings[key]}
    affected = changed | collisions
    if not affected or not _only_table_uses(trial, changed):
        return tree
    if any(_unnamed_column(ctes[key]) for key in affected):
        return tree
    # The old check also holds back names that differ in non-ASCII letters.
    for cte in definitions:
        if any(
            cte.alias.lower() == name.lower()
            and cte.alias.translate(_LOWER) != name.translate(_LOWER)
            for name in physical
        ):
            return tree
    for key in changed:
        ctes[key].args["alias"].set("this", exp.to_identifier(spellings[key]))
    # A second spelling among reads or their qualifiers still trips _two_cases.
    if _columns_depend(trial, tables) or _sources(trial, {}, sql) is None:
        return tree

    visible: list[exp.Table] = []
    for table in reads:
        key = table.name.translate(_LOWER)
        if key not in ctes and table.name not in tables:
            continue
        found = _means_a_cte(table)
        if found is None:
            return tree
        if found:
            visible.append(table)
        elif key in entities and table.name not in tables:
            return tree
    if changed - collisions - {table.name.translate(_LOWER) for table in visible}:
        return tree

    used = {name.name.translate(_LOWER) for name in trial.find_all(exp.Identifier)}
    fresh = fresh_names(used | entities | {name.translate(_LOWER) for name in physical})
    renamed = {ctes[key].alias: fresh("_cte") for key in sorted(affected)}
    for cte in definitions:
        if cte.alias in renamed:
            cte.args["alias"].set("this", exp.to_identifier(renamed[cte.alias]))
    for table in visible:
        if table.name in renamed:
            if table.args.get("alias") is None:
                table.set("alias", exp.TableAlias(this=table.this.copy()))
            table.set("this", exp.to_identifier(renamed[table.name]))
    return trial


def bind(sql: str, tables: Mapping[str, str]) -> exp.Expr:
    """Parse neutral SQL, without its comments, and replace each table named by an entity id with
    its physical name. Separate visible CTEs from tables first (``_separate_ctes``). Bind all
    occurrences in a statement with one of ``_WRITES``, and in a query with an undecided name
    (``_means_a_cte``, ``_two_ctes``, ``_near_ctes``,
    ``_columns_depend``)."""
    sql = uncommented(sql)
    original = sqlglot.parse_one(sql)
    tree = _separate_ctes(original, tables, sql)
    named = [
        table
        for table in tree.find_all(exp.Table)
        if table.name in tables and table.args.get("db") is None
    ]
    of_ctes = [_means_a_cte(table) for table in named]
    whole = (
        None in of_ctes
        or _two_ctes(tree, tables)
        or _near_ctes(tree, tables, {table.name for table in named})
        or _columns_depend(tree, tables)
        or tree.find(*_WRITES) is not None
    )
    for table, of_a_cte in zip(named, of_ctes, strict=True):
        if of_a_cte and not whole:
            continue
        entity = table.name
        physical = tables[entity]
        parts = physical.split(".")
        table.set("this", exp.to_identifier(parts[-1]))
        if len(parts) > 1:
            table.set("db", exp.to_identifier(parts[-2]))
        if len(parts) > 2:
            table.set("catalog", exp.to_identifier(parts[-3]))
        if table.args.get("alias") is None or (tree is original and not table.alias):
            # columns stay qualified by the entity id the consumer wrote
            table.set("alias", exp.TableAlias(this=exp.to_identifier(entity)))
    return tree


def count_query(mine: exp.Expr, theirs: exp.Expr) -> exp.Select:
    """Counts only: rows on each side, and rows only one side has (EXCEPT, so duplicates
    collapse). Built as an AST so every dialect gets its own set-operation syntax."""

    def wrapped(source: exp.Expr, alias: str) -> exp.Subquery:
        return exp.Subquery(this=source.copy(), alias=exp.TableAlias(this=exp.to_identifier(alias)))

    def count(source: exp.Expr, alias: str) -> exp.Expr:
        inner = exp.select(exp.Count(this=exp.Star())).from_(wrapped(source, alias))
        return exp.Subquery(this=inner)

    def side(source: exp.Expr, alias: str) -> exp.Select:
        # an operand of EXCEPT is a plain SELECT: a side that starts with WITH stays valid
        return exp.select(exp.Star()).from_(wrapped(source, alias))

    only_mine = exp.except_(side(mine, "m"), side(theirs, "t"), distinct=True)
    only_theirs = exp.except_(side(theirs, "t"), side(mine, "m"), distinct=True)
    return exp.select(
        exp.alias_(count(mine, "c"), "consumer_rows"),
        exp.alias_(count(theirs, "r"), "reference_rows"),
        exp.alias_(count(only_mine, "d"), "only_consumer"),
        exp.alias_(count(only_theirs, "e"), "only_reference"),
    )


def count_columns(tree: exp.Expr) -> frozenset[int]:
    """The positions of the output columns of a query that are a plain ``COUNT``: over no row
    such a column is 0, where another aggregate is NULL; ``COUNT(...) FILTER (...)`` is one too.
    A set operation has none here."""
    if not isinstance(tree, exp.Select):
        return frozenset()

    def plain(node: exp.Expr) -> bool:
        return isinstance(node.this if isinstance(node, exp.Filter) else node, exp.Count)

    return frozenset(i for i, column in enumerate(tree.selects) if plain(column.unalias()))


def value_query(theirs: exp.Expr) -> exp.Select:
    """One count: the distinct rows of the reference that hold a value. 0 says the reference
    read no row: it returned none, or one with NULL in every column, or 0 in a column that is
    a ``COUNT``, as an aggregate over no row does. Such a row is taken out with EXCEPT, which
    needs the number of columns; a reference that selects ``*`` has no number to read here,
    and then every row is counted."""

    def wrapped(source: exp.Expr, alias: str) -> exp.Subquery:
        return exp.Subquery(this=source.copy(), alias=exp.TableAlias(this=exp.to_identifier(alias)))

    rows: exp.Query = exp.select(exp.Star()).from_(wrapped(theirs, "v"))
    selects = theirs.selects if isinstance(theirs, exp.Query) else []
    if selects and not theirs.is_star:
        counts = count_columns(theirs)
        nothing = [
            exp.Literal.number(0) if i in counts else exp.Null() for i in range(len(selects))
        ]
        rows = exp.except_(rows, exp.select(*nothing), distinct=True)
    inner = exp.select(exp.Count(this=exp.Star())).from_(wrapped(rows, "w"))
    return exp.select(exp.alias_(exp.Subquery(this=inner), "reference_values"))


# Types that sqlglot reads as types with a fraction and writes for SQLite by a name SQLite does not
# know. The three left out are written as REAL.
NOT_REAL_ON_SQLITE = exp.DataType.REAL_TYPES - {
    exp.DType.DOUBLE,
    exp.DType.FLOAT,
    exp.DType.DECIMAL,
}


def _cast_divided_to_real(tree: exp.Expr) -> None:
    """For SQLite, cast a side of a division to REAL where it is cast to a type SQLite has not.

    In a layer ``a / b`` keeps its fraction. sqlglot adds no cast when a side is already cast to a
    type with a fraction, such as BIGDECIMAL, but SQLite keeps a whole number whole there. Only a
    side of a division changes: elsewhere a whole number that a float cannot hold stays exact."""
    for division in tree.find_all(exp.Div, exp.SafeDivide):
        if division.args.get("typed"):  # read in a dialect where whole numbers drop the fraction
            continue
        for side in (division.this, division.expression):
            if isinstance(side, exp.Cast) and side.to.this in NOT_REAL_ON_SQLITE:
                side.set("to", exp.DataType.build("double"))


def _parenthesise(node: exp.Expr) -> None:
    """Put parentheses around a node inside a tree, unless it has them. The node itself moves and
    not a copy, so what a caller has found inside it is still in the tree."""
    if node.parent is None or isinstance(node, exp.Paren) or isinstance(node.parent, exp.Paren):
        return
    paren = exp.Paren()
    node.replace(paren)
    paren.set("this", node)


def _parenthesise_matches(tree: exp.Expr) -> None:
    """For SQLite, keep a ``REGEXP_LIKE`` and each of its arguments one operand.

    sqlglot writes the call as ``x REGEXP p``. SQLite gives REGEXP the rank of ``=``, read from the
    left, and binds ``||``, arithmetic and ``<`` tighter. What sqlglot writes around the call or in
    an argument is not looked at: some functions, such as ``CONCAT`` and ``GREATEST``, become an
    operator or their one argument there. An ESCAPE belongs to its operator and stays with the call.
    A NOT right before the call gets parentheses too: ``x NOT RLIKE p`` is one operand, and sqlglot
    writes it as ``NOT x REGEXP p``. A call that is the first argument of another needs none: SQLite
    reads such a chain as the tree is, and a long one with parentheses is too deep for sqlglot."""
    for call in list(tree.find_all(exp.RegexpLike)):
        for argument in (call.this, call.expression):
            if not isinstance(argument, exp.Column | exp.Literal | exp.RegexpLike):
                _parenthesise(argument)
        if isinstance(call.parent, exp.RegexpLike) and call.arg_key == "this":
            continue
        operand = call.parent if isinstance(call.parent, exp.Escape) else call
        _parenthesise(operand)
        outer = operand.parent.parent if operand.parent else None
        if isinstance(outer, exp.Not):
            _parenthesise(outer)


def _replace_every_match(tree: exp.Expr) -> None:
    """For PostgreSQL, write the occurrence 0 in a ``REGEXP_REPLACE`` that has only a position.

    In a layer such a call replaces every match from the position on. sqlglot writes that as the
    flag ``g`` right after the position, where PostgreSQL reads the number of the match."""
    for call in tree.find_all(exp.RegexpReplace):
        if call.args.get("position") and not call.args.get("occurrence"):
            call.set("occurrence", exp.Literal.number(0))


def _parenthesise_search_values(tree: exp.Expr) -> None:
    """Keep each search value of a ``DECODE`` one operand.

    For most engines sqlglot writes ``DECODE(x, s, a, b)`` as a ``CASE`` with the condition ``x = s
    OR (x IS NULL AND s IS NULL)``, shorter for a literal or NULL. Without parentheses SQLite reads
    ``x = y IN (5)`` as ``(x = y) IN (5)``, and every engine reads ``NOT y IS NULL`` as ``NOT (y IS
    NULL)``. Which call becomes an operator depends on the dialect, so every search value gets them
    but a column, a literal, NULL, a truth value and one that is written with its own. The last of
    an even number of arguments is the default and no search value."""
    alone = exp.Column | exp.Literal | exp.Null | exp.Boolean | exp.Subquery | exp.Tuple
    for call in list(tree.find_all(exp.DecodeCase)):
        for search in call.expressions[1:-1:2]:
            if not isinstance(search, alone):
                _parenthesise(search)


def render(tree: exp.Expr, dialect: str) -> str:
    tree = tree.copy()
    _parenthesise_search_values(tree)
    if dialect == "sqlite":
        _cast_divided_to_real(tree)
        _parenthesise_matches(tree)
    elif dialect == "postgres":
        _replace_every_match(tree)
    return tree.sql(dialect=dialect, identify=True)


def _sorted_conjuncts(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.And):
        parts = list(node.flatten())
        return exp.and_(*sorted((_sorted_conjuncts(p) for p in parts), key=lambda p: p.sql()))
    return node


def normalise(sql: str) -> str:
    """The predicate-level form of a query: lower-case identifiers, no quoting, conjunctions
    sorted, literals kept, no comment. Two queries with the same form ask the same thing."""
    tree = sqlglot.parse_one(uncommented(sql))
    for ident in tree.find_all(exp.Identifier):
        ident.set("this", ident.name.lower())
        ident.set("quoted", False)
    tree = tree.transform(_sorted_conjuncts)
    return tree.sql(pretty=False)


# How two numbers are the same (D-030). A whole number is compared exactly. Another number of
# size 1 or more is compared to six decimal places. A smaller one is compared to SMALL_DIGITS
# significant digits, so that two different small numbers are not both 0; below ZERO a number is
# what float arithmetic leaves of 0. NaN is the same as NaN, as EXCEPT has it on DuckDB, SQLite
# (which stores NaN as NULL) and PostgreSQL.
SMALL_DIGITS = 7
ZERO = 1e-12
# An integer and a Decimal do not become a float on the way, which holds whole numbers only up to
# 2**53: from size 1 up a Decimal is rounded as a Decimal, with as many digits as it has (the
# default context stops at 28).
SIX_PLACES = Decimal("0.000001")
DIGITS = Context(MAX_PREC, ROUND_HALF_EVEN, MIN_EMIN, MAX_EMAX)


class _NaN:
    """The one value every NaN becomes: equal to itself only."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NaN"


NAN = _NaN()


def _number(number: float) -> int | float | _NaN:
    if math.isnan(number):
        return NAN
    if math.isinf(number):
        return number
    if number.is_integer():
        return int(number)
    if abs(number) >= 1:
        return round(number, 6)
    if abs(number) < ZERO:
        return 0
    return float(f"{number:.{SMALL_DIGITS}g}")


def _exact(number: int | Decimal) -> int | float | Decimal | _NaN:
    if isinstance(number, int):
        return number
    if number.is_infinite() or -1 < number < 1:
        return _number(float(number))
    return number.quantize(SIX_PLACES, context=DIGITS)


def _cell(value: Any, as_float: bool = False) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, Decimal) and value.is_nan():  # no float and no order: it may signal
        return NAN
    if isinstance(value, int | Decimal):
        # through Decimal an integer above the range of a float is an infinity, not an error
        return _number(float(Decimal(value))) if as_float else _exact(value)
    return str(value)


def _float_columns(rows: Iterable[Sequence[Any]]) -> set[int]:
    """The columns a side returns as floats. Every value counts, NULL aside: SQLite has no type
    for a column, and there one float among integers says nothing about the integers."""
    floats: dict[int, bool] = {}
    for row in rows:
        for i, value in enumerate(row):
            if value is not None:
                floats[i] = floats.get(i, True) and isinstance(value, float)
    return {i for i, only in floats.items() if only}


def holds_a_value(rows: Iterable[Sequence[Any]], counts: frozenset[int] = frozenset()) -> bool:
    """Whether a result read a row: some row holds a value. NULL is no value, and neither is
    0 in a column that is a ``COUNT`` (``counts``, from ``count_columns``). So no rows, and
    the one row an aggregate over no row returns, both read none."""
    return any(
        value is not None and not (i in counts and value == 0)
        for row in rows
        for i, value in enumerate(row)
    )


def same_rows(left: Iterable[Sequence[Any]], right: Iterable[Sequence[Any]]) -> bool:
    """The same rows, as multisets: order does not matter, duplicates do.

    A column one side returns as a float is compared as floats, as ``EXCEPT`` does on DuckDB and
    PostgreSQL: a mean is a NUMERIC from ``AVG`` and a DOUBLE from ``SUM / COUNT``. So there an
    integer the float cannot hold is the same as the float beside it."""
    sides = [list(left), list(right)]
    floats = _float_columns(sides[0]) | _float_columns(sides[1])
    mine, theirs = (
        Counter(tuple(_cell(value, i in floats) for i, value in enumerate(row)) for row in rows)
        for rows in sides
    )
    return mine == theirs
