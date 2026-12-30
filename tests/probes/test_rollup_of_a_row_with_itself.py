"""A rollup over a hierarchy that one grain field cannot stand for: no probe is written.

``fact probe generate`` puts the grain field of a rollup in the place of every column of the
hierarchy. Where the parent code is in a column of its own, or in another table, both sides of
the join became the same field: each row was joined to itself, and every parent was ``exact``.
"""

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
import sqlglot

from factmodel.adapters.sql import measure
from factmodel.io.yaml_strict import load
from factmodel.model import joins, same_code
from factmodel.probes import GENERATED_HEADER, build, probe_id
from tests import test_status_measurement as measured
from tests.gate.test_layers import _edit

HARD_CASE = Path(__file__).parents[1] / "fixtures" / "hard-cases" / "layer-minimal"
AREAS = "physical/entities/areas.yaml"
SUPPRESSED = "  suppressed: not_applicable\n"

TWO_FIELDS = (
    "the hierarchy reads more than one field of areas (area_code, area_title), so the one grain "
    "field of a rollup cannot stand for both the parent and the child"
)
ITSELF = (
    "the hierarchy holds a code against itself once the one grain field of a rollup stands for "
    "both the parent and the child, so each parent would be compared with itself"
)
IN_A_COLUMN = "areas.area_title = areas.area_code"
FILTER = "substr(areas.area_code, 1, 2) = areas.area_code AND areas.area_title <> 'x'"
NEVER = "employment.area_code = areas.area_code OR 1 = 0"
TWICE = "employment.area_code = areas.area_code OR areas.area_code = employment.area_code"
BESIDE = (
    "employment.area_code = areas.area_code OR substr(employment.area_code, 1, 2) = areas.area_code"
)
FILTERED = f"({BESIDE}) AND employment.area_code <> '99' AND areas.area_code <> '99'"
WITH_NULL = (
    "COALESCE(employment.area_code, 'US') = areas.area_code "
    "AND (employment.area_code IS NULL OR employment.area_code <> '99')"
)
NEGATED = "NOT (areas.area_code <> areas.area_code)"
COMPUTED = "substr(areas.area_code, 1, 2) = areas.area_code AND length(areas.area_code) > 2"
CASES = [
    pytest.param("areas.in-state", IN_A_COLUMN, TWO_FIELDS, id="A: the parent in a column"),
    pytest.param("employment.in-area", None, ITSELF, id="B: the parent in another table"),
    pytest.param("employment.in-area", NEVER, ITSELF, id="B with OR"),
    pytest.param("employment.in-area", TWICE, ITSELF, id="B with OR of the same"),
    pytest.param("employment.in-area", BESIDE, ITSELF, id="B beside the children"),
    pytest.param("employment.in-area", FILTERED, ITSELF, id="B filtered on both ends"),
    pytest.param("employment.in-area", WITH_NULL, ITSELF, id="B with a null"),
    pytest.param("areas.in-state", NEGATED, ITSELF, id="A negated"),
    pytest.param("areas.in-state", FILTER, TWO_FIELDS, id="C: a filter of another column"),
]


