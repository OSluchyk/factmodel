"""Key and join proposals measured on data (``fact propose keys``, ``fact propose joins``).

Both commands read a snapshot of a source and measure the live source through the ``sql``
adapter, counts only. ``keys`` tests single columns and column pairs of every table that
declares no primary key for uniqueness and non-null. ``joins`` tests every type-compatible
column pair across tables for inclusion: the share of the source column's distinct non-null
values that exist in the target column, where the target column (or pair) is unique. An
inclusion to a target that repeats is measured for two bounded kinds of target and listed
apart from the candidates (D-052). An inclusion that uses only the low end of its target key is
listed apart too (D-055).
Candidates go to ``drafts/<source>/keys.yaml`` and ``drafts/<source>/joins.yaml``, each with a
measurement record (``status: inferred``), never into ``physical/``: a person, not this code,
turns a candidate into a key or a relationship. The method is a brute-force check with two
prunings, adequate for tens of tables (``spec/ALGORITHMS.md``, section 4).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import combinations
from typing import Any

from sqlglot import exp

from factmodel import vocabulary
from factmodel.core.drafts import slug
from factmodel.model.types import Snapshot, SnapshotObject
from factmodel.probes import build

KEYS_FILE = "keys.yaml"
JOINS_FILE = "joins.yaml"
HEADER = "# written by fact propose - a proposal, not a model file; the gate never reads drafts/"


def key_classes() -> frozenset[str]:
    """Type classes a key or a join column may have (``vocabulary:key_type_class``)."""
    return frozenset(vocabulary.load()["key_type_class"])


# Queries (neutral sqlglot ASTs, rendered per dialect, counts only) ---------------------------


def column_stats(physical: str, fields: Sequence[str]) -> exp.Select:
    """Row count, non-null count and distinct count of every field, in one query."""
    selects: list[exp.Expr] = [exp.alias_(exp.Count(this=exp.Star()), "row_count")]
    for i, name in enumerate(fields):
        col = build.column("t", name)
        selects.append(exp.alias_(exp.Count(this=col), f"non_null_{i}"))
        distinct = exp.Count(this=exp.Distinct(expressions=[col.copy()]))
        selects.append(exp.alias_(distinct, f"distinct_{i}"))
    return exp.select(*selects).from_(build.table(physical, "t"))


def _not_null(cols: Sequence[exp.Expr]) -> exp.Expr:
    return exp.and_(*(exp.Not(this=exp.Is(this=c.copy(), expression=exp.Null())) for c in cols))


def _count() -> exp.Expr:
    return exp.Count(this=exp.Star())


def _scalar(query: exp.Select, name: str) -> exp.Expr:
    return exp.alias_(exp.Subquery(this=query), name)


def pair_stats(physical: str, fields: Sequence[str]) -> exp.Select:
    """Rows where every field is not null, and distinct combinations among them."""
    cols = [build.column("t", f) for f in fields]
    table = build.table(physical, "t")
    non_null = exp.select(_count()).from_(table).where(_not_null(cols))
    inner = exp.select(*cols).distinct().from_(table.copy()).where(_not_null(cols))
    distinct = exp.select(_count()).from_(inner.subquery("d"))
    return exp.select(_scalar(non_null, "non_null"), _scalar(distinct, "distinct"))


def inclusion(
    source: str, source_fields: Sequence[str], target: str, target_fields: Sequence[str]
) -> exp.Select:
    """Distinct non-null source values (or combinations), and how many exist in the target."""
    s_cols = [build.column("s", f) for f in source_fields]
    projected = [exp.alias_(c, f"c{i}") for i, c in enumerate(s_cols)]
    distinct = (
        exp.select(*projected).distinct().from_(build.table(source, "s")).where(_not_null(s_cols))
    )
    on = exp.and_(
        *(
            exp.EQ(this=build.column("t", tf), expression=exp.column(f"c{i}", table="d"))
            for i, tf in enumerate(target_fields)
        )
    )
    exists = exp.select(exp.Literal.number(1)).from_(build.table(target, "t")).where(on)
    total = exp.select(_count()).from_(distinct.subquery("d"))
    included = (
        exp.select(_count()).from_(distinct.copy().subquery("d")).where(exp.Exists(this=exists))
    )
    return exp.select(_scalar(total, "source_distinct"), _scalar(included, "included"))


def outside_range(source: str, source_field: str, target: str, target_field: str) -> exp.Select:
    """How many target rows lie below the smallest source value, and how many above the largest.
    The database compares: no value of the source leaves it."""

    def rows(beyond: type[exp.Binary], bound: type[exp.AggFunc]) -> exp.Select:
        end = exp.select(bound(this=build.column("s", source_field)))
        end = end.from_(build.table(source, "s"))
        where = beyond(this=build.column("t", target_field), expression=exp.Subquery(this=end))
        return exp.select(_count()).from_(build.table(target, "t")).where(where)

    return exp.select(
        _scalar(rows(exp.LT, exp.Min), "below"), _scalar(rows(exp.GT, exp.Max), "above")
    )


def before(physical: str, pairs: Sequence[tuple[str, str]]) -> exp.Select:
    """For every pair of date columns, the rows whose first is before the second."""
    selects: list[exp.Expr] = []
    for i, (a, b) in enumerate(pairs):
        lt = exp.LT(this=build.column("t", a), expression=build.column("t", b))
        selects.append(exp.alias_(exp.Sum(this=exp.Case(ifs=[exp.If(this=lt, true=exp.Literal.number(1))], default=exp.Literal.number(0))), f"before_{i}"))
    return exp.select(*selects).from_(build.table(physical, "t"))


def _starts_where_it_ends(n: exp.Expr, e: exp.Expr, dialect: str, timestamp: bool) -> exp.Expr:
    """The next start is the end; or the day after it; or, for a timestamp, within a second."""

    def plus(col: exp.Expr, unit: str) -> exp.Expr:
        if dialect == "sqlite":
            fmt = "%Y-%m-%d %H:%M:%f"
            args = [exp.Literal.string(fmt), col.copy()]
            return exp.Anonymous(this="STRFTIME", expressions=[*args, exp.Literal.string(f"+1 {unit}")] if unit else args)
        if not unit:
            return col.copy()
        return exp.Add(this=col.copy(), expression=exp.Interval(this=exp.Literal.string("1"), unit=exp.var(unit.upper())))

    day = exp.EQ(this=plus(n, ""), expression=plus(e, "day"))
    if not timestamp:
        return exp.paren(exp.or_(exp.EQ(this=n.copy(), expression=e.copy()), day))
    close = exp.and_(exp.GTE(this=n.copy(), expression=e.copy()), exp.LTE(this=plus(n, ""), expression=plus(e, "second")))
    return exp.paren(exp.or_(close, day))


def chain(physical: str, field: str, start: str, ends: Sequence[str], dialect: str = "", timestamp: bool = False) -> exp.Select:
    """Rows with a next row of the same value by start; among them, for each end column, the
    rows whose next row starts at the end or at most a day after it."""
    v, s = build.column("t", field), build.column("t", start)
    nxt = exp.Window(this=exp.Lead(this=s.copy()), partition_by=[v.copy()], order=exp.Order(expressions=[exp.Ordered(this=s.copy(), nulls_first=False)]))
    inner = exp.select(exp.alias_(s.copy(), "s"), exp.alias_(nxt, "n"), *(exp.alias_(build.column("t", e), f"e{i}") for i, e in enumerate(ends)))
    inner = inner.from_(build.table(physical, "t")).where(_not_null([v, s]))
    w = lambda c: exp.column(c, table="w")
    out: list[exp.Expr] = [exp.alias_(exp.Count(this=w("n")), "next_rows")]
    for i, _ in enumerate(ends):
        on = exp.and_(exp.GT(this=w(f"e{i}"), expression=w("s")), _starts_where_it_ends(w("n"), w(f"e{i}"), dialect, timestamp))
        out.append(exp.alias_(exp.Sum(this=exp.Case(ifs=[exp.If(this=on, true=exp.Literal.number(1))], default=exp.Literal.number(0))), f"follow_{i}"))
    return exp.select(*out).from_(inner.subquery("w"))


# Measurements ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ColumnStats:
    object: str
    field: str
    type_class: str
    row_count: int
    non_null: int
    distinct: int

    @property
    def unique(self) -> bool:
        """Every non-null value appears once: fit to be referenced."""
        return self.non_null > 0 and self.distinct == self.non_null

    @property
    def key(self) -> bool:
        """Unique and never null: fit to be a primary key."""
        return self.unique and self.non_null == self.row_count


Runner = Callable[[list[tuple[str, str]]], list[dict[str, Any]]]


@dataclass
class Session:
    """Runs rendered queries, keeps the count and the failures."""

    run: Runner
    dialect: str
    queries: int = 0
    failed: list[str] = field(default_factory=list)
    # targets propose_joins could not use: (table, column, non-null rows, distinct values)
    not_unique: list[tuple[str, str, int, int]] = field(default_factory=list)
    # inclusions to a target that repeats, and the tables that may hold a row per version (D-052)
    repeats: list["RepeatingTarget"] = field(default_factory=list)
    versions: list["Versions"] = field(default_factory=list)
    # inclusions that use only the low end of a target key (D-055)
    low: list["LowInTarget"] = field(default_factory=list)
    version_queries: int = 0

    def one(self, query_id: str, query: exp.Select) -> dict[str, float] | None:
        sql = query.sql(dialect=self.dialect, identify=True)
        self.queries += 1
        result = self.run([(query_id, sql)])[0]
        if "error" in result:
            self.failed.append(query_id)
            return None
        measurement: dict[str, float] = result["measurement"]
        return measurement


def _tables(snap: Snapshot) -> list[SnapshotObject]:
    return [o for o in snap.objects if o.object_type == "table"]


def _candidate_fields(obj: SnapshotObject) -> list[tuple[str, str]]:
    """Top-level fields whose type class may carry a key: (name, type class)."""
    classes = key_classes()
    out = []
    for f in obj.fields:
        cls = f.type_class or "other"
        if f.path is None and cls in classes:
            out.append((f.name, cls))
    return out


def stats_of(session: Session, obj: SnapshotObject) -> dict[str, ColumnStats]:
    """Column statistics of one table, by field name; empty when the query failed."""
    fields = _candidate_fields(obj)
    if not fields:
        return {}
    got = session.one(f"stats-{slug(obj.name)}", column_stats(obj.name, [n for n, _ in fields]))
    if got is None:
        return {}
    rows = int(got["row_count"])
    return {
        name: ColumnStats(
            obj.name, name, cls, rows, int(got[f"non_null_{i}"]), int(got[f"distinct_{i}"])
        )
        for i, (name, cls) in enumerate(fields)
    }


def _declared(obj: SnapshotObject, kinds: Sequence[str]) -> list[tuple[str, ...]]:
    return [tuple(c.fields) for c in obj.constraints or [] if c.constraint_type in kinds]


# Keys ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class KeyCandidate:
    object: str
    fields: tuple[str, ...]
    row_count: int
    non_null: int
    distinct: int


def propose_keys(
    snap: Snapshot, session: Session, max_columns: int = 2
) -> tuple[list[KeyCandidate], list[str]]:
    """Unique, non-null columns and column pairs of every table without a primary key.

    A pair is tried only when neither column is a key on its own (minimal keys), both are
    never null, and the product of their distinct counts reaches the row count; otherwise the
    pair cannot be unique. Returns the candidates and the tables that were skipped, with why.
    """
    if max_columns not in (1, 2):
        raise ValueError("--max-columns is 1 or 2")
    candidates: list[KeyCandidate] = []
    skipped: list[str] = []
    for obj in sorted(_tables(snap), key=lambda o: o.name):
        if _declared(obj, ["primary_key"]):
            skipped.append(f"{obj.name}: declares a primary key")
            continue
        stats = stats_of(session, obj)
        if not stats:
            skipped.append(f"{obj.name}: no column of a key type class, or the query failed")
            continue
        rows = next(iter(stats.values())).row_count
        if rows == 0:
            skipped.append(f"{obj.name}: no rows")
            continue
        singles = [s for s in stats.values() if s.key]
        for s in singles:
            candidates.append(KeyCandidate(obj.name, (s.field,), rows, s.non_null, s.distinct))
        if max_columns < 2:
            continue
        rest = [s for s in stats.values() if not s.key and s.non_null == rows]
        for a, b in combinations(rest, 2):
            if a.distinct * b.distinct < rows:
                continue
            got = session.one(
                f"pair-{slug(obj.name)}-{slug(a.field)}-{slug(b.field)}",
                pair_stats(obj.name, [a.field, b.field]),
            )
            if got is None:
                continue
            non_null, distinct = int(got["non_null"]), int(got["distinct"])
            if non_null == rows and distinct == rows:
                candidates.append(
                    KeyCandidate(obj.name, (a.field, b.field), rows, non_null, distinct)
                )
    return candidates, skipped


# Joins -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class JoinCandidate:
    source: str
    source_fields: tuple[str, ...]
    target: str
    target_fields: tuple[str, ...]
    source_distinct: int
    included: int
    target_distinct: int
    source_unique: bool

    @property
    def inclusion(self) -> float:
        return round(self.included / self.source_distinct, 6) if self.source_distinct else 0.0

    @property
    def coverage(self) -> float:
        """The share of the target's distinct values the source reaches: reported, not a rule."""
        return round(self.included / self.target_distinct, 6) if self.target_distinct else 0.0

    @property
    def cardinality(self) -> str:
        """From the uniqueness side only: the target is unique by construction."""
        return "one_to_one" if self.source_unique else "many_to_one"


