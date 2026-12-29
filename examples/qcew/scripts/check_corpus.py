"""Check every corpus item against the raw slices: the cell BLS published, read with the csv
module, against the answer of the consumer on the loaded tables.

    uv run python examples/qcew/scripts/check_corpus.py   (writes measurements/corpus-published.txt)

The reference SQL of a corpus item runs on the loaded table, like the consumer's SQL, so the
two can agree on a wrong answer. This check does not use it. For each item it finds the
published row in the slices under data/raw by the item's request and by the aggregation level
the item's note names (``agglvl_code NN`` after ``Published BLS row``: the author's reading of
the BLS file, not the consumer's lookup). The expected answer is read from that row: the value
when BLS discloses it; no value and one withheld cell when it does not; no value when the row
is padding (``-``), with one cell that is no record beside an establishment count; nothing when
there is no row. The cells the note states (``field value``
after the semicolon) are compared with the file too.

Verdicts: ``equal``; ``DIFFERENT``; ``refused`` when the consumer gives no SQL, with what the
file holds for that request (``no record``, ``published``, or ``not read``: a request by MSA
needs the crosswalk). Needs the fetched slices and the database FACT_DSN_QCEW_REAL names.
"""

import csv
import importlib.util
import math
import os
import re
import sys
from pathlib import Path
from typing import Any

import sqlglot

from factmodel.equivalence import harness
from factmodel.model.loader import load_model

HERE = Path(__file__).resolve().parents[1]
RAW = HERE / "data" / "raw"
LAYER = "employment-wages"
Row = dict[str, str]


def _mean3(r: Row) -> float:
    return (int(r["month1_emplvl"]) + int(r["month2_emplvl"]) + int(r["month3_emplvl"])) / 3.0


# how the answer of a measure is read from one published row
READ: dict[str, Any] = {
    "employment_month3": lambda r: int(r["month3_emplvl"]),
    "employment_avg": _mean3,
    "total_wages": lambda r: int(r["total_qtrly_wages"]),
    "avg_weekly_wage": lambda r: int(r["total_qtrly_wages"]) / _mean3(r) / 13,
    "establishments": lambda r: int(r["qtrly_estabs"]),
    "oty_employment_change": lambda r: int(r["oty_month3_emplvl_chg"]),
    "annual_employment": lambda r: int(r["annual_avg_emplvl"]),
}
# filled on a withheld row too; the count beside it is of rows that are no record, not withheld
STORED = {"establishments"}
OVER_THE_YEAR = {"oty_employment_change"}  # withheld when either flag is N


def published(year: str, period: str, area: str, own: str, industry: str, level: str) -> Row | None:
    """The row of one slice with this ownership, industry and level, size class 0."""
    path = RAW / year / period / f"{area}.csv"
    if not path.is_file():
        return None
    with path.open(encoding="utf-8", newline="") as handle:
        found = [
            row
            for row in csv.DictReader(handle)
            if (row["own_code"], row["industry_code"], row["agglvl_code"], row["size_code"])
            == (own, industry, level, "0")
        ]
    if len(found) > 1:
        raise SystemExit(f"check_corpus: {path} repeats a key")
    return found[0] if found else None


def cell(measure: str, row: Row | None) -> str:
    if row is None:
        return "no row"
    if row["disclosure_code"] == "-":
        return "padding (-)"
    if row["disclosure_code"] == "N" and measure not in STORED:
        return "withheld (N)"
    if measure in OVER_THE_YEAR and row["oty_disclosure_code"] == "N":
        return "change withheld (N)"
    return "disclosed"


def expected(measure: str, row: Row | None) -> tuple[Any, ...]:
    """What the published row says the answer is: (value, withheld cells), or (value, cells that
    are no record) for a measure that is filled on a withheld row."""
    state = cell(measure, row)
    value = READ[measure](row) if row is not None and state == "disclosed" else None
    if row is None:
        return (None, None)
    counted = "padding" if measure in STORED else "withheld"
    return (value, 1 if counted in state else 0)


def same(left: Any, right: Any) -> bool:
    if isinstance(left, float) or isinstance(right, float):
        return left is not None and right is not None and math.isclose(left, right, rel_tol=1e-9)
    return bool(left == right)


def note_cells(note: str, row: Row | None) -> str:
    """The cells a one-row note states, against the file: 'n of n', or '' when it states none."""
    sentence = re.search(r"Published BLS row: (.*?)(?:\. |\.$)", note)
    if sentence is None or row is None:
        return ""
    text = sentence.group(1)
    pairs = [("disclosure_code", v) for v in re.findall(r" disclosure_code (blank|N|-)", text)]
    pairs += [
        ("oty_disclosure_code", v) for v in re.findall(r"oty_disclosure_code (blank|N)", text)
    ]
    pairs += re.findall(r"(\w+) (-?\d+)(?=,|$)", text.partition(";")[2])
    good = sum((row[field] or "blank") == value for field, value in pairs)
    return f"{good} of {len(pairs)}" if good == len(pairs) else f"{good} of {len(pairs)} DIFFER"