CHILD, PARENT = "employment.area_code", "areas.area_code"
PREFIX = f"substr({CHILD}, 1, 2) = {PARENT}"
AS_NUMBER = f"CASE WHEN {CHILD} = {PARENT} THEN 1 ELSE 0 END"
IN_STATE, IN_AREA = "areas.in-state", "employment.in-area"
# each hierarchy with the reason of its skip, or None where it keeps its probe
HIERARCHIES = [
    (IN_STATE, IN_A_COLUMN, TWO_FIELDS),
    (IN_AREA, f"{CHILD} = {PARENT}", ITSELF),
    (IN_STATE, FILTER, TWO_FIELDS),
    (IN_AREA, NEVER, ITSELF),
    (IN_AREA, TWICE, ITSELF),
    (IN_STATE, NEGATED, ITSELF),
    (IN_AREA, BESIDE, ITSELF),
    (IN_AREA, FILTERED, ITSELF),
    (IN_AREA, WITH_NULL, ITSELF),
    (IN_STATE, f"{PARENT} = {PARENT}", ITSELF),
    (IN_AREA, f"({BESIDE}) AND length({CHILD}) > 2 AND length({PARENT}) = 2", ITSELF),
    (IN_AREA, f"{AS_NUMBER} = 1", ITSELF),
    (IN_AREA, f"{CHILD} IS NOT DISTINCT FROM {PARENT}", ITSELF),
    (IN_AREA, f"{CHILD} IN ({PARENT}, '99')", ITSELF),
    (IN_AREA, f"{CHILD} BETWEEN {PARENT} AND {PARENT}", ITSELF),
    # the parent is computed from the code, or the join tells a code from itself
    (IN_STATE, COMPUTED, None),
    (IN_AREA, f"{PREFIX} AND length({CHILD}) > 2", None),
    (IN_AREA, f"({BESIDE}) AND {CHILD} <> {PARENT}", None),
    (IN_AREA, f"COALESCE({CHILD}, 'US') = {PARENT} AND {CHILD} IS NULL", None),
    (IN_AREA, f"NOT {CHILD} = {PARENT} AND {PREFIX}", None),
    (IN_AREA, f"CASE WHEN {CHILD} = {PARENT} THEN 0 ELSE 1 END = 1 AND {PREFIX}", None),
    (
        IN_AREA,
        f"CAST({CHILD} AS INTEGER) = CAST({PARENT} AS INTEGER) "
        f"AND length({CHILD}) > length({PARENT})",
        None,
    ),
    # an equality that is not found, as VOCABULARY.md says
    (IN_AREA, AS_NUMBER, None),
    (IN_AREA, f"{AS_NUMBER} AND {CHILD} IS NOT NULL", None),
    (IN_AREA, f"NULLIF({CHILD} = {PARENT}, FALSE)", None),
    (IN_AREA, f"({CHILD} = {PARENT}) + 0", None),
    (IN_AREA, f"CAST({CHILD} AS TEXT) = {PARENT}", None),
    (IN_AREA, f"{CHILD} || '' = {PARENT}", None),
    (
        IN_AREA,
        f"CASE WHEN length({CHILD}) > 2 THEN substr({CHILD}, 1, 2) ELSE {CHILD} END = {PARENT}",
        None,
    ),
    (IN_AREA, f"CAST({CHILD} AS TEXT) = {PARENT} OR {PREFIX}", None),
]


def _with_rollup(tmp_path: Path, hierarchy: str, join: str | None) -> Path:
    """The hard case with a rollup of ``employment`` over ``hierarchy``. ``join`` is that of the
    hierarchy: the relationship ``in-state`` of the areas is added with it."""
    root = tmp_path / "model"
    shutil.copytree(HARD_CASE, root)
    if hierarchy == "employment.in-area" and join is not None:
        before = "join: employment.area_code = areas.area_code"
        _edit(root, before, f"join: {json.dumps(join)}", measured.ENTITY)
    elif join is not None:
        path = root / AREAS
        relationship = (
            f"relationships:\n- key: in-state\n  to: areas\n  join: {json.dumps(join)}\n"
            "  meaning: The state of an area.\n  mechanism: inferred_join\n"
            "  cardinality: many_to_one\n  evidence:\n  - ev-confirmed\n"
        )
        path.write_text(path.read_text(encoding="utf-8") + relationship, encoding="utf-8")
    rollups = f"  rollups:\n  - {{hierarchy: {hierarchy}, field: area_code}}\n"
    _edit(root, SUPPRESSED, SUPPRESSED + rollups, measured.LAYER)
    return root


def _probe_file(root: Path, hierarchy: str) -> Path:
    return root / "probes" / f"rollup-employment-{hierarchy.replace('.', '-')}.yaml"


def _generate(root: Path) -> str:
    return measured._cli("probe", "generate", "--root", str(root))


def _element(root: Path, hierarchy: str) -> str:
    return measured._classes(root)[("rollup", f"employment over {hierarchy}")]


def _old_probe(root: Path, hierarchy: str) -> Path:
    """The file the command wrote before: each row joined to itself."""
    path = _probe_file(root, hierarchy)
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        f"{GENERATED_HEADER}\nkind: probe\nid: {path.stem}\nprobe_kind: rollup\n"
        f"entity: employment\nfact: {hierarchy}\nexpected:\n  beyond:\n    max: 0\n"
        "volatile: true\ndialect: postgres\nsql: SELECT COUNT(*) AS parents_compared, 0 AS beyond "
        "FROM stats.employment AS p JOIN stats.employment AS c ON c.area_code = p.area_code\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(("hierarchy", "join", "reason"), CASES)