def _suffix(name: str) -> str:
    head, sep, tail = name.partition("_")
    return tail if sep and len(head) <= 3 and tail else name


def name_note(a: str, b: str) -> str:
    """How the two column names relate. Reported for the reader; never a criterion."""
    if a == b:
        return "same column name (reported, not a criterion)"
    if _suffix(a) == _suffix(b):
        return f"names share the suffix {_suffix(a)} (reported, not a criterion)"
    short, long = sorted((a, b), key=len)
    if short in long:
        return f"{short} is part of {long} (reported, not a criterion)"
    return "names differ (reported, not a criterion)"


def unique_pairs(
    snap: Snapshot, keys: Mapping[str, Sequence[Sequence[str]]]
) -> dict[str, list[tuple[str, ...]]]:
    """Two-column keys per table: declared primary or unique constraints, and the pairs a
    ``keys`` proposal found (``drafts/<source>/keys.yaml``)."""
    out: dict[str, list[tuple[str, ...]]] = {}
    for obj in _tables(snap):
        pairs: list[tuple[str, ...]] = [
            k for k in _declared(obj, ["primary_key", "unique"]) if len(k) == 2
        ]
        pairs += [tuple(k) for k in keys.get(obj.name, []) if len(k) == 2]
        seen: list[tuple[str, ...]] = []
        for p in pairs:
            if p not in seen:
                seen.append(p)
        out[obj.name] = seen
    return out


