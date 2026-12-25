"""The fields a current-row rule reads, for the list of changes between two releases.

A rule is a condition on one row of its entity. A subquery of it may read that entity again, or
another one. A column belongs to the nearest SELECT around it that reads a table under the name
the column writes or, for a bare column, that lists it; else to the row the rule speaks of. Where
the text does not say whose a column is, every entity of the rule that lists it counts: a line
too many in the list is better than a change that nothing says.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from factmodel import vocabulary

Ref = tuple[str, str]  # (entity, field address)
# the name of a column in a rule that does not parse
WORD = re.compile(r"[^\W\d][\w$]*(?:\.[\w$]+)*")
# the name a probe gives the table of the entity, which a rule may write too
ALIAS = "t"


@dataclass(frozen=True)
class _Source:
    """What a SELECT reads from."""

    names: frozenset[str]  # what a column may write before its own name
    entities: frozenset[str] = frozenset()  # whose fields it gives on
    columns: frozenset[str] = frozenset()  # what a subquery gives on under a name of its own
    known: bool = True  # False for a table that the model does not hold


def _written(column: exp.Column) -> list[str]:
    """The names a text writes for a column and the fields it opens in it. A fifth name, and a
    field of a column in parentheses, stand outside the column in the tree."""
    names = [part.name for part in column.parts]
    node: exp.Expr = column
    while isinstance(node.parent, exp.Dot | exp.Paren) and node.parent.this is node:
        node = node.parent
        if isinstance(node, exp.Dot):
            names.append(node.expression.name)
    return names


def _one_table(one: Sequence[str], other: Sequence[str]) -> bool:
    """Whether two names of a table, with or without its schema, may be one."""
    n = min(len(one), len(other))
    return one[-n:] == other[-n:]


class _Rule:
    """The entities of a model as one rule reads them."""

    def __init__(
        self, entity: str, lateral: bool, models: Iterable[Mapping[str, dict[str, Any]]]
    ) -> None:
        self.entity = entity
        self.lateral = lateral  # whether a subquery in a FROM sees the tables beside it
        self.fields: dict[str, dict[str, str]] = {entity: {}}
        self.tables: dict[str, list[list[str]]] = {entity: []}
        for model in models:
            for name, document in model.items():
                self.tables.setdefault(name, []).append(
                    str(document.get("physical_name")).lower().split(".")
                )
                listed = [f for f in document.get("fields") or [] if isinstance(f, dict)]
                addresses = [str(f.get("path") or f.get("name")) for f in listed]
                known = self.fields.setdefault(name, {})
                for address in addresses:
                    known.setdefault(address.lower(), address)
                known.update({address: address for address in addresses})
        self.read: set[str] = set()  # the entities of the tables of the rule
        self.withs: dict[str, exp.CTE] = {}
        self.sources: dict[int, list[tuple[exp.Expr, _Source]]] = {}

    def _entities(self, node: exp.Expr, passed: frozenset[str] = frozenset()) -> frozenset[str]:
        """The entities whose table a part of the rule reads, through a WITH too."""
        found: set[str] = set()
        for table in node.find_all(exp.Table):
            written = [part.name.lower() for part in table.parts]
            held = self.withs.get(written[0]) if len(written) == 1 else None
            if held is not None and written[0] not in passed:
                found |= self._entities(held.this, passed | {written[0]})
            named = {
                e for e, names in self.tables.items() if any(_one_table(written, n) for n in names)
            }
            found |= named or (set(written) & set(self.tables) if len(written) == 1 else set())
        return frozenset(found)

    def _given(self, names: Iterable[str], query: exp.Expr, renamed: list[str]) -> _Source:
        """A subquery as a source. The columns its text names are counted where they stand in
        it; only through a star do the fields of its tables go on."""
        while isinstance(query, exp.Subquery | exp.Lateral):
            query = query.this
        listed = query.named_selects if isinstance(query, exp.Query) else []
        star = isinstance(query, exp.Query) and bool(query.is_star or query.find(exp.Columns))
        return _Source(
            frozenset(names) - {""},
            self._entities(query) if star else frozenset(),
            frozenset(name.lower() for name in [*listed, *renamed]),
            isinstance(query, exp.Query) or bool(renamed),
        )

    def _sources(self, select: exp.Select) -> list[tuple[exp.Expr, _Source]]:
        if id(select) in self.sources:
            return self.sources[id(select)]
        out: list[tuple[exp.Expr, _Source]] = []
        for node in select.find_all(exp.Table, exp.DerivedTable, bfs=False):  # as the text goes
            if isinstance(node, exp.CTE) or node.find_ancestor(exp.Select) is not select:
                continue
            alias = node.alias.lower()
            if isinstance(node, exp.Table):
                written = [part.name.lower() for part in node.parts]
                names = {alias} if alias else {".".join(written[n:]) for n in range(len(written))}
                held = self.withs.get(written[0]) if len(written) == 1 else None
                if held is not None and node.find_ancestor(exp.CTE) is not held:
                    source = self._given(names, held.this, held.alias_column_names)
                else:
                    entities = self._entities(node)
                    source = _Source(frozenset(names), entities, known=bool(entities))
                out.append((node, source))
            elif isinstance(node.this, exp.Table):  # tables in parentheses, each a source
                if alias:
                    out.append((node, _Source(frozenset([alias]), self._entities(node))))
            elif alias or isinstance(node.parent, exp.From | exp.Join):
                out.append((node, self._given([alias], node, node.alias_column_names)))
        self.sources[id(select)] = out
        return out

    def _scopes(self, column: exp.Expr) -> list[list[_Source]]:
        """What the SELECTs around a column read from, the nearest first, as far as it sees them:
        nothing of the one whose WITH it stands in, and of the one whose FROM it stands in only
        what comes before, where that is LATERAL or the engine does not ask for the word."""
        scopes: list[list[_Source]] = []
        inside, node = {id(column)}, column
        lateral, fenced, joined = self.lateral, False, False
        while (parent := node.parent) is not None:
            lateral = lateral or isinstance(node, exp.Lateral)
            read = isinstance(parent, exp.From | exp.Join) and node.arg_key == "this"
            read = read and bool(scopes) and not joined
            fenced = fenced or isinstance(parent, exp.With) or (read and not lateral)
            if isinstance(parent, exp.Select):
                seen = [] if fenced else self._sources(parent)
                end = next((n for n, (at, _) in enumerate(seen) if id(at) in inside), len(seen))
                scopes.append([source for _, source in seen[:end]])
                lateral, fenced, joined = self.lateral, False, False
            else:
                # the tree makes a join in parentheses a part of the first table in them
                joined = joined or node.arg_key == "joins"
            node = parent
            if not joined:
                inside.add(id(node))
        return scopes

    def _address(self, entity: str, text: str) -> str | None:
        known = self.fields[entity]
        return known.get(text) or known.get(text.lower())

    def _listed(self, entities: Iterable[str], names: list[str], least: int = 1) -> set[Ref]:
        """The field at the longest head of the names, in each of the entities that lists it. A
        single name that is none stands for the fields below it: a column that holds fields need
        not be listed, and a text may open it in another way than by a dot."""
        entities = list(entities)
        for end in range(len(names), least - 1, -1):
            head = ".".join(names[:end])
            if found := {(e, a) for e in entities if (a := self._address(e, head))}:
                return found
        if len(names) > 1:
            return set()
        below = names[0].lower() + "."
        return {
            (e, a) for e in entities for a in self.fields[e].values() if a.lower().startswith(below)
        }

    def _own(self, names: list[str]) -> bool:
        """Whether the names before a column are the table of the entity."""
        written = [name.lower() for name in names]
        return written in ([self.entity], [ALIAS]) or any(
            _one_table(written, table) for table in self.tables[self.entity]
        )

    def owners(self, names: list[str], scopes: list[list[_Source]]) -> set[Ref]:
        """The fields that a column with these names may be, the nearest SELECT first."""
        heads = [(n, ".".join(names[:n]).lower()) for n in range(1, len(names))]
        met = False
        for source in (source for scope in scopes for source in scope):
            for n, head in heads:
                if head not in source.names:
                    continue
                if found := self._listed(source.entities, names[n:]):
                    return found
                if not source.known or names[n].lower() in source.columns:
                    return set()
                met = True  # an engine may look for the name further out
        around = [
            (
                frozenset().union(*(source.entities for source in scope)),
                frozenset().union(*(source.columns for source in scope)),
            )
            for scope in scopes
        ]
        own = (frozenset({self.entity}), frozenset[str]())
        around += [own, (frozenset(self.read), frozenset())]
        # the path of a nested field comes before a table of its first name, and that table
        # before a column that holds fields
        tried = [(level, names, 2) for level in around if heads]
        tried += [(own, names[n:], 1) for n, _ in heads if self._own(names[:n])]
        tried += [(level, names, 1) for level in around]
        for (entities, columns), rest, least in tried:
            if found := self._listed(entities, rest, least):
                return found
            if least == 1 and len(rest) == 1 and rest[0].lower() in columns:
                return set()
        # a name that nothing explains, as that of a function that returns rows or of a whole row
        return self.owners(names[1:], scopes) if heads and not met else set()

    def parsed(self, tree: exp.Expr) -> set[Ref]:
        self.sources = {}
        self.withs = {w.alias.lower(): w for w in tree.find_all(exp.CTE)}
        self.read = set(self._entities(tree))
        columns: list[tuple[exp.Expr, list[str]]]
        columns = [(c, _written(c)) for c in tree.find_all(exp.Column) if not c.is_star]
        for join in tree.find_all(exp.Join):
            columns += [(join, [name.name]) for name in join.args.get("using") or []]
        return {ref for node, names in columns for ref in self.owners(names, self._scopes(node))}

    def words(self, text: str) -> set[Ref]:
        """The fields among the words of a text, of the entity and of each one it names."""
        words = [word.split(".") for word in WORD.findall(text)]
        named = [[name.lower() for name in word] for word in words]
        self.read = {
            entity
            for entity, tables in self.tables.items()
            if any([entity] == name or _one_table(name, t) for name in named for t in tables)
        }
        anywhere: list[list[list[_Source]]] = [[], [[_Source(frozenset(), frozenset(self.read))]]]
        return {ref for word in words for at in anywhere for ref in self.owners(word, at)}


def fields(
    rule: str, entity: str, dialect: str | None, *models: Mapping[str, dict[str, Any]]
) -> set[Ref]:
    """Every (entity, field address) a current-row rule of an entity reads, among the fields the
    entity files of one of the models list. The gate does not refuse a rule that does not parse:
    of such a rule each word that is a field counts."""
    reader = _Rule(entity, dialect in vocabulary.flag_map("dialect_implicit_lateral"), models)
    try:
        return reader.parsed(sqlglot.parse_one(rule, dialect=dialect))
    except (SqlglotError, RecursionError, ValueError):  # a damaged number is a ValueError
        return reader.words(rule)