def show(values: tuple[Any, ...]) -> str:
    return ", ".join(
        "none" if v is None else f"{v:.4f}" if isinstance(v, float) else str(v) for v in values
    )


def report(db: str) -> tuple[str, list[str]]:
    """The check as a table, one line per corpus item, and the verdicts."""
    import duckdb

    spec = importlib.util.spec_from_file_location("measure", HERE / "scripts" / "measure.py")
    assert spec and spec.loader
    measure = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(measure)
    model = load_model(HERE)
    setup = harness.setup(HERE, model, LAYER)
    compile_request = harness.load_compile(HERE, setup.consumer)
    conn = duckdb.connect(db, read_only=True)
    out = []
    for item in setup.items:
        request = item.request
        name = request["measure"]
        period = request.get("qtr", "a")
        note = item.note or ""
        level = re.search(r"Published BLS rows?: .*?agglvl_code (\d\d)", note)
        if level is None:
            raise SystemExit(f"check_corpus: the note of {item.id} names no agglvl_code")
        key = (request["ownership"], request["industry"], level.group(1))
        areas = request.get("areas")
        counties = None
        if areas is None:
            rows = {request["area"]: published(request["year"], period, request["area"], *key)}
        elif areas["kind"] == "nation":
            rows = {"US000": published(request["year"], period, "US000", *key)}
        elif areas["kind"] == "county":
            folder = RAW / request["year"] / period
            codes = sorted(
                p.stem
                for p in folder.glob(f"{areas['state']}*.csv")
                if p.stem != f"{areas['state']}000"
            )
            counties = {c: published(request["year"], period, c, *key) for c in codes}
            rows = {c: r for c, r in counties.items() if r is not None}
        else:
            rows = {}
        asked = f"counties of {areas['state']}" if counties is not None else next(iter(rows), "")
        where = ", ".join(x for x in (asked, f"{request['year']}/{period}", f"level {key[2]}") if x)
        if counties is None and len(rows) == 1:
            (row,) = rows.values()
            what, want = cell(name, row), show(expected(name, row))
            stated = note_cells(note, row)
        else:
            states = [cell(name, r) for r in rows.values()]
            withheld = sum(r["disclosure_code"] == "N" for r in rows.values())
            total = sum(
                READ[name](r)
                for r, s in zip(rows.values(), states, strict=True)
                if s == "disclosed"
            )
            what = f"{len(rows)} rows, {withheld} withheld" if rows else "not read"
            if rows and name in STORED:
                what += " (count filled)"
            want = f"sum {total}" if rows else ""
            stated = ""
        try:
            sql = sqlglot.transpile(compile_request(dict(request), setup.layer), write="duckdb")[0]
        except ValueError:
            held = {"disclosed": "published", "not read": "not read"}.get(what, "no record")
            out.append((item.id, name, where, what, want, "", stated, f"refused, {held}"))
            continue
        answer = conn.execute(sql).fetchall()
        if counties is None:
            (row,) = rows.values()
            got = show(answer[0])
            ok = len(answer) == 1 and all(
                same(a, b) for a, b in zip(answer[0], expected(name, row), strict=True)
            )
        else:
            mine = {r[0]: (r[2], *r[3:]) for r in answer}
            theirs = {c: expected(name, r) for c, r in rows.items()}
            got = f"sum {sum(v[0] for v in mine.values() if v[0] is not None)}"
            ok = mine.keys() == theirs.keys() and all(
                same(a, b) for c in mine for a, b in zip(mine[c], theirs[c], strict=True)
            )
        ok = ok and "DIFFER" not in stated
        out.append((item.id, name, where, what, want, got, stated, "equal" if ok else "DIFFERENT"))
    conn.close()
    columns = ["item", "measure", "published", "cell", "expected", "consumer", "note_cells"]
    return measure.table([*columns, "verdict"], out), [row[-1] for row in out]


def main() -> int:
    dsn = os.environ.get("FACT_DSN_QCEW_REAL", "")
    if not dsn.startswith("duckdb:///"):
        raise SystemExit("check_corpus: set FACT_DSN_QCEW_REAL=duckdb:///<file>")
    text, verdicts = report(dsn.removeprefix("duckdb:///"))
    (HERE / "measurements" / "corpus-published.txt").write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    refused = sum(v.startswith("refused") for v in verdicts)
    print(
        f"check_corpus: {len(verdicts)} items, {verdicts.count('equal')} equal, "
        f"{verdicts.count('DIFFERENT')} different, {refused} refused"
    )
    print("check_corpus: wrote measurements/corpus-published.txt")
    return 1 if "DIFFERENT" in verdicts else 0


if __name__ == "__main__":
    raise SystemExit(main())
