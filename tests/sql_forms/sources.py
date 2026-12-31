"""What a statement of the set reads: a CTE of its own, a table that is known, or something else."""

import re
from collections.abc import Iterable, Set

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from tests import engines

_PLAIN_UNION = {"this", "expression", "distinct", "with_"}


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


def _folded(name: str) -> str:
    """The name as SQLite and DuckDB compare it: the case of an ASCII letter alone is nothing."""
    return "".join(letter.lower() if letter.isascii() else letter for letter in name)


def _parts(names: Iterable[str]) -> tuple[str, ...]:
    """The name of a table; ``main`` is the schema of a bare one."""
    lower = tuple(_folded(name) for name in names)
    return lower[1:] if len(lower) == 2 and lower[0] == "main" else lower


# The functions of DuckDB that hold a query on its catalogue. No other macro of it does.
CATALOGUE = {"format_type", "get_block_size", "pg_get_constraintdef", "pg_get_viewdef"}


def outside(sql: str, engine: str, tables: Set[str]) -> list[str]:
    """What the statement, as SQLite or DuckDB runs it, reads that is neither a CTE of it nor one
    of the tables: another table, a system table, a file, a function in the place of a table, the
    columns of a table by DESCRIBE or SUMMARIZE, or one of ``CATALOGUE``. A name whose CTE is not
    known to be seen from there is outside too. Not seen is a function that says something of the
    engine or the session, such as its version, its clock, a setting or ``current_database``, or
    of a column, such as ``stats``."""
    known = {_parts(table.split(".")) for table in tables}
    try:
        tree = sqlglot.parse_one(sql, dialect=engine)
    except SqlglotError:
        return [f"what does not parse when it is written for {engine}"]
    found = []
    for node in tree.walk():
        source: exp.Expr | None = None
        if isinstance(node, exp.Table):
            source = node
        elif isinstance(node, exp.In) and engine == engines.SQLITE:
            source = node.args.get("field")  # in DuckDB it is a value, such as a list
        elif isinstance(node, exp.Lateral) and not isinstance(node.this, exp.Subquery | exp.Unnest):
            found.append(node.sql(dialect=engine))
        elif isinstance(node, exp.Describe | exp.Summarize):
            found.append(node.sql(dialect=engine))
        elif isinstance(node, exp.Anonymous) and node.name.lower() in CATALOGUE:
            found.append(f"{node.name}()")
        if source is None:
            continue
        parts = source.parts if isinstance(source, exp.Table | exp.Column) else [source]
        if not all(isinstance(part, exp.Identifier) for part in parts):
            found.append(source.sql(dialect=engine))
            continue
        name = _parts(part.name for part in parts)
        is_cte = len(parts) == 1 and name[0] in {_folded(cte) for cte in ctes_seen_from(node)}
        if name not in known and not is_cte:
            found.append(".".join(part.name for part in parts))
    return found