def test_such_a_hierarchy_is_skipped_with_the_reason(
    tmp_path: Path, hierarchy: str, join: str | None, reason: str
) -> None:
    root = _with_rollup(tmp_path, hierarchy, join)
    out = _generate(root)
    assert out.count(f"  skipped {hierarchy}: {reason}\n") == 1
    assert "1 fact skipped\n" in out
    assert not list((root / "probes").glob("rollup-*.yaml"))
    # the probes of the relationship itself stay
    assert (root / "probes" / f"join-match-{hierarchy.replace('.', '-')}.yaml").is_file()
    assert _element(root, hierarchy) == "no probe applies"


@pytest.mark.parametrize(("hierarchy", "join", "reason"), HIERARCHIES)
def test_which_hierarchies_get_a_probe(
    tmp_path: Path, hierarchy: str, join: str, reason: str | None
) -> None:
    root = _with_rollup(tmp_path, hierarchy, join)
    out = _generate(root)
    skipped = [line for line in out.splitlines() if line.startswith(f"  skipped {hierarchy}: ")]
    assert skipped == ([] if reason is None else [f"  skipped {hierarchy}: {reason}"])
    written = [path.name for path in (root / "probes").glob("rollup-*.yaml")]
    assert written == ([_probe_file(root, hierarchy).name] if reason is None else [])


def test_two_measures_over_such_a_hierarchy_name_it_once(tmp_path: Path) -> None:
    root = _with_rollup(tmp_path, "areas.in-state", IN_A_COLUMN)
    text = (root / measured.LAYER).read_text(encoding="utf-8")
    block = text[text.index("- id: employment\n") : text.index("hazards: [H-0001]\nhazards:")]
    again = block.replace("- id: employment\n", "- id: employment_again\n")
    end = "hazards: [H-0001]\nhazards:"
    _edit(root, end, f"hazards: [H-0001]\n{again}{end}", measured.LAYER)
    out = _generate(root)
    assert out.count("  skipped areas.in-state: ") == 1
    assert not list((root / "probes").glob("rollup-*.yaml"))
    second = ("rollup", "employment_again over areas.in-state")
    assert measured._classes(root)[second] == "no probe applies"


@pytest.mark.parametrize(("hierarchy", "join", "reason"), CASES)
def test_the_file_written_before_is_removed_and_its_result_counts_nothing(
    tmp_path: Path, hierarchy: str, join: str | None, reason: str
) -> None:
    root = _with_rollup(tmp_path, hierarchy, join)
    probe = _old_probe(root, hierarchy)
    counts = {"parents_compared": 3, "exact": 3, "within_rounding": 0, "beyond": 0}
    record = measured._record("ev-rollup-before", probe.stem, counts, "2026-12-01")
    measured._records(root, "before", [record])
    assert _element(root, hierarchy) == "measured"  # what the defect did
    assert f"  removed probes/{probe.name}: {reason}\n" in _generate(root)
    assert not probe.exists()
    assert _element(root, hierarchy) == "no probe applies"
    out = measured._cli("status", "--root", str(root))
    assert "no probe applies 1; " in out


@pytest.mark.parametrize(("hierarchy", "join", "reason"), CASES)
def test_a_probe_written_by_hand_is_kept_and_counted(
    tmp_path: Path, hierarchy: str, join: str | None, reason: str
) -> None:
    root = _with_rollup(tmp_path, hierarchy, join)
    probe = _old_probe(root, hierarchy)
    text = probe.read_text(encoding="utf-8").removeprefix(f"{GENERATED_HEADER}\n")
    probe.write_text(text, encoding="utf-8")
    out = _generate(root)
    assert f"  kept probes/{probe.name}: written by hand\n" in out
    assert f"skipped {hierarchy}" not in out
    assert probe.read_text(encoding="utf-8") == text
    assert _element(root, hierarchy) == "not run"


LONG = "average_annual_employment_of_private_owners"


@pytest.mark.parametrize(
    ("measure", "hierarchy", "expected"),
    [
        ("employment", "areas.class_", "rollup-employment-areas-class"),
        ("employment", "areas.class_-_", "rollup-employment-areas-class"),
        ("avg_pay", "areas.in_state", "rollup-avg-pay-areas-in-state"),
        ("avg_", "areas.a__b", "rollup-avg--areas-a--b"),
        ("m" * 36, "areas.in-state-of-us_", f"rollup-{'m' * 36}-areas-in-state-of-us"),
        (LONG, "employment.in-area_", None),
        ("m" * 41, "areas.x_____in-state", None),
    ],
)
def test_the_id_of_a_rollup_is_made_as_the_vocabulary_says(
    measure: str, hierarchy: str, expected: str | None
) -> None:
    text = f"rollup-{measure}-{hierarchy.replace('.', '-')}"
    made = text.rstrip("_-")
    if len(made) > 64:
        made = f"{made[:55].rstrip('_-')}-{hashlib.sha1(text.encode()).hexdigest()[:8]}"
    made = made.replace("_", "-")
    assert expected in (None, made)
    assert probe_id("rollup", measure, hierarchy.replace(".", "-")) == made