# Targets that repeat (D-052) ---------------------------------------------------------------------

NEARLY_UNIQUE = "nearly_unique"
ROW_PER_VERSION = "row_per_version"
DUPLICATE_SHARE = 0.01
# The share of a repeating column's distinct values that one column of another table must
# reach before its table is said to look like one with a row per version.
REFERENCED = 0.5
# Type classes of the key vocabulary that name a thing, and those that say when.
_IDENTIFIERS = frozenset({"integer", "text"})
_DATES = frozenset({"date", "timestamp"})


@dataclass(frozen=True)
class RepeatingTarget:
    """An inclusion at or above the threshold to a target column that is not unique. Not a
    candidate: the counts do not say how many target rows a source row finds."""

    source: str
    source_field: str
    target: str
    target_field: str
    source_distinct: int
    included: int
    target_non_null: int
    target_distinct: int
    reason: str

    @property
    def inclusion(self) -> float:
        return round(self.included / self.source_distinct, 6) if self.source_distinct else 0.0

    @property
    def coverage(self) -> float:
        return round(self.included / self.target_distinct, 6) if self.target_distinct else 0.0

    @property
    def duplicate_rows(self) -> int:
        return self.target_non_null - self.target_distinct


@dataclass(frozen=True)
class VersionsHint:
    """A table whose rows have the shape of a row per version, and that other tables refer to."""

    object: str
    field: str
    unique_with: str
    other_dates: tuple[str, ...]
    included_columns: int
    row_count: int
    distinct: int


