"""Whether a hierarchy over one code field joins each row to itself and to no other code.

A rollup joins the rows of one table through one field that holds the code of the child ``c`` and
of the parent ``p`` (D-020). An equality of the two codes can be written in many ways
(``c.x = p.x OR 1 = 0``, ``NOT c.x <> p.x``, ``c.x || '' = p.x``), so the condition is not matched
against a list of forms: it is run, in SQLite in memory, on pairs of sample codes. The samples hold
the constants of the condition and what its expressions make of the other samples, so a parent
computed from a code is among them.

A condition is said to join only equal codes when it joins a code to itself and no code to
another one. The samples can miss a pair, but never at the cost of a right hierarchy: one that
joins a parent to itself counts the parent among its own children.
"""

import sqlite3

from sqlglot import exp
from sqlglot.errors import SqlglotError

# codes of the usual kinds: prefixes of each other, padded with zeros, with a point, a hyphen
_SAMPLES = (
    *("1", "10", "11", "101", "1011", "10110", "10111", "101110", "1011101112131415161718"),
    *("10000", "10100", "01", "01000", "01001", "20", "20000", "0"),
    *("10.1", "10.2", "10.11", "A", "A1", "A10", "B", "US", "US-CA", "US-NY", "US01", "US01001"),
)
_MOST_CODES = 400
# steps of the SQLite machine, in thousands, after which the condition is not judged
_MOST_STEPS = 50_000


def only_same_code(condition: exp.Expr) -> bool:
    """Whether the condition joins a code to itself and to no other code; upper and lower case
    and spaces at the ends make no other code. Every column is the code of the end its table
    names, ``c`` or ``p``. False when SQLite cannot run the condition, unless a part of its
    ``AND`` is the bare equality.

    A part that reads one end only is a filter: it takes pairs away and adds none, so it is left
    out, and a filter that no sample passes hides nothing."""
    parts = list(condition.flatten()) if isinstance(condition, exp.And) else [condition]
    parts = [part.unnest() for part in parts]
    if any(isinstance(p, exp.EQ) and _bare(p.this) and _bare(p.expression) for p in parts):
        return True
    joined = exp.and_(*(part for part in parts if len(_ends(part)) == 2)).transform(_cut_to_length)
    conn = sqlite3.connect(":memory:")
    try:
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 100_000)
        conn.create_function("CONCAT", -1, _concat, deterministic=True)
        steps = iter(range(_MOST_STEPS))
        conn.set_progress_handler(lambda: next(steps, None) is None, 1000)
        _fill(conn, joined)
        meets = f"SELECT 1 FROM code AS c, code AS p WHERE ({_sql(joined)}) AND "
        itself = conn.execute(f"{meets} c.x = p.x LIMIT 1").fetchone()
        other = conn.execute(f"{meets} UPPER(TRIM(c.x)) <> UPPER(TRIM(p.x)) LIMIT 1").fetchone()
        return itself is not None and other is None
    except (sqlite3.Error, SqlglotError):
        return False
    finally:
        conn.close()


def _ends(node: exp.Expr) -> set[str]:
    return {column.table for column in node.find_all(exp.Column)}


def _bare(node: exp.Expr) -> bool:
    return isinstance(node.unnest(), exp.Column)


def _concat(*values: object) -> str:
    return "".join(str(value) for value in values if value is not None)


def _cut_to_length(node: exp.Expr) -> exp.Expr:
    """A cast to text of a length cuts the text; SQLite reads the length and ignores it."""
    if isinstance(node, exp.Cast) and node.to.is_type(*exp.DataType.TEXT_TYPES):
        length = node.to.find(exp.DataTypeParam)
        if length is not None:
            return exp.Substring(
                this=node.this, start=exp.Literal.number(1), length=length.this.copy()
            )
    return node


def _sql(node: exp.Expr) -> str:
    """The text for SQLite, with each column under the one name the samples have."""
    node = node.copy()
    for column in node.find_all(exp.Column):
        column.set("this", exp.to_identifier("x"))
    return node.sql(dialect="sqlite", identify=True)


def _fill(conn: sqlite3.Connection, condition: exp.Expr) -> None:
    """The table of the sample codes: the fixed ones, the constants of the condition, and the
    values of its expressions that read one end."""
    conn.execute("CREATE TABLE code (x TEXT PRIMARY KEY)")
    conn.executemany("INSERT INTO code VALUES (?)", [(code,) for code in _SAMPLES])
    constants = dict.fromkeys(str(literal.this) for literal in condition.find_all(exp.Literal))
    constants |= dict.fromkeys(text.strip("%") for text in constants)
    room = f"SELECT ? WHERE (SELECT COUNT(*) FROM code) < {_MOST_CODES // 2}"
    conn.executemany(f"INSERT OR IGNORE INTO code {room}", [(text,) for text in constants])
    computed = [
        node
        for node in condition.find_all(exp.Func, exp.Binary, exp.Neg)
        if len(_ends(node)) == 1 and not isinstance(node, exp.Predicate | exp.Connector)
    ]
    for text in dict.fromkeys(_sql(node) for node in computed):
        end = "c" if '"c".' in text else "p"
        conn.execute(
            f"INSERT OR IGNORE INTO code SELECT v FROM (SELECT CAST({text} AS TEXT) AS v "
            f"FROM code AS {end}) WHERE v IS NOT NULL AND (SELECT COUNT(*) FROM code) < ?",
            (_MOST_CODES,),
        )
