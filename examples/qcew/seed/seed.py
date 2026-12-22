"""Synthetic rows for the QCEW data tables, and the real BLS code lists (D-011, D-016).

A local engine seeded by this script is a test fixture, not a platform. The `annual` and `qtrly`
rows are made up; every code they use exists in the BLS title files, which are loaded as they
are from `sources/codelists/` (public domain, committed unchanged under D-016).

What the seed reproduces, by design (the ids are those of the owner's `profile.md`):

- G1: the key (area_fips, own_code, industry_code, size_code, year, qtr) never repeats, and
  `agglvl_code` follows from it (the A4 matrix: geography digit, then industry level).
- V2: suppressed rows (`disclosure_code = 'N'`) carry 0 in employment and wages, never NULL,
  while their establishment count stays filled.
- V1, G2: the quarterly table pads MSA detail keys to four quarters with `'-'` rows whose
  measures are all 0 (2025 Q3 and Q4, after BLS stopped publishing MSA detail).
- H5: a parent disclosed while a child is suppressed (Kent County construction), and the
  reverse (Montgomery County retail suppressed, its children disclosed).
- M5: annual values are the averages and sums of the quarterly ones (12-month employment
  rounded half to even, annual wages the sum of the four quarters); every parent row (state,
  NAICS parent, domain, total, ownership total, the MSA) is the sum of its children, so
  monthly levels add up wherever nothing is suppressed, and annual averages only within
  rounding (H-0001).
- M1: `avg_wkly_wage` is quarterly wages divided by the mean of the three months, divided
  by 13, rounded half up.
- size_code is 0 only (G4); own_code 4 never occurs (Q03).
- F-0013: a disclosed cell whose over-the-year change is withheld (Delaware private
  unclassified, 2025): `oty_disclosure_code` is N and every change holds 0.
- F-0009: areas the two states do not add up to. The U.S. total (US000, level 10) and a
  micropolitan area (C1570, level 80) carry a total row only. The seed holds two of the
  states and none of the counties of C1570, so neither is a sum of rows: the U.S. total is
  forty times the two states and the MicroSA is drawn.
- The overlapping total: total government (own_code 8) is a state row at level 96, the sum
  of ownerships 1, 2 and 3, in the quarterly table only.
- The seven Maryland counties of Baltimore-Columbia-Towson (C1258), so MSA detail after
  2025 Q2 can be built from county rows. The MSA itself has no row.
- D-038, F-0014: four cells outside the drawn hierarchy, in the quarterly table only, with
  the codes the rules of a measure read. Petroleum wholesalers (4247) in the three Delaware
  counties: one withheld, one disclosed, one with no record after 2025 Q2. Coal mining (2121)
  in the MSA at level 46: withheld in 2024, the zeros of a '-' row under a blank code in
  2025 Q1, withheld in Q2, no record after it. No parent row holds them, so no sum changes.

The 2024 rows carry no over-the-year values (NULL), because 2023 is not in the example; the
2025 rows carry the change from 2024. A blank disclosure code is NULL, as the owner's loader
reads an empty field.

Usage:
    python examples/qcew/seed/seed.py sqlite <file.db>
    python examples/qcew/seed/seed.py duckdb <file.duckdb>
    python examples/qcew/seed/seed.py postgres <dsn>     # for example after docker compose up
"""

import csv
import random
import sqlite3
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

