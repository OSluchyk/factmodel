"""Ask the reference consumer of an earlier tag one request of the current corpus.

    python3 examples/qcew/scripts/ask_before.py v0.3.2 new-castle-unclassified-2025q1
    python3 examples/qcew/scripts/ask_before.py v0.3.2 --request measure=employment_month3 \
        area=10001 industry=2121 ownership=5 year=2025 qtr=1

Takes the request of the named item from the corpus as it is now, or a request written out as
``key=value`` pairs after ``--request``. Extracts the tag with
``git archive`` into a temporary folder, and there compiles the request with the consumer,
the layer and the framework code of that tag, and runs the SQL on the QCEW DuckDB file. Prints
the tag, the request, the SQL, the columns and the rows, or the reason of a refusal. Nothing
is checked out and no file of the repository changes. The database is the file
FACT_DSN_QCEW_REAL names (duckdb:///<path>), or ``--db <path>``.
"""

import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from factmodel.io.yaml_strict import load

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
CORPUS = HERE / "semantic" / "employment-wages" / "corpus"

# runs inside the extracted tree, with the code of the tag on the path
CHILD = """
import json, sys
import duckdb, sqlglot
from pathlib import Path
from factmodel.equivalence import harness
from factmodel.model.loader import load_model

here, db, request = Path(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])
model = load_model(here)
setup = harness.setup(here, model, "employment-wages")
compile_request = harness.load_compile(here, setup.consumer)
try:
    neutral = compile_request(request, setup.layer)
except ValueError as reason:
    print("refused:  ", reason)
    raise SystemExit(0)
sql = sqlglot.transpile(neutral, write="duckdb")[0]
conn = duckdb.connect(db, read_only=True)
try:
    cursor = conn.execute(sql)
    columns = [c[0] for c in cursor.description]
    answer = cursor.fetchall()
finally:
    conn.close()
print("sql:      ", sql)
print("columns:  ", ", ".join(columns))
print("answer:   ", sorted(answer, key=repr))
"""


def main(argv: list[str]) -> int:
    db = None
    if "--db" in argv:
        at = argv.index("--db")
        db = argv[at + 1]
        argv = argv[:at] + argv[at + 2 :]
    request = None
    if "--request" in argv:
        at = argv.index("--request")
        pairs = argv[at + 1 :]
        argv = [*argv[:at], ""]
        if not pairs or any("=" not in pair for pair in pairs):
            print(__doc__)
            return 2
        request = dict(pair.split("=", 1) for pair in pairs)
    if len(argv) != 2:
        print(__doc__)
        return 2
    tag, item_id = argv
    if db is None:
        dsn = os.environ.get("FACT_DSN_QCEW_REAL", "")
        if not dsn.startswith("duckdb:///"):
            raise SystemExit("ask_before: set FACT_DSN_QCEW_REAL=duckdb:///<file> or pass --db")
        db = dsn.removeprefix("duckdb:///")
    for path in sorted(CORPUS.glob("*.yaml")) if request is None else ():
        data = load(path).data
        if data.get("id") == item_id:
            request = data["request"]
    if request is None:
        raise SystemExit(f"ask_before: no corpus item {item_id!r}")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "tag.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "-o", str(archive), tag], check=True)
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        print("tag:      ", tag)
        print("request:  ", ", ".join(f"{k} {v}" for k, v in request.items()))
        sys.stdout.flush()
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                CHILD,
                str(Path(tmp) / "examples" / "qcew"),
                db,
                json.dumps(request),
            ],
            env={**os.environ, "PYTHONPATH": str(Path(tmp) / "src")},
            cwd=tmp,
            check=False,
        )
    return done.returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
