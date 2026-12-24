"""The verdict of an accepted run follows from its items (D-021): the gate computes it again
with the harness's own functions, and a run that says another thing than its items give
proves no layer. Each edit below is made to ``equivalence/accepted.json`` of a copy of the
Chinook example, with the fingerprint untouched."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import read_corpus
from factmodel.equivalence.fingerprint import fingerprint
from factmodel.gate.runner import run_gate
from factmodel.gate.stages import layers as layers_stage
from factmodel.model.loader import load_model

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "chinook"
LAYER = "customer-purchases"
CONSUMER = f"semantic/{LAYER}/consumer.yaml"
CODE = ("layers", "inconsistent_accepted")
Run = dict[str, Any]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    out = tmp_path / "chinook"
    shutil.copytree(EXAMPLE, out)
    assert _codes(out) == []
    return out


def _codes(root: Path) -> list[tuple[str, str]]:
    return [(s.name, i.code) for s in run_gate(root).stages for i in s.issues]


def _messages(root: Path) -> list[str]:
    return [i.message for s in run_gate(root).stages for i in s.issues]


def _change(root: Path, edit: Callable[[Run], None]) -> Run:
    path = root / harness.ACCEPTED
    data = json.loads(path.read_text(encoding="utf-8"))
    run: Run = data["layers"][LAYER]
    edit(run)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return run


def _first(run: Run) -> str:
    return next(k for k, v in sorted(run["items"].items()) if v["mode"] == "same_rows")


def _move(run: Run, item: str, outcome: str) -> None:
    """Give an item another outcome and move its count with it."""
    row = run["items"][item]
    for mode in (row["mode"], "all"):
        run["counts"][mode][row["outcome"]] -= 1
        run["counts"][mode][outcome] += 1
    row["outcome"] = outcome


def _every_item_fails(run: Run) -> None:
    for item in run["items"]:
        _move(run, item, "fail")
    run["share"] = 0.0


def _no_items(run: Run) -> None:
    run["items"], run["counts"] = {}, {}
    del run["share"]


def _counts_alone(run: Run) -> None:
    run["counts"]["all"]["pass"] += 1


def _one_fails_and_the_rest_stands(run: Run) -> None:
    _move(run, _first(run), "fail")


def _one_fails_and_only_proven_stands(run: Run) -> None:
    item = _first(run)
    _move(run, item, "fail")
    run["share"] = round((len(run["items"]) - 1) / len(run["items"]), 6)
    run["unexplained"] = [item]


def _an_item_gone(run: Run) -> None:
    item = _first(run)
    _move(run, item, "fail")
    run["counts"]["same_rows"]["fail"] -= 1
    run["counts"]["all"]["fail"] -= 1
    del run["items"][item]


def _an_item_more(run: Run) -> None:
    run["items"]["not-in-the-corpus"] = {"mode": "same_rows", "outcome": "pass"}
    run["counts"]["same_rows"]["pass"] += 1
    run["counts"]["all"]["pass"] += 1


def _another_mode(run: Run) -> None:
    item = _first(run)
    run["items"][item]["mode"] = "same_predicate"
    run["counts"]["same_rows"]["pass"] -= 1
    run["counts"]["same_predicate"]["pass"] += 1


def _a_lower_threshold(run: Run) -> None:
    run["threshold"] = 0.5


def _share_as_text(run: Run) -> None:
    run["share"] = "1.0"


def _items_a_list(run: Run) -> None:
    run["items"] = []


def _an_outcome_unknown(run: Run) -> None:
    run["items"][_first(run)]["outcome"] = "passed"


EDITS: dict[str, tuple[Callable[[Run], None], str]] = {
    # the two edits of the issue that passed the gate
    "every item fails, proven stays": (_every_item_fails, "proven is true"),
    "no items, no counts, no share, proven stays": (_no_items, "its items lack corpus items"),
    # one key at a time
    "counts alone": (_counts_alone, "counts is not the count of its items"),
    "one item fails, share and proven stay": (_one_fails_and_the_rest_stands, "share is 1.0"),
    "one item fails, only proven stays": (_one_fails_and_only_proven_stands, "proven is true"),
    "an item gone": (_an_item_gone, "its items lack corpus items"),
    "an item the corpus lacks": (_an_item_more, "its items hold items the corpus lacks"),
    "another mode than the corpus": (_another_mode, "give another mode than the corpus"),
    "a lower threshold": (_a_lower_threshold, "threshold is 0.5"),
    "share as text": (_share_as_text, "share is '1.0'"),
    "items a list": (_items_a_list, "its items do not read"),
    "an outcome that is none": (_an_outcome_unknown, "its items do not read"),
}


@pytest.mark.parametrize("edit", EDITS)
def test_a_run_that_contradicts_itself_proves_no_layer(root: Path, edit: str) -> None:
    change, says = EDITS[edit]
    _change(root, change)
    assert set(_codes(root)) == {CODE}
    messages = _messages(root)
    assert any(says in m for m in messages), messages
    assert all(f"the accepted run of {LAYER!r} contradicts itself: " in m for m in messages)


def test_a_run_that_says_not_proven_is_not_accepted_as_before(root: Path) -> None:
    _change(root, lambda run: run.update(proven=False))
    assert _codes(root) == [("layers", "not_accepted")]


@pytest.mark.parametrize("edit", list(EDITS)[:2])
def test_without_the_check_the_word_proven_is_the_whole_proof(
    root: Path, monkeypatch: pytest.MonkeyPatch, edit: str
) -> None:
    monkeypatch.setattr(layers_stage, "_consistent", lambda ctx, layer, issue: iter(()))
    _change(root, EDITS[edit][0])
    assert _codes(root) == []


def test_the_gate_and_the_harness_define_proven_once(root: Path) -> None:
    """What the harness wrote agrees with itself: the examples pass unchanged, and the gate
    reads the verdict from ``RunResult.proven``, not from a rule of its own."""
    model = load_model(root)
    run = _change(root, lambda run: None)
    corpus = harness.read_corpus(root / "semantic" / LAYER / "corpus")
    consumer = model.consumers[model.layers[LAYER].consumer]
    assert harness.disagreements(run, LAYER, harness.threshold_of(consumer), corpus) == []
    calls: list[int] = []
    proven = harness.RunResult.proven

    def counted(self: harness.RunResult) -> bool:
        calls.append(1)
        return proven(self)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(harness.RunResult, "proven", counted)
        assert _codes(root) == []
    assert calls


def test_a_stale_run_is_named_stale_and_not_compared(root: Path) -> None:
    item = next((root / "semantic" / LAYER / "corpus").glob("*.yaml"))
    item.unlink()
    assert _codes(root) == [("layers", "stale_accepted")]


# --- a corpus named by a pin: the gate does not open it --------------------------------------


def _pin(root: Path) -> None:
    """Name the corpus by a pin and give the accepted run the fingerprint of the files now."""
    path = root / CONSUMER
    text = path.read_text(encoding="utf-8")
    assert "  location: corpus\n" in text
    pinned = text.replace("  location: corpus\n", "  location: corpus\n  pin: questions@1\n")
    path.write_text(pinned, encoding="utf-8")
    stamp = fingerprint(root, load_model(root), LAYER)
    _change(root, lambda run: run.update(fingerprint=stamp))
    assert _codes(root) == []


@pytest.mark.parametrize("edit", list(EDITS)[:3])
def test_under_a_pin_a_run_is_compared_with_its_own_items(root: Path, edit: str) -> None:
    _pin(root)
    _change(root, EDITS[edit][0])
    assert set(_codes(root)) == {CODE}


@pytest.mark.parametrize(
    ("edit", "says"),
    [
        (lambda run: run.update(unexplained=["not-an-item"]), "unexplained names an item"),
        (lambda run: run.update(share=0.5), "proven is true"),
        (_a_lower_threshold, "threshold is 0.5"),
    ],
    ids=["unexplained", "share below the threshold", "threshold"],
)
def test_under_a_pin_the_stated_verdict_must_follow_from_what_the_run_states(
    root: Path, edit: Callable[[Run], None], says: str
) -> None:
    _pin(root)
    _change(root, edit)
    assert set(_codes(root)) == {CODE}
    assert any(says in m for m in _messages(root))


def test_under_a_pin_a_failing_item_counted_as_a_known_gap_passes(root: Path) -> None:
    """The limit the guarantees page states: which items carry a known gap or a finding is in
    the corpus, and the gate does not open a corpus named by a pin. Without the pin the same
    run fails."""
    _pin(root)
    _change(root, _one_fails_and_the_rest_stands)
    assert _codes(root) == []
    path = root / CONSUMER
    path.write_text(path.read_text(encoding="utf-8").replace("  pin: questions@1\n", ""))
    stamp = fingerprint(root, load_model(root), LAYER)
    _change(root, lambda run: run.update(fingerprint=stamp))
    assert set(_codes(root)) == {CODE}


def test_a_regression_is_not_computed_again(root: Path) -> None:
    """A regression needs the run before this one, which accepted.json no longer holds: a run
    the harness would call not proven for a regression alone passes with ``proven: true``."""
    run = _change(root, lambda run: None)
    result = harness.RunResult(LAYER, "", "", "", "", threshold=run["threshold"])
    result.items = [
        harness.ItemResult(
            item, row["mode"], row["outcome"], reference_read=row.get("reference_read")
        )
        for item, row in run["items"].items()
    ]
    assert result.proven()
    result.regressions = [_first(run)]
    assert not result.proven()
    assert result.summary()["items"] == run["items"]
    assert _codes(root) == []


# --- coverage: what a passing item uses is computed again (D-023) ---------------------------

CASES = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases"


def _case(tmp_path: Path, name: str, edit: Callable[[Run], None]) -> list[tuple[str, str]]:
    """The codes of a copy of a hard case after an edit to the coverage of its accepted run."""
    out = tmp_path / name
    shutil.copytree(CASES / name, out, ignore=shutil.ignore_patterns("expected"))
    path = out / harness.ACCEPTED
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data["layers"]["employment"]["coverage"])
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return _codes(out)


def test_an_element_added_to_tested_by_hand_does_not_silence_missing_reason(
    tmp_path: Path,
) -> None:
    case = "layer-untested-missing-reason"
    assert _case(tmp_path / "as-kept", case, lambda cov: None) == [("layers", "missing_reason")]
    added = _case(tmp_path / "edited", case, lambda cov: cov["tested"].append("concept area"))
    assert added == [CODE]


def test_an_element_taken_out_of_tested_by_hand_does_not_hide_stale_untested(
    tmp_path: Path,
) -> None:
    case = "layer-untested-stale"
    assert _case(tmp_path / "as-kept", case, lambda cov: None) == [("layers", "stale_untested")]
    label = "measure (weak) employment"
    assert _case(tmp_path / "edited", case, lambda cov: cov["tested"].remove(label)) == [CODE]


def _coverage(edit: Callable[[Run], None]) -> Callable[[Run], None]:
    return lambda run: edit(run["coverage"])


def _swap(cov: Run) -> None:
    """Move an element from tested to no_passing_item: the counts stay as they were."""
    cov["no_passing_item"].append(cov["tested"].pop())


COVERAGE_EDITS: dict[str, tuple[Callable[[Run], None], str]] = {
    "an element gone from tested": (lambda cov: cov["tested"].pop(), "coverage.tested differs"),
    "an element that is none in tested": (
        lambda cov: cov["tested"].append("concept nothing"),
        "coverage.tested differs",
    ),
    "tested is no list": (lambda cov: cov.update(tested="all"), "coverage.tested differs"),
    "an element moved to no_passing_item": (_swap, "coverage.no_passing_item differs"),
    "an element in not_exercised": (
        lambda cov: cov["not_exercised"].append("entity genre"),
        "coverage.not_exercised differs",
    ),
    "an element in not_found_as_written": (
        lambda cov: cov["not_found_as_written"].append("concept period (as written)"),
        "coverage.not_found_as_written differs",
    ),
    "an element in not_evaluated": (
        lambda cov: cov["not_evaluated"].append("concept genre (distinct)"),
        "coverage.not_evaluated differs",
    ),
    "fewer elements": (lambda cov: cov.update(elements=1), "coverage.elements is 1"),
    "fewer exercised": (lambda cov: cov.update(exercised=True), "coverage.exercised is True"),
    "an item the trace cannot read": (
        lambda cov: cov.update(unresolved_items=3),
        "coverage.unresolved_items is 3",
    ),
    "an element tested by no row only": (
        lambda cov: cov["tested_by_no_row_only"].append("entity genre"),
        "coverage.tested_by_no_row_only differs",
    ),
    "tested_by_no_row_only gone": (
        lambda cov: cov.pop("tested_by_no_row_only"),
        "coverage.tested_by_no_row_only differs",
    ),
}


@pytest.mark.parametrize("edit", COVERAGE_EDITS)
def test_coverage_that_its_items_do_not_give_proves_no_layer(root: Path, edit: str) -> None:
    change, says = COVERAGE_EDITS[edit]
    _change(root, _coverage(change))
    assert set(_codes(root)) == {CODE}
    assert any(says in m for m in _messages(root)), _messages(root)


def test_the_order_of_a_coverage_list_is_not_compared(root: Path) -> None:
    _change(root, _coverage(lambda cov: cov["tested"].reverse()))
    assert _codes(root) == []


def test_an_item_whose_reference_read_no_row_must_show_in_the_coverage(root: Path) -> None:
    """``tested_by_no_row_only`` follows from the items: with every item said to have read no
    row, a list left empty contradicts them. Whether a reference read a row is taken as
    written: the gate runs no query."""

    def none_read(run: Run) -> None:
        for row in run["items"].values():
            row["reference_read"] = False

    run = _change(root, none_read)
    # a pass on a reference that read no row contradicts the run before its coverage is read
    assert set(_codes(root)) == {CODE}
    assert all("is a pass, and its reference read no row" in m for m in _messages(root))
    model = load_model(root)
    layer = model.layers[LAYER]
    folder = prints.corpus_folder(root, model, layer)
    assert folder is not None
    corpus = read_corpus(folder)
    found = harness.coverage_disagreements(run, layer, model, corpus)
    assert len(found) == 1 and "coverage.tested_by_no_row_only differs" in found[0]
    run["coverage"]["tested_by_no_row_only"] = run["coverage"]["tested"]
    assert run["coverage"]["tested"]
    assert harness.coverage_disagreements(run, layer, model, corpus) == []


def test_a_run_made_before_the_no_row_record_is_run_and_accepted_again(root: Path) -> None:
    """Such a run says what its items give, and holds no list of elements tested by no row
    only: nothing in it is inconsistent. The gate asks for it again, since its passes do not
    say whether a reference read a row (D-043)."""

    def older(run: Run) -> None:
        del run["coverage"]["tested_by_no_row_only"]
        for row in run["items"].values():
            row.pop("reference_read", None)

    _change(root, older)
    assert _codes(root) == [("layers", "no_reference_read")]
    assert "does not say whether the reference read a row for" in _messages(root)[0]


def test_without_the_check_coverage_is_taken_as_written(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(harness, "coverage_disagreements", lambda run, layer, model, corpus: [])
    _change(root, _coverage(COVERAGE_EDITS["an element that is none in tested"][0]))
    assert _codes(root) == []


def test_the_gate_and_the_harness_define_coverage_once(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate computes coverage with ``tracing.coverage``, as the harness does, and what the
    harness wrote for the example agrees with it."""
    model = load_model(root)
    run = _change(root, lambda run: None)
    corpus = harness.read_corpus(root / "semantic" / LAYER / "corpus")
    assert harness.coverage_disagreements(run, model.layers[LAYER], model, corpus) == []
    calls: list[int] = []
    coverage = tracing.coverage

    def counted(*args: Any, **kwargs: Any) -> tracing.Coverage:
        calls.append(1)
        return coverage(*args, **kwargs)

    monkeypatch.setattr(tracing, "coverage", counted)
    assert _codes(root) == []
    assert calls