def nearly_unique(column: ColumnStats, share: float) -> bool:
    """Not unique, and the rows beyond the first of each value are at most the share."""
    # the share as the decimal the person wrote, so that an exact share is inside the bound
    bound = Fraction(str(share)) * column.non_null
    return 0 < column.non_null - column.distinct <= bound


FOLLOW = Fraction(4, 5)


@dataclass(frozen=True)
class Versions:
    object: str
    fields: tuple[str, ...]
    start: str
    end: str
    row_count: int
    distinct: int
    next_rows: int
    follow: int
    null_starts: int


def _versions(session: Session, tables: Sequence[SnapshotObject], stats: Mapping[str, Mapping[str, ColumnStats]]) -> list[Versions]:
    out: list[Versions] = []
    for obj in tables:
        cols = stats[obj.name]
        dates = [c for c in cols.values() if c.type_class in _DATES and c.non_null]
        ids = [c for c in cols.values() if c.type_class in _IDENTIFIERS and c.non_null == c.row_count and c.distinct < c.row_count]
        pairs = [(a, b) for a in dates for b in dates if a is not b and a.type_class == b.type_class]
        if not pairs or not ids:
            continue
        got = session.one(f"before-{slug(obj.name)}", before(obj.name, [(a.field, b.field) for a, b in pairs]))
        if got is None:
            continue
        lt = {(a.field, b.field): int(got[f"before_{i}"] or 0) for i, (a, b) in enumerate(pairs)}
        found: list[tuple[int, int, int, ColumnStats, ColumnStats, str]] = []
        for c in ids:
            for s in dates:
                least = FOLLOW * (s.non_null - c.distinct)
                if least <= 0 or c.distinct * (s.distinct - 1) < least:
                    continue
                ends = [b.field for a, b in pairs if a is s and lt[(s.field, b.field)] >= least]
                if not ends:
                    continue
                got = session.one(f"chain-{slug(obj.name)}-{slug(c.field)}-{slug(s.field)}", chain(obj.name, c.field, s.field, ends, session.dialect, s.type_class == "timestamp"))
                if got is None or not got["next_rows"]:
                    continue
                n = int(got["next_rows"])
                for i, e in enumerate(ends):
                    k = int(got[f"follow_{i}"] or 0)
                    if k and k >= FOLLOW * n:
                        found.append((n, k, lt[(s.field, e)], c, s, e))
        if not found:
            continue
        # the identifier is the column with the most rows that follow: another column that joins
        # two identifiers, or splits one, loses some; on a tie, the fewest that do not follow
        most = max((f[1], -f[0], f[2]) for f in found)
        best = next(f for f in found if (f[1], -f[0], f[2]) == most)
        same = [f for f in found if (f[1], f[0], f[4].field, f[5]) == (best[1], best[0], best[4].field, best[5])]
        out.append(Versions(obj.name, tuple(f[3].field for f in same), best[4].field, best[5], best[3].row_count, best[3].distinct, best[0], best[1], best[4].row_count - best[4].non_null))
    return out


# Candidates at the low end of their target key (D-055) --------------------------------------------

LOW_BELOW = Fraction(1, 100)
LOW_ABOVE = Fraction(1, 2)
# The type classes the rule judges. A class added to the key vocabulary later is not judged,
# and costs no query, until it is added here.
_RANGED = frozenset({"integer", "decimal", "date", "time", "timestamp"})


