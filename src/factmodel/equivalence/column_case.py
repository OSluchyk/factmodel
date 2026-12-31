"""The case of a column that a query names in one case and reads in another.

``compare.render`` puts every name in quotes, so PostgreSQL tells ``"X"`` from ``"x"``, where it
reads ``X`` and ``x`` as one name in the query as written. A name that finds no column in a CTE is
then read from a query around it, and the answer is another one with no message. ``mark`` notes
the case in which PostgreSQL finds such a column, and ``apply`` writes it.

Only the database knows the case of a column of a table. So a name that can read one, or of which
it is not known what it reads, stays as it is written. If all names of a column are known, or in
lower case already, each is written in lower case. Else only a name that reads ``AS X`` of a CTE
or a subquery changes, to that case. ``"X"`` in quotes is another name than ``X``, as in
PostgreSQL."""

import re
from collections.abc import Callable, Iterable, Iterator

from sqlglot import exp

CteOf = Callable[[exp.Table], exp.CTE | None]
# What a source says of a name: the case of the column that it gives out by that name, False where
# it gives none, None where that is not known, as for a table.
Given = str | bool | None
MARK = "postgres_case"


def mark(tree: exp.Expr, cte_of: CteOf) -> None:
    """Note the case of each such column. ``cte_of`` gives the CTE that a table name means."""
    names: dict[str, list[exp.Identifier]] = {}
    for name in tree.find_all(exp.Identifier):
        if _is_given(name) or _is_read(name) or _is_of_a_function(name):
            names.setdefault(_folded(name), []).append(name)
    natural = any(join.method == "NATURAL" for join in tree.find_all(exp.Join))
    for folded, found in names.items():
        if len({name.name for name in found}) == 1:
            continue
        for lower in (False,) if natural else (True, False):
            column = _Column(folded, lower, cte_of)
            for cte in tree.find_all(exp.CTE):  # in their order, so that no chain goes deep
                column.of(cte)
            cases = [column.case_of(name) for name in found]
            pairs = list(zip(found, cases, strict=True))
            if lower and any(case is None and name.name != folded for name, case in pairs):
                continue
            for name, case in pairs:
                name.meta[MARK] = case or name.name
            break


def apply(tree: exp.Expr) -> exp.Expr:
    """A copy of the query with each marked column in its case."""
    tree = tree.copy()
    for name in tree.find_all(exp.Identifier):
        name.set("this", name.meta.get(MARK, name.name))
    return tree


def _folded(name: exp.Identifier) -> str:
    """The name as PostgreSQL reads it. It leaves a letter such as ``É`` as it is."""
    if name.args.get("quoted"):
        return name.name
    return re.sub("[A-Z]+", lambda found: found[0].lower(), name.name)


def _is_given(name: exp.Identifier) -> bool:
    """``AS x``, or ``x`` in ``AS t(x)``."""
    return (isinstance(name.parent, exp.Alias) and name.arg_key == "alias") or (
        isinstance(name.parent, exp.TableAlias) and name.arg_key == "columns"
    )


def _is_of_a_function(name: exp.Identifier) -> bool:
    """``x`` in ``unnest(...) AS x``: a function can name its column by its alias."""
    alias, source = name.parent, name.parent and name.parent.parent
    if not isinstance(alias, exp.TableAlias) or name.arg_key != "this":
        return False
    return isinstance(source, exp.Unnest) or (
        isinstance(source, exp.Table | exp.Lateral) and isinstance(source.this, exp.Func)
    )


def _is_read(name: exp.Identifier) -> bool:
    return (
        (isinstance(name.parent, exp.Column) and name.arg_key == "this")
        or (isinstance(name.parent, exp.Join) and name.arg_key == "using")
        or (isinstance(name.parent, exp.Dot) and name.arg_key == "expression")
    )


