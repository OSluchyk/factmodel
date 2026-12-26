"""``fact status`` does not count a field as measured by a ``null_rate`` record that counts
nothing (D-070).

``fact probe intake`` refuses such a result. A record written by hand, or taken in by an older
version, is read by the same rule: the field is ``not run``, and the line says why.
"""

from pathlib import Path

import pytest

from factmodel.model.loader import load_model
from factmodel.probes.build import null_rate_contradiction
from tests.test_status_join_counts_that_contradict import ROOT, _chinook, _status, _swap

NAME = "evidence/probes/null-rate-genre-name@2026-10-23.yaml"
WHY = "    not run: field genre.Name (the counts of its record contradict each other)\n"
# the committed record: row_count 8, non_null 8, null_rate 0.0


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("non_null: 8", "non_null: 9"),
        ("non_null: 8", "non_null: 7.5"),
        ("row_count: 8", "row_count: 7"),
        ("row_count: 8", "row_count: 0"),
        ("row_count: 8", "row_count: 8.5"),
    ],
)
def test_a_field_whose_record_contradicts_itself_is_not_run(
    tmp_path: Path, old: str, new: str
) -> None:
    root = _chinook(tmp_path)
    assert "measured 19," in _status(root)
    _swap(root, NAME, old, new)
    after = _status(root)
    assert "measured 18," in after and "not run 1," in after
    assert "read no row 0, out of range 0," in after
    assert WHY in after
    assert "take in the results for 1 elements of layer customer-purchases" in after


def test_an_inferred_record_is_read_by_the_same_rule(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _swap(root, NAME, "status: confirmed", "status: inferred")
    assert "measured 18, inferred only 1," in _status(root)
    _swap(root, NAME, "non_null: 8", "non_null: 9")
    after = _status(root)
    assert "measured 18, inferred only 0," in after and "not run 1," in after
    assert WHY in after


def test_a_record_that_contradicts_itself_is_not_judged_by_its_bound(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    probe = "probes/null-rate-genre-name.yaml"
    text = (root / probe).read_text(encoding="utf-8")
    bound = "expected:\n  null_rate:\n    max: 0.1\n"
    (root / probe).write_text(text + bound, encoding="utf-8")
    # the record belongs to the query without the bound: read it as one that names no query
    record = (root / NAME).read_text(encoding="utf-8").splitlines(keepends=True)
    lines = [line for line in record if "probe_fingerprint" not in line]
    (root / NAME).write_text("".join(lines), encoding="utf-8")
    _swap(root, NAME, "non_null: 8", "non_null: 0.5")
    _swap(root, NAME, "null_rate: 0.0", "null_rate: 0.9375")
    after = _status(root)
    assert "out of range 0," in after and WHY in after


@pytest.mark.parametrize("non_null", [0, 5])
def test_a_field_with_missing_values_stays_measured(tmp_path: Path, non_null: int) -> None:
    root = _chinook(tmp_path)
    _swap(root, NAME, "non_null: 8", f"non_null: {non_null}")
    after = _status(root)
    assert "measured 19," in after and "contradict" not in after


def test_the_committed_examples_hold_no_such_record() -> None:
    read = 0
    for name in ("chinook", "qcew", "tpch"):
        model = load_model(ROOT / "examples" / name)
        for record in model.evidence.values():
            probe = model.probes.get(record.probe or "")
            if probe is not None and probe.probe_kind == "null_rate" and record.measurement:
                read += 1
                assert null_rate_contradiction(dict(record.measurement)) is None, record.id
    assert read > 60