SEED = 20261027
HERE = Path(__file__).resolve().parents[1]
DDL = HERE / "sources" / "ddl"
CODELISTS = HERE / "sources" / "codelists"
YEARS = ("2024", "2025")
TITLES = ("agglevel", "area", "industry", "ownership", "size")
# area code -> geography digit of agglvl_code (A4): 4 MSA, 5 state, 7 county
AREAS = {
    "10000": 5,  # Delaware
    "10001": 7,  # Kent County, DE
    "10003": 7,  # New Castle County, DE
    "10005": 7,  # Sussex County, DE
    "24000": 5,  # Maryland
    "24015": 7,  # Cecil County, MD
    "24031": 7,  # Montgomery County, MD
    "24003": 7,  # Anne Arundel County, MD
    "24005": 7,  # Baltimore County, MD
    "24013": 7,  # Carroll County, MD
    "24025": 7,  # Harford County, MD
    "24027": 7,  # Howard County, MD
    "24035": 7,  # Queen Anne's County, MD
    "24510": 7,  # Baltimore City, MD
}
MSA = "C3798"  # Philadelphia-Camden-Wilmington, PA-NJ-DE-MD: crosses state lines
# industry code -> industry digit of agglvl_code (A4) for own_code 1 to 5
INDUSTRIES = {
    "10": 1,  # total, all industries
    "101": 2,  # domain: goods-producing
    "102": 2,  # domain: service-providing
    "1012": 3,  # supersector: construction
    "1013": 3,  # supersector: manufacturing
    "1021": 3,  # supersector: trade, transportation, and utilities
    "1025": 3,  # supersector: education and health services
    "1029": 3,  # supersector: unclassified
    "23": 4,  # sector: construction
    "31-33": 4,  # sector written as a range
    "42": 4,  # sector: wholesale trade
    "44-45": 4,  # sector written as a range
    "62": 4,  # sector: health care and social assistance
    "99": 4,  # sector: unclassified
    "236": 5,
    "311": 5,
    "445": 5,
    "236115": 8,
    "311811": 8,
    "445110": 8,
}
SUPPRESSED = {
    ("10001", "5", "23"),  # child suppressed under a disclosed supersector (H5)
    ("24031", "5", "44-45"),  # parent suppressed over disclosed children (H5, reverse)
    ("10005", "5", "311811"),
    ("10001", "5", "62"),  # the establishment count stays filled on a withheld row (F-0003)
}
# Disclosed cells whose over-the-year change is withheld, in the quarterly table (F-0013)
OTY_WITHHELD = {("10000", "5", "99")}
# Areas with a total row only, at their own level (F-0009): the nation and a MicroSA
TOTAL_ONLY = (("US000", "0", "10", "10"), ("C1570", "0", "10", "80"))
GOVERNMENT = ("1", "2", "3")  # own_code 8 is their total, at level 96 on a state (quarterly)
ANNUAL = (
    "annual_avg_estabs",
    "annual_avg_emplvl",
    "total_annual_wages",
    "taxable_annual_wages",
    "annual_contributions",
    "annual_avg_wkly_wage",
    "avg_annual_pay",
)
QTRLY = (
    "qtrly_estabs",
    "month1_emplvl",
    "month2_emplvl",
    "month3_emplvl",
    "total_qtrly_wages",
    "taxable_qtrly_wages",
    "qtrly_contributions",
    "avg_wkly_wage",
)

Rows = dict[str, list[tuple[Any, ...]]]
Key = tuple[str, str, str, str]
Base = tuple[list[int], list[int], list[int]]


def keys() -> list[tuple[str, str, str, str]]:
    """(area_fips, own_code, industry_code, agglvl_code) of every published key."""
    out = []
    for area, geo in AREAS.items():
        out.append((area, "0", "10", f"{geo}0"))
        out += [(area, own, "10", f"{geo}1") for own in ("1", "2", "3")]
        out += [(area, "5", code, f"{geo}{level}") for code, level in INDUSTRIES.items()]
    out.append((MSA, "0", "10", "40"))
    out += TOTAL_ONLY
    return out


MSA_DETAIL = (MSA, "5", "10", "41")  # quarterly only: MSA detail (G3)
STATE_GOVERNMENT = tuple((state, "8", "10", "96") for state in ("10000", "24000"))
QUARTERLY_ONLY = (MSA_DETAIL, *STATE_GOVERNMENT)
# Cells outside the drawn hierarchy, quarterly only (D-038, F-0014). Per key: the monthly
# employment, the establishments, and what a quarter shows where it is not a disclosed
# value, by (year, quarter from 0): "N" withheld, "-" no record, "0" every number 0 under a
# blank code.
ALL_QUARTERS = tuple((year, q) for year in YEARS for q in range(4))
EXTRA: dict[Key, tuple[int, int, dict[tuple[str, int], str]]] = {
    ("10001", "5", "4247", "76"): (22, 2, dict.fromkeys(ALL_QUARTERS, "N")),
    ("10003", "5", "4247", "76"): (31, 8, {}),
    ("10005", "5", "4247", "76"): (18, 3, {("2025", 2): "-", ("2025", 3): "-"}),
    (MSA, "5", "2121", "46"): (
        9,
        1,
        {
            **{("2024", q): "N" for q in range(4)},
            ("2025", 0): "0",
            ("2025", 1): "N",
            ("2025", 2): "-",
            ("2025", 3): "-",
        },
    ),
}