class _Column:
    """The names of one column, by its name as PostgreSQL reads it."""

    def __init__(self, folded: str, lower: bool, cte_of: CteOf) -> None:
        self.folded = folded
        self.lower = lower  # write each given name in lower case
        self.cte_of = cte_of
        self.cases: dict[int, str | None] = {}
        self.said: dict[int, Given] = {}

    def case_of(self, name: exp.Identifier) -> str | None:
        """The case for a name, or None where it is not known what it reads."""
        if _is_given(name):
            return self.folded if self.lower else str(name.name)
        if _is_of_a_function(name):
            return str(name.name)
        if id(name) not in self.cases:
            self.cases[id(name)] = None  # for a CTE that reads itself
            found = self._read_by(name)
            self.cases[id(name)] = found if isinstance(found, str) else None
        return self.cases[id(name)]

    def _read_by(self, name: exp.Identifier) -> Given:
        """What the queries around a name say of the column, the nearest first. A name alone in
        ORDER BY is first one that its query gives, and in GROUP BY one of its sources."""
        parent = name.parent
        if isinstance(parent, exp.Join) and isinstance(parent.parent, exp.Select):
            sides = [self.of(source) for source in _sources(parent.parent)]
            return None if None in sides else _first(sides)
        if not isinstance(parent, exp.Column):
            return None
        around = None if parent.table else parent.parent
        if isinstance(around, exp.Ordered) and around.parent:
            query = around.parent.parent
            given = self.of(query) if isinstance(query, exp.Query) else False
            if given or isinstance(query, exp.SetOperation):
                return given
        for select in _selects_around(name):
            found = _first(self.of(source) for source in _sources(select, parent.table))
            if found is False and isinstance(around, exp.Group):
                found = self.of(select)
            if found is not False:
                return found
        return False

    def of(self, source: exp.Expr) -> Given:
        """What a query, or a source of one, says of the column."""
        if id(source) not in self.said:
            self.said[id(source)] = None  # for a CTE that reads itself
            self.said[id(source)] = self._of(source)
        return self.said[id(source)]

    def _of(self, source: exp.Expr) -> Given:
        alias = source.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            for name in alias.columns or [alias.this]:
                known = name and (_is_given(name) or _is_of_a_function(name))
                if known and _folded(name) == self.folded:
                    return self.case_of(name)
            if alias.columns:
                return None  # a column can have lost this name here
        while isinstance(source, exp.SetOperation):
            source = source.this
        if isinstance(source, exp.Select):
            return _first(self._of_item(item, source) for item in source.expressions)
        inner = source.this
        if isinstance(source, exp.Table) and isinstance(inner, exp.Identifier):
            inner = self.cte_of(source)
        elif not isinstance(inner, exp.Query):
            return None
        return None if inner is None else self.of(inner)

    def _of_item(self, item: exp.Expr, select: exp.Select) -> Given:
        if isinstance(item, exp.Alias):
            name = item.args["alias"]
            return self.case_of(name) if _folded(name) == self.folded else False
        if isinstance(item, exp.Column) and not item.is_star:
            # what the query reads it as, or the name as it is written
            name = item.this
            return (self.case_of(name) or str(name.name)) if _folded(name) == self.folded else False
        star = item.this if isinstance(item, exp.Column) else item
        if isinstance(star, exp.Star) and not any(star.args.values()):
            table = item.table if isinstance(item, exp.Column) else ""
            return _first(self.of(source) for source in _sources(select, table))
        return None  # the engine names it


def _first(said: Iterable[Given]) -> Given:
    """What sources say together: the case that one gives, else None if one does not know."""
    known = list(said)
    return next((case for case in known if case), None if None in known else False)


def _selects_around(name: exp.Expr) -> Iterator[exp.Select]:
    """The queries around a name, the nearest first."""
    select = name.find_ancestor(exp.Select)
    while select is not None:
        yield select
        select = select.find_ancestor(exp.Select)


def _sources(select: exp.Select, name: str = "") -> Iterator[exp.Expr]:
    """The sources of a query, or those of that name."""
    for clause in [select.args.get("from_"), *(select.args.get("joins") or [])]:
        if clause is not None and (not name or clause.this.alias_or_name == name):
            yield clause.this
