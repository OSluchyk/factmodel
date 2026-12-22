"""The QCEW reference consumer measure-sql answers a request at the level BLS publishes it
at, or refuses it with a reason. It never compiles a request to a level that holds no row
for it: the four cases of 0.3.2 and the MSA levels after 2025 Q2 (F-0009, F-0012, F-0013).
What a code does to a measure, and what a measure is not summed over, it reads from the
layer (D-038): a value and one counter per rule of no value, or a refusal that names the rule."""

import csv
import importlib.util
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel.equivalence import compare, harness
from factmodel.model.loader import load_model

QCEW = Path(__file__).resolve().parents[2] / "examples" / "qcew"
LAYER = "employment-wages"


@pytest.fixture(scope="module")
def consumer() -> tuple[Any, Any]:
    setup = harness.setup(QCEW, load_model(QCEW), LAYER)
    return harness.load_compile(QCEW, setup.consumer), setup.layer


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


def test_breakdown_keeps_every_row_and_applies_the_rules_of_the_measure(
    consumer: tuple[Any, Any],
) -> None:
    compile_request, layer = consumer
    counties = {"area": None, "areas": {"kind": "county", "state": "10"}}
    stored = compile_request(_request(measure="establishments", **counties), layer)
    # an N row keeps its count; a '-' row gives none and is counted
    assert "SUM(CASE WHEN qtrly.disclosure_code = '-' THEN NULL ELSE qtrly.qtrly_estabs END)" in (
        stored
    )
    assert "AS no_record_cells" in stored and "suppressed_cells" not in stored
    levels = compile_request(_request(**counties), layer)
    assert (
        "SUM(CASE WHEN qtrly.disclosure_code = 'N' THEN NULL WHEN qtrly.disclosure_code = '-' "
        "THEN NULL ELSE qtrly.month3_emplvl END) AS value"
    ) in levels
    assert "AS suppressed_cells, " in levels and levels.count(" AS no_record_cells") == 1
    assert " WHERE " in levels and "disclosure_code" not in levels.partition(" WHERE ")[2]


def test_the_rules_of_a_measure_come_from_the_layer(consumer: tuple[Any, Any]) -> None:
    """D-038: the consumer keeps no pairing of companion and predicate (F-0013). The columns
    after the value are the companions of the measure's rules, in the order of the rules."""
    compile_request, layer = consumer
    assert "EXTRA_PREDICATE" not in compile_request.__globals__
    concepts = {c.id: c.predicate for c in layer.concepts}
    for measure in layer.measures:
        if measure.id.startswith(("suppressed_", "no_record_")):
            continue
        request = _request(measure=measure.id, qtr=None if measure.id.startswith("annual") else "1")
        sql = compile_request(request, layer)
        rules = measure.no_value_when or []
        assert re.findall(r"\) AS (\w+)", sql) == ["value", *(r.companion for r in rules)]
        for rule in rules:
            assert f"WHEN {concepts[rule.concept]} THEN 0" in sql
    change = next(m for m in layer.measures if m.id == "oty_employment_change")
    assert [(r.concept, r.companion) for r in change.no_value_when] == [
        ("suppressed", "suppressed_cells"),
        ("no_record", "no_record_cells"),
        ("suppressed_oty", "suppressed_oty_cells"),
    ]
    assert change.companion == "suppressed_oty_cells"  # the old key names one of them
    stored = next(m for m in layer.measures if m.id == "establishments")
    assert [r.concept for r in stored.no_value_when] == ["no_record"]


def test_a_level_is_refused_over_several_quarters_and_a_flow_is_summed(
    consumer: tuple[Any, Any],
) -> None:
    compile_request, layer = consumer
    year = {"qtr": None, "qtrs": ["1", "2", "3", "4"]}
    for measure, pointer in [
        ("employment_month3", ". annual_employment holds the level of the year"),
        ("employment_avg", ". annual_employment holds the level of the year"),
        ("establishments", "is not their sum"),
        ("oty_employment_change", "is not their sum"),
    ]:
        with pytest.raises(ValueError, match="non_additive_over in the layer, D-038") as refused:
            compile_request(_request(measure=measure, **year), layer)
        assert type(refused.value).__name__ == "Refusal"
        assert f"{measure} is not aggregated over qtr" in str(refused.value)
        assert str(refused.value).endswith(pointer)
    by_layer = {m.id: m.non_additive_over for m in layer.measures}
    assert by_layer["total_wages"] is None and by_layer["avg_weekly_wage"] is None
    for measure in ("total_wages", "avg_weekly_wage"):
        sql = compile_request(_request(measure=measure, **year), layer)
        assert sql.count("qtrly.qtr IN ('1', '2', '3', '4')") == 3  # the value and two counters
    # one quarter in a list is one quarter, and a level answers it
    one = compile_request(_request(qtr=None, qtrs=["2"]), layer)
    assert one == compile_request(_request(qtr="2"), layer)
    # the level has to hold records in the last quarter asked for (F-0012)
    with pytest.raises(ValueError, match="holds records through 2025q2"):
        compile_request(
            _request(measure="total_wages", area="C3798", qtr=None, qtrs=["1", "2", "3"]), layer
        )


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> Any:
    spec = importlib.util.spec_from_file_location("qcew_seed_consumer", QCEW / "seed" / "seed.py")
    assert spec and spec.loader
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    url = seed.load_sqlite(tmp_path_factory.mktemp("qcew") / "db.sqlite")
    conn = sqlite3.connect(url.removeprefix("sqlite:///"))
    yield conn
    conn.close()


