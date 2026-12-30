"""The QCEW reference consumer measure-sql answers a request at the level BLS publishes it
at, or refuses it with a reason. It never compiles a request to a level that holds no row
for it: the four cases of 0.3.2 and the MSA levels after 2025 Q2 (F-0009, F-0012, F-0013)."""

import csv
import importlib.util
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel.equivalence import harness
from factmodel.model.loader import load_model

QCEW = Path(__file__).resolve().parents[2] / "examples" / "qcew"
LAYER = "employment-wages"


@pytest.fixture(scope="module")
def consumer() -> tuple[Any, Any]:
    setup = harness.setup(QCEW, load_model(QCEW), LAYER)
    return harness.load_compile(QCEW, setup.consumer), setup.layer


def _module(folder: str, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"qcew_{name}", QCEW / folder / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _request(**changes: Any) -> dict[str, Any]:
    base = {
        "measure": "employment_month3",
        "area": "10000",
        "industry": "10",
        "ownership": "5",
        "year": "2025",
        "qtr": "1",
    }
    return {k: v for k, v in (base | changes).items() if v is not None}


@pytest.mark.parametrize(
    ("changes", "level"),
    [
        ({}, "51"),
        ({"ownership": "0"}, "50"),
        ({"area": "C3798", "ownership": "0"}, "40"),  # an MSA
        ({"area": "C1570", "ownership": "0"}, "80"),  # a MicroSA: same code shape
        ({"ownership": "8"}, "96"),  # total government, a state
        ({"area": "US000", "ownership": "8"}, "95"),
        ({"area": "US000", "ownership": "9"}, "94"),
        ({"area": "C3798", "qtr": "2"}, "41"),  # the last quarter with records
        ({"area": "C3798", "ownership": "0", "qtr": "4"}, "40"),  # the total goes on
        ({"measure": "annual_employment", "area": "C3798", "year": "2024", "qtr": None}, "41"),
    ],
)
def test_request_compiles_to_the_published_level(
    consumer: tuple[Any, Any], changes: dict[str, Any], level: str
) -> None:
    compile_request, layer = consumer
    sql = compile_request(_request(**changes), layer)
    assert f"agglvl_code = '{level}'" in sql


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"area": "C3798", "qtr": "3"}, "holds records through 2025q2"),
        ({"area": "C3798", "industry": "23", "qtr": "4"}, "F-0012"),
        ({"measure": "annual_employment", "area": "C3798", "qtr": None}, "request is for 2025"),
        ({"area": "C1570"}, "no level for (micro, total, by_ownership)"),
        ({"area": "10001", "ownership": "8"}, "no level for (county, total, total_government)"),
        ({"industry": "23", "ownership": "8"}, "no level for (state, sector, total_government)"),
        ({"area": "C9999", "ownership": "0"}, "cbsa_kind in the layer does not list it"),
        ({"area": None, "areas": {"kind": "msa", "msa": "C1258"}}, "no breakdown of kind 'msa'"),
        ({"area": None, "areas": {"kind": "nation"}}, "no breakdown of kind 'nation'"),
    ],
)
def test_request_without_a_published_cell_is_refused_with_a_reason(
    consumer: tuple[Any, Any], changes: dict[str, Any], reason: str
) -> None:
    compile_request, layer = consumer
    with pytest.raises(ValueError, match=r"F-00|level_matrix|cbsa_kind") as refused:
        compile_request(_request(**changes), layer)
    assert type(refused.value).__name__ == "Refusal"
    assert reason in str(refused.value)


def test_breakdown_reads_a_measure_as_its_suppressed_key_says(consumer: tuple[Any, Any]) -> None:
    compile_request, layer = consumer
    counties = {"area": None, "areas": {"kind": "county", "state": "10"}}
    stored = compile_request(_request(measure="establishments", **counties), layer)
    # every record as stored, withheld or not; a row that is no record gives no value (F-0002)
    assert (
        "SUM(CASE WHEN qtrly.disclosure_code = '-' THEN NULL ELSE qtrly.qtrly_estabs END) AS value"
    ) in stored
    assert "disclosure_code IS NULL" not in stored and "'N'" not in stored
    assert "THEN 1 ELSE 0 END) AS no_record_cells" in stored
    excluded = compile_request(_request(**counties), layer)
    assert "SUM(CASE WHEN qtrly.disclosure_code IS NULL THEN qtrly.month3_emplvl END)" in excluded
    assert "AS suppressed_cells" in excluded


