"""``fact status``: what of each layer rests on a measurement, one class per element.

The model is the hard case ``layer-minimal`` on SQLite: a layer over ``employment`` and
``areas`` with one join, a field concept and one measure. Probes are generated, results are
taken in through ``fact probe intake``, and the class of every element is read back.
"""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.model.loader import load_model
from factmodel.status import CLASSES, LayerMeasure, status
from tests.equivalence import test_harness as toy
from tests.gate.test_layers import _edit

runner = CliRunner()
LAYER = "semantic/employment/layer.yaml"
ENTITY = "physical/entities/employment.yaml"
NESTED = """- name: detail
  type: STRUCT
  nullable: true
  meaning: Details of the row.
- name: code
  path: detail.code
  type: TEXT
  nullable: true
  meaning: A detail code.
"""
# every element of the layer as the hard case writes it
ELEMENTS = {
    ("field", "employment.area_code"),
    ("field", "areas.area_code"),
    ("field", "employment.employment"),
    ("field", "employment.industry_code"),
    ("field", "employment.year"),
    ("key", "areas(area_code)"),
    ("join", "employment.in-area"),
}


def _cli(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _model(tmp_path: Path, reviewed: bool = True) -> Path:
    root, _ = toy._model(tmp_path)
    if reviewed:
        _edit(root, "status: draft", "status: reviewed", LAYER)
    return root


def _generate(root: Path) -> None:
    _cli("probe", "generate", "--root", str(root))


def _intake(root: Path, results: dict[str, dict[str, int]], quality: str, day: str) -> None:
    header = {
        "source": "stats-db",
        "pin": f"sqlite:stats@{day}",
        "environment": "local",
        "data_quality": quality,
        "ran_on": day,
    }
    lines = [header, *({"probe": k, "measurement": v} for k, v in results.items())]
    path = root.parent / f"results-{quality}-{day}.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    _cli("probe", "intake", str(path), "--root", str(root))


def _layer(root: Path) -> LayerMeasure:
    (layer,) = status(root).layers
    return layer


def _classes(root: Path) -> dict[tuple[str, str], str]:
    return {(e.kind, e.id): e.measure for e in _layer(root).elements}


def _nested(root: Path) -> None:
    """A field concept on a nested field of employment."""
    path = root / ENTITY
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("relationships:\n", NESTED + "relationships:\n"), encoding="utf-8")
    concept = (
        "- id: detail\n  meaning: The detail code of a row.\n  field: employment.detail.code\n"
    )
    _edit(root, "measures:\n", f"{concept}measures:\n", LAYER)


def _all_classes(root: Path) -> None:
    """One element in each class: measured, inferred only, out of range, not run and no
    probe applies."""
    _nested(root)
    _generate(root)
    representative = {
        "key-duplicates-areas": {"duplicate_keys": 0},
        "join-match-employment-in-area": {"source_rows": 5, "orphans_left": 2, "orphans_right": 0},
        "fan-out-employment-in-area": {"max_fan_out": 1},
    }
    _intake(root, representative, "representative", "2026-12-01")
    _intake(
        root,
        {"null-rate-employment-year": {"row_count": 5, "non_null": 5}},
        "synthetic",
        "2026-12-01",
    )