def test_a_probe_written_by_hand_for_a_key_that_ends_in_an_underscore(tmp_path: Path) -> None:
    root = _with_rollup(tmp_path, "areas.in-state", IN_A_COLUMN)
    _edit(root, "key: in-state", "key: class_", AREAS)
    _edit(root, "areas.in-state", "areas.class_", measured.LAYER)
    other = root / "probes" / "rollup-employment-areas-class-.yaml"
    text = _old_probe(root, "areas.class").read_text(encoding="utf-8")
    text = text.removeprefix(f"{GENERATED_HEADER}\n").replace(
        "fact: areas.class", "fact: areas.class_"
    )
    right = _probe_file(root, "areas.class")
    right.unlink()
    other.write_text(text.replace(f"id: {right.stem}", f"id: {other.stem}"), encoding="utf-8")
    assert f"  skipped areas.class_: {TWO_FIELDS}\n" in _generate(root)
    assert _element(root, "areas.class_") == "no probe applies"
    other.unlink()
    right.write_text(text, encoding="utf-8")
    out = _generate(root)
    assert f"  kept probes/{right.name}: written by hand\n" in out
    assert "skipped areas.class_" not in out
    assert _element(root, "areas.class_") == "not run"


def test_a_parent_computed_from_the_code_is_summed(tmp_path: Path) -> None:
    root = _with_rollup(tmp_path, "areas.in-state", COMPUTED)
    _edit(
        root,
        "fields: [area_code, industry_code, year]",
        "fields: [area_code, year]",
        measured.LAYER,
    )
    assert "0 facts skipped\n" in _generate(root)
    sql = load(_probe_file(root, "areas.in-state")).data["sql"]
    path = tmp_path / "stats.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE employment (area_code TEXT, year INTEGER, employment INTEGER)")
        rows = [("S1", 999), ("S1a", 4), ("S1b", 6), ("S2", 5), ("S2a", 5)]
        conn.executemany("INSERT INTO employment VALUES (?, 2025, ?)", rows)
    query = sqlglot.parse_one(sql.replace('"stats".', ""), read="postgres").sql("sqlite")
    (result,) = measure(f"sqlite:///{path}", [("rollup", query)])
    got = result["measurement"]
    assert (got["parents_compared"], got["exact"], got["beyond"]) == (2, 1, 1)


@pytest.mark.parametrize(
    ("join", "codes", "expected"),
    [
        (NEVER, ("S1", "C1", "C2"), (3, 3, 0)),
        (TWICE, ("S1", "C1", "C2"), (3, 3, 0)),
        (NEGATED, ("S1", "C1", "C2"), (3, 3, 0)),
        # 10 = 4 + 6 is right, and is beyond: the parent is counted beside its children
        (BESIDE, ("10", "101", "102"), (3, 2, 1)),
        (FILTERED, ("10", "101", "102"), (3, 2, 1)),
    ],
)
def test_the_query_written_before_met_each_row_with_itself(
    tmp_path: Path, join: str, codes: tuple[str, ...], expected: tuple[int, ...]
) -> None:
    """Why no such probe is written: a parent is summed as a child of its own."""
    source, target = ("areas", "areas") if join == NEGATED else ("employment", "areas")
    hierarchy = joins.condition(join, source, target, "c", "p")
    query = build.rollup(
        "employment", hierarchy, "area_code", ["year"], build.column("t", "employment"), None
    )
    path = tmp_path / "stats.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE employment (area_code TEXT, year INTEGER, employment INTEGER)")
        rows = zip(codes, (10, 4, 6), strict=True)
        conn.executemany("INSERT INTO employment VALUES (?, 2026, ?)", rows)
    (result,) = measure(f"sqlite:///{path}", [("rollup", query.sql("sqlite", identify=True))])
    got = result["measurement"]
    assert (got["parents_compared"], got["exact"], got["beyond"]) == expected


# the rule, on the text of a join: ``a`` is the child and ``b`` the parent, or both are ``a``

