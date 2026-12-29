"""The bench questions of the QCEW example, on the seeded SQLite file: no model is called.

The questions are checked against the corpus they belong to, and the judging is checked with
three answer sources that need no model: the references themselves, the consumer of the layer
and the naive queries the corpus keeps in its notes."""

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import pytest

from factmodel import bench
from factmodel.equivalence import compare, harness
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2] / "examples" / "qcew"
LAYER = "employment-wages"
SOURCE = "qcew-sqlite"
DAY = "2026-12-23"
# the consumer gives no SQL for these: the corpus says why under ``known_gap``
KNOWN_GAPS = {"msa-detail-from-counties-2025q3", "msa-private-2025q3", "nation-from-states-2025q1"}


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> str:
    path = tmp_path_factory.mktemp("qcew-bench") / "qcew.db"
    spec = importlib.util.spec_from_file_location("qcew_seed_bench", ROOT / "seed" / "seed.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.load_sqlite(path)
    return f"sqlite:///{path}"


@pytest.fixture(scope="module")
def setup() -> harness.Setup:
    return harness.setup(ROOT, load_model(ROOT), LAYER)


def _run(url: str, sources: dict[str, bench.Source], runs: int = 1) -> bench.Result:
    return bench.run(
        ROOT,
        load_model(ROOT),
        LAYER,
        sources=sources,
        url=url,
        source=SOURCE,
        dialect="sqlite",
        ran_on=DAY,
        runs=runs,
    )


def _references(setup: harness.Setup) -> bench.Source:
    """The reference of each item, given back as the answer."""
    by_id = {i.id: i for i in setup.items}

    def answer(ask: bench.Ask) -> bench.Answer:
        tree = compare.bind(by_id[ask.item].reference, setup.tables)
        return bench.Answer(compare.render(tree, "sqlite"))

    return answer


def test_there_is_one_question_for_each_corpus_item(setup: harness.Setup) -> None:
    asked = bench.questions(ROOT, LAYER)
    assert sorted(asked) == sorted(i.id for i in setup.items)
    assert len(asked) == 43
    assert len(set(asked.values())) == 43, "two items are asked with the same words"
    for item, text in asked.items():
        assert text[0].isupper() and text[-1] in ".?", item


def test_a_question_names_what_its_request_asks_for(setup: harness.Setup) -> None:
    """The area and the year of the request, and its industry unless it is the total: a
    question that names another area or year than its item is a wrong question."""
    asked = bench.questions(ROOT, LAYER)
    for item in setup.items:
        request: dict[str, Any] = dict(item.request)
        text = asked[item.id]
        assert request["year"] in text, item.id
        if "area" in request:
            assert request["area"] in text, item.id
        elif request["areas"]["kind"] == "county":
            assert f"(state {request['areas']['state']})" in text, item.id
        elif request["areas"]["kind"] == "msa":
            assert request["areas"]["msa"] in text, item.id
        if request["industry"] != "10":
            assert request["industry"] in text, item.id
        elif "predicate" not in item.id:
            assert "all industries" in text, item.id


def test_a_question_asks_for_every_column_of_its_reference(setup: harness.Setup) -> None:
    """A reference that counts withheld cells is asked for them in words, and one that does
    not is not: the words must fit the columns the question ends with."""
    asked = bench.questions(ROOT, LAYER)
    for item in setup.items:
        names = bench.columns(item.reference)
        text = asked[item.id].lower()
        assert ("withheld" in text) == any(n.startswith("suppressed") for n in names), item.id
        assert ("over-the-year" in text) == ("suppressed_oty_cells" in names), item.id
        assert ("area code" in text) == ("area_fips" in names), item.id


def test_a_question_whose_reference_divides_says_the_value_is_not_rounded(
    setup: harness.Setup,
) -> None:
    """The comparison is exact, so a question whose value is a quotient has one answer only
    when it says that the value is not rounded. A sum or a published level needs no such
    sentence."""
    asked = bench.questions(ROOT, LAYER)
    divided = {i.id for i in setup.items if "/" in i.reference}
    assert divided == {
        "cecil-manufacturing-avg-2025q1",
        "de-private-weekly-wage-2025q1",
        "md-private-avg-2025q3",
        "montgomery-total-weekly-wage-2025q4",
    }
    for item, text in asked.items():
        assert ("not round" in text) == (item in divided), item
        assert ("published average weekly wage" in text) == ("weekly-wage" in item), item


def test_a_rounded_value_and_the_published_wage_fail_as_the_question_says(
    url: str, setup: harness.Setup
) -> None:
    """Two answers a reader could take for right are judged wrong, and the question says so
    beforehand: a value rounded to the dollar or to the cent, and for the weekly wage the
    column the table publishes, which is rounded to the dollar."""
    by_id = {i.id: i for i in setup.items}

    def rows_and_sql(item: str) -> tuple[list[tuple[Any, ...]], str]:
        sql = compare.render(compare.bind(by_id[item].reference, setup.tables), "sqlite")
        return harness._fetch(url, sql), sql

    for item in ("de-private-weekly-wage-2025q1", "md-private-avg-2025q3"):
        rows, sql = rows_and_sql(item)
        assert rows[0][0] != round(rows[0][0]), "the seeded value is whole: nothing to round"
        for places in (0, 2):
            rounded = f"SELECT ROUND(value, {places}), suppressed_cells FROM ({sql}) AS r"
            assert bench.judge(rounded, rows, url, "sqlite") == "fail", (item, places)
    cells = {
        "de-private-weekly-wage-2025q1": ("10000", "5", "1", "51"),
        "montgomery-total-weekly-wage-2025q4": ("24031", "0", "4", "70"),
    }
    for item, (area, own, qtr, level) in cells.items():
        rows, _ = rows_and_sql(item)
        published = (
            "SELECT MAX(CASE WHEN disclosure_code IS NULL THEN avg_wkly_wage END), "
            "SUM(CASE WHEN disclosure_code = 'N' THEN 1 ELSE 0 END) FROM qtrly "
            f"WHERE area_fips = '{area}' AND industry_code = '10' AND own_code = '{own}' "
            f"AND year = '2025' AND qtr = '{qtr}' AND agglvl_code = '{level}'"
        )
        answered = harness._fetch(url, published)
        assert answered and answered[0][0] is not None, item
        assert answered[0][1] == rows[0][1], item
        assert bench.judge(published, rows, url, "sqlite") == "fail", item


def test_every_item_is_scored_and_its_reference_passes_as_an_answer(
    url: str, setup: harness.Setup
) -> None:
    """The seeded rows the repository ships are enough to judge every question: no reference
    is left out, and each one given back as the answer returns its own rows."""
    result = _run(url, {"references": _references(setup)})
    assert result.not_scored == {}
    assert len(result.scored) == 43
    for cell in result.cells:
        assert cell.count("stable_pass") == 43, cell.verdicts()


def test_the_consumer_passes_all_but_its_known_gaps(url: str, setup: harness.Setup) -> None:
    result = _run(url, {bench.CONSUMER: bench.consumer_source(ROOT, setup, "sqlite")})
    assert {i.id for i in setup.items if i.known_gap} == KNOWN_GAPS
    for cell in result.cells:
        verdicts = cell.verdicts()
        assert {k for k, v in verdicts.items() if v == "error"} == KNOWN_GAPS
        assert cell.count("stable_pass") == 40


def test_the_naive_query_of_an_item_fails_it(url: str, setup: harness.Setup) -> None:
    """The corpus keeps, for some items, the query the schema alone suggests. Each is judged
    a wrong answer on the seeded rows, so these questions tell a wrong reading from a right
    one. A naive query returns the value alone, so it is compared with that column."""
    naive = {
        i.id: re.search(r"Naive SQL: (.*?) Why it differs:", i.note or "")
        for i in setup.items
        if "naive" in (i.tags or [])
    }
    assert len(naive) >= 5 and all(naive.values())
    for item in setup.items:
        found = naive.get(item.id)
        if found is None:
            continue
        tree = compare.bind(item.reference, setup.tables)
        rows = harness._fetch(url, compare.render(tree, "sqlite"))
        assert rows
        answered = harness._fetch(url, found.group(1))
        assert answered, item.id
        width = len(answered[0])
        # the value is the last column a naive query returns, and the one before the count
        # of withheld cells in the reference
        mine = [row[:width] for row in rows]
        assert bench.judge(found.group(1), mine, url, "sqlite") == "fail", item.id
        assert bench.judge(compare.render(tree, "sqlite"), rows, url, "sqlite") == "pass", item.id


def test_the_questions_file_is_what_a_run_keeps(url: str, setup: harness.Setup) -> None:
    result = _run(url, {"references": _references(setup)})
    record = result.record()
    kept = json.loads((bench.folder(ROOT, LAYER) / bench.QUESTIONS).read_text(encoding="utf-8"))
    assert record["questions"] == kept
    assert set(record["contexts"]) == {"schema", "layer"}
    assert "employment_month3" in record["contexts"]["layer"]
    assert "employment_month3" not in record["contexts"]["schema"]
