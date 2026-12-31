"""A statement of plain form, in which the trace judges a sum over DISTINCT values (D-079).

``read`` reads the words of a statement by a closed list of forms, the list of item 1 of D-079. It
does not ask the parser, which reads several ways to write a form as one and leaves out words it
does not need. What the list does not name raises ``NotListed``, however harmless it looks, and the
reference keeps the result it has without this module. So a new form is taken in only on purpose.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import pairwise

import sqlglot
from sqlglot import exp

from factmodel.equivalence import constants, plain_values
from factmodel.equivalence.plain_values import NotListed as NotListed
from factmodel.equivalence.words import Words

Field = tuple[str, str]  # (entity, field in lower case): no table is read twice
Columns = dict[str, Field | None]  # name -> what it is; None for a name that means two fields

_COMPARISONS = {"=", "<>", "!=", "<", "<=", ">", ">="}
_AGGREGATES = {"COUNT", "SUM", "AVG", "TOTAL", "MIN", "MAX"}
_ADDS_UP = {"SUM", "AVG", "TOTAL"}
_CLAUSES = ("SELECT", "FROM", "WHERE", "GROUP BY", "ORDER BY")
# what may stand before JOIN
_JOINS = {
    *("", "INNER", "CROSS", "NATURAL", "NATURAL INNER", "NATURAL CROSS"),
    *(
        f"{natural}{side}{outer}"
        for natural in ("", "NATURAL ")
        for side in ("LEFT", "RIGHT", "FULL")
        for outer in ("", " OUTER")
    ),
}
_Later = tuple[Words | None, Words | None, Words | None]  # WHERE, GROUP BY, ORDER BY
# of a join of another kind, where they stand after a source with no alias
_OTHER_JOINS = {
    *("SEMI", "ANTI", "ASOF", "POSITIONAL", "ANY", "GLOBAL", "ARRAY", "HASH", "LOOP", "MERGE"),
    *("REMOTE", "PASTE", "STRAIGHT_JOIN", "LATERAL"),
}
_JOIN_WORDS = {"INNER", "CROSS", "NATURAL", "LEFT", "RIGHT", "FULL", "OUTER"}


@dataclass(frozen=True)
class Tables:
    """How the caller finds a table of a query in the model."""

    entity: Callable[[exp.Table], str | None]  # the name its entity is read by
    origin: Callable[[exp.Table], str | None]  # the entity, whatever role it is read in
    fields: Callable[[str], Iterable[str]]  # the fields of an entity


@dataclass
class Sum:
    """A SUM, AVG or TOTAL over the DISTINCT values of one column. ``node`` adds up each value."""

    node: exp.Expr
    column: Field


@dataclass
class Plain:
    """What the statement says, with each query that passes columns on read through."""

    entities: list[str] = field(default_factory=list)
    sums: list[Sum] = field(default_factory=list)
    group: list[Field] | None = None
    # the columns that a term or a join holds equal
    equal: list[tuple[Field, Field]] = field(default_factory=list)
    # those of two tables, but for a USING of which the trace does not read what it compares
    joined: list[tuple[Field, Field]] = field(default_factory=list)
    fixed: set[Field] = field(default_factory=set)  # held to one value
    nested: set[Field] = field(default_factory=set)  # held to the result of a nested query
    unknown: set[Field] = field(default_factory=set)  # held to a value the text does not show

    def equals(self, columns: Iterable[Field]) -> set[Field]:
        """The columns, and those held equal to one of them, directly or through others."""
        found, before = set(columns), -1
        while len(found) > before:
            before = len(found)
            found |= {c for pair in self.equal if found & set(pair) for c in pair}
        return found

    def excused(self, grain: Iterable[Field], keys: Iterable[Iterable[Field]]) -> bool:
        """Whether the groups are parted by the key of the grain, or a term holds one of ``keys``
        to one value or a field of it to one the check cannot tell (item 2 of D-079)."""
        grain = list(grain)
        if self.group is not None and grain and set(grain) <= self.equals(self.group):
            return True
        held = self.equals(self.fixed | (self.nested & self.equals(grain)))
        unknown = self.equals(self.unknown)
        fields = [set(key) for key in keys]
        return any(key and key <= held for key in fields) or any(key & unknown for key in fields)

    def query(self, aggregate: Sum) -> exp.Select:
        """The plain sum over the same tables, with no condition but the equalities of columns of
        two tables."""

        def column(of: Field) -> exp.Column:
            return exp.column(of[1], table=f"t{self.entities.index(of[0])}")

        node = aggregate.node.copy()
        for col in list(node.find_all(exp.Column)):
            col.replace(column(aggregate.column))
        tables = [exp.to_table(e, alias=f"t{n}") for n, e in enumerate(self.entities)]
        select = exp.Select(expressions=[node], from_=exp.From(this=tables[0]))
        select.set("joins", [exp.Join(this=t, kind="CROSS") for t in tables[1:]])
        if self.joined:
            terms = [exp.EQ(this=column(a), expression=column(b)) for a, b in self.joined]
            select.set("where", exp.Where(this=exp.and_(*terms, copy=False)))
        if self.group is not None:
            select.set("group", exp.Group(expressions=[column(c) for c in self.group]))
        return select


def read(tree: exp.Expr, sql: str, tables: Tables, measured: Callable[[Sum], bool]) -> Plain:
    """The statement ``sql``. ``tree`` is what the parser made of it, with the place of each table
    in the text (``mark_places``). ``measured`` says whether a measure of the layer adds up that sum
    without the DISTINCT. ``NotListed`` where a part is not on the list. A CTE under the name of a
    table is for the caller to leave out: it knows the names the model has."""
    return _Reader(tree, tables, measured).statement(Words.of(sql))


def mark_places(tree: exp.Expr) -> None:
    """Keeps the place of each table in the text, whatever name the caller gives it later."""
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Identifier):  # ROWS FROM (...) has no name
            table.meta["at"] = table.this.meta.get("start")


def _name(words: Words) -> list[str]:
    """The parts of a name, in lower case: ``schema.table.column``."""
    words = words.opened()
    parts = [words[n].name for n in range(0, len(words), 2)]
    _need(len(words) % 2 == 1 and None not in parts)
    _need(all(words[n].text == "." for n in range(1, len(words), 2)))
    _need(len(words) > 1 or words[0].quoted or words[0].text not in ("NULL", "TRUE", "FALSE"))
    return [part for part in parts if part is not None]


@dataclass(frozen=True)
class DistinctSum:
    """A SUM, AVG or TOTAL over the DISTINCT values of one column, ordered by one or by none."""

    function: str
    column: list[str]
    order: list[str] | None


def distinct_sum(words: Words) -> DistinctSum | None:
    """The sum over DISTINCT values that the words are. Which columns the names mean is for
    the caller to find."""
    called = words.call()
    if called is None or called[0] not in _ADDS_UP or not called[1].starts("DISTINCT"):
        return None
    argument, order = called[1][1:].cut("ORDER BY")
    try:
        if order is not None and order.last() in ("ASC", "DESC"):
            order = order[:-1]
        return DistinctSum(called[0], _name(argument), None if order is None else _name(order))
    except NotListed:
        return None


def distinct_sums(formula: str) -> list[DistinctSum]:
    """The sums over DISTINCT values that a formula holds, with no FILTER and no OVER."""
    words, out = Words.of(formula), []
    for n in range(len(words) - 1):
        if words[n].quoted or words[n].text not in _ADDS_UP or words[n + 1].text != "(":
            continue
        end = words.close(n + 1) + 1
        found = distinct_sum(words[n:end])
        while end < len(words) and words[end].text == ")":
            end += 1
        if found and (end == len(words) or words[end].text not in ("FILTER", "OVER")):
            out.append(found)
    return out


class _Reader:
    def __init__(self, tree: exp.Expr, tables: Tables, measured: Callable[[Sum], bool]) -> None:
        self.tables, self.measured = tables, measured
        self.places = {t.meta.get("at"): t for t in tree.find_all(exp.Table)}
        self.out = Plain()
        self.origins: set[str] = set()
        self.ctes: dict[str, Words] = {}  # those that no query has read yet

    def statement(self, words: Words) -> Plain:
        if words.last() == ";":
            words = words[:-1]
        if words.starts("WITH"):
            words = self.with_(words[1:])
        select, from_, where, group, order = self.clauses(words)
        sources = self.rows(from_, where)
        _need(not self.ctes)
        items = [self.item(item, sources) for item in select.split(",")]
        if group is not None:
            self.out.group = [self.group(term, sources, items) for term in group.split(",")]
        for term in order.split(",") if order is not None else []:
            self.order(term, sources, items)
        return self.out

    def with_(self, words: Words) -> Words:
        """Keeps each CTE, and gives the words after them."""
        while True:
            _need(len(words) > 3 and words[1].text == "AS" and words[2].text == "(")
            name, end = words[0].name, words.close(2)
            _need(name is not None and name not in self.ctes)
            self.ctes[name or ""] = words[3:end]
            words = words[end + 1 :]
            if not words.starts(","):
                return words
            words = words[1:]

    def clauses(self, words: Words) -> tuple[Words, Words, *_Later]:
        """The words of SELECT, FROM, WHERE, GROUP BY and ORDER BY, which stand in this order."""
        found = [n for n in words.places() if words[n].text in _CLAUSES]
        names = [words[n].text for n in found]
        _need(names[:2] == ["SELECT", "FROM"] and found[0] == 0)
        _need(names == [c for c in _CLAUSES if c in names])
        parts = {
            name: words[start + 1 : end]
            for name, start, end in zip(names, found, [*found[1:], len(words)], strict=True)
        }
        if parts["SELECT"].starts("/*+"):
            parts["SELECT"] = parts["SELECT"][1:]
        later = parts.get("WHERE"), parts.get("GROUP BY"), parts.get("ORDER BY")
        return parts["SELECT"], parts["FROM"], *later

    # sources -------------------------------------------------------------------------------

    def rows(self, from_: Words, where: Words | None) -> dict[str, Columns]:
        """Reads FROM, the joins and WHERE. Gives the columns of each source by its name."""
        sources: dict[str, Columns] = {}
        merged: list[set[tuple[str, str]]] = []  # (source, name) that a USING made one column
        terms = []
        for n, (kind, words) in enumerate(_joined(from_)):
            source, on = words.cut("ON")
            source, using = source.cut("USING")
            name, columns = self.source(source, n)
            _need(name not in sources)
            natural = kind.startswith("NATURAL")
            _need((on is not None) + (using is not None) + natural <= (1 if n else 0))
            shared = []
            if using is not None:
                shared = [_only_name(part) for part in using.inside().split(",")]
            elif natural:
                shared = [c for c in columns if any(c in s for s in sources.values())]
            self.merge(shared, n, sources, columns, name, merged)
            if on is not None:
                terms.append(on)
            sources[name] = columns
        if where is not None:
            terms.append(where)
        for condition in terms:
            self.condition(condition, sources, held=True)
        return sources

    def source(self, words: Words, n: int) -> tuple[str, Columns]:
        """The name of a source, one that no text can have where it has none, and its columns."""
        _need(len(words) > 0)
        nested = words[0].text == "("
        end = words.close(0) + 1 if nested else 1
        while not nested and end < len(words) and words[end].text == ".":
            end += 2
        body, alias = words[:end], words[end:]
        if alias.starts("AS"):
            alias = alias[1:]
            _need(len(alias) == 1)
        _need(not alias.starts(*_OTHER_JOINS))
        _need(len(alias) <= 1)
        name = _only_name(alias) if alias else None
        if nested:
            return name or f"source {n}", self.passing(body[1:-1])
        parts = _name(body)
        if len(parts) == 1 and parts[0] in self.ctes:
            return name or parts[0], self.passing(self.ctes.pop(parts[0]))
        table = self.places.get(body[-1].start)
        entity, origin = (
            (self.tables.entity(table), self.tables.origin(table)) if table else (None, None)
        )
        if entity is None or origin is None or origin in self.origins:
            raise NotListed
        self.origins.add(origin)
        self.out.entities.append(entity)
        columns = {f.lower(): (entity, f.lower()) for f in self.tables.fields(entity)}
        return name or parts[-1], dict(columns)

    def passing(self, words: Words) -> Columns:
        """The columns of a query that only passes columns on."""
        select, from_, where, group, order = self.clauses(words)
        _need(group is None and order is None)
        sources = self.rows(from_, where)
        out: Columns = {}

        def add(name: str, column: Field | None) -> None:
            out[name] = None if name in out and out[name] != column else column

        for item in select.split(","):
            if item.last() != "*":
                body, alias = item.alias()
                add(alias or _name(body)[-1], self.column(body, sources))
                continue
            table = _name(item[:-2])[-1] if len(item) > 2 and item[-2].text == "." else None
            _need(len(item) == 1 or table in sources)
            for name in [table] if table else sources:
                for passed, column in sources[name].items():
                    add(passed, column)
        return out

    def merge(
        self,
        shared: list[str],
        n: int,
        sources: dict[str, Columns],
        columns: Columns,
        name: str,
        merged: list[set[tuple[str, str]]],
    ) -> None:
        """Holds the columns equal that a USING or a NATURAL joins."""
        for column in shared:
            left = [(s, column) for s, known in sources.items() if column in known]
            one = next((m for m in merged if left and left[0] in m), set(left[:1]))
            _need(bool(left) and set(left) <= one)  # else the name is that of two columns
            here, there = sources[left[0][0]][column], columns.get(column)
            if here is None or there is None:
                raise NotListed
            self.out.equal.append((here, there))
            # of several names after the first join, D-029 does not read one that more tables have
            if n == 1 or len(shared) == 1 or len(left) == 1:
                self.out.joined.append((here, there))
            if one in merged:
                one.add((name, column))
            else:
                merged.append({*one, (name, column)})

    def column(self, words: Words, sources: dict[str, Columns]) -> Field:
        return self.named(_name(words), sources)

    def named(self, parts: list[str], sources: dict[str, Columns]) -> Field:
        *table, column = parts
        found = [
            columns[column]
            for name, columns in sources.items()
            if column in columns and (not table or table[-1] == name)
        ]
        if len(found) != 1 or found[0] is None:
            raise NotListed
        return found[0]

    # conditions ----------------------------------------------------------------------------

    def condition(self, words: Words, sources: dict[str, Columns], held: bool) -> None:
        """``held``: it is joined by AND alone, so what it says holds for each row."""
        either = words.split("OR")
        for part in either:
            for term in part.split("AND", between=True):
                own = held and len(either) == 1
                while term.starts("NOT"):
                    term, own = term[1:], False
                if term.starts("(") and term.close(0) == len(term) - 1:
                    self.condition(term[1:-1], sources, own)
                else:
                    self.term(term, sources, own)

    def term(self, words: Words, sources: dict[str, Columns], held: bool) -> None:
        if words.starts("TRUE") and len(words) == 1:
            return
        if words.starts("EXISTS"):
            _need(_is_nested(words[1:]))
            return
        at = next((n for n in words.places() if words[n].text in _OPERATORS), None)
        if at is None:
            raise NotListed
        left, word, right = words[:at], words[at].text, words[at + 1 :]
        if word in _COMPARISONS:
            self.compare(left, right, sources, held and word == "=")
            return
        if word == "IS":
            self.column(left, sources)
            _need([w.text for w in right] in (["NULL"], ["NOT", "NULL"]))
            return
        if left.last() == "NOT":
            left, held = left[:-1], False
        if word == "IN" and _is_nested(right):
            row = left.starts("(") and left.close(0) == len(left) - 1
            for part in left[1:-1].split(",") if row else [left]:
                self.column(part, sources)
            return
        column = self.column(left, sources)
        if word == "BETWEEN":
            bounds = right.split("AND")
            _need(len(bounds) == 2)
        else:
            bounds = right.inside().split(",") if word == "IN" else [right]
        values = [self.value(bound, sources) for bound in bounds]
        if held and word != "LIKE":
            self.hold(column, values)

    def compare(self, left: Words, right: Words, sources: dict[str, Columns], held: bool) -> None:
        """A comparison; ``held``: the two sides are equal in each row."""
        sides = [self.side(words, sources) for words in (left, right)]
        columns = [side for side in sides if isinstance(side, tuple)]
        values = [side for side in sides if isinstance(side, exp.Expr)]
        if len(columns) + len(values) == 1:  # one side is neither
            _need(isinstance(sides[0], tuple) and _is_nested(right))
            if held:
                self.out.nested.add(columns[0])
        elif held and len(columns) == 2:
            one, other = columns
            self.out.equal.append((one, other))
            if one[0] != other[0]:
                self.out.joined.append((one, other))
        elif held and len(columns) == 1:
            self.hold(columns[0], values)
        else:
            _need(len(columns) + len(values) == 2)

    def side(self, words: Words, sources: dict[str, Columns]) -> Field | exp.Expr | None:
        """A side of a comparison: a column, a value, or None for another thing."""
        if _is_nested(words):
            return None
        try:
            return self.column(words, sources)
        except NotListed:
            return self.value(words, sources)

    def value(
        self, words: Words, sources: dict[str, Columns], alone: bool = True, operand: bool = False
    ) -> exp.Expr:
        """A value (``plain_values``), with no column that is called or asked for a part: the
        parser reads ``l.TrackId(+)`` and ``i.BillingCountry.upper()`` as calls."""
        known = {*sources, *(name for columns in sources.values() for name in columns)}
        _need(not any(w.name in known and after.text == "." for w, after in pairwise(words)))
        _need("(+)" not in "".join(w.text for w in words))
        return plain_values.value(words, alone, operand)

    def hold(self, column: Field, values: list[exp.Expr]) -> None:
        """What a term says of its column: it has one of the values, or lies between them."""
        shown = [constants.fixed(value) for value in values]
        if None not in shown:
            if len(set(shown)) == 1:
                self.out.fixed.add(column)
        elif len(values) == 1 and not constants.may_change(values[0]):
            self.out.unknown.add(column)

    # outputs -------------------------------------------------------------------------------

    def item(self, words: Words, sources: dict[str, Columns]) -> tuple[str | None, Field | None]:
        """(the alias, the column) of an item; no column for an expression."""
        body, alias = words.alias()
        try:
            return alias, self.column(body, sources)
        except NotListed:
            _need("CASE" not in [w.text for w in body if not w.quoted])
            self.output(body, sources)
            return alias, None

    def output(self, words: Words, sources: dict[str, Columns], operand: bool = False) -> None:
        """An expression of aggregates, values and calls. What has no aggregate is one value.
        ``operand``: it stands beside ``+ - * / %``."""
        if not any(
            w.text in _AGGREGATES and not w.quoted and after.text == "("
            for w, after in pairwise(words)
        ):
            self.value(words, sources, alone=False, operand=operand)
            return
        for part in words.operands():
            while part.starts("+", "-"):
                part = part[1:]
            if part.starts("(") and part.close(0) == len(part) - 1:
                self.output(part[1:-1], sources)
            elif len(part) != len(words):
                self.output(part, sources, operand=True)
            else:
                self.call(part, sources)

    def call(self, words: Words, sources: dict[str, Columns]) -> None:
        called = words.call()
        if called is None:
            raise NotListed
        function, inside = called
        parts = inside.split(",")
        if function in _AGGREGATES and not (function in ("MIN", "MAX") and len(parts) > 1):
            self.aggregate(function, words, inside, sources)
        elif function == "CAST":
            value, type_ = inside.cut("AS")
            _need(type_ is not None and len(type_) > 0 and all(not w.quoted for w in type_))
            self.output(value, sources)
        else:
            _need(function != "TRY_CAST" and words[0].name not in sources)
            unit = plain_values.unit(function, parts)
            for n, part in enumerate(parts):
                if n != unit:
                    self.output(part, sources)

    def aggregate(
        self, function: str, words: Words, inside: Words, sources: dict[str, Columns]
    ) -> None:
        found = distinct_sum(words)
        if found is not None:
            node = sqlglot.parse_one(f"{function}(a)")
            one = Sum(node, self.named(found.column, sources))
            if found.order is not None:
                _need(self.named(found.order, sources) == one.column)
                _need(self.measured(one))  # any other aggregate has no ORDER BY
            self.out.sums.append(one)
            return
        argument = inside[1:] if inside.starts("DISTINCT") else inside
        if len(argument) == 1 and argument[0].text == "*":
            return
        try:
            self.column(argument, sources)
        except NotListed:
            self.value(argument, sources, alone=False)

    def group(
        self,
        words: Words,
        sources: dict[str, Columns],
        items: list[tuple[str | None, Field | None]],
    ) -> Field:
        column: Field | None
        words = words.opened()
        aliases = {alias for alias, of in items if alias and of is not None}
        if words.is_number():
            column = items[_ordinal(words, len(items))][1]
        elif len(words) == 1 and words[0].name in aliases:
            name = words[0].name
            _need(not any(name in map(str.lower, self.tables.fields(e)) for e in self.out.entities))
            named = {of for alias, of in items if alias == name}
            column = named.pop() if len(named) == 1 else None
        else:
            column = self.column(words, sources)
        if column is None:
            raise NotListed
        return column

    def order(
        self,
        words: Words,
        sources: dict[str, Columns],
        items: list[tuple[str | None, Field | None]],
    ) -> None:
        if len(words) > 2 and words[-2].text == "NULLS" and words.last() in ("FIRST", "LAST"):
            words = words[:-2]
        if len(words) > 1 and words.last() in ("ASC", "DESC"):
            words = words[:-1]
        words = words.opened()
        if words.is_number():
            _ordinal(words, len(items))
        elif not (len(words) == 1 and words[0].name in [alias for alias, _ in items if alias]):
            self.column(words, sources)


_OPERATORS = {*_COMPARISONS, "IN", "BETWEEN", "LIKE", "IS"}


def _need(holds: bool) -> None:
    if not holds:
        raise NotListed


def _only_name(words: Words) -> str:
    """The one word of a name."""
    name = words[0].name if len(words) == 1 else None
    if name is None:
        raise NotListed
    return name


def _is_nested(words: Words) -> bool:
    """Whether the words are a nested query in parentheses."""
    return (
        len(words) > 2
        and words[0].text == "("
        and words[1].text in ("SELECT", "WITH", "FROM")
        and words.close(0) == len(words) - 1
    )


def _joined(words: Words) -> list[tuple[str, Words]]:
    """Each source with its condition, and the words before its JOIN; a comma has none."""
    out, kind, start = [], "", 0
    places = list(words.places())
    for n in places:
        text = words[n].text
        if text == ",":
            out.append((kind, words[start:n]))
            kind, start = "", n + 1
        elif text == "JOIN":
            first = n
            while first > start and words[first - 1].text in _JOIN_WORDS:
                first -= 1
            out.append((kind, words[start:first]))
            kind, start = " ".join(w.text for w in words[first:n]), n + 1
            _need(kind in _JOINS)
    return [*out, (kind, words[start:])]


def _ordinal(words: Words, items: int) -> int:
    digits = words[0].text.lstrip("0")
    _need(digits.isdecimal() and len(digits) < 9 and int(digits) <= items)
    return int(digits) - 1