# conditions that are true on some engine or in some collation, or for some codes
UNREAD = [
    "'us' = 'US'",
    "'01' = '1'",
    "'a-b' = 'ab'",
    "NOT 'aa' < 'b'",
    "'\u00e9' = 'e'",
    "1234567890123456789 = 1234567890123456788",
    "100000 * 100000 = 1",
    "1 = '1'",
    "2 IS TRUE",
    "CASE WHEN length(a.code) = 3 THEN 'x' END IS NULL",
    "a.code IN UNNEST(b.code)",
    "3 BETWEEN SYMMETRIC 5 AND 1",
    "0.1 + 0.2 <> 0.3",
    "NOT length(a.code) IS NOT DISTINCT FROM 9",
]
ONE_CODE = [
    ("a.code = b.code", "b"),
    ("b.id = a.code", "b"),
    ("a.code = a.code", "a"),
    ("(a.code = a.code) AND length(a.code) > 2", "a"),
    ("a.code = b.code AND 1 = 0", "b"),
    ("substr(a.code, 1, 2) = b.code AND a.code = b.code", "b"),
    ("a.code = b.code AND length(a.code) = 9", "b"),
    ("a.code = b.code AND REGEXP_LIKE(a.code, 'x')", "b"),
    # OR
    ("a.code = b.code OR 1 = 0", "b"),
    ("a.code = b.code OR 1 = 0.5", "b"),
    ("a.code = b.code OR 1 = -1", "b"),
    ("a.code = b.code OR 2 * 3 - 1 < 5", "b"),
    ("a.code = b.code OR 3 BETWEEN 4 AND 5", "b"),
    ("a.code = b.code OR 'a' = 'b'", "b"),
    ("a.code = b.code OR 1 + 1 = 3 OR FALSE", "b"),
    ("a.code = b.code OR NULL", "b"),
    ("a.code = b.code OR NULL IS NOT NULL", "b"),
    ("a.code = b.code OR a.code <> a.code", "b"),
    ("a.code = b.code OR (a.code IS NULL AND b.code IS NULL)", "b"),
    ("(a.code = b.code AND length(a.code) > 2) OR (b.code = a.code AND a.code LIKE 'x')", "b"),
    ("(a.code = b.code AND length(a.code) = 9) OR 1 = 0", "b"),
    # NOT
    ("NOT (a.code <> a.code)", "a"),
    ("NOT (a.code <> a.code) AND length(a.code) = 9", "a"),
    ("NOT (a.code < b.code OR a.code > b.code)", "b"),
    ("NOT NOT a.code = b.code", "b"),
    # other comparisons
    ("a.code IS NOT DISTINCT FROM a.code AND 1 = 1", "a"),
    ("NOT a.code IS DISTINCT FROM b.code", "b"),
    ("a.code IN (b.code)", "b"),
    ("a.code IN (b.code, NULL)", "b"),
    ("a.code BETWEEN b.code AND b.code", "b"),
    ("a.code >= a.code AND a.code <= a.code", "a"),
    # the equality as a value
    ("(a.code = b.code) = TRUE", "b"),
    ("(a.code = b.code) IS TRUE", "b"),
    ("CASE WHEN a.code = b.code THEN 2 END IS TRUE", "b"),
    ("(a.code = b.code) = 1", "b"),
    ("COALESCE(a.code = b.code, FALSE)", "b"),
    ("CASE WHEN a.code = b.code THEN 'Y' ELSE 'N' END = 'Y'", "b"),
    ("CASE WHEN a.code = b.code THEN '1' ELSE '0' END = '1'", "b"),
    # a null stands for a constant, and every code meets itself
    ("COALESCE(a.code, '') = COALESCE(b.code, '')", "b"),
    ("COALESCE(a.code, '') = COALESCE(a.code, '')", "a"),
    ("COALESCE(a.code, 'US') = b.code", "b"),
    ("CASE WHEN a.code = b.code THEN 1 ELSE 0 END = 1", "b"),
    ("CASE a.code WHEN b.code THEN 1 END = 1", "b"),
    ("CASE WHEN length(a.code) > 2 THEN a.code END = b.code", "b"),
    # a code meets itself beside its children
    ("a.code = b.code OR substr(a.code, 1, 2) = b.code", "b"),
    ("(a.code = b.code OR substr(a.code, 1, 2) = b.code) AND length(a.code) > 0", "b"),
    ("(a.code = b.code OR substr(a.code, 1, 2) = b.code) AND b.code <> 'x'", "b"),
    ("(a.code = b.code AND length(a.code) = 2) OR substr(a.code, 1, 2) = b.code", "b"),
    ("NOT (a.code <> b.code AND substr(a.code, 1, 2) <> b.code)", "b"),
    ("b.code IN (a.code, substr(a.code, 1, 2))", "b"),
    ("substr(a.code, 1, 2) = b.code AND (a.code = b.code OR length(a.code) > 2)", "b"),
    ("COALESCE(a.code, '') = COALESCE(b.code, '') AND a.code <> ''", "b"),
    ("COALESCE(a.code, 'US') = b.code AND b.code LIKE 'U%'", "b"),
    ("COALESCE(a.code, 'US') = b.code AND a.code LIKE 'U%'", "b"),
    ("COALESCE(a.code, 'US') = b.code AND (a.code IS NULL OR a.code <> '99')", "b"),
    ("COALESCE(a.code, '') = COALESCE(b.code, '') AND COALESCE(a.code, '') <> '99'", "b"),
    ("CASE WHEN a.code IS NULL THEN 'US' ELSE a.code END = b.code AND length(a.code) = 2", "b"),
    ("substr(a.code, 1, 2) = b.code OR a.code = b.code", "b"),
    ("a.code = b.code OR 1 = 1", "b"),
    ("a.code = b.code OR 'us' = 'US'", "b"),
    ("a.code = b.code OR '01' = '1'", "b"),
    ("a.code = b.code OR 'a-b' = 'ab'", "b"),
    ("a.code = b.code OR NOT 'aa' < 'b'", "b"),
    ("a.code = b.code OR '\u00e9' = 'e'", "b"),
    ("a.code = b.code OR 1234567890123456789 = 1234567890123456788", "b"),
    ("a.code = b.code OR 100000 * 100000 = 1", "b"),
    ("a.code = b.code OR 1 = '1'", "b"),
    ("a.code = b.code OR 2 IS TRUE", "b"),
    ("a.code = b.code OR CASE WHEN length(a.code) = 3 THEN 'x' END IS NULL", "b"),
    ("a.code = b.code OR COALESCE(NULL, NULL) IS NULL", "b"),
    ("a.code = b.code OR a.code IN UNNEST(b.code)", "b"),
    ("a.code = b.code OR 3 BETWEEN SYMMETRIC 5 AND 1", "b"),
    ("a.code = b.code OR 0.1 + 0.2 <> 0.3", "b"),
    ("a.code = b.code OR NOT length(a.code) IS NOT DISTINCT FROM 9", "b"),
    ("(a.code = b.code AND length(a.code) = 9) OR (a.code IS NULL AND b.code = 'US')", "b"),
    *((f"a.code = b.code OR {other}", "b") for other in UNREAD),
]
# filters beside a parent that is among its own children: that they may let no code through on both
# ends changes nothing
FILTERS = [
    "a.code <> '99' AND b.code <> '99'",
    "NOT (a.code = '99' OR b.code = '99')",
    "length(a.code) >= 2 AND length(b.code) = 2",
    "length(a.code) >= 12 AND length(b.code) = 15",
    "length(a.code) >= length(b.code)",
    "a.code NOT IN ('98', '99') AND b.code NOT IN ('98', '99')",
    "a.code LIKE 'US-%' AND b.code LIKE 'US-%'",
    "a.code LIKE 'US%' AND length(b.code) = 5",
    "REGEXP_LIKE(a.code, 'x') AND REGEXP_LIKE(b.code, 'x')",
    "a.code >= 10 AND b.code <= 99",
    "1 < 2",
    "length(a.code) > 2 AND length(b.code) = 2",
    "length(a.code) > length(b.code)",
    "a.code LIKE '%.%' AND b.code NOT LIKE '%.%'",
    "a.code >= 100 AND b.code <= 99",
    "CAST(a.code AS INTEGER) > 99 AND CAST(b.code AS INTEGER) < 100",
    "a.code LIKE 'c%' AND b.code LIKE 'C%'",
    "REGEXP_LIKE(a.code, 'x') AND REGEXP_LIKE(b.code, 'y')",
    "a.code <= b.code",
    "1 = '2'",
]
COMPUTED_CODE = [
    (
        "substr(a.code, 1, 2) = b.code AND (CASE WHEN a.code <> b.code THEN 2 ELSE 1 END) IS TRUE",
        "b",
    ),
    ("substr(a.code, 1, 2) = a.code", "a"),
    ("substr(a.code,1,2) = a.code", "a"),  # it has the shape of the equality form
    ("substr(a.code, 1, 2) = b.id", "b"),
    ("CAST(a.code AS CHAR(2)) = a.code AND a.code <> 'x'", "a"),
    ("TRIM(TRAILING '0' FROM a.code) = a.code", "a"),
    ("substr(a.code, 1, 2) = b.code AND a.code <> b.code", "b"),
    ("substr(a.code, 1, 2) = b.code AND 1 = 0", "b"),
    ("substr(a.code, 1, 2) = substr(b.code, 1, 2) AND length(a.code) > length(b.code)", "b"),
    ("substr(a.code, 1, 5) = b.code AND a.code LIKE '%-%-%'", "b"),
    ("a.code LIKE CONCAT(b.code, '_')", "b"),
    ("a.code > a.code AND substr(a.code, 1, 2) = a.code", "a"),
    # a column held against itself is no comparison of the ends
    ("a.code = a.code AND substr(a.code, 1, 2) = b.code AND length(a.code) > 2", "b"),
    # constants with the text of the names of the ends
    ("CASE WHEN length(a.code) = 3 THEN 'c' ELSE a.code END = b.code", "b"),
    ("COALESCE(NULLIF(a.code, 'C1'), 'p') = b.code", "b"),
    # one function gives one value for several codes, and another part tells child from parent
    ("CAST(a.code AS INTEGER) = CAST(b.code AS INTEGER) AND length(a.code) > length(b.code)", "b"),
    ("TRIM(a.code) = a.code AND length(a.code) > length(a.code)", "a"),
    ("UPPER(a.code) = b.code AND a.code <> b.code", "b"),
    # the null codes belong to US, and no code meets itself
    ("COALESCE(a.code, 'US') = b.code AND a.code IS NULL", "b"),
    ("COALESCE(a.code, 'US') = a.code AND a.code IS NULL", "a"),
    ("COALESCE(a.code, 'US') = b.code AND a.code IS DISTINCT FROM b.code", "b"),
    ("COALESCE(a.code, 'US') = b.code AND (a.code IS NULL OR a.code <> b.code)", "b"),
    ("(a.code = b.code OR a.code IS NULL) AND a.code IS DISTINCT FROM b.code", "b"),
    ("CASE a.code WHEN 'C1' THEN 'S1' ELSE a.code END = b.code", "b"),
    # another condition beside one that holds for two equal codes
    ("(a.code = b.code OR substr(a.code, 1, 2) = b.code) AND a.code <> b.code", "b"),
    ("a.code IS NOT NULL AND b.code = 'US' AND a.code <> 'US'", "b"),
    ("a.code >= b.code AND substr(a.code, 1, 2) = b.code", "b"),
]
# an equality that is not found: the probe is written, as VOCABULARY.md says
NOT_FOUND = [
    ("a.code >= b.code AND a.code <> '99'", "b"),
    ("((a.code = b.code OR substr(a.code, 1, 2) = b.code) AND length(a.code) > 0) IS TRUE", "b"),
    ("CASE WHEN a.code = b.code THEN 1 ELSE 0 END", "b"),
    ("NULLIF(a.code = b.code, FALSE)", "b"),
    ("(a.code = b.code) + 0", "b"),
    ("(a.code = 'US' AND b.code = 'US') OR substr(a.code, 1, 2) = b.code", "b"),
    ("UPPER(a.code) = b.code", "b"),
    ("a.code || '' = b.code", "b"),
    ("(a.code, 1) = (b.code, 1)", "b"),
    ("CASE WHEN length(a.code) > 2 THEN substr(a.code, 1, 2) ELSE a.code END = b.code", "b"),
    ("REPLACE(a.code, '-', '') = REPLACE(b.code, '-', '')", "b"),
]
MORE_FIELDS = [
    ("a.parent = a.code", "a"),
    ("a.code = b.code AND a.year = b.year", "b"),
    ("substr(a.code, 1, 2) = b.code AND b.kind = 'state'", "b"),
    ("substr(a.code, 1, 2) = a.code AND a.kind = 'county'", "a"),
]


