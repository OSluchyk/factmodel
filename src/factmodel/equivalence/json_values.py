"""Where a query reads the value of a ``JSON_EXTRACT`` with several paths, and what it is there.

A query can give the value a name and read it in another place. A column is followed to what it
stands for through the sources of its own query, so a column of the same name elsewhere is another
one. What cannot be followed, such as a column of a table, is taken for no value of a call."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from sqlglot import exp


@dataclass(frozen=True)
class Kind:
    """A JSON value, or a list, a map or a struct and what it holds."""

    name: str
    item: "Kind | None" = None
    fields: "dict[str, Kind | None]" = field(default_factory=dict)


JSON = Kind("json")
LIST, MAP, STRUCT = "list", "map", "struct"

# what an output of a query stands for: an expression, or an item of it after UNNEST
Origin = tuple[exp.Expr, bool]
Output = tuple[str, list[Origin]]

_SAME = (
    exp.Paren | exp.Max | exp.Min | exp.AnyValue | exp.First | exp.Last | exp.FirstValue
    | exp.LastValue | exp.Lag | exp.Lead | exp.NthValue | exp.Nullif | exp.Window | exp.Filter
    | exp.IgnoreNulls | exp.RespectNulls | exp.Order | exp.Distinct | exp.ArraySlice
    | exp.ArrayConcat | exp.ArrayReverse | exp.ArrayDistinct
)  # fmt: skip
_JSON = exp.ParseJSON | exp.JSONObject | exp.JSONArray | exp.JSONObjectAgg | exp.JSONArrayAgg
_JSON_NAMES = {
    *("to_json", "array_to_json", "row_to_json", "json_array", "json_object"),
    *("json_merge_patch", "json_group_array", "json_group_object"),
}
_LIST_NAMES = {
    *("reverse", "sort", "reverse_sort", "distinct", "slice", "concat", "cat", "filter"),
    *("resize", "append", "push_back"),
}
_ITEM_NAMES = {"extract", "element", "first", "last"}


def above(node: exp.Expr) -> Iterator[exp.Expr]:
    while node.parent is not None:
        node = node.parent
        yield node


def _column_names(source: exp.Expr) -> list[str]:
    alias = source.args.get("alias")
    return [c.name.lower() for c in alias.columns] if isinstance(alias, exp.TableAlias) else []


def _sources(query: exp.Expr) -> list[exp.Expr]:
    first = query.args.get("from_")
    joined = [*(query.args.get("joins") or []), *(query.args.get("laterals") or [])]
    found = [first.this] if first else []
    return found + [one.this if isinstance(one, exp.Join) else one for one in joined]


class Values:
    """What each expression of a tree is. ``call`` says whether a node is a call, and ``matches``
    whether a path alone gives a list. The tree must not change while it is asked."""

    def __init__(self, call: Callable[[exp.Expr], bool], matches: Callable[[exp.Expr], bool]):
        self._call, self._matches = call, matches
        self._kinds: dict[int, Kind | None] = {}
        self._reads: dict[int, bool] = {}
        self._outputs: dict[int, list[Output] | None] = {}
        self._origins: dict[int, list[Origin]] = {}

    # --- names

    def outputs(self, query: exp.Expr | None) -> list[Output] | None:
        """The columns that a query gives, in order. None when they are not all known."""
        if query is None:
            return None
        if id(query) not in self._outputs:
            self._outputs[id(query)] = None  # a query that reads itself
            self._outputs[id(query)] = self._outputs_of(query)
        return self._outputs[id(query)]

    def _outputs_of(self, query: exp.Expr) -> list[Output] | None:
        if isinstance(query, exp.Subquery) and not query.args.get("pivots"):
            return self.outputs(query.this)
        if isinstance(query, exp.SetOperation):
            left, right = self.outputs(query.this), self.outputs(query.expression)
            if left is None or right is None:
                # the first branch of a recursive query says what its columns are
                return left
            if query.args.get("by_name"):
                others = dict(right)
                known = {name for name, _ in left}
                more = [one for one in right if one[0] not in known]
                return [(name, found + others.get(name, [])) for name, found in left] + more
            return [(a[0], a[1] + b[1]) for a, b in zip(left, right, strict=False)]
        if not isinstance(query, exp.Select):
            return None
        found: list[Output] = []
        for one in query.expressions:
            if one.is_star:
                star = one.this if isinstance(one, exp.Column) else one
                table = one.table.lower() if isinstance(one, exp.Column) else ""
                out = {c.name.lower() for c in star.args.get("except_") or []}
                new = {c.alias.lower(): c.this for c in star.args.get("replace") or []}
                renamed = {
                    c.this.name.lower(): c.alias.lower() for c in star.args.get("rename") or []
                }
                for source in _sources(query):
                    if table in ("", source.alias_or_name.lower()):
                        columns = self._columns(source)
                        if columns is None:
                            return None
                        found += [
                            (renamed.get(name, name), [(new[name], False)] if name in new else one)
                            for name, one in columns
                            if name not in out
                        ]
            else:
                found.append((one.alias_or_name.lower(), [(one.unalias(), False)]))
        return found

    def _columns(self, source: exp.Expr) -> list[Output] | None:
        names = _column_names(source)
        columns: list[Output] | None
        if source.args.get("pivots"):
            return None
        if isinstance(source, exp.Values):
            rows = [row.expressions for row in source.expressions if isinstance(row, exp.Tuple)]
            width = min(map(len, rows), default=0)
            columns = [(f"col{i}", [(row[i], False) for row in rows]) for i in range(width)]
        elif isinstance(source, exp.Unnest):
            columns = [("unnest", [(one, True)]) for one in source.expressions]
        elif isinstance(source, exp.Lateral):
            columns = self._columns(source.this) if isinstance(source.this, exp.Unnest) else None
            columns = columns or self.outputs(source.this)
        elif isinstance(source, exp.Table):
            columns = self._with(source)
        else:
            columns = self.outputs(source)
        if columns is None:
            return None
        return [(name, one[1]) for name, one in zip(names, columns, strict=False)] + columns[
            len(names) :
        ]

    def _with(self, table: exp.Expr) -> list[Output] | None:
        """The columns of a table that a WITH around it defines."""
        if table.args.get("db"):
            return None
        for holder in above(table):
            clause = holder.args.get("with_")
            for one in clause.expressions if clause else []:
                if one.alias.lower() == table.name.lower():
                    names, columns = _column_names(one), self.outputs(one.this)
                    if columns is None:
                        return None
                    head = [(name, c[1]) for name, c in zip(names, columns, strict=False)]
                    return head + columns[len(names) :]
        return None

    def origins(self, column: exp.Column) -> list[Origin]:
        """The expressions that a column stands for. None when it is not known."""
        if id(column) not in self._origins:
            self._origins[id(column)] = []  # a column that stands for itself
            self._origins[id(column)] = self._origins_of(column)
        return self._origins[id(column)]

    def _origins_of(self, column: exp.Column) -> list[Origin]:
        name, table = column.name.lower(), column.args.get("table")
        parts = [part.name.lower() for part in column.parts]
        below: exp.Expr = column
        for holder in above(column):
            if isinstance(holder, exp.SetOperation) and below.arg_key not in ("this", "expression"):
                return dict(self.outputs(holder) or []).get(name, [])
            if isinstance(holder, exp.Select):
                sources, hidden = _sources(holder), False
                for source in sources:
                    if table and source.alias_or_name.lower() != table.name.lower():
                        continue
                    columns = self._columns(source)
                    hidden = hidden or columns is None
                    found = dict(columns or []).get(name)
                    if found is not None:
                        return found
                if hidden:
                    return []
                if not table:
                    for one in holder.expressions:
                        if (
                            one is not below
                            and isinstance(one, exp.Alias)
                            and one.alias.lower() == name
                        ):
                            return [(one.this, False)]
                elif len(parts) > 1:  # a field of a column: q.x.y or x.y
                    for source in sources:
                        for start in (0, 1):
                            if start and source.alias_or_name.lower() != parts[0]:
                                continue
                            held = dict(self._columns(source) or [])
                            if len(parts) > start + 1 and parts[start] in held:
                                return [
                                    (one, False)
                                    for origin, item in held[parts[start]]
                                    for one in self._field(origin, parts[start + 1 :], item)
                                ]
            below = holder
        return []

    def _field(self, value: exp.Expr, names: list[str], item: bool) -> list[exp.Expr]:
        """What the fields of a struct hold, one in another."""
        value = value.unnest() if isinstance(value, exp.Paren) else value
        if isinstance(value, exp.Column) and not item:
            return [one for v, i in self.origins(value) for one in self._field(v, names, i)]
        if item or not isinstance(value, exp.Struct):
            return []
        for one in value.expressions:
            if isinstance(one, exp.PropertyEQ) and one.this.name.lower() == names[0]:
                inner = one.expression
                return self._field(inner, names[1:], False) if names[1:] else [inner]
        return []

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
            if isinstance(part, exp.Column):
                found = [one for one, _ in self.origins(part)]
            elif isinstance(part, exp.Query):
                found = [one for _, origins in self.outputs(part) or [] for one, _ in origins]
            else:
                parts += part.iter_expressions()
                continue
            if any(self.reads(one) for one in found):
                return True
        return False

    def kind(self, node: exp.Expr | None) -> Kind | None:
        if node is None:
            return None
        if id(node) not in self._kinds:
            self._kinds[id(node)] = None
            self._kinds[id(node)] = self._kind_of(node)
        return self._kinds[id(node)]

    def _first(self, nodes: list[exp.Expr | None]) -> Kind | None:
        return next((kind for kind in map(self.kind, nodes) if kind), None)

    def _from(self, origins: list[Origin]) -> Kind | None:
        for origin, item in origins:
            kind = self.kind(origin)
            if item:
                kind = kind.item if kind and kind.name == LIST else None
            if kind:
                return kind
        return None

    def _kind_of(self, node: exp.Expr) -> Kind | None:
        if self._call(node):
            return Kind(LIST, JSON)
        if isinstance(node, exp.Column):
            return self._from(self.origins(node))
        if isinstance(node, exp.Query):
            found = self.outputs(node) or []
            return self._from(found[0][1]) if len(found) == 1 else None
        if isinstance(node, exp.JSONExtract):
            listed = self._matches(node) or isinstance(node.expression, exp.Array)
            return Kind(LIST, JSON) if listed else JSON
        if isinstance(node, _JSON):
            return JSON
        if isinstance(node, exp.Cast):
            return JSON if node.is_type(exp.DType.JSON) else None
        if isinstance(node, exp.Case):
            branches = [one.args.get("true") for one in node.args["ifs"]]
            return self._first([*branches, node.args.get("default")])
        if isinstance(node, exp.If):
            return self._first([node.args.get("true"), node.args.get("false")])
        if isinstance(node, exp.Coalesce):
            return self._first([node.this, *node.expressions])
        if isinstance(node, exp.Array | exp.List):
            return Kind(LIST, self._first(list(node.expressions)))
        if isinstance(node, exp.ArrayAgg):
            return Kind(LIST, self.kind(node.this))
        if isinstance(node, exp.Map):
            held = self.kind(node.args.get("values"))
            return Kind(MAP, held.item if held else None)
        if isinstance(node, exp.Struct):
            pairs = [one for one in node.expressions if isinstance(one, exp.PropertyEQ)]
            return Kind(STRUCT, None, {p.this.name.lower(): self.kind(p.expression) for p in pairs})
        if isinstance(node, exp.Unnest | exp.Explode):
            held = self.kind(node.expressions[0] if isinstance(node, exp.Unnest) else node.this)
            return held.item if held and held.name == LIST else None
        if isinstance(node, exp.Dot):
            held = self.kind(node.this)
            return held.fields.get(node.expression.name.lower()) if held else None
        if isinstance(node, exp.Bracket):
            return self._taken(node)
        if isinstance(node, exp.Anonymous):
            return self._named(node)
        return self.kind(node.this) if isinstance(node, _SAME) else None

    def _taken(self, node: exp.Bracket) -> Kind | None:
        held = self.kind(node.this)
        if held is None or len(node.expressions) != 1:
            return None
        index = node.expressions[0]
        if held.name == STRUCT:
            return held.fields.get(index.name.lower())
        return held if held is JSON or isinstance(index, exp.Slice) else held.item

    def _named(self, node: exp.Anonymous) -> Kind | None:
        name = node.name.lower()
        if name in _JSON_NAMES:
            return JSON
        first = self.kind(node.expressions[0]) if node.expressions else None
        prefix, _, rest = name.partition("_")
        if first is None or first.name != LIST or prefix not in ("list", "array"):
            return None
        return first.item if rest in _ITEM_NAMES else first if rest in _LIST_NAMES else None
