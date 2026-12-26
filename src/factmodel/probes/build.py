"""Probe queries as neutral sqlglot ASTs.

Every probe returns counts only, under fixed column aliases that become measurement keys. No
query selects a value or an identifier from the data. Identifiers are always quoted when
rendered (``identify=True``), so mixed-case names survive on engines that fold case.

A probe that tests a fact also returns how many rows it read: the rows its check could have
failed on (``ROWS_READ``, D-032; the parents a ``rollup`` compared, D-035 and D-036). A result
over no row confirms nothing.
"""

import math
from collections.abc import Mapping, Sequence

from sqlglot import exp

# Measurement keys per probe kind, in select order.
METRICS: dict[str, tuple[str, ...]] = {
    "key_duplicates": ("duplicate_keys", "rows_read"),
    "join_match": ("source_rows", "orphans_left", "orphans_right", "target_rows"),
    "fan_out": ("max_fan_out", "rows_read"),
    "null_rate": ("row_count", "non_null"),
    "row_count": ("row_count",),
    "current_row_ties": ("tied_keys", "rows_read"),
    "value_set": ("distinct_values", "outside_values", "outside_rows", "rows_read"),
    "rollup": (
        "parents_compared",
        "exact",
        "within_rounding",
        "beyond",
        "parents_with_suppressed_child",
        "suppressed_parents_disclosed_children",
    ),
}

# The measurement key that holds the rows a probe read, per probe kind (D-032): the rows its
# check could have failed on. For ``rollup`` these are the parents it compared (D-035): the
# parents with nothing suppressed, the only ones ``beyond`` is counted among. ``row_count`` is
# not here: it is itself the count and carries its own bound.
ROWS_READ: dict[str, str] = {
    "key_duplicates": "rows_read",
    "join_match": "source_rows",
    "fan_out": "rows_read",
    "null_rate": "row_count",
    "current_row_ties": "rows_read",
    "value_set": "rows_read",
    "rollup": "parents_compared",
}


# The counts of a ``rollup`` that say a parent was compared (D-036). ``parents_compared`` counts
# the parents with nothing suppressed, also one whose value, or the sum of its children, is
# null; such a parent is in none of these three, and the check could not have failed on it.
ROLLUP_COMPARED: tuple[str, ...] = ("exact", "within_rounding", "beyond")


def _rollup_parts(measurement: Mapping[str, float | int]) -> float | int | None:
    """``exact + within_rounding + beyond``, or None when the measurement lacks one of them."""
    parts = [measurement[key] for key in ROLLUP_COMPARED if key in measurement]
    return sum(parts) if len(parts) == len(ROLLUP_COMPARED) else None


def rows_read(kind: str, measurement: Mapping[str, float | int]) -> float | int | None:
    """The rows the probe read, or None when its kind has no such key or the measurement does
    not hold it (a record written before the key, or a probe whose SQL does not return it).

    For a ``rollup`` these are the parents it compared a value of (D-036): the parents that
    are ``exact``, ``within_rounding`` or ``beyond``, and never more than ``parents_compared``.
    A measurement that lacks one of the three is read by ``parents_compared`` alone.
    """
    key = ROWS_READ.get(kind)
    count = measurement.get(key) if key is not None else None
    if kind != "rollup" or count is None:
        return count
    parts = _rollup_parts(measurement)
    return count if parts is None else min(count, parts)


# the counts of a join_match result, each a number of rows
JOIN_COUNTS = ("source_rows", "orphans_left", "orphans_right", "target_rows")


def _rows(count: float | int) -> str:
    return str(int(count)) if float(count).is_integer() else str(count)


def _no_count(key: str, measurement: Mapping[str, float | int]) -> str | None:
    """Why the value under the key is no count of rows, or None. A key the measurement does not
    hold is not named."""
    value = measurement.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not math.isfinite(value) or value < 0 or value != int(value):
        return f"{key} is {value}, not a whole number of rows"
    return None