@pytest.mark.parametrize(("join", "target"), ONE_CODE)
def test_a_code_held_against_itself_is_not_one_field(join: str, target: str) -> None:
    assert joins.not_one_field(join, "a", target) == ITSELF


@pytest.mark.parametrize("filters", FILTERS)
def test_a_filter_does_not_hide_a_parent_among_its_children(filters: str) -> None:
    beside = "(a.code = b.code OR substr(a.code, 1, 2) = b.code)"
    assert joins.not_one_field(f"{beside} AND {filters}", "a", "b") == ITSELF
    in_a_branch = f"(a.code = b.code AND {filters}) OR substr(a.code, 1, 2) = b.code"
    assert joins.not_one_field(in_a_branch, "a", "b") == ITSELF
    for as_value in ("THEN 'Y' ELSE 'N' END = 'Y'", "THEN 1 ELSE 0 END = 1"):
        told = f"CASE WHEN a.code = b.code {as_value} AND {filters}"
        assert joins.not_one_field(told, "a", "b") == ITSELF
    assert joins.not_one_field(f"(a.code = b.code) = 1 AND {filters}", "a", "b") == ITSELF
    with_null = "COALESCE(a.code, 'US') = b.code OR substr(a.code, 1, 2) = b.code"
    assert joins.not_one_field(f"({with_null}) AND {filters}", "a", "b") == ITSELF
    listed = f"b.code IN (a.code, substr(a.code, 1, 2)) AND {filters}"
    assert joins.not_one_field(listed, "a", "b") == ITSELF


