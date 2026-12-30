"""``fact status``: what of each layer rests on a measurement, one class per element.

The model is the hard case ``layer-minimal`` on SQLite: a layer over ``employment`` and
``areas`` with one join, a field concept and one measure. Probes are generated, results are
taken in through ``fact probe intake``, and the class of every element is read back.
"""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel import probes as probes_module
from factmodel.cli import app
from factmodel.model import uses
from factmodel.model.loader import load_model
from factmodel.status import CLASSES, LayerMeasure, status
from tests.equivalence import test_harness as toy
from tests.gate.test_layers import _edit

runner = CliRunner()
LAYER = "semantic/employment/layer.yaml"
ENTITY = "physical/entities/employment.yaml"
PARENT_IN_A_COLUMN = "join: industries.parent_code = industries.industry_code\n"
COMPUTED_PARENT = (
    "join: substr(industries.industry_code, 1, 2) = industries.industry_code "
    "AND length(industries.industry_code) > 2\n"
)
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
        "  employment (reviewed): 8 elements; measured 1, inferred only 1, read no row 0, "
        "out of range 1, not run 4, no probe applies 1; not read 0\n"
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
    line = "  employment (draft): 7 elements; measured 0, inferred only 0, read no row 0, "
    assert line in out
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
    [
        "none",
        "all classes",
        "broken predicate",
        "broken current row rule",
        "broken join",
        "join that does not tokenize",
    ],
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
    elif change == "join that does not tokenize":
        _edit(
            root,
            "join: employment.area_code = areas.area_code",
            'join: "employment.area_code = areas.area_code AND areas.area_code <> \'x"',
            ENTITY,
        )
    out = _cli("status", "--root", str(root))
    assert "what of each layer rests on measurement: 1\n" in out
    unread = {
        "none": [],
        "all classes": [],
        "broken predicate": ["concept area"],
        "broken current row rule": ["current row rule of employment"],
        # fact probe generate skips a join it cannot read: the join and its key are not read,
        # and the rest of the layer is classified (in 0.6.0 nothing was)
        "broken join": ["join employment.in-area"],
        "join that does not tokenize": ["join employment.in-area"],
    }[change]
    layer = _layer(root)
    assert [u.part for u in layer.unread] == unread
    kinds = {e.kind for e in layer.elements}
    assert kinds == ({"field"} if "join" in change else {"field", "key", "join"})


