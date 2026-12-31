"""One spelling for a column that a query writes in several cases.

``compare.render`` puts every name in quotes, so PostgreSQL tells ``"X"`` from ``"x"``, where it
reads ``X`` and ``x`` as one name in the query as written. A name that finds no column in a CTE is
then read from a query around it, and the answer is another one with no message. ``unify`` writes
the names that a query gives, and those that read them, in lower case. A name that reads a column
of a table, or can read one, stays as it is written, because only the database knows the case of a
column there. A wrong guess would again find the column of a query around. ``"X"`` in quotes is
another name than ``X``, as in PostgreSQL."""

from collections.abc import Callable, Iterable, Iterator

from sqlglot import exp

CteOf = Callable[[exp.Table], exp.CTE | None]
# What a source says of a name: the case of the column that it gives out by that name, False where
# it gives none, None where that is not known, as for a table.
Given = str | bool | None


def unify(tree: exp.Expr, cte_of: CteOf) -> None:
    """Write each such column in place. ``cte_of`` gives the CTE that the name of a table means."""
    names: dict[str, list[exp.Identifier]] = {}
    for name in tree.find_all(exp.Identifier):
        if _is_given(name) or _is_read(name):
            names.setdefault(_folded(name), []).append(name)
    for folded, found in names.items():
        written = {name.name for name in found}
        quoted = names.keys() - {folded}
        if len(written) > 1 or written & quoted:
            column = _Column(folded, quoted, cte_of)
            cases = [folded if _is_given(name) else column.case_of(name) for name in found]
            for name, case in zip(found, cases, strict=True):
                name.set("this", case)


def _folded(name: exp.Identifier) -> str:
    return name.name if name.args.get("quoted") else name.name.lower()


def _is_given(name: exp.Identifier) -> bool:
    """``AS x``, or ``x`` in ``AS t(x)``."""
    return (isinstance(name.parent, exp.Alias) and name.arg_key == "alias") or (
        isinstance(name.parent, exp.TableAlias) and name.arg_key == "columns"
    )


def _is_read(name: exp.Identifier) -> bool:
    return (isinstance(name.parent, exp.Column) and name.arg_key == "this") or (
        isinstance(name.parent, exp.Join) and name.arg_key == "using"
    )


class _Column:
    """The names of one column, by the name in lower case."""

    def __init__(self, folded: str, quoted: set[str], cte_of: CteOf) -> None:
        self.folded = folded
        self.quoted = quoted
        self.cte_of = cte_of
        self.cases: dict[int, str] = {}
        self.within: set[int] = set()

    def case_of(self, name: exp.Identifier) -> str:
        """The case for a name that reads the column."""
        if id(name) not in self.cases:
            self.cases[id(name)] = name.name  # for a CTE that reads itself
            found = self._read_by(name)
            if isinstance(found, str):
                self.cases[id(name)] = found
        return self.cases[id(name)]

    def _read_by(self, name: exp.Identifier) -> Given:
        """What the queries around a name say of the column, the nearest first. A name alone in
        ORDER BY is first one that its query gives, and in GROUP BY one of its sources."""
        table = name.parent.table if isinstance(name.parent, exp.Column) else ""
        around = None if table or name.parent is None else name.parent.parent
        if isinstance(around, exp.Ordered) and around.parent:
            query = around.parent.parent
            given = self._of(query) if isinstance(query, exp.Query) else None
            if given:
                return given
        for select in _selects_around(name):
            found = self._of_any(self._of(source) for source in _sources(select, table))
            if not found and isinstance(around, exp.Group):
                found = self._of(select) or found
            if found is not False:
                return found
            if name.name in self.quoted:
                return self.folded  # not that other column, if this query has it
        return False

    def _of_any(self, found: Iterable[Given]) -> Given:
        said = list(found)
        return next(
            (case for case in said if isinstance(case, str)), None if None in said else False
        )

    def _of(self, source: exp.Expr) -> Given:
        """What a source of a query says of the column."""
        alias = source.args.get("alias")
        if isinstance(alias, exp.TableAlias) and self.folded in map(_folded, alias.columns):
            return self.folded
        if isinstance(source, exp.Select):
            return self._of_any(self._of_item(item, source) for item in source.expressions)
        if isinstance(source, exp.Table):
            inner: object = self.cte_of(source)
        elif isinstance(source, exp.CTE | exp.Subquery | exp.Lateral | exp.SetOperation):
            inner = source.this
        else:
            return None
        if not isinstance(inner, exp.Expr) or id(inner) in self.within:
            return None
        self.within.add(id(inner))
        found = self._of(inner)
        self.within.remove(id(inner))
        return found

    def _of_item(self, item: exp.Expr, select: exp.Select) -> Given:
        if isinstance(item, exp.Alias):
            return self.folded if _folded(item.args["alias"]) == self.folded else False
        if isinstance(item, exp.Column) and not item.is_star:
            return self.case_of(item.this) if _folded(item.this) == self.folded else False
        if isinstance(item, exp.Star | exp.Column):
            table = item.table if isinstance(item, exp.Column) else ""
            return self._of_any(self._of(s) for s in _sources(select, table))
        return None  # the engine names it


def _selects_around(name: exp.Expr) -> Iterator[exp.Select]:
    """The queries around a name, the nearest first."""
    select = name.find_ancestor(exp.Select)
    while select is not None:
        yield select
        select = select.find_ancestor(exp.Select)


def _sources(select: exp.Select, name: str) -> Iterator[exp.Expr]:
    """The sources of a query, or those of that name."""
    for clause in [select.args.get("from_"), *(select.args.get("joins") or [])]:
        if clause is not None and (not name or clause.this.alias_or_name == name):
            yield clause.this