def join_contradiction(
    measurement: Mapping[str, float | int], rows_of_source: float | int | None
) -> str | None:
    """Why the counts of a ``join_match`` measurement contradict each other, or None (D-049).

    A count of rows is a whole number that is not negative; the rows without a partner are
    among the rows read (``orphans_left`` among ``source_rows``, ``orphans_right`` among
    ``target_rows``); and the rows with a key are among the rows of the source, where the
    caller knows that count. A measurement that says otherwise counts nothing: one rule for
    ``fact probe intake``, the join table of a layer and ``fact status``."""
    for key in JOIN_COUNTS:
        if why := _no_count(key, measurement):
            return why
    pairs = [
        ("orphans_left", "source_rows", measurement.get("source_rows")),
        ("orphans_right", "target_rows", measurement.get("target_rows")),
        ("source_rows", "the row_count of the source", rows_of_source),
    ]
    for part, whole, every in pairs:
        some = measurement.get(part)
        if some is not None and every is not None and some > every:
            return f"{part} is {_rows(some)}, above {whole}, {_rows(every)}"
    return None


def null_rate_contradiction(measurement: Mapping[str, float | int]) -> str | None:
    """Why the counts of a ``null_rate`` measurement contradict each other, or None (D-070):
    both are whole numbers that are not negative, and the rows with a value (``non_null``) are
    among the rows (``row_count``). One rule for ``fact probe intake`` and ``fact status``."""
    for key in METRICS["null_rate"]:
        if why := _no_count(key, measurement):
            return why
    rows, some = measurement.get("row_count"), measurement.get("non_null")
    if rows is not None and some is not None and some > rows:
        return f"non_null is {_rows(some)}, above row_count, {_rows(rows)}"
    return None


def rollup_without_a_value(measurement: Mapping[str, float | int]) -> float | int:
    """The parents a ``rollup`` counts under ``parents_compared`` that are in none of
    ``exact``, ``within_rounding`` and ``beyond``: no value on one side, so nothing was
    compared (D-036). 0 when the measurement does not hold the four counts."""
    count = measurement.get(ROWS_READ["rollup"])
    parts = _rollup_parts(measurement)
    return 0 if count is None or parts is None else max(count - parts, 0)


def table(physical_name: str, alias: str) -> exp.Table:
    parts = physical_name.split(".")
    name = parts[-1]
    db = parts[-2] if len(parts) > 1 else None
    catalog = parts[-3] if len(parts) > 2 else None
    return exp.table_(name, db=db, catalog=catalog, alias=alias)


def column(alias: str, address: str) -> exp.Expr:
    """``alias.field``, or ``alias.struct.field`` for a nested path."""
    parts = address.split(".")
    if len(parts) == 1:
        return exp.column(parts[0], table=alias)
    return exp.Dot.build([exp.to_identifier(alias), *(exp.to_identifier(p) for p in parts)])


def _count() -> exp.Expr:
    return exp.Count(this=exp.Star())


def _not_null(cols: Sequence[exp.Expr]) -> exp.Expr:
    return exp.and_(*(exp.Not(this=exp.Is(this=c, expression=exp.Null())) for c in cols))


def _scalar(query: exp.Select, name: str) -> exp.Expr:
    return exp.alias_(exp.Subquery(this=query), name)


def key_duplicates(physical: str, keys: Sequence[str]) -> exp.Select:
    cols = [column("t", k) for k in keys]
    inner = (
        exp.select(*cols)
        .from_(table(physical, "t"))
        .where(_not_null(cols))
        .group_by(*cols)
        .having(exp.GT(this=_count(), expression=exp.Literal.number(1)))
    )
    # the rows with a key: the ones that could have been a duplicate
    read = exp.select(_count()).from_(table(physical, "t")).where(_not_null(cols))
    return exp.select(exp.alias_(_count(), "duplicate_keys"), _scalar(read, "rows_read")).from_(
        inner.subquery("d")
    )