def test_a_stop_of_fact_probe_generate_is_said_and_status_ends_with_exit_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever stops the generator inside status is one line per layer, never a traceback."""
    from factmodel import probes as probes_module

    def stop(*_: object, **__: object) -> None:
        raise ValueError("a text the generator cannot read")

    root = _model(tmp_path)
    monkeypatch.setattr(probes_module, "generate", stop)
    out = _cli("status", "--root", str(root))
    assert "not read: fact probe generate: stops: a text the generator cannot read" in out
    assert [u.part for u in _layer(root).unread] == ["fact probe generate"]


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


# --- what else a layer rests on, probes written by hand, texts that do not read

ROLLUP = {
    "parents_compared": 3,
    "exact": 3,
    "within_rounding": 0,
    "beyond": 0,
    "parents_with_suppressed_child": 0,
    "suppressed_parents_disclosed_children": 0,
}
RULE = "prior_year IS NULL"


def _records(root: Path, name: str, records: list[dict[str, object]]) -> None:
    (root / "evidence" / f"{name}.yaml").write_text(
        json.dumps({"kind": "evidence", "records": records}), encoding="utf-8"
    )


def _record(rid: str, probe: str, measurement: dict[str, int], day: str, **extra: str) -> dict:
    return {
        "id": rid,
        "source": "stats-db",
        "pin": f"sqlite:stats@{day}",
        "measurement": measurement,
        "status": "confirmed",
        "read_on": day,
        "probe": probe,
        "environment": "local",
        "data_quality": "representative",
        **extra,
    }


def computed_parent(root: Path) -> None:
    """The industries get a hierarchy whose parent code is computed from the code, so a rollup
    over it has a probe. In the hard case the parent code is a column of its own."""
    path = root / "physical" / "entities" / "industries.yaml"
    text = path.read_text(encoding="utf-8")
    if PARENT_IN_A_COLUMN in text:
        path.write_text(text.replace(PARENT_IN_A_COLUMN, COMPUTED_PARENT), encoding="utf-8")


def _rollup(root: Path, measure: str = "employment") -> None:
    computed_parent(root)
    rollup = "  rollups:\n  - {hierarchy: industries.parent, field: industry_code}\n"
    text = (root / LAYER).read_text(encoding="utf-8")
    if measure == "employment":
        _edit(root, "  suppressed: not_applicable\n", "  suppressed: not_applicable\n" + rollup)
        return
    block = text[text.index("- id: employment\n") : text.index("hazards: [H-0001]\nhazards:")]
    again = block.replace("- id: employment\n", f"- id: {measure}\n")
    _edit(
        root,
        "hazards: [H-0001]\nhazards:",
        f"hazards: [H-0001]\n{again}hazards: [H-0001]\nhazards:",
    )


def _rule(root: Path, text: str = RULE) -> None:
    rule = f"current_row_rule: {json.dumps(text)}"
    _edit(root, "- entity: employment\n  current_row_rule: null", f"- entity: employment\n  {rule}")
    _edit(root, "  current_row_rule: null\nevidence:", f"  {rule}\nevidence:", ENTITY)


# --- what a layer reads (review breaks M1, M2, M4, M19)


def test_a_field_read_only_by_a_rollup_is_read_as_the_rollup_reads_it(tmp_path: Path) -> None:
    """The gate asks a rollup field to be a grain field; read before the gate, a rollup field
    outside the grain is still read, by the rollup alone."""
    root = _model(tmp_path)
    _edit(
        root,
        "  suppressed: not_applicable\n",
        "  suppressed: not_applicable\n  rollups:\n  - {hierarchy: industries.parent, "
        "field: prior_year}\n",
    )
    model = load_model(root)
    read = uses.read(model.layers["employment"], model.entities)
    assert [u.kind for u in read.uses if u.address == "prior_year"] == ["measure rollup"]
    assert _classes(root)[("field", "employment.prior_year")] == "not run"


def test_a_field_read_only_by_a_values_table_is_listed(tmp_path: Path) -> None:
    root = _model(tmp_path)
    table = "  values_table: {entity: areas, columns: [area_code, area_title]}\n"
    _edit(root, "  field: areas.area_code\n", table)
    assert _classes(root)[("field", "areas.area_title")] == "not run"


def test_a_field_read_only_as_the_time_of_a_measure_is_listed(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(root, "time: {field: employment.year", "time: {field: employment.prior_year")
    assert _classes(root)[("field", "employment.prior_year")] == "not run"


def test_a_column_a_rule_names_with_another_entity_is_that_entitys(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(
        root,
        "- entity: areas\n  current_row_rule: null",
        "- entity: areas\n  current_row_rule: employment.prior_year IS NULL",
    )
    model = load_model(root)
    read = uses.read(model.layers["employment"], model.entities)
    rule = [u.field for u in read.uses if u.kind == "current row rule"]
    assert rule == ["employment.prior_year"]


# --- how a class is found (M10, M11, M13, M14, M20, M22)


def test_a_retracted_record_is_never_the_newest(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _generate(root)
    probe = "key-duplicates-areas"
    good = _record("ev-good", probe, {"duplicate_keys": 0}, "2026-12-01")
    bad = _record(
        "ev-bad",
        probe,
        {"duplicate_keys": 4},
        "2026-12-02",
        status="retracted",
        named_error="read on the wrong copy",
        superseded_by="ev-good",
    )
    _records(root, "two", [good, bad])
    assert _classes(root)[("key", "areas(area_code)")] == "measured"


def test_the_range_of_the_models_own_probe_file_counts(tmp_path: Path) -> None:
    """A probe of the model is read as the file says, not as generate would write it."""
    root = _model(tmp_path)
    _generate(root)
    path = root / "probes" / "key-duplicates-areas.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("max: 0", "max: 5"))
    _intake(root, {"key-duplicates-areas": {"duplicate_keys": 3}}, "representative", "2026-12-01")
    assert _classes(root)[("key", "areas(area_code)")] == "measured"


def test_out_of_range_wins_over_not_run(tmp_path: Path) -> None:
    """A join has two probes: one out of range and one with no record is out of range."""
    root = _model(tmp_path)
    _generate(root)
    match = {"source_rows": 5, "orphans_left": 2, "orphans_right": 0}
    _intake(root, {"join-match-employment-in-area": match}, "representative", "2026-12-01")
    assert _classes(root)[("join", "employment.in-area")] == "out of range"


def test_the_key_two_joins_reach_is_one_element(tmp_path: Path) -> None:
    """Two joins to the same target key (a second path, which the gate stops) list it once."""
    root = _model(tmp_path)
    again = (
        "- key: in-area-again\n  to: areas\n  join: employment.area_code = areas.area_code\n"
        "  meaning: The same area.\n  mechanism: inferred_join\n  cardinality: many_to_one\n"
        "  evidence:\n  - ev-confirmed\n"
    )
    _edit(root, "relationships:\n", f"relationships:\n{again}", ENTITY)
    _edit(root, "- employment.in-area\n", "- employment.in-area\n- employment.in-area-again\n")
    ids = [(e.kind, e.id) for e in _layer(root).elements]
    assert ids.count(("key", "areas(area_code)")) == 1
    assert ("join", "employment.in-area-again") in ids


def test_a_target_key_that_is_not_bare_columns_is_not_read(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(
        root,
        "join: employment.area_code = areas.area_code",
        "join: employment.area_code = CAST(areas.area_code AS TEXT)",
        ENTITY,
    )
    layer = _layer(root)
    assert [(u.part, u.reason) for u in layer.unread] == [
        ("target key of join employment.in-area", "not bare columns")
    ]
    assert not [e for e in layer.elements if e.kind == "key"]


def test_a_source_with_no_dialect_does_not_stop_status(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(root, "engine: sqlite", "engine: teradata", "sources/stats-db.yaml")
    out = _cli("status", "--root", str(root))
    layer = _layer(root)
    assert {e.measure for e in layer.elements} == {"no probe applies"}
    assert "employment (reviewed): 7 elements" in out


# --- probes written by hand (part C)


def test_a_null_rate_written_by_hand_under_another_id_tests_its_field(tmp_path: Path) -> None:
    """The last case of the review: status counts it, and generate writes no second probe."""
    root = _model(tmp_path)
    _generate(root)
    generated = root / "probes" / "null-rate-employment-year.yaml"
    body = "\n".join(x for x in generated.read_text().splitlines() if not x.startswith("#"))
    (root / "probes" / "year-nulls.yaml").write_text(
        body.replace("id: null-rate-employment-year", "id: year-nulls") + "\n"
    )
    generated.unlink()
    _intake(root, {"year-nulls": {"row_count": 5, "non_null": 5}}, "representative", "2026-12-01")
    assert _classes(root)[("field", "employment.year")] == "measured"
    out = _cli("probe", "generate", "--root", str(root))
    assert not generated.exists()
    kept = "kept probes/year-nulls.yaml: it tests null_rate of employment.year; "
    assert f"  {kept}null-rate-employment-year is not written\n" in out


def test_a_file_written_by_hand_is_never_written_over_whatever_its_kind(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _generate(root)
    path = root / "probes" / "key-duplicates-areas.yaml"
    mine = path.read_text().replace(probes_module.GENERATED_HEADER + "\n", "")
    mine = mine.replace("max: 0", "max: 2")
    path.write_text(mine)
    out = _cli("probe", "generate", "--root", str(root))
    assert path.read_text() == mine
    assert "  kept probes/key-duplicates-areas.yaml: written by hand\n" in out
    _intake(root, {"key-duplicates-areas": {"duplicate_keys": 2}}, "representative", "2026-12-01")
    assert _classes(root)[("key", "areas(area_code)")] == "measured"


def test_two_probes_of_one_kind_for_one_fact_both_count(tmp_path: Path) -> None:
    """One by hand, one generated before: the newest record of each counts."""
    root = _model(tmp_path)
    _generate(root)
    body = (root / "probes" / "null-rate-employment-year.yaml").read_text()
    body = "\n".join(x for x in body.splitlines() if not x.startswith("#")) + "\n"
    (root / "probes" / "year-nulls.yaml").write_text(
        body.replace("id: null-rate-employment-year", "id: year-nulls")
    )
    element = ("field", "employment.year")
    full = {"row_count": 5, "non_null": 5}
    _intake(root, {"null-rate-employment-year": full}, "representative", "2026-12-01")
    assert _classes(root)[element] == "not run"
    probes = {e.id: e.probes for e in _layer(root).elements}["employment.year"]
    assert set(probes) == {"null-rate-employment-year", "year-nulls"}
    _intake(root, {"year-nulls": full}, "synthetic", "2026-12-02")
    assert _classes(root)[element] == "inferred only"
    _intake(root, {"year-nulls": full}, "representative", "2026-12-03")
    assert _classes(root)[element] == "measured"


# --- rollups and current-row rules (part D)


def test_a_rollup_is_an_element_tested_by_the_rollup_probe_of_its_measure(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _rollup(root)
    _rollup(root, "employment_again")
    _generate(root)
    first = ("rollup", "employment over industries.parent")
    second = ("rollup", "employment_again over industries.parent")
    assert _classes(root)[first] == _classes(root)[second] == "not run"
    _intake(root, {"rollup-employment-industries-parent": ROLLUP}, "representative", "2026-12-01")
    got = _classes(root)
    assert (got[first], got[second]) == ("measured", "not run")
    out = _cli("status", "--root", str(root))
    assert "    not run: rollup employment_again over industries.parent\n" in out


def test_a_rollup_the_generator_cannot_write_has_no_probe(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(
        root,
        "  suppressed: not_applicable\n",
        "  suppressed: not_applicable\n  rollups:\n  - {hierarchy: areas.nope, field: area_code}\n",
    )
    assert _classes(root)[("rollup", "employment over areas.nope")] == "no probe applies"


def test_a_current_row_rule_is_an_element_tested_by_current_row_ties(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _rule(root)
    _generate(root)
    element = ("current row rule", "employment")
    assert _classes(root)[element] == "not run"
    out = _cli("status", "--root", str(root))
    assert "    not run: current row rule of employment\n" in out
    _intake(root, {"current-row-ties-employment": {"tied_keys": 0}}, "representative", "2026-12-01")
    assert _classes(root)[element] == "measured"
    assert set(_classes(root)) == ELEMENTS | {element, ("field", "employment.prior_year")}


def test_a_current_row_rule_that_does_not_read_is_not_read(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _rule(root, "prior_year = 'x")
    layer = _layer(root)
    assert [u.part for u in layer.unread] == ["current row rule of employment"]
    assert layer.unread[0].reason.startswith("cannot parse current-row rule: ")
    assert ("current row rule", "employment") not in {(e.kind, e.id) for e in layer.elements}
    out = _cli("probe", "generate", "--root", str(root))
    assert "  skipped employment current_row_rule: cannot parse current-row rule: " in out


# --- texts that do not read: the reader names the part (part A), generate skips (part B)


def test_the_reader_names_the_part_it_cannot_parse(tmp_path: Path) -> None:
    root = _model(tmp_path)
    concept = "- id: broken\n  meaning: Not a condition.\n  predicate: employment.prior_year >\n"
    _edit(root, "measures:\n", f"{concept}measures:\n")
    _edit(root, "expression: employment.employment", 'expression: "employment.employment * \'x"')
    _edit(
        root,
        "join: employment.area_code = areas.area_code",
        'join: "employment.area_code = areas.area_code AND areas.area_code <> \\"x"',
        ENTITY,
    )
    reasons = {u.part: u.reason for u in _layer(root).unread}
    assert reasons["concept broken"].startswith("cannot parse predicate: ")
    assert reasons["measure employment"].startswith("cannot parse expression: ")
    assert reasons["join employment.in-area"].startswith("cannot parse join: ")


def test_generate_skips_a_join_that_does_not_read_and_writes_the_rest(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(
        root,
        "join: employment.area_code = areas.area_code",
        'join: "employment.area_code = areas.area_code AND areas.area_code <> \'x"',
        ENTITY,
    )
    out = _cli("probe", "generate", "--root", str(root))
    assert "  skipped employment.in-area: cannot parse join: " in out
    written = {p.stem for p in (root / "probes").glob("*.yaml")}
    assert "key-duplicates-areas" in written and "join-match-employment-in-area" not in written


def test_a_field_a_layer_reads_that_its_entity_lacks_gets_no_probe(tmp_path: Path) -> None:
    """The gate fails such a layer (``bad_expression``); generate says so and writes nothing."""
    root = _model(tmp_path)
    _edit(root, "expression: employment.employment", "expression: employment.no_such_field")
    out = _cli("probe", "generate", "--root", str(root))
    assert "  skipped employment.no_such_field: not a field of the entity\n" in out
    assert not (root / "probes" / "null-rate-employment-no-such-field.yaml").exists()


def test_a_join_owned_by_another_source_is_read_for_this_one(tmp_path: Path) -> None:
    """``employment`` is on a second source and owns the join to ``areas``. Generating for the
    first source reads that join from the whole model: ``areas.area_code`` gets its null rate,
    though no other part of the layer reads it."""
    root = _model(tmp_path)
    source = (root / "sources" / "stats-db.yaml").read_text(encoding="utf-8")
    (root / "sources" / "geo-db.yaml").write_text(
        source.replace("id: stats-db", "id: geo-db"), encoding="utf-8"
    )
    _edit(root, "source: stats-db", "source: geo-db", ENTITY)
    _edit(root, "field: areas.area_code", "field: areas.area_title")
    out = _cli("probe", "generate", "--root", str(root), "--source", "stats-db")
    assert "probes" in out
    written = {p.stem for p in (root / "probes").glob("null-rate-*.yaml")}
    assert written == {"null-rate-areas-area-code", "null-rate-areas-area-title"}


def test_generate_skips_a_rollup_whose_measure_does_not_read(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _rollup(root)
    _edit(root, "expression: employment.employment", 'expression: "employment.employment * \'x"')
    out = _cli("probe", "generate", "--root", str(root))
    assert "  skipped industries.parent: measure employment: a text does not read: " in out


def test_the_vocabulary_holds_the_elements_and_the_classes_the_code_uses() -> None:
    """spec/VOCABULARY.md is the contract: its two tables name every element kind with its
    probe kinds, and every class, as status.py has them."""
    import re

    from factmodel.status import TESTED_BY

    text = (Path(__file__).resolve().parents[1] / "spec" / "VOCABULARY.md").read_text()
    section = text[
        text.index("**What a layer rests on.**") : text.index("```yaml vocabulary:probe_kind")
    ]
    rows = [r for r in section.splitlines() if r.startswith("| ") and not r.startswith("| ---")]
    elements = {
        r.split(" | ")[0][2:]: tuple(re.findall(r"`([a-z_]+)`", r.split(" | ")[2]))
        for r in rows
        if r.count(" | ") == 2 and not r.startswith("| Element") and not r.startswith("| Class")
    }
    assert elements == TESTED_BY
    classes = [re.findall(r"^\| `([a-z ]+)` \|", r)[0] for r in rows if r.startswith("| `")]
    assert sorted(classes) == sorted(CLASSES)
    # the rules apply in the order of the table
    assert classes == [
        "no probe applies",
        "out of range",
        "not run",
        "read no row",
        "inferred only",
        "measured",
    ]
