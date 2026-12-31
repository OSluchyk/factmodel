"""What a statement of the set reads: a CTE of its own, a table that is known, or something else."""

import re
from collections.abc import Set

import sqlglot
from sqlglot import exp

from tests import engines

_PLAIN_UNION = {"this", "expression", "distinct"}


def ctes_seen_from(node: exp.Expr) -> set[str]:
    """The names of the CTEs that a table at this place can mean."""
    names: set[str] = set()
    passed: list[exp.Expr] = []  # the nodes from the place up to ``node``
    while (parent := node.parent) is not None:
        if isinstance(parent, exp.With):
            # inside a CTE: the ones before it. With RECURSIVE also itself, but only in the second
            # part of a plain UNION. Elsewhere, as behind BY NAME, the name is not known to be
            # the CTE: DuckDB can take it, and the name of a later CTE, for a table
            names |= {cte.alias for cte in parent.expressions[: node.index or 0]}
            union = node.this
            if (
                parent.recursive
                and isinstance(union, exp.Union)
                and {key for key, value in union.args.items() if value} <= _PLAIN_UNION
                and any(inner is union.expression for inner in passed)
            ):
                names.add(node.alias)
        elif isinstance(parent, exp.Query) and not isinstance(node, exp.With):
            names |= {cte.alias for cte in parent.ctes}
        passed.append(node)
        node = parent
    return names


# The engines do not agree on where the name of a CTE holds. A second guard behind the rule above:
# the name of a CTE is a plain word, so no path of a file, which DuckDB reads, and none of the
# system tables that hold rows in an empty database. The list leaves out what only a shell adds.
CTE_NAME = re.compile(
    r"(?!pg_|sqlite_|duckdb_|pragma_|json_(each|tree)$|dbstat$)[a-z_][a-z0-9_]*", re.IGNORECASE
)


# --- the sources of a reference ----------------------------------------------------------------

# a name that means a system table, or a file by its ending, where it is not the name of a CTE
_NO_CTE = re.compile(r"(pg_|sqlite_|duckdb_|pragma_|json_(each|tree)$|dbstat$)|.*\.", re.IGNORECASE)


def _plain(name: str) -> str:
    """A name of a table as SQLite and DuckDB compare it: ``main`` is the schema of a bare name."""
    return name.lower().removeprefix("main.")


def _is_cte(name: str, node: exp.Expr) -> bool:
    seen = {cte.lower() for cte in ctes_seen_from(node)}
    return name.lower() in seen and not _NO_CTE.match(name)


def outside(sql: str, engine: str, tables: Set[str]) -> list[str]:
    """What the statement, as SQLite or DuckDB runs it, reads that is neither a CTE of it nor one
    of the tables: another table, a system table, a file, or a function in the place of a table.
    What this cannot place is outside too."""
    known = {_plain(table) for table in tables}
    found = []
    for node in sqlglot.parse_one(sql, dialect=engine).walk():
        source: exp.Expr | None = None
        if isinstance(node, exp.Table):
            source = node
        elif isinstance(node, exp.In) and engine == engines.SQLITE:
            source = node.args.get("field")  # in DuckDB it is a value, such as a list
        elif isinstance(node, exp.Lateral) and not isinstance(node.this, exp.Subquery | exp.Unnest):
            found.append(node.sql(dialect=engine))
        if source is None:
            continue
        parts = source.parts if isinstance(source, exp.Table | exp.Column) else [source]
        if not all(isinstance(part, exp.Identifier) for part in parts):
            found.append(source.sql(dialect=engine))
            continue
        name = ".".join(part.name for part in parts)
        if _plain(name) not in known and not (len(parts) == 1 and _is_cte(name, node)):
            found.append(name)
    return found