def join_match(source: str, target: str, pairs: Sequence[tuple[str, str]]) -> exp.Select:
    """Source rows with a key, source rows that match no target row, and target rows no source
    row points to. ``pairs`` holds (source field, target field)."""
    on = exp.and_(*(exp.EQ(this=column("s", a), expression=column("t", b)) for a, b in pairs))
    return join_match_on(source, target, on, [column("s", a) for a, _ in pairs])


def join_match_on(
    source: str,
    target: str,
    on: exp.Expr,
    source_keys: Sequence[exp.Expr],
    source_filters: Sequence[exp.Expr] = (),
    target_filters: Sequence[exp.Expr] = (),
) -> exp.Select:
    """``join_match`` for any join condition over aliases ``s`` and ``t`` (D-017). A source row
    counts when every column in ``source_keys`` is not null and every source filter holds; a
    target row counts for ``orphans_right`` when every target filter holds."""
    keyed = exp.and_(_not_null(source_keys), *(f.copy() for f in source_filters))
    any_target = exp.select(exp.Literal.number(1)).from_(table(target, "t")).where(on)
    any_source = exp.select(exp.Literal.number(1)).from_(table(source, "s")).where(on.copy())
    source_rows = exp.select(_count()).from_(table(source, "s")).where(keyed)
    orphans_left = (
        exp.select(_count())
        .from_(table(source, "s"))
        .where(exp.and_(keyed.copy(), exp.Not(this=exp.Exists(this=any_target))))
    )
    target_rows = exp.select(_count()).from_(table(target, "t"))
    if target_filters:
        target_rows = target_rows.where(exp.and_(*(f.copy() for f in target_filters)))
    orphans_right = (
        exp.select(_count())
        .from_(table(target, "t"))
        .where(
            exp.and_(*(f.copy() for f in target_filters), exp.Not(this=exp.Exists(this=any_source)))
        )
    )
    return exp.select(
        _scalar(source_rows, "source_rows"),
        _scalar(orphans_left, "orphans_left"),
        _scalar(orphans_right, "orphans_right"),
        _scalar(target_rows, "target_rows"),
    )


def fan_out(target: str, fields: Sequence[str]) -> exp.Select:
    """The most target rows that share one join-key value: how many rows a source row meets."""
    return fan_out_on(target, [column("t", f) for f in fields])


def fan_out_on(
    target: str, keys: Sequence[exp.Expr], filters: Sequence[exp.Expr] = ()
) -> exp.Select:
    """``fan_out`` grouped by any target-side expressions over alias ``t``, counting target rows
    where every filter holds (D-017)."""
    keyed = exp.and_(_not_null(keys), *(f.copy() for f in filters))
    per_key = (
        exp.select(exp.alias_(_count(), "n"))
        .from_(table(target, "t"))
        .where(keyed)
        .group_by(*(k.copy() for k in keys))
    )
    # the target rows with a key: the ones that could have shared one
    read = exp.select(_count()).from_(table(target, "t")).where(keyed.copy())
    most = exp.Coalesce(
        this=exp.Max(this=exp.column("n", table="f")), expressions=[exp.Literal.number(0)]
    )
    return exp.select(exp.alias_(most, "max_fan_out"), _scalar(read, "rows_read")).from_(
        per_key.subquery("f")
    )


