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

from factmodel.equivalence import harness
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