@dataclass(frozen=True)
class LowInTarget:
    """An inclusion that starts at the first values of the target key and stops before its
    middle, as every column of small numbers does. ``below`` and ``above`` count the target
    values outside the range of the source values."""

    candidate: JoinCandidate
    below: int
    above: int


def low_in_target(
    session: Session, candidate: JoinCandidate, type_class: str
) -> LowInTarget | None:
    """The candidate with its two counts when it is low in its target, else ``None``.

    One query, and none where the answer is known: a type class outside ``_RANGED``, or a
    source that holds more than half of the target values, which leaves fewer than half above
    it. ``None`` too when the query failed: the candidate stays where it was.
    """
    total = candidate.target_distinct
    if type_class not in _RANGED or candidate.included > (1 - LOW_ABOVE) * total:
        return None
    source, target = candidate.source, candidate.target
    a, b = candidate.source_fields[0], candidate.target_fields[0]
    got = session.one(
        f"range-{slug(source)}-{slug(a)}-{slug(target)}-{slug(b)}",
        outside_range(source, a, target, b),
    )
    if got is None:
        return None
    below, above = int(got["below"]), int(got["above"])
    if below > LOW_BELOW * total or above < LOW_ABOVE * total:
        return None
    return LowInTarget(candidate, below, above)


def propose_joins(
    snap: Snapshot,
    session: Session,
    threshold: float = 0.999,
    keys: Mapping[str, Sequence[Sequence[str]]] | None = None,
    duplicate_share: float = DUPLICATE_SHARE,
    pairs_searched: bool = False,
) -> tuple[list[JoinCandidate], list[str]]:
    """Inclusions at or above the threshold from every column to every unique column of
    another table of the same type class, and from column pairs to unique column pairs.

    Pruning: a source with more distinct values than the target divided by the threshold
    cannot reach it; a pair is tried only when each of its columns is included on its own.

    A target column that repeats is measured in two cases (D-052): its duplicate rows are at
    most ``duplicate_share`` of its rows, or it has the shape of a version identifier
    (``_version_shapes``). Such inclusions go to ``session.repeats``, never to the candidates.
    ``pairs_searched`` says that ``keys`` holds the result of a search over column pairs.

    An inclusion of one column that uses only the low end of its target key (D-055,
    ``low_in_target``) goes to ``session.low``, not to the candidates.
    """
    if not 0 < threshold <= 1:
        raise ValueError("--threshold is a share between 0 and 1")
    if not 0 <= duplicate_share < 1:
        raise ValueError("--duplicate-share is a share from 0 up to, not including, 1")
    tables = sorted(_tables(snap), key=lambda o: o.name)
    stats = {obj.name: stats_of(session, obj) for obj in tables}
    skipped = [
        f"{name}: no column of a key type class, or the query failed"
        for name, s in stats.items()
        if not s
    ]
    pairs = unique_pairs(snap, keys or {})
    # A table without a unique column and without a unique pair cannot be referenced. Its
    # columns that come close to a key (not unique, at most two rows a value on average) are
    # named, so a missing join is explained by the measurement and not left to the reader.
    # No query is added for this. A table a pair can reference is left alone: a long text
    # column of it, such as a comment, comes close to a key and is no one's target.
    for name, columns in stats.items():
        if columns and not any(c.unique for c in columns.values()) and not pairs.get(name):
            session.not_unique += [
                (name, c.field, c.non_null, c.distinct)
                for c in columns.values()
                if c.distinct < c.non_null <= 2 * c.distinct
            ]
    q0 = session.queries
    session.versions = _versions(session, tables, stats)
    session.version_queries = session.queries - q0
    shapes = {(v.object, f) for v in session.versions for f in v.fields}
    candidates: list[JoinCandidate] = []
    cache: dict[tuple[str, str, str, str], tuple[int, int] | None] = {}

    def single(a: ColumnStats, b: ColumnStats) -> tuple[int, int] | None:
        key = (a.object, a.field, b.object, b.field)
        if key not in cache:
            got = session.one(
                f"inc-{slug(a.object)}-{slug(a.field)}-{slug(b.object)}-{slug(b.field)}",
                inclusion(a.object, [a.field], b.object, [b.field]),
            )
            cache[key] = (int(got["source_distinct"]), int(got["included"])) if got else None
        return cache[key]

    for src in tables:
        for tgt in tables:
            if src.name == tgt.name or not stats[src.name] or not stats[tgt.name]:
                continue
            for a in stats[src.name].values():
                for b in stats[tgt.name].values():
                    if a.type_class != b.type_class or a.distinct == 0:
                        continue
                    if b.distinct < threshold * a.distinct:
                        continue
                    reason = None
                    if not b.unique:
                        if (tgt.name, b.field) in shapes:
                            reason = ROW_PER_VERSION
                        elif nearly_unique(b, duplicate_share):
                            reason = NEARLY_UNIQUE
                        else:
                            continue
                    got = single(a, b)
                    if got is None:
                        continue
                    total, included = got
                    if reason and total and included / total >= threshold:
                        session.repeats.append(
                            RepeatingTarget(
                                src.name,
                                a.field,
                                tgt.name,
                                b.field,
                                total,
                                included,
                                b.non_null,
                                b.distinct,
                                reason,
                            )
                        )
                    elif total and included / total >= threshold:
                        candidate = JoinCandidate(
                            src.name,
                            (a.field,),
                            tgt.name,
                            (b.field,),
                            total,
                            included,
                            b.distinct,
                            a.unique,
                        )
                        low = low_in_target(session, candidate, a.type_class)
                        if low is None:
                            candidates.append(candidate)
                        else:
                            session.low.append(low)
            for b_pair in pairs.get(tgt.name, []):
                b1, b2 = (stats[tgt.name].get(f) for f in b_pair)
                if b1 is None or b2 is None:
                    continue
                for a1, a2 in combinations(stats[src.name].values(), 2):
                    for x, y in ((a1, a2), (a2, a1)):
                        if (x.type_class, y.type_class) != (b1.type_class, b2.type_class):
                            continue
                        if x.distinct == 0 or y.distinct == 0:
                            continue
                        if any(
                            (got := single(p, q)) is None
                            or not got[0]
                            or got[1] / got[0] < threshold
                            for p, q in ((x, b1), (y, b2))
                        ):
                            continue
                        got_pair = session.one(
                            f"inc-{slug(src.name)}-{slug(x.field)}-{slug(y.field)}-{slug(tgt.name)}",
                            inclusion(src.name, [x.field, y.field], tgt.name, list(b_pair)),
                        )
                        if got_pair is None:
                            continue
                        total, included = (
                            int(got_pair["source_distinct"]),
                            int(got_pair["included"]),
                        )
                        if total and included / total >= threshold:
                            target_distinct = session.one(
                                f"pair-{slug(tgt.name)}-{slug(b1.field)}-{slug(b2.field)}",
                                pair_stats(tgt.name, list(b_pair)),
                            )
                            candidates.append(
                                JoinCandidate(
                                    src.name,
                                    (x.field, y.field),
                                    tgt.name,
                                    tuple(b_pair),
                                    total,
                                    included,
                                    int(target_distinct["distinct"]) if target_distinct else 0,
                                    total == next(iter(stats[src.name].values())).row_count,
                                )
                            )
    return candidates, skipped