def fan_out_from(
    source: str,
    target: str,
    on: exp.Expr,
    source_keys: Sequence[str],
    source_filters: Sequence[exp.Expr] = (),
) -> exp.Select:
    """``fan_out`` counted from the source (D-051): the most target rows that one set of source
    values meets under ``on``, and the source rows that meet more than one.

    ``source_keys`` are the source fields ``on`` reads, over alias ``s``; a source row counts
    when every source filter holds. A field that holds no value is a value of its set: the
    join text may give such a row a partner (``s.until IS NULL OR ...``), and where it does
    not, the set meets no row. ``rows_read`` is the number of distinct sets of source values
    that met a target row: the ones that could have met two. ``repeated_rows`` is the number
    of source rows whose set met more than one."""
    cols = [column("s", k) for k in source_keys]
    # the count stands beside the source fields: a name one of them has, in any letter case,
    # would be read for the other
    taken = {k.rpartition(".")[2].lower() for k in source_keys}
    count = "c"
    while count in taken:
        count += "c"
    values = exp.select(*cols, exp.alias_(_count(), count)).from_(table(source, "s"))
    if source_filters:
        values = values.where(exp.and_(*(f.copy() for f in source_filters)))
    values = values.group_by(*(c.copy() for c in cols))
    per_set = (
        exp.select(
            exp.alias_(_count(), "n"),
            exp.alias_(exp.Max(this=exp.column(count, table="s")), "c"),
        )
        .from_(values.subquery("s"))
        .join(table(target, "t"), on=on)
        .group_by(*(c.copy() for c in cols))
    )
    zero = exp.Literal.number(0)
    most = exp.Coalesce(this=exp.Max(this=exp.column("n", table="f")), expressions=[zero])
    more_than_one = exp.GT(this=exp.column("n", table="f"), expression=exp.Literal.number(1))
    repeated = exp.Coalesce(
        this=exp.Sum(
            this=exp.Case(
                ifs=[exp.If(this=more_than_one, true=exp.column("c", table="f"))],
                default=zero.copy(),
            )
        ),
        expressions=[zero.copy()],
    )
    return exp.select(
        exp.alias_(most, "max_fan_out"),
        exp.alias_(_count(), "rows_read"),
        exp.alias_(repeated, "repeated_rows"),
    ).from_(per_set.subquery("f"))


def null_rate(physical: str, field: str) -> exp.Select:
    return exp.select(
        exp.alias_(_count(), "row_count"),
        exp.alias_(exp.Count(this=column("t", field)), "non_null"),
    ).from_(table(physical, "t"))


def row_count(physical: str) -> exp.Select:
    return exp.select(exp.alias_(_count(), "row_count")).from_(table(physical, "t"))


def current_row_ties(
    physical: str, keys: Sequence[str], rule: exp.Expr, alias: str = "t"
) -> exp.Select:
    """``alias`` is the name under which the rule reads the table."""
    cols = [column(alias, k) for k in keys]
    inner = (
        exp.select(*cols)
        .from_(table(physical, alias))
        .where(rule)
        .group_by(*cols)
        .having(exp.GT(this=_count(), expression=exp.Literal.number(1)))
    )
    # the rows the rule keeps: the ones that could have tied
    read = exp.select(_count()).from_(table(physical, alias)).where(rule.copy())
    return exp.select(exp.alias_(_count(), "tied_keys"), _scalar(read, "rows_read")).from_(
        inner.subquery("d")
    )


def _literal(value: str | float) -> exp.Expr:
    if isinstance(value, str):
        return exp.Literal.string(value)
    return exp.Literal.number(int(value) if float(value).is_integer() else value)


def value_set(physical: str, field: str, values: Sequence[str | float] | None = None) -> exp.Select:
    """How many distinct values a field holds, how many fall outside its declared domain, on
    how many rows, and how many rows hold a value: counts, never the values. Nulls are never
    outside the domain."""
    col = column("t", field)
    selects = [exp.alias_(exp.Count(this=exp.Distinct(expressions=[col])), "distinct_values")]
    if values:
        outside = exp.Not(this=exp.In(this=col, expressions=[_literal(v) for v in values]))
        case = exp.Case(ifs=[exp.If(this=outside, true=col)])
        selects.append(
            exp.alias_(exp.Count(this=exp.Distinct(expressions=[case])), "outside_values")
        )
        flag = exp.Case(ifs=[exp.If(this=outside.copy(), true=exp.Literal.number(1))])
        selects.append(exp.alias_(exp.Count(this=flag), "outside_rows"))
    # the rows with a value: a null is never outside the domain
    selects.append(exp.alias_(exp.Count(this=col.copy()), "rows_read"))
    return exp.select(*selects).from_(table(physical, "t"))


