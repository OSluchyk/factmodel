"""``fact status`` does not count a join as measured by a record that counts nothing (D-049).

A ``join_match`` record whose counts contradict each other is rejected by ``fact probe
intake`` and shows no count on its side of the join table of a layer. ``fact status`` reads
it by the same rule: the join is ``not run``, and the line says why.
"""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.core import derived
from factmodel.model.loader import load_model
from factmodel.probes.build import join_contradiction

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()
JOIN = "evidence/probes/join-match-track-to-genre@2026-10-23.yaml"
ROWS = "evidence/probes/row-count-track@2026-10-23.yaml"
WHY = "    not run: join track.to-genre (the counts of its record contradict each other)\n"
# the committed record: source_rows 296, orphans_left 0, orphans_right 0, target_rows 8


def _chinook(tmp_path: Path) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(
        ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out", "expected")
    )
    return root


def _swap(root: Path, file: str, old: str, new: str) -> None:
    path = root / file
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new), encoding="utf-8")


def _status(root: Path) -> str:
    out = runner.invoke(app, ["status", "--root", str(root)])
    assert out.exit_code == 0, out.output
    return out.output


CONTRADICTING = {
    "orphans_right 9 of 8": [(JOIN, "orphans_right: 0", "orphans_right: 9")],
    "orphans_right 3 of 0": [
        (JOIN, "orphans_right: 0", "orphans_right: 3"),
        (JOIN, "target_rows: 8", "target_rows: 0"),
    ],
    "target_rows 8.5": [(JOIN, "target_rows: 8", "target_rows: 8.5")],
    "orphans_left 297 of 296": [(JOIN, "orphans_left: 0", "orphans_left: 297")],
    "source_rows 301 of 300": [(JOIN, "source_rows: 296", "source_rows: 301")],
    "row_count 295 below source_rows": [(ROWS, "row_count: 300", "row_count: 295")],
}


@pytest.mark.parametrize("swaps", CONTRADICTING.values(), ids=CONTRADICTING.keys())
def test_a_join_whose_record_contradicts_itself_is_not_run(
    tmp_path: Path, swaps: list[tuple[str, str, str]]
) -> None:
    root = _chinook(tmp_path)
    before = _status(root)
    assert "measured 19," in before and "not run 0," in before
    for file, old, new in swaps:
        _swap(root, file, old, new)
    after = _status(root)
    assert "measured 18," in after and "not run 1," in after
    assert "out of range 0," in after
    assert WHY in after
    assert "take in the results for 1 elements of layer customer-purchases" in after
    # the join table reads the record by the same rule: a side of it holds no count
    sides = derived.unmatched(load_model(root), "track.to-genre")
    assert sides.source is None or sides.target is None


def test_a_record_that_contradicts_itself_is_not_judged_by_its_bound(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    # more rows without a genre than rows with a key: out of the bound, and no count at all
    _swap(root, JOIN, "orphans_left: 0", "orphans_left: 297")
    after = _status(root)
    assert "out of range 0," in after and WHY in after


def test_a_target_side_that_read_no_row_is_no_contradiction(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _swap(root, JOIN, "target_rows: 8", "target_rows: 0")
    after = _status(root)
    assert "measured 19," in after and "contradict" not in after
    assert derived.unmatched(load_model(root), "track.to-genre").target is None


def test_a_join_record_with_no_row_count_of_its_pin_is_judged_by_its_own_counts(
    tmp_path: Path,
) -> None:
    root = _chinook(tmp_path)
    (root / ROWS).unlink()
    _swap(root, JOIN, "source_rows: 296", "source_rows: 301")
    assert "contradict" not in _status(root)


def test_the_committed_examples_hold_no_such_record() -> None:
    for name in ("chinook", "qcew", "tpch"):
        model = load_model(ROOT / "examples" / name)
        for record in model.evidence.values():
            probe = model.probes.get(record.probe or "")
            if probe is None or probe.probe_kind != "join_match" or not probe.entity:
                continue
            assert derived.contradicts(model, probe.entity, record) is None, record.id


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), -1, 0.5, True], ids=["nan", "inf", "-1", "0.5", "true"]
)
def test_a_value_that_is_no_count_of_rows_contradicts(value: float) -> None:
    why = join_contradiction({"source_rows": 5, "orphans_left": value}, None)
    assert why is not None and "not a whole number of rows" in why


def test_whole_counts_are_compared_and_shown_exactly() -> None:
    big = 2**53
    assert join_contradiction({"orphans_right": big, "target_rows": big}, None) is None
    why = join_contradiction({"orphans_right": big + 1, "target_rows": big}, None)
    assert why == f"orphans_right is {big + 1}, above target_rows, {big}"
