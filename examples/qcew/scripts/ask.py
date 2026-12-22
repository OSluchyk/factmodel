"""Answer one corpus item through the layer's consumer, on the QCEW DuckDB file.

    uv run python examples/qcew/scripts/ask.py de-private-total-2025q1
    uv run python examples/qcew/scripts/ask.py --request measure=employment_month3 area=10001 \
        industry=2121 ownership=5 year=2025 qtr=1

Prints the item's request, the SQL the consumer measure-sql compiles from the request and the
layer employment-wages, the columns and the rows that SQL returns, and the rows of the item's
reference SQL. The columns are the value and one counter per rule of no value of the measure
(D-038). When the consumer refuses the request, prints the request and the reason it gives, and
runs nothing. The database is the file FACT_DSN_QCEW_REAL names (duckdb:///<path>), or ``--db
<path>``.

``--request`` takes a request written out as ``key=value`` pairs, in place of an item: a
request the corpus does not hold, such as a cell with no row at all, whose reference would
read no row. It has no reference, so the two lines about the reference are not printed.
"""

import os
import sys
from pathlib import Path

import sqlglot

from factmodel.equivalence import harness
from factmodel.model.loader import load_model

HERE = Path(__file__).resolve().parents[1]
LAYER = "employment-wages"


def main(argv: list[str]) -> int:
    import duckdb

    db = None
    if "--db" in argv:
        at = argv.index("--db")
        db = argv[at + 1]
        argv = argv[:at] + argv[at + 2 :]
    written = None
    if "--request" in argv:
        at = argv.index("--request")
        pairs = argv[at + 1 :]
        argv = argv[:at]
        if not pairs or any("=" not in pair for pair in pairs):
            print(__doc__)
            return 2
        written = dict(pair.split("=", 1) for pair in pairs)
    if len(argv) != (0 if written else 1):
        print(__doc__)
        return 2
    if db is None:
        dsn = os.environ.get("FACT_DSN_QCEW_REAL", "")
        if not dsn.startswith("duckdb:///"):
            raise SystemExit("ask: set FACT_DSN_QCEW_REAL=duckdb:///<file> or pass --db <file>")
        db = dsn.removeprefix("duckdb:///")
    model = load_model(HERE)
    setup = harness.setup(HERE, model, LAYER)
    request: dict[str, object]
    reference_sql = None
    if written:
        request = dict(written)
    else:
        item = next((i for i in setup.items if i.id == argv[0]), None)
        if item is None:
            raise SystemExit(f"ask: no corpus item {argv[0]!r}")
        request, reference_sql = item.request, item.reference
    compile_request = harness.load_compile(HERE, setup.consumer)
    asked = ", ".join(f"{k} {v}" for k, v in request.items())
    try:
        neutral = compile_request(request, setup.layer)
    except ValueError as reason:  # the consumer's Refusal: no SQL, and the reason
        print("request:  ", asked)
        print("refused:  ", reason)
        return 0
    except KeyError as missing:  # a written request that leaves a key out
        raise SystemExit(f"ask: the request has no {missing.args[0]}") from None
    sql = sqlglot.transpile(neutral, write="duckdb")[0]
    conn = duckdb.connect(db, read_only=True)
    try:
        cursor = conn.execute(sql)
        columns = [column[0] for column in cursor.description]
        answer = cursor.fetchall()
        reference = None
        if reference_sql is not None:
            reference = conn.execute(sqlglot.transpile(reference_sql, write="duckdb")[0]).fetchall()
    finally:
        conn.close()
    print("request:  ", asked)
    print("sql:      ", sql)
    print("columns:  ", ", ".join(columns))
    print("answer:   ", sorted(answer, key=repr))
    if reference is None:
        return 0
    print("reference:", sorted(reference, key=repr))
    print("same:     ", "yes" if sorted(answer, key=repr) == sorted(reference, key=repr) else "no")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