def _flag(predicate: exp.Expr | None) -> exp.Expr:
    if predicate is None:
        return exp.Literal.number(0)
    one, zero = exp.Literal.number(1), exp.Literal.number(0)
    return exp.Case(ifs=[exp.If(this=predicate, true=one)], default=zero)


def _count_if(condition: exp.Expr, name: str) -> exp.Expr:
    total = exp.Sum(this=_flag(condition))
    return exp.alias_(exp.Coalesce(this=total, expressions=[exp.Literal.number(0)]), name)


def rollup(
    physical: str,
    hierarchy: exp.Expr,
    code_field: str,
    equal_fields: Sequence[str],
    value: exp.Expr,
    suppressed: exp.Expr | None,
) -> exp.Select:
    """Each parent row against the sum of its children at one level (D-020).

    ``hierarchy`` relates a child row ``c`` to its parent row ``p`` through ``code_field``;
    ``equal_fields`` are the other key fields both share. ``value`` and ``suppressed`` are
    written over alias ``t`` and requalified for each side. Counts only.
    """

    def side(node: exp.Expr, alias: str) -> exp.Expr:
        node = node.copy()
        for col in node.find_all(exp.Column):
            col.set("table", exp.to_identifier(alias))
        return node

    on = exp.and_(
        hierarchy.copy(),
        *(exp.EQ(this=column("c", f), expression=column("p", f)) for f in equal_fields),
    )
    keys = [column("p", f) for f in [code_field, *equal_fields]]
    pairs = (
        exp.select(
            exp.alias_(exp.Max(this=side(value, "p")), "parent_value"),
            exp.alias_(
                exp.Max(this=_flag(side(suppressed, "p") if suppressed else None)),
                "parent_suppressed",
            ),
            exp.alias_(_count(), "children"),
            exp.alias_(exp.Sum(this=side(value, "c")), "child_sum"),
            exp.alias_(
                exp.Sum(this=_flag(side(suppressed, "c") if suppressed else None)),
                "suppressed_children",
            ),
        )
        .from_(table(physical, "p"))
        .join(table(physical, "c"), on=on)
        .group_by(*keys)
    )

    def col(name: str) -> exp.Expr:
        return exp.column(name, table="r")

    zero = exp.Literal.number(0)
    clean = exp.and_(
        exp.EQ(this=col("parent_suppressed"), expression=zero),
        exp.EQ(this=col("suppressed_children"), expression=zero.copy()),
    )
    diff = exp.Abs(this=exp.Sub(this=col("child_sum"), expression=col("parent_value")))
    return exp.select(
        _count_if(clean, "parents_compared"),
        _count_if(
            exp.and_(clean.copy(), exp.EQ(this=col("child_sum"), expression=col("parent_value"))),
            "exact",
        ),
        _count_if(
            exp.and_(
                clean.copy(),
                exp.GT(this=diff, expression=zero.copy()),
                exp.LTE(this=diff.copy(), expression=col("children")),
            ),
            "within_rounding",
        ),
        _count_if(
            exp.and_(clean.copy(), exp.GT(this=diff.copy(), expression=col("children"))), "beyond"
        ),
        _count_if(
            exp.GT(this=col("suppressed_children"), expression=zero.copy()),
            "parents_with_suppressed_child",
        ),
        _count_if(
            exp.and_(
                exp.EQ(this=col("parent_suppressed"), expression=exp.Literal.number(1)),
                exp.LT(this=col("suppressed_children"), expression=col("children")),
            ),
            "suppressed_parents_disclosed_children",
        ),
    ).from_(pairs.subquery("r"))