@pytest.mark.parametrize(("join", "target"), [*COMPUTED_CODE, *NOT_FOUND])
def test_a_code_computed_from_the_code_is_one_field(join: str, target: str) -> None:
    assert joins.not_one_field(join, "a", target) is None


def test_a_long_list_of_codes_is_judged() -> None:
    codes = ", ".join(f"'{n:05}'" for n in range(1000))
    listed = f"(a.code <> b.code AND a.code NOT IN ({codes}))"
    assert joins.not_one_field(f"NOT (a.code <> b.code OR a.code IN ({codes}))", "a", "b")
    assert joins.not_one_field(f"substr(a.code, 1, 2) = b.code AND {listed}", "a", "b") is None


def test_a_long_filter_of_one_end_is_one_part() -> None:
    any_of = " OR ".join(f"a.code LIKE '{n}%'" for n in range(300))
    join = f"(a.code = b.code OR substr(a.code, 1, 2) = b.code) AND ({any_of})"
    assert joins.not_one_field(join, "a", "b") == ITSELF


def test_a_long_filter_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not once for each combination of the branches beside it."""
    read = []
    truth = same_code._truth
    monkeypatch.setattr(same_code, "_truth", lambda *of: read.append(of) or truth(*of))
    some = " OR ".join(f"substr(a.code, 1, {n}) = b.code" for n in range(40))
    join = f"({some}) AND ({some}) AND a.code NOT IN ('97', '98', '99')"
    assert joins.not_one_field(join, "a", "b") is None
    assert len(read) < 1600


def test_many_combinations_are_not_taken_apart() -> None:
    def beside(branches: int) -> str:
        some = " OR ".join(f"substr(a.code, 1, {n}) = b.code" for n in range(1, branches))
        return f"(a.code = b.code OR {some})"

    two = "{0} AND {0} AND a.code <> '99'"
    assert joins.not_one_field(two.format(beside(40)), "a", "b") == ITSELF
    assert joins.not_one_field(two.format(beside(50)), "a", "b") is None
    assert joins.not_one_field(f"{two.format(beside(50))} AND a.code = b.code", "a", "b") == ITSELF
    assert joins.not_one_field(f"{beside(300)} AND a.code <> '99'", "a", "b") == ITSELF


def test_a_long_chain_ends_in_no_traceback() -> None:
    assert joins.not_one_field("a.code" + " || ''" * 600 + " = b.code", "a", "b") is None
    ones = " + ".join(["1"] * 400)
    assert joins.not_one_field(f"a.code = b.code OR {ones} = 0", "a", "b") == ITSELF
    nested = "a.code"
    for _ in range(25):
        nested = f"CASE {nested} WHEN '1' THEN b.code WHEN '2' THEN b.code ELSE a.code END"
    assert joins.not_one_field(f"{nested} = b.code AND a.code <> b.code", "a", "b") is None
    joins.not_one_field("(a.code = b.code)" + " = TRUE" * 900, "a", "b")  # proven or not


@pytest.mark.parametrize(("join", "target"), MORE_FIELDS)
def test_a_second_field_of_an_end_is_named(join: str, target: str) -> None:
    reason = joins.not_one_field(join, "a", target)
    assert reason is not None and reason.startswith("the hierarchy reads more than one field of ")