def test_each_element_is_in_its_class(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _all_classes(root)
    got = _classes(root)
    assert got.pop(("key", "areas(area_code)")) == "measured"
    assert got.pop(("field", "employment.year")) == "inferred only"
    assert got.pop(("join", "employment.in-area")) == "out of range"
    assert got.pop(("field", "employment.detail.code")) == "no probe applies"
    assert set(got.values()) == {"not run"}
    assert set(got) == ELEMENTS - {
        ("key", "areas(area_code)"),
        ("field", "employment.year"),
        ("join", "employment.in-area"),
    }


def test_every_element_is_listed_once_and_in_one_class(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _all_classes(root)
    layer = _layer(root)
    ids = [(e.kind, e.id) for e in layer.elements]
    assert len(ids) == len(set(ids)) == len(ELEMENTS) + 1
    assert all(e.measure in CLASSES for e in layer.elements)
    assert sum(layer.count(c) for c in CLASSES) == len(ids)
    out = _cli("status", "--root", str(root))
    listed = [line.strip() for line in out.splitlines() if line.startswith("    ")]
    assert len(listed) == len(set(listed)) == len(ids) - layer.count("measured")
    for e in layer.elements:
        shown = [line for line in listed if line.endswith(f": {e.kind} {e.id}")]
        assert shown == ([] if e.measure == "measured" else [f"{e.measure}: {e.kind} {e.id}"])


def test_the_line_and_the_next_action_of_a_layer(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _all_classes(root)
    out = _cli("status", "--root", str(root))
    assert "what of each layer rests on measurement: 1\n" in out
    line = (
        "  employment (reviewed): 8 elements; measured 1, inferred only 1, out of range 1, "
        "not run 4, no probe applies 1; not read 0\n"
    )
    assert line in out
    action = "run fact probe generate and take in the results for 5 elements of layer employment"
    assert f"  - {action}\n" in out


def test_synthetic_evidence_is_measured_only_where_the_model_treats_it_so(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _generate(root)
    _intake(root, {"key-duplicates-areas": {"duplicate_keys": 0}}, "synthetic", "2026-12-01")
    assert _classes(root)[("key", "areas(area_code)")] == "inferred only"
    config = root / "factmodel.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "treat_synthetic_as_representative: true\n",
        encoding="utf-8",
    )
    assert _classes(root)[("key", "areas(area_code)")] == "inferred only"  # read as inferred
    _intake(root, {"key-duplicates-areas": {"duplicate_keys": 0}}, "synthetic", "2026-12-02")
    assert _classes(root)[("key", "areas(area_code)")] == "measured"


def test_a_confirmed_record_on_synthetic_data_is_inferred_only(tmp_path: Path) -> None:
    """Written by hand as confirmed, on synthetic rows, in a model that does not treat them as
    representative: the gate passes such a record (docs/guarantees.md), the class does not."""
    root = _model(tmp_path)
    _generate(root)
    record = {
        "id": "ev-by-hand",
        "source": "stats-db",
        "pin": "sqlite:stats@2026-12-01",
        "measurement": {"duplicate_keys": 0},
        "status": "confirmed",
        "read_on": "2026-12-01",
        "probe": "key-duplicates-areas",
        "environment": "local",
        "data_quality": "synthetic",
    }
    (root / "evidence" / "by-hand.yaml").write_text(
        json.dumps({"kind": "evidence", "records": [record]}), encoding="utf-8"
    )
    assert load_model(root).evidence["ev-by-hand"].status == "confirmed"
    assert _classes(root)[("key", "areas(area_code)")] == "inferred only"
    record["data_quality"] = "representative"
    (root / "evidence" / "by-hand.yaml").write_text(
        json.dumps({"kind": "evidence", "records": [record]}), encoding="utf-8"
    )
    assert _classes(root)[("key", "areas(area_code)")] == "measured"


def test_the_newest_record_counts(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _generate(root)
    _intake(root, {"key-duplicates-areas": {"duplicate_keys": 3}}, "representative", "2026-12-01")
    assert _classes(root)[("key", "areas(area_code)")] == "out of range"
    _intake(root, {"key-duplicates-areas": {"duplicate_keys": 0}}, "representative", "2026-12-02")
    assert _classes(root)[("key", "areas(area_code)")] == "measured"
    _intake(root, {"key-duplicates-areas": {"duplicate_keys": 1}}, "representative", "2026-12-03")
    assert _classes(root)[("key", "areas(area_code)")] == "out of range"


def test_a_join_is_measured_only_when_each_of_its_probes_is(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _generate(root)
    match = {
        "join-match-employment-in-area": {"source_rows": 5, "orphans_left": 0, "orphans_right": 0}
    }
    _intake(root, match, "representative", "2026-12-01")
    assert _classes(root)[("join", "employment.in-area")] == "not run"
    _intake(
        root, {"fan-out-employment-in-area": {"max_fan_out": 1}}, "representative", "2026-12-01"
    )
    assert _classes(root)[("join", "employment.in-area")] == "measured"


def test_a_key_that_is_not_the_primary_key_has_no_probe(tmp_path: Path) -> None:
    """``key_duplicates`` tests the primary key; a join to other fields has no key probe."""
    root = _model(tmp_path)
    assert _classes(root)[("key", "areas(area_code)")] == "not run"
    _edit(
        root,
        "  - area_code\n  current_row_rule",
        "  - area_code\n  - area_title\n  current_row_rule",
        "physical/entities/areas.yaml",
    )
    assert _classes(root)[("key", "areas(area_code)")] == "no probe applies"


def test_a_field_read_only_by_a_predicate_is_listed(tmp_path: Path) -> None:
    root = _model(tmp_path)
    concept = (
        "- id: recent\n  meaning: Rows after 2000.\n  predicate: employment.prior_year > 2000\n"
    )
    _edit(root, "measures:\n", f"{concept}measures:\n", LAYER)
    got = _classes(root)
    assert got[("field", "employment.prior_year")] == "not run"
    assert set(got) == ELEMENTS | {("field", "employment.prior_year")}


def test_a_predicate_that_does_not_read_is_not_read(tmp_path: Path) -> None:
    root = _model(tmp_path)
    concept = "- id: broken\n  meaning: Not a condition.\n  predicate: employment.prior_year >\n"
    _edit(root, "measures:\n", f"{concept}measures:\n", LAYER)
    layer = _layer(root)
    assert [u.part for u in layer.unread] == ["concept broken"]
    assert {(e.kind, e.id) for e in layer.elements} == ELEMENTS  # nothing guessed
    out = _cli("status", "--root", str(root))
    assert "    not read: concept broken: " in out and "; not read 1\n" in out


def test_a_nested_field_has_a_probe_where_the_dialect_reads_paths(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _nested(root)
    assert _classes(root)[("field", "employment.detail.code")] == "no probe applies"
    _edit(root, "engine: sqlite", "engine: bigquery", "sources/stats-db.yaml")
    assert _classes(root)[("field", "employment.detail.code")] == "not run"


def test_a_draft_layer_is_counted_and_its_items_are_not_listed(tmp_path: Path) -> None:
    root = _model(tmp_path, reviewed=False)
    out = _cli("status", "--root", str(root))
    assert "  employment (draft): 7 elements; measured 0, inferred only 0, out of range 0, " in out
    assert not [line for line in out.splitlines() if line.startswith("    ")]
    action = "run fact probe generate and take in the results for 7 elements of layer employment"
    assert action in out


def test_a_layer_with_no_corpus_is_read_from_its_own_keys(tmp_path: Path) -> None:
    root = _model(tmp_path)
    for path in (root / "semantic" / "employment" / "corpus").glob("*.yaml"):
        path.unlink()
    (root / "semantic" / "employment" / "corpus").rmdir()
    assert set(_classes(root)) == ELEMENTS


def test_a_model_without_layers_lists_none(tmp_path: Path) -> None:
    root = _model(tmp_path)
    (root / LAYER).unlink()
    assert status(root).layers == []
    assert "what of each layer rests on measurement: 0\n" in _cli("status", "--root", str(root))


@pytest.mark.parametrize(
    "change",
    ["none", "all classes", "broken predicate", "broken current row rule", "broken join"],
)
def test_status_ends_with_exit_0(tmp_path: Path, change: str) -> None:
    root = _model(tmp_path)
    if change == "all classes":
        _all_classes(root)
    elif change == "broken predicate":
        _edit(root, "  field: areas.area_code", "  predicate: areas.area_code IN (", LAYER)
    elif change == "broken current row rule":
        _edit(root, "current_row_rule: null", "current_row_rule: 'year = ('", LAYER)
    elif change == "broken join":
        _edit(
            root,
            "join: employment.area_code = areas.area_code",
            "join: employment.area_code = = areas.area_code",
            ENTITY,
        )
    out = _cli("status", "--root", str(root))
    assert "what of each layer rests on measurement: 1\n" in out
    unread = {
        "none": [],
        "all classes": [],
        "broken predicate": ["concept area"],
        "broken current row rule": ["current row rule of employment"],
        # fact probe generate itself stops on a join it cannot read: nothing is classified
        "broken join": ["fact probe generate"],
    }[change]
    layer = _layer(root)
    assert [u.part for u in layer.unread] == unread
    assert bool(layer.elements) == (change != "broken join")


def test_the_elements_are_those_the_layer_reads(tmp_path: Path) -> None:
    """Every field the trace of the layer's corpus reads that the layer names is listed."""
    from factmodel.equivalence import trace as tracing
    from factmodel.equivalence.corpus import read_corpus

    root = _model(tmp_path)
    model = load_model(root)
    layer = model.layers["employment"]
    traced = set()
    for item in read_corpus(root / "semantic" / "employment" / "corpus"):
        traced |= set(tracing.trace(item.reference, layer, model).fields)
    fields = {e.id for e in _layer(root).elements if e.kind == "field"}
    assert traced and traced <= fields, traced - fields