# Named keys (D-024) -----------------------------------------------------------------------------


@dataclass(frozen=True)
class NamedKey:
    """A column list a person named, measured as it is: no search, no minimality."""

    object: str
    fields: tuple[str, ...]
    row_count: int
    non_null: int
    distinct: int

    @property
    def unique(self) -> bool:
        """Never null and no combination twice: fit to be a primary key."""
        return self.row_count > 0 and self.non_null == self.distinct == self.row_count

    @property
    def duplicate_rows(self) -> int:
        """Rows beyond the first of each combination, among the rows without a null."""
        return self.non_null - self.distinct

    @property
    def repeats(self) -> bool:
        """Some combination occurs more than once: the table may keep versions of a thing."""
        return self.duplicate_rows > 0


VERSIONS_HINT = (
    "; the combinations repeat: if these columns name one thing and the table keeps a row "
    "for each change or each load, state keys.versions and keys.version_of on the entity, "
    "with evidence of the load pattern; this count does not say which"
)


def parse_named_key(text: str) -> tuple[str, tuple[str, ...]]:
    """``<table>:<column>,<column>,...`` as (table, columns)."""
    table, sep, columns = text.partition(":")
    fields = tuple(c.strip() for c in columns.split(",") if c.strip())
    if not sep or not table.strip() or not fields:
        raise ValueError(f"--key {text!r}: write <table>:<column>,<column>,...")
    if len(set(fields)) != len(fields):
        raise ValueError(f"--key {text!r}: a column is named twice")
    return table.strip(), fields


def measure_named_keys(
    snap: Snapshot, session: Session, named: Sequence[tuple[str, Sequence[str]]]
) -> list[NamedKey]:
    """Row count, rows without a null and distinct combinations of every named column list.

    Two queries per list, whatever its length. The table and every column must be in the
    snapshot; a type class that cannot carry a key is not refused, because the person named it.
    """
    tables = {o.name: o for o in _tables(snap)}
    out: list[NamedKey] = []
    for table, fields in named:
        obj = tables.get(table)
        if obj is None:
            raise ValueError(f"--key: no table {table!r} in the snapshot")
        known = {f.name for f in obj.fields if f.path is None}
        missing = [f for f in fields if f not in known]
        if missing:
            raise ValueError(f"--key: {table} has no column {', '.join(missing)}")
        key_id = "-".join(slug(f) for f in fields)
        rows = session.one(f"rows-{slug(table)}", build.row_count(obj.name))
        got = session.one(f"named-{slug(table)}-{key_id}", pair_stats(obj.name, list(fields)))
        if rows is None or got is None:
            continue
        out.append(
            NamedKey(
                table,
                tuple(fields),
                int(rows["row_count"]),
                int(got["non_null"]),
                int(got["distinct"]),
            )
        )
    return out