NO_RECORD = {"area": "C3798", "qtr": "3", "level": "41"}  # one of the two '-' rows of the seed


def test_establishments_of_a_cell_with_no_record_are_no_value_and_one_such_cell(
    consumer: tuple[Any, Any], tmp_path: Path
) -> None:
    compile_request, layer = consumer
    sql = compile_request(_request(measure="establishments", **NO_RECORD), layer)
    value, _, counted = sql.partition(") AS value, ")
    assert "SUM(CASE WHEN qtrly.disclosure_code = '-' THEN NULL ELSE" in value
    assert "SUM(CASE WHEN qtrly.disclosure_code = '-' THEN 1 ELSE 0 END)" in counted
    assert counted.endswith(") AS no_record_cells")
    measure = next(m for m in layer.measures if m.id == "establishments")
    assert (measure.suppressed, measure.companion) == ("include", "no_record_cells")
    _module("seed", "seed").load_sqlite(tmp_path / "qcew.db")
    with sqlite3.connect(tmp_path / "qcew.db") as conn:

        def rows(**changes: Any) -> list[Any]:
            return conn.execute(compile_request(_request(**changes), layer)).fetchall()

        assert rows(measure="establishments", **NO_RECORD) == [(None, 1)]
        # a record keeps its stored count, a withheld one too (F-0003)
        assert rows(measure="establishments", area="C3798", qtr="2") == [(1058, 0)]
        assert rows(measure="establishments", area="10001", industry="23") == [(6, 0)]
        # a measure that leaves withheld cells out does not change
        assert rows(**NO_RECORD) == [(None, 0)]
        assert rows(area="C3798", qtr="2") == [(15567, 0)]


@pytest.mark.parametrize(
    ("measure", "flag", "answer"),
    [
        ("establishments", "-", (None, 1)),
        ("establishments", "N", (7, 0)),
        ("establishments", "", (7, 0)),
        ("employment_month3", "-", (None, 0)),
        ("employment_month3", "N", (None, 1)),
        ("employment_month3", "", (9, 0)),
    ],
)
def test_the_check_against_the_slices_expects_the_count_beside_the_value(
    measure: str, flag: str, answer: tuple[Any, ...]
) -> None:
    check = _module("scripts", "check_corpus")
    row = {"disclosure_code": flag, "oty_disclosure_code": "", "qtrly_estabs": "7"}
    assert check.expected(measure, row | {"month3_emplvl": "9"}) == answer
    assert check.expected(measure, None) == (None, None)


def test_over_the_year_measure_has_its_own_predicate_and_companion(
    consumer: tuple[Any, Any],
) -> None:
    compile_request, layer = consumer
    sql = compile_request(_request(measure="oty_employment_change", industry="99"), layer)
    value, _, withheld = sql.partition(") AS value, ")
    assert value.endswith("qtrly.disclosure_code IS NULL AND qtrly.oty_disclosure_code IS NULL")
    assert "qtrly.oty_disclosure_code = 'N'" in withheld
    assert withheld.endswith("AS suppressed_oty_cells")
    measure = next(m for m in layer.measures if m.id == "oty_employment_change")
    assert measure.companion == "suppressed_oty_cells"
    assert measure.applies == "disclosed_oty"


def test_the_consumer_takes_the_predicate_of_a_measure_from_the_layer(
    consumer: tuple[Any, Any],
) -> None:
    compile_request, layer = consumer
    request = _request(measure="oty_employment_change")
    bare = [m.model_copy(update={"applies": None}) for m in layer.measures]
    without = compile_request(request, layer.model_copy(update={"measures": bare}))
    assert "qtrly.oty_disclosure_code IS NULL" not in without.partition(") AS value, ")[0]
    # no id of a measure in the code, or of a concept that one applies or its companion counts
    code = (QCEW / "consumers" / "measure-sql" / "compile.py").read_text(encoding="utf-8")
    assert [m.id for m in layer.measures if m.id in code] == []
    ids = [c.id for c in layer.concepts if c.id.startswith(("disclosed", "suppressed"))]
    assert len(ids) == 6
    assert [name for name in ids if f'"{name}"' in code or f"'{name}'" in code] == []