def test_under_a_pin_coverage_is_taken_as_written(root: Path) -> None:
    """The limit the guarantees page states: coverage is computed from the references, and
    the gate does not open a corpus named by a pin. Without the pin the same run fails."""
    _pin(root)
    _change(root, _coverage(lambda cov: cov["tested"].append("concept nothing")))
    assert _codes(root) == []
    path = root / CONSUMER
    path.write_text(path.read_text(encoding="utf-8").replace("  pin: questions@1\n", ""))
    stamp = fingerprint(root, load_model(root), LAYER)
    _change(root, lambda run: run.update(fingerprint=stamp))
    assert _codes(root) == [CODE]


# --- the message names what differs, and both causes --------------------------------------------


def _said(root: Path) -> str:
    (message,) = _messages(root)
    return message


def test_one_label_added_to_tested_prints_that_label_only(root: Path) -> None:
    before = _change(root, _coverage(lambda cov: cov["tested"].append("concept nothing")))
    assert len(before["coverage"]["tested"]) > 10
    assert _said(root) == (
        f"the accepted run of {LAYER!r} contradicts itself: coverage.tested differs from what "
        "its items give: the file holds concept nothing, which its items do not give"
    )


def test_one_label_removed_from_tested_prints_that_label_only(root: Path) -> None:
    gone: list[str] = []
    _change(root, _coverage(lambda cov: gone.append(cov["tested"].pop(0))))
    assert _said(root) == (
        f"the accepted run of {LAYER!r} contradicts itself: coverage.tested differs from what "
        f"its items give: its items give {gone[0]}, which the file does not hold"
    )