# Documents -------------------------------------------------------------------------------------


def _evidence_id(*parts: str) -> str:
    value = "-".join(["ev", "propose", *parts]).replace("_", "-")
    return value if len(value) <= 64 else slug(value)


def _record(
    record_id: str,
    snap: Snapshot,
    pin: str,
    day: str,
    meta: Mapping[str, str],
    measurement: dict[str, float],
    note: str,
) -> dict[str, Any]:
    return {
        "id": record_id,
        "source": snap.source,
        "pin": pin,
        "measurement": measurement,
        "status": "inferred",
        "read_on": day,
        "environment": meta["environment"],
        "data_quality": meta["data_quality"],
        "note": note,
    }


def keys_document(
    snap: Snapshot,
    candidates: Sequence[KeyCandidate],
    skipped: Sequence[str],
    session: Session,
    pin: str,
    day: str,
    meta: Mapping[str, str],
    max_columns: int,
    named: Sequence[NamedKey] = (),
) -> dict[str, Any]:
    objects: dict[str, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    named_items: list[dict[str, Any]] = []
    for key in named:
        entity = slug(key.object)
        record_id = _evidence_id("named-key", entity, *(slug(f) for f in key.fields))
        named_items.append(
            {
                "object": key.object,
                "entity": entity,
                "fields": list(key.fields),
                "unique": key.unique,
                "row_count": key.row_count,
                "duplicate_rows": key.duplicate_rows,
                "status": "inferred",
                "evidence": [record_id],
            }
        )
        verdict = "unique and never null" if key.unique else "not a key"
        records.append(
            _record(
                record_id,
                snap,
                pin,
                day,
                meta,
                {
                    "row_count": key.row_count,
                    "non_null": key.non_null,
                    "null_count": key.row_count - key.non_null,
                    "distinct": key.distinct,
                    "duplicate_rows": key.duplicate_rows,
                },
                f"fact propose keys --key: a named column list, {verdict} on this data; "
                "measured, not found" + (VERSIONS_HINT if key.repeats else ""),
            )
        )
    for c in candidates:
        entity = slug(c.object)
        item = objects.setdefault(
            c.object,
            {"object": c.object, "entity": entity, "row_count": c.row_count, "candidates": []},
        )
        record_id = _evidence_id("key", entity, *(slug(f) for f in c.fields))
        item["candidates"].append(
            {"fields": list(c.fields), "status": "inferred", "evidence": [record_id]}
        )
        records.append(
            _record(
                record_id,
                snap,
                pin,
                day,
                meta,
                {
                    "row_count": c.row_count,
                    "non_null": c.non_null,
                    "null_count": c.row_count - c.non_null,
                    "distinct": c.distinct,
                },
                "fact propose keys: unique and never null on this data; a candidate, not a key",
            )
        )
    return {
        "proposal": "keys",
        "source": snap.source,
        "snapshot_pin": snap.pin,
        "proposed_on": day,
        "environment": meta["environment"],
        "data_quality": meta["data_quality"],
        "max_columns": max_columns,
        "queries": session.queries,
        "skipped": list(skipped) + [f"query failed: {q}" for q in session.failed],
        "objects": list(objects.values()),
        **({"named": named_items} if named_items else {}),
        "records": records,
    }


def _reading_order(c: JoinCandidate) -> tuple[Any, ...]:
    """By source column, then the target it covers best; on a tie the smaller target."""
    return (c.source, c.source_fields, -c.coverage, c.target_distinct, c.target, c.target_fields)


def _join_text(c: JoinCandidate) -> str:
    return " AND ".join(
        f"{slug(c.source)}.{a} = {slug(c.target)}.{b}"
        for a, b in zip(c.source_fields, c.target_fields, strict=True)
    )


def joins_document(
    snap: Snapshot,
    candidates: Sequence[JoinCandidate],
    skipped: Sequence[str],
    session: Session,
    pin: str,
    day: str,
    meta: Mapping[str, str],
    threshold: float,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    for c in sorted(candidates, key=_reading_order):
        src, tgt = slug(c.source), slug(c.target)
        record_id = _evidence_id(
            "join",
            src,
            *(slug(f) for f in c.source_fields),
            tgt,
            *(slug(f) for f in c.target_fields),
        )
        notes = "; ".join(
            name_note(a, b) for a, b in zip(c.source_fields, c.target_fields, strict=True)
        )
        items.append(
            {
                "from": src,
                "fields": list(c.source_fields),
                "to": tgt,
                "to_fields": list(c.target_fields),
                "join": _join_text(c),
                "mechanism": "inferred_join",
                "cardinality": c.cardinality,
                "inclusion": c.inclusion,
                "coverage": c.coverage,
                "status": "inferred",
                "note": notes,
                "evidence": [record_id],
            }
        )
        records.append(
            _record(
                record_id,
                snap,
                pin,
                day,
                meta,
                {
                    "source_distinct": c.source_distinct,
                    "included": c.included,
                    "inclusion": c.inclusion,
                    "target_distinct": c.target_distinct,
                    "coverage": c.coverage,
                },
                "fact propose joins: distinct non-null source values found in a unique "
                "target; a candidate, not a relationship",
            )
        )
    repeats: list[dict[str, Any]] = []
    for r in sorted(
        session.repeats, key=lambda r: (r.target, r.target_field, r.source, r.source_field)
    ):
        src, tgt = slug(r.source), slug(r.target)
        record_id = _evidence_id("repeat", src, slug(r.source_field), tgt, slug(r.target_field))
        repeats.append(
            {
                "from": src,
                "fields": [r.source_field],
                "to": tgt,
                "to_fields": [r.target_field],
                "reason": r.reason,
                "inclusion": r.inclusion,
                "duplicate_rows": r.duplicate_rows,
                "status": "inferred",
                "note": name_note(r.source_field, r.target_field),
                "evidence": [record_id],
            }
        )
        records.append(
            _record(
                record_id,
                snap,
                pin,
                day,
                meta,
                {
                    "source_distinct": r.source_distinct,
                    "included": r.included,
                    "inclusion": r.inclusion,
                    "target_distinct": r.target_distinct,
                    "coverage": r.coverage,
                    "target_non_null": r.target_non_null,
                    "target_duplicate_rows": r.duplicate_rows,
                },
                "fact propose joins: distinct non-null source values found in a target "
                "that repeats; not a candidate, the counts do not say how many target rows "
                "a source row finds",
            )
        )
    versions = [
        {"object": v.object, "fields": list(v.fields), "start": v.start, "end": v.end, "row_count": v.row_count,
         "distinct": v.distinct, "next_rows": v.next_rows, "follow": v.follow, "null_starts": v.null_starts}
        for v in session.versions
    ]
    low = [
        {
            "join": _join_text(x.candidate),
            "source_distinct": x.candidate.source_distinct,
            "included": x.candidate.included,
            "target_distinct": x.candidate.target_distinct,
            "target_below": x.below,
            "target_above": x.above,
        }
        for x in sorted(session.low, key=lambda x: _reading_order(x.candidate))
    ]
    return {
        "proposal": "joins",
        "source": snap.source,
        "snapshot_pin": snap.pin,
        "proposed_on": day,
        "environment": meta["environment"],
        "data_quality": meta["data_quality"],
        "threshold": threshold,
        "queries": session.queries,
        "skipped": list(skipped) + [f"query failed: {q}" for q in session.failed],
        **(
            {
                "targets_not_unique": [
                    {
                        "object": table,
                        "field": column,
                        "non_null": non_null,
                        "distinct": distinct,
                        "duplicate_rows": non_null - distinct,
                    }
                    for table, column, non_null, distinct in session.not_unique
                ]
            }
            if session.not_unique
            else {}
        ),
        **({"targets_that_repeat": repeats} if repeats else {}),
        **({"rows_per_version": versions} if versions else {}),
        "candidates": items,
        **({"low_in_target": low} if low else {}),
        "records": records,
    }


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def low_line(session: Session) -> str:
    """What ``fact propose joins`` prints about the inclusions listed under ``low_in_target``."""
    return (
        f"{_n(len(session.low), 'inclusion uses', 'inclusions use')} only the low end of the "
        "target key, listed under low_in_target, not proposed"
    )


def repeat_lines(session: Session) -> list[str]:
    """What ``fact propose joins`` prints about targets that repeat: one line per target
    column, then one per table that may hold a row per version."""
    lines: list[str] = []
    by_target: dict[tuple[str, str], list[RepeatingTarget]] = {}
    for r in session.repeats:
        by_target.setdefault((r.target, r.target_field), []).append(r)
    for (table, column), found in sorted(by_target.items()):
        first = found[0]
        kind = "nearly unique" if first.reason == NEARLY_UNIQUE else "row per version shape"
        lines.append(
            f"target that repeats {table}.{column}: {kind}, "
            f"{_n(first.duplicate_rows, 'duplicate row', 'duplicate rows')} of "
            f"{first.target_non_null}; "
            f"{_n(len(found), 'column of another table is', 'columns of other tables are')} "
            "included in it, listed under targets_that_repeat, not proposed"
        )
    for v in session.versions:
        lines.append(f"{v.object} may hold a row per version: {', '.join(v.fields)} repeats ({v.distinct} values in {v.row_count} rows), ({v.start}, {v.end}): {v.follow} of {v.next_rows} next rows start where the one before ends; null starts {v.null_starts}")
    lines.append(f"VERSION QUERIES {session.version_queries}")
    return lines


def keys_from_document(doc: Mapping[str, Any] | None) -> dict[str, list[list[str]]]:
    """The candidate key fields per object of a ``keys`` proposal document."""
    out: dict[str, list[list[str]]] = {}
    for item in (doc or {}).get("objects", []):
        out[str(item["object"])] = [list(c["fields"]) for c in item.get("candidates", [])]
    return out
