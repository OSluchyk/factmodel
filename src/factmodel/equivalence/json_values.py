"""Where a query reads the value of a ``JSON_EXTRACT`` with several paths, and what it is there.

A query can give the value a name and read it in another place. A column is followed to what it
can stand for through the sources of its own query, so a column of the same name elsewhere is
another one. The columns of a table are not known here. Where one of them could hide a name that
the query gives, the value may be read, and only the engine knows what the column is."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import takewhile

from sqlglot import exp


@dataclass(frozen=True)
class Kind:
    """A JSON value, or a list, a map or a struct and what it holds."""

    name: str
    item: "Kind | None" = None
    fields: "dict[str, Kind | None]" = field(default_factory=dict)


JSON = Kind("json")
LIST, MAP, STRUCT = "list", "map", "struct"

# what an output of a query can stand for: an expression, or an item of it after UNNEST
Origin = tuple[exp.Expr, bool]
Output = tuple[str, list[Origin]]
# the name of the output for columns that are not known, with what they can stand for
REST = "*"
UNKNOWN: Origin = (exp.Placeholder(), False)

_SAME = (
    exp.Paren | exp.Max | exp.Min | exp.AnyValue | exp.First | exp.Last | exp.FirstValue
    | exp.LastValue | exp.Window | exp.Filter | exp.IgnoreNulls | exp.RespectNulls
)  # fmt: skip
_JSON = exp.ParseJSON | exp.JSONObject | exp.JSONArray | exp.JSONObjectAgg | exp.JSONArrayAgg


def above(node: exp.Expr) -> Iterator[exp.Expr]:
    while node.parent is not None:
        node = node.parent
        yield node


def _column_names(source: exp.Expr) -> list[str]:
    alias = source.args.get("alias")
    return [c.name.lower() for c in alias.columns] if isinstance(alias, exp.TableAlias) else []


Source = tuple[exp.Expr, exp.Join | None]


def _flat(source: exp.Expr, join: exp.Join | None = None) -> Iterator[Source]:
    """A source and what is joined to it in parentheses, each with its join."""
    if (
        isinstance(source, exp.Subquery)
        and not isinstance(source.this, exp.Select | exp.SetOperation)
        and not source.alias
    ):
        for place, (one, inner) in enumerate(_flat(source.this)):
            yield one, inner if place else join
    else:
        yield source, join
    yield from _joined(source)


def _joined(holder: exp.Expr) -> Iterator[Source]:
    for join in holder.args.get("joins") or []:
        if join.kind not in ("SEMI", "ANTI"):  # these give no column
            yield from _flat(join.this, join)


def _sources(query: exp.Expr) -> list[Source]:
    first = query.args.get("from_")
    found = list(_flat(first.this)) if first else []
    return [*found, *_joined(query), *((one, None) for one in query.args.get("laterals") or [])]


def _merged(left: list[Output], right: list[Output], join: exp.Join | None) -> list[Output]:
    """The columns of a join. One that both sides are joined by is there once, on the left."""
    both = {name.name.lower() for name in (join.args.get("using") or [] if join else [])}
    if join is not None and join.method == "NATURAL":
        names = dict(left).keys() & dict(right).keys()
        if REST in dict(left) or REST in dict(right):  # so is a column that is not known
            return [(REST, _all(left + right)), *left, *right]
        both = set(names)
    once = {name: origins for name, origins in right if name in both}
    left = [(name, _once(found + once.get(name, []))) for name, found in left]
    return left + [one for one in right if one[0] not in both]


def _once(origins: Iterable[Origin]) -> list[Origin]:
    return list({(id(one), item): (one, item) for one, item in origins}.values())


def _all(columns: list[Output]) -> list[Origin]:
    return _once(origin for _, origins in columns for origin in origins)


def _named(names: list[str], columns: list[Output]) -> list[Output]:
    """The columns under the names that an alias gives them, in order."""
    if _known(columns) == len(columns):
        names = names[: len(columns)]  # DuckDB takes more names than there are columns
    found = [(name, _at(columns, place)) for place, name in enumerate(names)]
    return found + columns[min(len(names), _known(columns)) :]


def _known(columns: list[Output]) -> int:
    """How many columns stand before one that is not known."""
    return next((i for i, (name, _) in enumerate(columns) if name == REST), len(columns))


def _at(columns: list[Output], place: int) -> list[Origin]:
    """What the column at a place can stand for."""
    known = _known(columns)
    return _all(columns[place : place + 1] if place < known else columns[known:])


def _of_name(columns: list[Output], name: str) -> tuple[list[Origin] | None, bool]:
    """What the first column of a name can stand for, and whether that is sure."""
    rest: list[Origin] = []
    sure = True
    for one, origins in columns:
        if one == name:
            return _once(rest + origins), sure
        if one == REST:
            rest, sure = _once(rest + origins), False
    return (None if sure else rest), sure


_FROM = ("from_", "joins", "laterals")


class Values:
    """What each expression of a tree is. ``call`` says whether a node is a call, and ``matches``
    whether its path alone gives a list. The tree must not change while it is asked."""

    def __init__(self, call: Callable[[exp.Expr], bool], matches: Callable[[exp.Expr], bool]):
        self._call, self._matches = call, matches
        self._kinds: dict[int, Kind | None] = {}
        self._reads: dict[int, bool] = {}
        self._outputs: dict[int, list[Output]] = {}
        self._origins: dict[int, tuple[list[Origin], bool]] = {}

    # --- names

    def outputs(self, query: exp.Expr) -> list[Output]:
        """The columns that a query gives, in order."""
        branches = [query]
        while isinstance(branches[-1], exp.SetOperation):
            branches.append(branches[-1].this)
        for one in reversed(branches[1:]):  # a long UNION is as deep as it is long
            if id(one) not in self._outputs and isinstance(one, exp.SetOperation):
                self._outputs[id(one)] = [(REST, [UNKNOWN])]
                self._outputs[id(one)] = self._outputs_of(one)
        if id(query) not in self._outputs:
            self._outputs[id(query)] = [(REST, [UNKNOWN])]  # a query that reads itself
            self._outputs[id(query)] = self._outputs_of(query)
        return self._outputs[id(query)]

    def _outputs_of(self, query: exp.Expr) -> list[Output]:
        if isinstance(query, exp.Subquery):
            return self._columns(query)
        if isinstance(query, exp.SetOperation):
            left, right = self.outputs(query.this), self.outputs(query.expression)
            if query.args.get("by_name"):
                both = [(n, found + (_of_name(right, n)[0] or [])) for n, found in left]
                return both + [one for one in right if one[0] not in dict(left)]
            known = _known(left)
            return [
                (name, _once(found + (_at(right, place) if place < known else _all(right[known:]))))
                for place, (name, found) in enumerate(left)
            ]
        if not isinstance(query, exp.Select):
            return [(REST, [(query, False)])]
        return [found for one in query.expressions for found in self._given(query, one)]

    def _given(self, query: exp.Select, one: exp.Expr) -> list[Output]:
        """The columns that one expression of a SELECT gives."""
        value = one.unalias()
        if isinstance(value, exp.Columns):
            return [(REST, self._everything(query))]
        if isinstance(value, exp.Unnest | exp.Explode):
            # a struct gives a column for each field
            return [(one.alias_or_name.lower(), [(value, False)]), (REST, [(value, False)])]
        if not one.is_star:
            return [(one.alias_or_name.lower(), [(value, False)])]
        star = one.this if isinstance(one, exp.Column) else one
        table = one.table.lower() if isinstance(one, exp.Column) else ""
        out = {c.name.lower() for c in star.args.get("except_") or []}
        new = {c.alias.lower(): c.this for c in star.args.get("replace") or []}
        renamed = {c.this.name.lower(): c.alias.lower() for c in star.args.get("rename") or []}
        sources = [s for s in _sources(query) if table in ("", s[0].alias_or_name.lower())]
        if not sources:  # the fields of a struct
            return [(REST, self._everything(query))]
        held: list[Output] = []
        for source, join in sources:
            held = _merged(held, self._columns(source), None if table else join)
        found: list[Output] = []
        for name, origins in held:
            if name == REST:
                more = [(one, [(value, False)]) for one, value in new.items()]
                found += [(REST, _once(origins + _all(more))), *more]
            elif name not in out:
                given = [(new[name], False)] if name in new else origins
                found.append((renamed.get(name, name), given))
        return found

    def _everything(self, query: exp.Expr) -> list[Origin]:
        return [one for source, _ in _sources(query) for one in _all(self._columns(source))]

    def _columns(self, source: exp.Expr) -> list[Output]:
        """The columns of a source of a query."""
        names = _column_names(source)
        columns: list[Output]
        if isinstance(source, exp.Values):
            rows = [row.expressions for row in source.expressions if isinstance(row, exp.Tuple)]
            width = min(map(len, rows), default=0)
            columns = [(f"col{i}", [(row[i], False) for row in rows]) for i in range(width)]
        elif isinstance(source, exp.Unnest):
            columns = [("unnest", [(one, True)]) for one in source.expressions]
            columns.append((REST, [(one, True) for one in source.expressions]))
        elif isinstance(source, exp.Lateral | exp.Subquery):
            inner = source.this
            held = inner if isinstance(inner, exp.Query) else None
            if isinstance(inner, exp.Subquery | exp.Table | exp.Unnest | exp.Values):
                columns = []
                for part, join in _flat(inner):
                    columns = _merged(columns, self._columns(part), join)
            else:
                columns = self.outputs(held) if held else [(REST, [(inner, False)])]
        elif isinstance(source, exp.Table):
            columns = self._with(source)
        else:
            columns = self.outputs(source)
        if source.args.get("pivots"):
            columns = [(REST, _all(columns))]
            pivots = source.args["pivots"]
            names = names or [name for one in pivots for name in _column_names(one)]
        return _named(names, columns)

    def _with(self, table: exp.Expr) -> list[Output]:
        """The columns of a table, known where a WITH around it defines it."""
        if isinstance(table.this, exp.Values | exp.Unnest):
            return self._columns(table.this)
        if isinstance(table.this, exp.Func):
            return [(REST, [(table.this, False)])]
        below: exp.Expr = table
        inside: exp.Expr | None = None  # the query of a WITH in which the table stands
        for holder in above(table) if not table.args.get("db") else ():
            inside = holder if isinstance(holder, exp.CTE) else inside
            clause = holder.args.get("with_")
            visible = list(clause.expressions) if clause else []
            if clause is not None and below is clause:
                place = next(i for i, one in enumerate(visible) if one is inside)
                visible = visible[: place + bool(clause.args.get("recursive"))]
            for one in visible:
                if one.alias.lower() == table.name.lower():
                    return _named(_column_names(one), self.outputs(one.this))
            below = holder
        return [(REST, [UNKNOWN])]

    def origins(self, column: exp.Expr) -> tuple[list[Origin], bool]:
        """The expressions that a column can stand for, and whether these are all of them."""
        if id(column) not in self._origins:
            self._origins[id(column)] = [], False  # a column that stands for itself
            self._origins[id(column)] = self._origins_of(column)
        return self._origins[id(column)]

    def _origins_of(self, column: exp.Expr) -> tuple[list[Origin], bool]:
        columns = column.parts if isinstance(column, exp.Column) else [column]
        parts = [part.name.lower() for part in columns]
        below: exp.Expr = column
        found: list[Origin] = []
        passed = {id(column)}
        for holder in above(column):
            more: list[Origin] | None = None
            sure = True
            if isinstance(holder, exp.Lambda):
                if parts[0] in {one.name.lower() for one in holder.expressions}:
                    call = holder.parent
                    values = call.iter_expressions() if call else ()
                    return [(one, True) for one in values if one is not holder], False
            elif isinstance(holder, exp.Comprehension):
                names = [holder.expression, holder.args.get("position")]
                if below.arg_key != "iterator" and parts[0] in {n.name.lower() for n in names if n}:
                    return [(holder.args["iterator"], True)], len(parts) == 1
            elif isinstance(holder, exp.SetOperation):
                if below.arg_key not in ("this", "expression", "with_"):
                    more, sure = _of_name(self.outputs(holder), parts[-1])
            elif isinstance(holder, exp.Select) and below.arg_key != "with_":
                more, sure = self._in(holder, parts, below, passed)
            found += more or []
            if more is not None and sure:
                return found, len(found) == len(more)
            if below.arg_key != "joins":  # what is joined to a source sees it
                passed.add(id(holder))
            below = holder
        return found, False

    def _in(
        self, query: exp.Select, parts: list[str], below: exp.Expr, passed: set[int]
    ) -> tuple[list[Origin] | None, bool]:
        """What a name can stand for in one query. None when nothing there has the name."""
        found: list[Origin] = []
        seen = [source for source, _ in _sources(query)]
        if below.arg_key in _FROM:  # a source sees the ones before it
            seen = list(takewhile(lambda one: id(one) not in passed, seen))
        sources = [(one.alias_or_name.lower(), self._columns(one)) for one in seen]
        hidden = False  # a column that is not known can have the name
        for place in range(len(parts)):
            for alias, columns in sources:
                if alias != parts[place]:
                    continue
                if place + 1 == len(parts):  # a whole row
                    return (_all(columns), False) if place == 0 else (None, True)
                held, known = _of_name(columns, parts[place + 1])
                if held is None:
                    return _all(columns), False
                return self._field(held, parts[place + 2 :], known)
        given = [
            (one.this, False)
            for one in (query.expressions if below.arg_key not in _FROM else [])
            if one is not below and isinstance(one, exp.Alias) and one.alias.lower() == parts[0]
        ]
        # a name that a star gives with RENAME is read like an alias
        before = [
            change.this.name.lower()
            for one in (query.expressions if below.arg_key not in _FROM else [])
            if one is not below and one.is_star
            for change in (one.this if isinstance(one, exp.Column) else one).args.get("rename")
            or []
            if change.alias.lower() == parts[0]
        ]
        for one in before[:1]:
            for _, columns in sources:
                given += _of_name(columns, one)[0] or []
        for _, columns in sources:
            held, sure = _of_name(columns, parts[0])
            if held is not None and sure:
                both = bool(given) and below.arg_key == "order"
                more, sure = self._field(held + (given if both else []), parts[1:], not both)
                return found + more, sure and not hidden
            if held is not None:
                found, hidden = found + held, True
        if given:
            more, sure = self._field(given, parts[1:], True)
            return found + more, sure and not hidden
        return (found, False) if hidden else (None, True)

    def _field(
        self, origins: list[Origin], names: list[str], sure: bool
    ) -> tuple[list[Origin], bool]:
        """What the fields of a struct hold, one in another."""
        if not names:
            return origins, sure
        found: list[Origin] = []
        for origin, item in origins:
            value = origin.unnest() if isinstance(origin, exp.Paren) else origin
            more, known = [(value, True)], False
            if isinstance(value, exp.Column) and not item:
                held, known = self.origins(value)
                more, known = self._field(held, names, known)
            elif isinstance(value, exp.Struct) and not item:
                for one in value.expressions:
                    if isinstance(one, exp.PropertyEQ) and one.this.name.lower() == names[0]:
                        more, known = self._field([(one.expression, False)], names[1:], True)
            found, sure = found + more, sure and known
        return found, sure

    # --- values

    def reads(self, node: exp.Expr) -> bool:
        """Whether the value of a call is in the value of an expression."""
        if id(node) not in self._reads:
            self._reads[id(node)] = False
            self._reads[id(node)] = self._reads_of(node)
        return self._reads[id(node)]

    def _reads_of(self, node: exp.Expr) -> bool:
        parts = [node]
        while parts:
            part = parts.pop()
            if self._call(part):
                return True
            if isinstance(part, exp.Column) or (part is node and isinstance(part, exp.Identifier)):
                found = self.origins(part)[0]
            elif isinstance(part, exp.Columns):
                query = part.parent_select
                found = self._everything(query) if query else []
            elif isinstance(part, exp.Query):
                found = _all(self.outputs(part))
            else:
                parts += part.iter_expressions()
                continue
            if any(self.reads(one) for one, _ in found):
                return True
        return False

    def kind(self, node: exp.Expr | None) -> Kind | None:
        if node is None:
            return None
        if id(node) not in self._kinds:
            self._kinds[id(node)] = None
            self._kinds[id(node)] = self._kind_of(node)
        return self._kinds[id(node)]

    def _agreed(self, kinds: list[Kind | None]) -> Kind | None:
        return kinds[0] if kinds and all(one == kinds[0] for one in kinds) else None

    def _of_all(self, nodes: list[exp.Expr | None]) -> Kind | None:
        """The kind of a value that is one of these."""
        return self._agreed([self.kind(one) for one in nodes if not isinstance(one, exp.Null)])

    def _from(self, origins: list[Origin], sure: bool) -> Kind | None:
        kinds = []
        for origin, item in origins if sure else []:
            kind = self.kind(origin)
            if item:
                kind = kind.item if kind and kind.name == LIST else None
            kinds.append(kind)
        return self._agreed(kinds)

    def _kind_of(self, node: exp.Expr) -> Kind | None:
        if self._call(node):
            return Kind(LIST, JSON)
        if isinstance(node, exp.Column):
            return self._from(*self.origins(node))
        if isinstance(node, exp.Query):
            found = self.outputs(node)
            return self._from(found[0][1], True) if len(found) == 1 else None
        if isinstance(node, exp.JSONExtract):
            return self._extracted(node)
        if isinstance(node, _JSON):
            return JSON
        if isinstance(node, exp.Cast):
            return JSON if node.is_type(exp.DType.JSON) else None
        if isinstance(node, exp.Case):
            branches = [one.args.get("true") for one in node.args["ifs"]]
            return self._of_all([*branches, node.args.get("default") or exp.null()])
        if isinstance(node, exp.Coalesce):
            return self._of_all([node.this, *node.expressions])
        if isinstance(node, exp.Array):
            return Kind(LIST, self._of_all(list(node.expressions)))
        if isinstance(node, exp.ArrayAgg):
            return Kind(LIST, self.kind(node.this))
        if isinstance(node, exp.Map):
            held = self.kind(node.args.get("values"))
            return Kind(MAP, held.item if held else None)
        if isinstance(node, exp.Struct):
            pairs = [one for one in node.expressions if isinstance(one, exp.PropertyEQ)]
            return Kind(STRUCT, None, {p.this.name.lower(): self.kind(p.expression) for p in pairs})
        if isinstance(node, exp.Dot):
            held = self.kind(node.this)
            return held.fields.get(node.expression.name.lower()) if held else None
        if isinstance(node, exp.Bracket):
            return self._taken(node)
        if isinstance(node, _SAME) and not node.expressions:
            return self.kind(node.this)
        return None

    def _extracted(self, node: exp.JSONExtract) -> Kind | None:
        """A path that can match more than one value gives a list."""
        if self._matches(node) or isinstance(node.expression, exp.Array):
            return Kind(LIST, JSON)
        path = node.expression
        plain = isinstance(path, exp.JSONPath) and not path.find(
            exp.JSONPathWildcard, exp.JSONPathRecursive, exp.JSONPathSlice, exp.JSONPathUnion
        )
        return JSON if plain else None

    def _taken(self, node: exp.Bracket) -> Kind | None:
        held = self.kind(node.this)
        if held is None or len(node.expressions) != 1:
            return None
        index = node.expressions[0]
        if held.name == STRUCT:
            return held.fields.get(index.name.lower())
        return held if held is JSON or isinstance(index, exp.Slice) else held.item
