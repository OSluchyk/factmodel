"""Check every corpus item against the raw slices: the cell BLS published, read with the csv
module, against the answer of the consumer on the loaded tables.

    uv run python examples/qcew/scripts/check_corpus.py   (writes measurements/corpus-published.txt)

The reference SQL of a corpus item runs on the loaded table, like the consumer's SQL, so the
two can agree on a wrong answer. This check does not use it, and it does not read the layer's
rules of no value. For each item it finds the published rows in the slices under data/raw by
the item's request (one slice for a quarter, one per quarter for ``qtrs``) and by the
aggregation level the item's note names (``agglvl_code NN`` after ``Published BLS row``: the
author's reading of the BLS file, not the consumer's lookup). The expected answer is read from
those rows by what BLS documents about the codes: a value from the rows that have one, then a
count of the rows BLS withheld (``N``; the count of establishments is published on such a row,
so it has no such counter), a count of the rows that are no record (``-``) and, for the change
over the year, a count of the disclosed rows whose change is withheld. Every column is none
when there is no row. The cells a one-row note states (``field value`` after the semicolon)
are compared with the file too.

A level (employment, establishments, the change over the year) has no sum over quarters: BLS
publishes the level of a year as its own figure, the annual average. So for a request that
names several quarters of a level this check expects no answer, and an answer is DIFFERENT.

Verdicts: ``equal``; ``DIFFERENT``; ``refused`` when the consumer gives no SQL, with what the
file holds for that request (``no record``, ``published``, ``a level over quarters``, or
``not read``: a request by MSA needs the crosswalk). Needs the fetched slices and the database
FACT_DSN_QCEW_REAL names.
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
STORED = {"establishments"}  # filled on a withheld row too; no withheld count beside it
OVER_THE_YEAR = {"oty_employment_change"}  # withheld when either flag is N
# a count at a point in time, or a change of one: several quarters of it have no sum
LEVELS = {"employment_month3", "employment_avg", "establishments", "oty_employment_change"}
# the counters beside the value of a measure, in the order of the answer's columns, each named
# by the state of the row it counts (see ``cell``)
COUNTERS: dict[str, tuple[str, ...]] = {
    "employment_month3": ("withheld (N)", "padding (-)"),
    "employment_avg": ("withheld (N)", "padding (-)"),
    "total_wages": ("withheld (N)", "padding (-)"),
    "avg_weekly_wage": ("withheld (N)", "padding (-)"),
    "establishments": ("padding (-)",),
    "oty_employment_change": ("withheld (N)", "padding (-)", "change withheld (N)"),
    "annual_employment": ("withheld (N)",),
}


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
    """What one published row is to a measure: ``disclosed`` when it has a value."""
    if row is None:
        return "no row"
    if row["disclosure_code"] == "-":
        return "padding (-)"
    if row["disclosure_code"] == "N" and measure not in STORED:
        return "withheld (N)"
    if measure in OVER_THE_YEAR and row["oty_disclosure_code"] == "N":
        return "change withheld (N)"
    return "disclosed"


def value(measure: str, rows: list[Row]) -> Any:
    """The measure over the rows that have a value: a sum, or the weekly wage formula over
    the summed wages and the summed quarterly averages. None when no row has one."""
    if not rows:
        return None
    if measure == "avg_weekly_wage":
        levels = sum(_mean3(r) for r in rows)
        return sum(int(r["total_qtrly_wages"]) for r in rows) / levels / 13 if levels else None
    return sum(READ[measure](r) for r in rows)


def expected(measure: str, rows: list[Row | None]) -> tuple[Any, ...]:
    """What the published rows say the answer is: the value, then one count per counter of
    the measure. Every column is None when the slices hold no row for the request."""
    found = [r for r in rows if r is not None]
    counters = COUNTERS[measure]
    if not found:
        return (None,) * (1 + len(counters))
    states = [cell(measure, r) for r in found]
    with_value = [r for r, s in zip(found, states, strict=True) if s == "disclosed"]
    return (value(measure, with_value), *(states.count(c) for c in counters))


def described(measure: str, rows: list[Row | None]) -> str:
    """The rows of one cell for the table: the state of one row, or a count by state."""
    if len(rows) == 1:
        (row,) = rows
        stored = row is not None and row["disclosure_code"] == "N" and measure in STORED
        return "withheld (N), count published" if stored else cell(measure, row)
    states = [cell(measure, r) for r in rows]
    counts = [f"{states.count(s)} {s}" for s in dict.fromkeys(states)]
    return f"{len(rows)} rows: " + ", ".join(counts)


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
        periods = [str(q) for q in request.get("qtrs") or [request.get("qtr", "a")]]
        period = periods[0] if len(periods) == 1 else f"{periods[0]}-{periods[-1]}"
        note = item.note or ""
        level = re.search(r"Published BLS rows?: .*?agglvl_code (\d\d)", note)
        if level is None:
            raise SystemExit(f"check_corpus: the note of {item.id} names no agglvl_code")
        key = (request["ownership"], request["industry"], level.group(1))
        year = request["year"]
        areas = request.get("areas")
        counties: dict[str, Row | None] | None = None
        cells: list[Row | None] = []
        asked = ""
        if areas is None or areas["kind"] == "nation":
            asked = "US000" if areas else request["area"]
            cells = [published(year, p, asked, *key) for p in periods]
        elif areas["kind"] == "county":
            folder = RAW / year / periods[0]
            codes = sorted(
                p.stem
                for p in folder.glob(f"{areas['state']}*.csv")
                if p.stem != f"{areas['state']}000"
            )
            counties = {c: published(year, periods[0], c, *key) for c in codes}
            counties = {c: r for c, r in counties.items() if r is not None}
            asked = f"counties of {areas['state']}"
        where = ", ".join(x for x in (asked, f"{year}/{period}", f"level {key[2]}") if x)
        stated = ""
        no_sum = len(periods) > 1 and name in LEVELS
        if counties is not None:
            rows = list(counties.values())
            states = [cell(name, r) for r in rows]
            withheld = sum(r is not None and r["disclosure_code"] == "N" for r in rows)
            padding = states.count("padding (-)")
            what = f"{len(rows)} rows, {withheld} withheld"
            what += f", {padding} padding" if padding else ""
            what += " (count filled)" if name in STORED else ""
            want = f"sum {sum(expected(name, [r])[0] or 0 for r in rows)}"
        elif cells:
            what, want = described(name, cells), show(expected(name, cells))
            if no_sum:
                want = "no sum of a level"
            stated = note_cells(note, cells[0]) if len(cells) == 1 else ""
        else:
            what, want = "not read", ""
        try:
            sql = sqlglot.transpile(compile_request(dict(request), setup.layer), write="duckdb")[0]
        except ValueError:
            has_value = any(cell(name, r) == "disclosed" for r in cells)
            held = "not read" if what == "not read" else "published" if has_value else "no record"
            held = "a level over quarters" if no_sum and cells else held
            out.append((item.id, name, where, what, want, "", stated, f"refused, {held}"))
            continue
        answer = conn.execute(sql).fetchall()
        if counties is None:
            got = show(answer[0])
            want_row = expected(name, cells)
            ok = (
                not no_sum
                and len(answer) == 1
                and len(answer[0]) == len(want_row)
                and all(same(a, b) for a, b in zip(answer[0], want_row, strict=True))
            )
        else:
            mine = {r[0]: (r[2], *r[3:]) for r in answer}
            theirs = {c: expected(name, [r]) for c, r in counties.items()}
            got = f"sum {sum(v[0] for v in mine.values() if v[0] is not None)}"
            ok = mine.keys() == theirs.keys() and all(
                len(mine[c]) == len(theirs[c])
                and all(same(a, b) for a, b in zip(mine[c], theirs[c], strict=True))
                for c in mine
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