@pytest.mark.parametrize(
    "predicate",
    [
        "qtrly.oty_disclosure_code IS NULL",
        "qtrly.oty_disclosure_code = 'N' OR qtrly.oty_disclosure_code IS NULL",
        # a function of SQLite, which another dialect names otherwise
        "instr(qtrly.oty_disclosure_code, 'N') = 1 OR qtrly.oty_disclosure_code IS NULL",
        "instr(qtrly.oty_disclosure_code, 'N') = 1 OR qtrly.oty_disclosure_code IS NULL; -- N",
        "instr(qtrly.oty_disclosure_code, 'N') = 1 OR qtrly.oty_disclosure_code IS NULL -- N",
        "qtrly.oty_disclosure_code IS NULL -- no flag",
        "qtrly.oty_disclosure_code IS NULL;",
        "qtrly.oty_disclosure_code IS NULL; -- no flag",
    ],
)
@pytest.mark.parametrize("breakdown", [False, True])
def test_a_predicate_with_or_frees_no_row_from_the_other_conditions(
    consumer: tuple[Any, Any], predicate: str, breakdown: bool
) -> None:
    compile_request, layer = consumer
    concepts = [
        c.model_copy(update={"predicate": predicate}) if c.id == "disclosed_oty" else c
        for c in layer.concepts
    ]
    where = {"area": None, "areas": {"kind": "county", "state": "10"}} if breakdown else {}
    request = _request(measure="oty_employment_change", **({"area": "10001"} | where))
    sql = compile_request(request, layer.model_copy(update={"concepts": concepts}))
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE qtrly (area_fips, own_code, industry_code, agglvl_code, year, qtr, "
        "disclosure_code, oty_disclosure_code, oty_month3_emplvl_chg)"
    )
    db.execute("CREATE TABLE area_titles (area_fips, area_title)")
    db.execute("INSERT INTO area_titles VALUES ('10001', 'Kent County, Delaware')")
    # the two flags and the change; the last row is of another year
    rows = [
        (None, None, 7, "2025"),
        (None, "N", 0, "2025"),
        ("N", None, 11, "2025"),
        ("-", "N", 0, "2025"),
        (None, None, 100, "2024"),
    ]
    db.executemany("INSERT INTO qtrly VALUES ('10001', '5', '10', '71', ?4, '1', ?1, ?2, ?3)", rows)
    (answer,) = db.execute(sql).fetchall()
    db.close()
    assert answer[-2:] == (7, 1)


@pytest.mark.parametrize("text", ["qtrly.select = qtrly.own_code", "qtrly.c's = qtrly.own_code"])
def test_a_field_name_that_sql_does_not_read_stays_as_written(
    consumer: tuple[Any, Any], text: str
) -> None:
    compile_request, layer = consumer
    concepts = [
        c.model_copy(update={"predicate": text}) if c.id == "disclosed" else c
        for c in layer.concepts
    ]
    sql = compile_request(_request(), layer.model_copy(update={"concepts": concepts}))
    assert f"{text}) AS value" in sql


def test_cbsa_kind_agrees_with_the_titles_of_the_committed_area_list(
    consumer: tuple[Any, Any],
) -> None:
    _, layer = consumer
    table = next(c for c in layer.concepts if c.id == "cbsa_kind").values_table
    assert table.columns == ["area_fips", "kind"]
    with (QCEW / "sources" / "codelists" / "area_titles.csv").open(encoding="utf-8") as handle:
        titles = dict(csv.reader(handle))
    suffix = {"msa": " MSA", "micro": " MicroSA"}
    assert len(table.rows) == 12
    for code, kind in table.rows:
        assert titles[code].endswith(suffix[kind]), code
