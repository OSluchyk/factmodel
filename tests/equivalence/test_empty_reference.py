"""An item whose reference read no row is not a pass, unless it says that empty is right (D-043).

The model is a copy of the Chinook example on its seeded SQLite file. A corpus moved to a year
the rows do not hold gives ``empty`` items and a layer that is not proven; an item marked
``expect: empty`` passes on a reference that read no row, is an error on one that read a row,
and tests no element. The gate computes the outcome again from what the accepted run records.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import harness
from factmodel.equivalence.corpus import CorpusError, CorpusItem, read_corpus
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model
from tests.equivalence.test_reference_read_no_row import (
    LAYER,
    _owner,
    _run,
    _script_results,
    chinook,
    needs_sqlite3,
)

runner = CliRunner()
ONE = "01-customers-genre-1-2024q1.yaml"
ONE_ID = "customers-genre-1-2024q1"


def _corpus(root: Path) -> Path:
    return root / "semantic" / LAYER / "corpus"


def _mark(path: Path) -> None:
    """Write ``expect: empty`` on a corpus item."""
    path.write_text(path.read_text(encoding="utf-8") + "expect: empty\n", encoding="utf-8")


def _mark_all(root: Path) -> None:
    for path in _corpus(root).iterdir():
        if "mode: same_predicate" not in path.read_text(encoding="utf-8"):
            _mark(path)


def _codes(root: Path) -> list[str]:
    return [i.code for s in run_gate(root).stages for i in s.issues]


def _messages(root: Path) -> list[str]:
    return [i.message for s in run_gate(root).stages for i in s.issues]


def _accept(root: Path, url: str) -> harness.RunResult:
    result = _run(root, url)
    harness.write(root, result)
    harness.accept(root, LAYER)
    return result


# --- the outcome ------------------------------------------------------------------------------


def _item(mode: str, expect: str | None = None) -> CorpusItem:
    return CorpusItem(id="x", request={}, reference="SELECT 1", mode=mode, expect=expect)


@pytest.mark.parametrize(
    ("mode", "expect", "outcome", "read", "judged"),
    [
        ("same_rows", None, "pass", True, "pass"),
        ("same_rows", None, "pass", False, "empty"),
        ("same_rows", None, "pass", None, "error"),
        ("same_count", None, "pass", False, "empty"),
        ("same_count", None, "pass", None, "error"),
        ("same_rows", None, "fail", False, "fail"),  # the consumer returned rows: a failure
        ("same_rows", None, "fail", None, "fail"),
        ("same_rows", None, "error", False, "error"),
        ("same_rows", "empty", "pass", False, "pass"),
        ("same_count", "empty", "pass", False, "pass"),
        ("same_rows", "empty", "pass", True, "error"),
        ("same_rows", "empty", "fail", True, "error"),  # whatever the consumer gave
        ("same_rows", "empty", "pass", None, "error"),
        ("same_rows", "empty", "fail", False, "fail"),
        ("same_rows", "empty", "error", True, "error"),
        ("same_predicate", None, "pass", False, "pass"),  # no result is compared
        ("same_predicate", None, "pass", None, "pass"),
        ("same_predicate", None, "fail", False, "fail"),
    ],
)
def test_the_outcome_of_an_item_once_the_run_knows_what_its_reference_read(
    mode: str, expect: str | None, outcome: str, read: bool | None, judged: str
) -> None:
    found = harness.ItemResult("x", mode, outcome, "detail", reference_read=read)
    after = harness._judged(_item(mode, expect), found)
    assert after.outcome == judged and after.reference_read is read
    if judged == outcome:
        assert after == found
    elif judged == "empty":
        assert after.detail == "detail; the reference read no row"
    else:
        assert after.detail in (harness.NOT_TOLD, harness.EXPECTED_EMPTY)


def test_an_empty_item_is_no_pass_in_any_rule_of_the_verdict() -> None:
    """It does not count towards the share and stays among the items the share is taken over;
    it is unexplained without a finding or a known gap; ``counts`` holds it."""
    result = harness.RunResult("layer", "consumer", "", "", "", threshold=0.5)
    result.items = [
        harness.ItemResult("a", "same_rows", "pass", reference_read=True),
        harness.ItemResult("b", "same_rows", "empty", reference_read=False),
    ]
    assert result.share() == 0.5 and result.unexplained() == ["b"] and not result.proven()
    assert result.counts()["all"] == {"pass": 1, "fail": 0, "error": 0, "empty": 1}
    result.items[1] = harness.ItemResult(
        "b", "same_rows", "empty", reference_read=False, finding="F-0001"
    )
    assert result.share() == 0.5 and result.unexplained() == [] and result.proven()
    result.items[1] = harness.ItemResult(
        "b", "same_rows", "empty", reference_read=False, known_gap=True
    )
    assert result.share() == 1.0 and result.proven()


def test_one_item_about_a_period_without_rows_stops_the_proof(tmp_path: Path) -> None:
    root, url = chinook(tmp_path, year=None)
    path = _corpus(root) / ONE
    path.write_text(path.read_text(encoding="utf-8").replace("'2024-", "'1990-"), encoding="utf-8")
    result = _run(root, url)
    assert result.empty() == [ONE_ID] == result.unexplained() == result.regressions
    assert result.share() == round(30 / 31, 6) and not result.proven()
    assert result.summary()["items"][ONE_ID] == {
        "mode": "same_rows",
        "outcome": "empty",
        "reference_read": False,
    }


def test_a_known_gap_explains_an_empty_item(tmp_path: Path) -> None:
    root, url = chinook(tmp_path, year=None)
    path = _corpus(root) / ONE
    moved = path.read_text(encoding="utf-8").replace("'2024-", "'1990-")
    path.write_text(moved + "known_gap: The seed holds no row of that year.\n", encoding="utf-8")
    (root / harness.ACCEPTED).unlink()  # no run before this one: nothing regresses
    result = _run(root, url)
    assert result.empty() == [ONE_ID] and result.unexplained() == [] and result.proven()


# --- expect: empty ----------------------------------------------------------------------------


def test_a_marked_item_passes_when_both_sides_are_empty(tmp_path: Path) -> None:
    root, url = chinook(tmp_path, year=None)
    path = _corpus(root) / ONE
    path.write_text(path.read_text(encoding="utf-8").replace("'2024-", "'1990-"), encoding="utf-8")
    _mark(path)
    result = _run(root, url)
    found = next(i for i in result.items if i.id == ONE_ID)
    assert (found.outcome, found.reference_read, found.expect) == ("pass", False, "empty")
    assert result.empty() == [] and result.proven() and result.share() == 1.0
    assert result.summary()["items"][ONE_ID] == {
        "mode": "same_rows",
        "outcome": "pass",
        "reference_read": False,
        "expect": "empty",
    }
    # an item without the mark records none: its entry is as it was before the key
    other = next(v for k, v in result.summary()["items"].items() if k != ONE_ID)
    assert "expect" not in other


def test_a_marked_item_whose_reference_reads_a_row_is_an_error(tmp_path: Path) -> None:
    root, url = chinook(tmp_path, year=None)
    _mark(_corpus(root) / ONE)
    result = _run(root, url)
    found = next(i for i in result.items if i.id == ONE_ID)
    assert (found.outcome, found.detail) == ("error", harness.EXPECTED_EMPTY)
    assert found.reference_read is True and not result.proven()
    assert result.unexplained() == [ONE_ID]


def test_a_marked_item_fails_when_the_consumer_returns_rows(tmp_path: Path) -> None:
    """The request asks for 2024 and the reference reads 1990: the consumer returns rows, the
    reference none. Marked or not, the item fails; it is not empty."""
    root, url = chinook(tmp_path, year=None)
    path = _corpus(root) / ONE
    text = path.read_text(encoding="utf-8")
    request, reference = text.split("reference:", 1)
    path.write_text(request + "reference:" + reference.replace("'2024-", "'1990-"), "utf-8")
    plain = next(i for i in _run(root, url).items if i.id == ONE_ID)
    assert (plain.outcome, plain.reference_read) == ("fail", False)
    _mark(path)
    marked = next(i for i in _run(root, url).items if i.id == ONE_ID)
    assert (marked.outcome, marked.reference_read) == ("fail", False)


def test_a_corpus_of_marked_items_is_proven_and_tests_nothing(tmp_path: Path) -> None:
    """Every item that compares results is marked on the moved corpus: each passes, and none
    tests an element. The run is proven; the gate asks for a reason for each element that only
    such items use (D-023)."""
    root, url = chinook(tmp_path)
    _mark_all(root)
    plain_root, plain_url = chinook(tmp_path / "plain")
    plain = _run(plain_root, plain_url).summary()
    result = _accept(root, url)
    summary = result.summary()
    assert result.proven() and summary["counts"]["all"] == {"pass": 31, "fail": 0, "error": 0}
    # what is tested is what the two same_predicate items use, as without the marks
    assert summary["coverage"]["tested"] == plain["coverage"]["tested"]
    assert len(summary["coverage"]["tested"]) == 12
    codes = _codes(root)
    assert codes and set(codes) == {"missing_reason"}
    assert any("measure 'customers_active'" in m for m in _messages(root))


def test_the_report_and_the_command_name_the_empty_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, url = chinook(tmp_path, year=None)
    path = _corpus(root) / ONE
    path.write_text(path.read_text(encoding="utf-8").replace("'2024-", "'1990-"), encoding="utf-8")
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", url)
    args = ["equivalence", "run", "--root", str(root), "--layer", LAYER, "--date", "2026-12-23"]
    done = runner.invoke(app, args)
    assert done.exit_code == 1, done.output
    lines = done.output.splitlines()
    assert lines[0] == f"{LAYER}: 30 pass, 0 fail, 0 error, 1 empty of 31"
    assert f"references that read no row: 1 of 31 items ({ONE_ID})" in lines
    assert any(line.startswith(f"empty, not a pass (D-043): {ONE_ID}; ") for line in lines)
    report = (root / "generated" / f"equivalence-{LAYER}.md").read_text(encoding="utf-8")
    assert f"Empty items: {ONE_ID}\n" in report
    assert f"| {ONE_ID} | same_rows | empty | 0 vs 0 rows; the reference read no row |  |" in report


@needs_sqlite3
def test_the_script_gives_the_outcomes_the_local_run_gives(tmp_path: Path) -> None:
    """The moved corpus with one item marked: the path the owner runs agrees item by item."""
    root, url = chinook(tmp_path)
    _mark(_corpus(root) / ONE)
    owner = _owner(root, _script_results(root, url, tmp_path))
    local = _run(root, url)
    assert owner.summary() == local.summary()
    assert len(owner.empty()) == 28
    assert next(i for i in owner.items if i.id == ONE_ID).outcome == "pass"


# --- the corpus item --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("mode: same_rows", "mode: same_rows\nexpect: nothing", "expect 'nothing' is not one of"),
        ("mode: same_rows", "mode: same_predicate\nexpect: empty", "compares none (D-043)"),
    ],
)
def test_a_mark_that_is_not_in_the_vocabulary_or_on_a_mode_that_compares_nothing_is_refused(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    root, _ = chinook(tmp_path, year=None)
    path = _corpus(root) / ONE
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(CorpusError, match=r"01-customers-genre-1-2024q1\.yaml") as error:
        read_corpus(_corpus(root))
    assert message in str(error.value)


def test_the_mark_is_part_of_what_a_run_proved(tmp_path: Path) -> None:
    """The ``corpus`` part of the fingerprint covers the mark, and an item without it hashes as
    before the key: the accepted run of the example still matches its files (D-027)."""
    root, _ = chinook(tmp_path, year=None)
    model = load_model(root)
    before = prints.fingerprint(root, model, LAYER)
    kept = json.loads((root / harness.ACCEPTED).read_text(encoding="utf-8"))
    assert before == kept["layers"][LAYER]["fingerprint"]
    _mark(_corpus(root) / ONE)
    after = prints.fingerprint(root, load_model(root), LAYER)
    assert prints.differing(before, after) == ["corpus"]
    assert "stale_accepted" in _codes(root)


# --- the gate ---------------------------------------------------------------------------------


def _row(mode: str, outcome: str, read: bool | None, expect: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"mode": mode, "outcome": outcome}
    if read is not None:
        out["reference_read"] = read
    if expect is not None:
        out["expect"] = expect
    return out


@pytest.mark.parametrize(
    ("row", "said"),
    [
        (_row("same_rows", "pass", True), None),
        (_row("same_rows", "pass", None), None),  # no_reference_read says this one
        (_row("same_rows", "pass", False), "is a pass, and its reference read no row"),
        (_row("same_count", "pass", False), "is a pass, and its reference read no row"),
        (_row("same_predicate", "pass", False), None),
        (_row("same_rows", "empty", False), None),
        (_row("same_rows", "empty", True), "is empty, and it is not an item"),
        (_row("same_rows", "empty", None), "is empty, and it is not an item"),
        (_row("same_predicate", "empty", False), "is empty, and it is not an item"),
        (_row("same_rows", "empty", False, "empty"), "is empty, and it is not an item"),
        (_row("same_rows", "pass", False, "empty"), None),
        (_row("same_rows", "pass", True, "empty"), "is a pass by expect: empty"),
        (_row("same_rows", "pass", None, "empty"), "is a pass by expect: empty"),
        (_row("same_rows", "fail", False), None),
        (_row("same_rows", "error", None, "empty"), None),
    ],
)
def test_an_outcome_that_its_own_record_does_not_give(
    row: dict[str, Any], said: str | None
) -> None:
    found = harness.outcome_disagreements({"items": {"x": row}}, None)
    assert found == [] if said is None else len(found) == 1 and said in found[0]


def test_a_recorded_mark_is_the_mark_of_the_corpus_item() -> None:
    marked = [_item("same_rows", "empty")]
    plain = [_item("same_rows")]
    run = {"items": {"x": _row("same_rows", "pass", False, "empty")}}
    assert harness.outcome_disagreements(run, marked) == []
    found = harness.outcome_disagreements(run, plain)
    assert found == ["item x records expect 'empty', and the corpus item says None"]
    run = {"items": {"x": _row("same_rows", "pass", True)}}
    found = harness.outcome_disagreements(run, marked)
    assert found == ["item x records expect None, and the corpus item says 'empty'"]


def test_a_run_accepted_before_the_rule_with_a_pass_on_no_row_fails_the_gate(
    tmp_path: Path,
) -> None:
    """What a version between the record and the rule accepted for the moved corpus: every
    item a pass, with ``reference_read: false`` beside it."""
    root, url = chinook(tmp_path)
    result = _accept(root, url)
    path = root / harness.ACCEPTED
    data = json.loads(path.read_text(encoding="utf-8"))
    run = data["layers"][LAYER]
    for row in run["items"].values():
        row["outcome"] = "pass"
    old = harness.RunResult(LAYER, "", "", "", "", threshold=run["threshold"])
    old.items = [harness.ItemResult(i.id, i.mode, "pass") for i in result.items]
    run.update(counts=old.counts(), share=old.share(), proven=True, unexplained=[])
    path.write_text(json.dumps(data), encoding="utf-8")
    assert harness.disagreements({**run, "items": {}}, LAYER, run["threshold"], None)
    codes = _codes(root)
    assert len(codes) == 29 and set(codes) == {"inconsistent_accepted"}
    assert all("is a pass, and its reference read no row" in m for m in _messages(root))


def test_an_accepted_run_made_before_the_record_is_run_and_accepted_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The accepted run of a released version says of no item whether its reference read a
    row. The gate names the layer, ``fact migrate`` says what to do, and a new run and accept
    settle it."""
    root, url = chinook(tmp_path, year=None)
    path = root / harness.ACCEPTED
    data = json.loads(path.read_text(encoding="utf-8"))
    run = data["layers"][LAYER]
    for row in run["items"].values():
        del row["reference_read"]
    del run["coverage"]["tested_by_no_row_only"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _codes(root) == ["no_reference_read"]
    message = _messages(root)[0]
    assert "for 29 passing items (customers-active-by-country-2024, " in message
    assert message.endswith(", ...) (D-043)")
    assert migrate.report(root).reread == (LAYER,)
    out = runner.invoke(app, ["migrate", "--root", str(root)]).output
    assert f"accept again (D-043): layer {LAYER} is reviewed" in out
    _accept(root, url)
    assert _codes(root) == [] and migrate.report(root).reread == ()


def test_a_draft_layer_needs_no_such_record(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path, year=None)
    path = root / harness.ACCEPTED
    data = json.loads(path.read_text(encoding="utf-8"))
    for row in data["layers"][LAYER]["items"].values():
        del row["reference_read"]
    path.write_text(json.dumps(data), encoding="utf-8")
    layer = root / "semantic" / LAYER / "layer.yaml"
    text = layer.read_text(encoding="utf-8")
    assert "status: reviewed" in text
    layer.write_text(text.replace("status: reviewed", "status: draft"), encoding="utf-8")
    assert "no_reference_read" not in _codes(root)
    assert migrate.report(root).reread == ()