def _half_up(value: Fraction) -> int:
    return int((value + Fraction(1, 2)).__floor__())


def _pct(change: int, prior: int) -> float:
    return float(round(Fraction(change * 100, prior), 1)) if prior else 0.0


def _base(rng: random.Random, key: Key) -> Base:
    """Twelve monthly employment levels, four quarterly wage totals and four establishment
    counts for one key and year."""
    level = int(key[3][1])
    size = max(20, 40_000 // (2**level) + rng.randint(-500, 500) // (level + 1))
    months = [max(1, size + rng.randint(-size // 10, size // 10)) for _ in range(12)]
    wages = [sum(months[3 * q : 3 * q + 3]) * rng.randint(3_800, 5_200) for q in range(4)]
    estabs = [max(1, size // 15 + rng.randint(-3, 3)) for _ in range(4)]
    return months, wages, estabs


# Leaves the seed draws; every other row is a sum of these, as in the BLS files (M5).
LEAF_INDUSTRIES = ("236115", "311811", "445110", "42")
# Leaves and counties added after the first draws; they draw from a generator of their own,
# so the leaves above keep the values they had.
LATER_LEAVES = ("62", "99")
CHILDREN = {  # parent -> children, private ownership
    "236": ("236115",),
    "23": ("236",),
    "311": ("311811",),
    "31-33": ("311",),
    "445": ("445110",),
    "44-45": ("445",),
    "1012": ("23",),
    "1013": ("31-33",),
    "1021": ("42", "44-45"),
    "1025": ("62",),
    "1029": ("99",),
    "101": ("1012", "1013"),
    "102": ("1021", "1025", "1029"),
    "10": ("101", "102"),
}
STATE_OF = {
    "10001": "10000",
    "10003": "10000",
    "10005": "10000",
    "24015": "24000",
    "24031": "24000",
    "24003": "24000",
    "24005": "24000",
    "24013": "24000",
    "24025": "24000",
    "24027": "24000",
    "24035": "24000",
    "24510": "24000",
}
FIRST_COUNTIES = ("10001", "10003", "10005", "24015", "24031")
MSA_COUNTIES = ("10003", "24015")


def _add(parts: list[Base]) -> Base:
    months = [sum(p[0][i] for p in parts) for i in range(12)]
    wages = [sum(p[1][i] for p in parts) for i in range(4)]
    estabs = [sum(p[2][i] for p in parts) for i in range(4)]
    return months, wages, estabs


def _measures() -> dict[str, dict[Key, Base]]:
    """Per year and key: monthly employment, quarterly wages, quarterly establishments. Leaves
    are drawn per county; parents (industries, ownership total, states, the MSA) are the sums
    of their children, so the true values add up even where a row is shown suppressed."""
    first = random.Random(SEED)
    # With this value the 2025 annual averages of private employment in the three Delaware
    # counties miss their state by rounding (H-0001), which a corpus item shows.
    later = random.Random(SEED + 7)
    level = {key[:3]: key for key in [*keys(), *QUARTERLY_ONLY]}
    out: dict[str, dict[Key, Base]] = {}
    for year in YEARS:
        values: dict[tuple[str, str, str], Base] = {}
        for county in STATE_OF:
            rng = first if county in FIRST_COUNTIES else later
            for own in GOVERNMENT:
                values[(county, own, "10")] = _base(rng, level[(county, own, "10")])
            for industry in LEAF_INDUSTRIES:
                values[(county, "5", industry)] = _base(rng, level[(county, "5", industry)])
            for industry in LATER_LEAVES:
                values[(county, "5", industry)] = _base(later, level[(county, "5", industry)])
            for parent in CHILDREN:  # in order: children come before their parents
                parts = [values[(county, "5", child)] for child in CHILDREN[parent]]
                values[(county, "5", parent)] = _add(parts)
            totals = [values[(county, own, "10")] for own in ("1", "2", "3", "5")]
            values[(county, "0", "10")] = _add(totals)
        for state in sorted(set(STATE_OF.values())):
            counties = [c for c, s in STATE_OF.items() if s == state]
            for _, own, industry in [k for k in values if k[0] == counties[0]]:
                parts = [values[(c, own, industry)] for c in counties]
                values[(state, own, industry)] = _add(parts)
            values[(state, "8", "10")] = _add([values[(state, own, "10")] for own in GOVERNMENT])
        for own in ("0", "5"):
            values[(MSA, own, "10")] = _add([values[(c, own, "10")] for c in MSA_COUNTIES])
        states = _add([values[(state, "0", "10")] for state in sorted(set(STATE_OF.values()))])
        values[("US000", "0", "10")] = (
            [40 * n for n in states[0]],
            [40 * n for n in states[1]],
            [40 * n for n in states[2]],
        )
        values[("C1570", "0", "10")] = _base(later, TOTAL_ONLY[1])
        out[year] = {key: values[key[:3]] for key in [*keys(), *QUARTERLY_ONLY]}
        for key, (employment, estabs, _) in EXTRA.items():  # the same in both years, not drawn
            out[year][key] = ([employment] * 12, [employment * 13_800] * 4, [estabs] * 4)
    return out


def _lq(rng: random.Random, n: int) -> list[float]:
    return [rng.randint(20, 300) / 100 for _ in range(n)]


def _quarter(months: list[int], wages: list[int], estabs: list[int], q: int) -> list[int]:
    m = months[3 * q : 3 * q + 3]
    w = wages[q]
    taxable = w * 3 // 10
    return [estabs[q], *m, w, taxable, taxable // 50, _half_up(Fraction(w * 3, sum(m) * 13))]


def _year(months: list[int], wages: list[int], estabs: list[int]) -> list[int]:
    total = sum(wages)
    taxable = sum(w * 3 // 10 for w in wages)
    contributions = sum(w * 3 // 10 // 50 for w in wages)
    employment = Fraction(sum(months), 12)
    return [
        round(Fraction(sum(estabs), 4)),  # half to even
        round(employment),  # half to even (profiling notes M3)
        total,
        taxable,
        contributions,
        _half_up(total / employment / 52),
        _half_up(total / employment),
    ]


def rows() -> Rows:
    """Every table's rows, in insert order."""
    measures = _measures()
    rng = random.Random(SEED + 1)
    extra = random.Random(SEED + 11)  # of its own, so that no other row changes
    out: Rows = {"annual": [], "qtrly": []}
    values: dict[tuple[str, str, str], list[int]] = {}
    for year in YEARS:
        base = measures[year]
        for key in keys():
            area, own, industry, agglvl = key
            months, wages, estabs = base[key]
            suppressed = (area, own, industry) in SUPPRESSED
            levels = _year(months, wages, estabs)
            if suppressed:
                levels = [levels[0], 0, 0, 0, 0, 0, 0]  # V2: zeros, establishments kept
            values[(year, "A", "|".join(key))] = levels
            prior = values.get((str(int(year) - 1), "A", "|".join(key)))
            lq = [0.0] * 7 if suppressed else _lq(rng, 7)
            out["annual"].append(
                (
                    *(area, own, industry, agglvl, "0", year, "A", "N" if suppressed else None),
                    *(*levels, "N" if suppressed else None, *lq),
                    *_oty(levels, prior, suppressed),
                )
            )
        for q in range(4):
            for key in [*keys(), *QUARTERLY_ONLY, *EXTRA]:
                area, own, industry, agglvl = key
                months, wages, estabs = base[key]
                qtr = str(q + 1)
                shown = EXTRA[key][2].get((year, q)) if key in EXTRA else None
                padded = (key == MSA_DETAIL and year == "2025" and q >= 2) or shown == "-"
                suppressed = (area, own, industry) in SUPPRESSED or shown == "N"
                levels = _quarter(months, wages, estabs, q)
                if padded or shown == "0":
                    levels = [0] * 8  # G2: no record; F-0014: the same zeros, code blank
                elif suppressed:
                    levels = [levels[0]] + [0] * 7
                values[(year, qtr, "|".join(key))] = levels
                prior = values.get((str(int(year) - 1), qtr, "|".join(key)))
                code = "-" if padded else ("N" if suppressed else None)
                hidden = padded or suppressed or shown == "0"
                lq = [0.0] * 8 if hidden else _lq(extra if key in EXTRA else rng, 8)
                withheld = (area, own, industry) in OTY_WITHHELD
                oty = _oty(levels, prior, suppressed or padded or withheld)
                if padded:
                    oty = (None, *(0 if i % 2 == 0 else 0.0 for i in range(16)))
                out["qtrly"].append(
                    (
                        *(area, own, industry, agglvl, "0", year, qtr, code),
                        *(*levels, "N" if suppressed else None, *lq),
                        *oty,
                    )
                )
    return out


def _oty(levels: list[int], prior: list[int] | None, suppressed: bool) -> tuple[Any, ...]:
    if prior is None:
        return (None,) * (1 + 2 * len(levels))
    if suppressed or not any(prior[1:]):
        return ("N", *(0 if i % 2 == 0 else 0.0 for i in range(2 * len(levels))))
    out: list[Any] = [None]
    for now, then in zip(levels, prior, strict=True):
        out += [now - then, _pct(now - then, then)]
    return tuple(out)


def code_lists() -> Rows:
    """The five BLS title files, every line after the first header line, unchanged (D-016)."""
    out: Rows = {}
    for name in TITLES:
        with (CODELISTS / f"{name}_titles.csv").open(newline="", encoding="utf-8") as handle:
            out[f"{name}_titles"] = [tuple(r) for r in list(csv.reader(handle))[1:]]
    return out


def all_rows() -> Rows:
    return {**rows(), **code_lists()}


def _statements(dialect: str) -> list[str]:
    text = (DDL / f"{dialect}.sql").read_text(encoding="utf-8")
    body = "\n".join(line for line in text.splitlines() if not line.strip().startswith("--"))
    return [s for s in body.split(";") if s.strip()]


def load_sqlite(path: Path) -> str:
    """Create the tables and rows in a SQLite file; return its SQLAlchemy URL."""
    with sqlite3.connect(path) as conn:
        for statement in _statements("sqlite"):
            conn.execute(statement)
        for table, items in all_rows().items():
            marks = ", ".join("?" for _ in items[0])
            conn.executemany(f"INSERT INTO {table} VALUES ({marks})", items)
    return f"sqlite:///{path}"


def load_duckdb(path: Path) -> str:
    """Create the tables and rows in a DuckDB file; return its SQLAlchemy URL."""
    import duckdb

    conn = duckdb.connect(str(path))
    try:
        for statement in _statements("duckdb"):
            conn.execute(statement)
        for table, items in all_rows().items():
            marks = ", ".join("?" for _ in items[0])
            conn.executemany(f"INSERT INTO {table} VALUES ({marks})", items)
    finally:
        conn.close()
    return f"duckdb:///{path}"


def load_postgres(url: str) -> None:
    """Create the tables and rows in the database (and search path) ``url`` names."""
    from sqlalchemy import create_engine, text

    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            for statement in _statements("postgres"):
                conn.execute(text(statement))
            for table, items in all_rows().items():
                names = ", ".join(f":c{i}" for i in range(len(items[0])))
                conn.execute(
                    text(f"INSERT INTO {table} VALUES ({names})"),
                    [{f"c{i}": v for i, v in enumerate(row)} for row in items],
                )
    finally:
        engine.dispose()


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("sqlite", "duckdb", "postgres"):
        print(__doc__)
        return 2
    if argv[0] == "sqlite":
        print(load_sqlite(Path(argv[1])))
    elif argv[0] == "duckdb":
        print(load_duckdb(Path(argv[1])))
    else:
        load_postgres(argv[1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