def test_a_label_added_and_a_label_removed_are_both_named(root: Path) -> None:
    gone: list[str] = []

    def edit(cov: Run) -> None:
        gone.append(cov["tested"].pop(0))
        cov["tested"].append("concept nothing")

    _change(root, _coverage(edit))
    assert _said(root).endswith(
        "coverage.tested differs from what its items give: the file holds concept nothing, "
        f"which its items do not give; its items give {gone[0]}, which the file does not hold"
    )


def test_a_label_listed_twice_is_named_once(root: Path) -> None:
    twice: list[str] = []
    _change(
        root,
        _coverage(lambda cov: twice.append(cov["tested"][0]) or cov["tested"].append(twice[0])),
    )
    assert _said(root).endswith(f": the file holds {twice[0]}, which its items do not give")


@pytest.mark.parametrize(
    ("edit", "says"),
    [
        (lambda cov: cov.update(tested="all"), "the file holds 'all', which is no list"),
        (lambda cov: cov.pop("tested"), "the file holds no such list"),
        (
            lambda cov: cov["not_evaluated"].append("concept genre (distinct)"),
            "coverage.not_evaluated differs from what its items give: the file holds "
            "concept genre (distinct), which its items do not give",
        ),
    ],
)
def test_a_list_that_is_none_or_holds_other_text_is_said(
    root: Path, edit: Callable[[Run], None], says: str
) -> None:
    _change(root, _coverage(edit))
    assert _said(root).endswith(says)


def test_the_fix_names_a_run_accepted_with_another_version(root: Path) -> None:
    """The same failure comes with no edit by hand, after an upgrade whose trace reads a
    reference another way: the fix line names that cause before the edit by hand."""
    _change(root, _coverage(lambda cov: cov["tested"].pop()))
    (fix,) = [i.hint for s in run_gate(root).stages for i in s.issues]
    assert "another version of FactModel" in fix
    assert fix.index("another version") < fix.index("edited by hand")
    assert fix.startswith("run fact equivalence run and fact equivalence accept again")