def _answer(conn: Any, sql: str) -> list[tuple[Any, ...]]:
    setup = harness.setup(QCEW, load_model(QCEW), LAYER)
    return list(conn.execute(compare.render(compare.bind(sql, setup.tables), "sqlite")))


def test_answers_on_the_seeded_rows_tell_three_zeros_apart(
    consumer: tuple[Any, Any], seeded: Any
) -> None:
    """Value, then one counter per rule. The seeded '-' rows are at level 41, which the
    consumer refuses after 2025 Q2 (F-0012), so those requests name the level themselves, and
    in one county at level 76, which holds records in every quarter."""
    compile_request, layer = consumer

    def ask(**changes: Any) -> tuple[Any, ...]:
        (row,) = _answer(seeded, compile_request(_request(**changes), layer))
        return row

    padded = {"area": "C3798", "qtr": "3", "level": "41"}
    stored = dict(
        seeded.execute(
            "SELECT disclosure_code, qtrly_estabs FROM qtrly WHERE area_fips = 'C3798' "
            "AND agglvl_code = '41' AND year = '2025' AND qtr IN ('2', '3')"
        )
    )
    assert stored["-"] == 0 and stored[None] > 0
    # no record: no value, never 0, and counted once
    assert ask(**padded) == (None, 0, 1)
    assert ask(measure="establishments", **padded) == (None, 1)
    assert ask(measure="oty_employment_change", **padded) == (None, 0, 1, 0)
    # withheld: employment has no value, the count of establishments is published
    withheld = {"area": "10001", "industry": "23"}
    assert ask(**withheld) == (None, 1, 0)
    count, without_record = ask(measure="establishments", **withheld)
    assert count > 0 and without_record == 0
    # both flags are N: one row, one counter
    assert ask(measure="oty_employment_change", **withheld) == (None, 1, 0, 0)
    # no record at a level that stays open: the same answer, with no level named
    open_level = {"area": "10005", "industry": "4247", "qtr": "3"}
    assert ask(**open_level) == (None, 0, 1)
    assert ask(measure="establishments", **open_level) == (None, 1)
    # the zeros of a '-' row under a blank code read as a published 0 (F-0014)
    assert ask(area="C3798", industry="2121") == (0, 0, 0)
    # no row matches the request at all: every column is NULL, the counters too
    assert ask(industry="2121") == (None, None, None)
    assert ask(measure="establishments", industry="2121") == (None, None)
    # a disclosed cell: a value and counters of 0
    value, *counters = ask()
    assert value > 0 and counters == [0, 0]


def test_four_quarters_of_wages_give_the_annual_figures_on_the_seeded_rows(
    consumer: tuple[Any, Any], seeded: Any
) -> None:
    compile_request, layer = consumer
    year = {"qtr": None, "qtrs": ["1", "2", "3", "4"]}
    (annual,) = seeded.execute(
        "SELECT total_annual_wages, annual_avg_emplvl, annual_avg_wkly_wage FROM annual WHERE "
        "area_fips = '10000' AND own_code = '5' AND industry_code = '10' AND year = '2025'"
    )
    ((wages, *counters),) = _answer(
        seeded, compile_request(_request(measure="total_wages", **year), layer)
    )
    assert wages == annual[0] and counters == [0, 0]
    ((weekly, *_),) = _answer(
        seeded, compile_request(_request(measure="avg_weekly_wage", **year), layer)
    )
    assert round(weekly) == annual[2]
    # a cell with two records and two rows that are none: the sum of the records, and a count
    msa = {"area": "C3798", "level": "41", **year}
    ((value, withheld, without_record),) = _answer(
        seeded, compile_request(_request(measure="total_wages", **msa), layer)
    )
    (records,) = seeded.execute(
        "SELECT SUM(total_qtrly_wages) FROM qtrly WHERE area_fips = 'C3798' AND agglvl_code = '41' "
        "AND year = '2025' AND disclosure_code IS NULL"
    )
    assert (value, withheld, without_record) == (records[0], 0, 2)


def test_a_row_that_matches_two_rules_is_counted_by_the_first(
    consumer: tuple[Any, Any], seeded: Any
) -> None:
    """D-038 item 4. The layer's own predicates do not overlap, so this one is made to: a
    second rule that every row with a code matches."""
    compile_request, layer = consumer
    overlap = {"predicate": "qtrly.disclosure_code IS NOT NULL"}
    concepts = [c.model_copy(update=overlap) if c.id == "no_record" else c for c in layer.concepts]
    wide = layer.model_copy(update={"concepts": concepts})
    for area, industry, level in [("10001", "23", None), ("C3798", "10", "41")]:
        request = _request(area=area, industry=industry, qtr="3", level=level)
        ((value, withheld, without_record),) = _answer(seeded, compile_request(request, wide))
        assert value is None and withheld + without_record == 1
        assert (withheld, without_record) == ((1, 0) if area == "10001" else (0, 1))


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
