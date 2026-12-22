"""``keys.versions`` and ``keys.version_of`` on an entity: whether the table holds more than one
row per thing, and the key of the thing.

The model is the hard case ``layer-minimal``, as in ``tests/test_status_measurement.py``. A
test that asks the gate keeps the layer a ``draft``: the model holds no accepted run.
"""

from pathlib import Path

import pytest

from factmodel import propose, vocabulary
from factmodel.gate.runner import run_gate
from factmodel.model.loader import inspect_model, load_model
from factmodel.model.types import Keys, Probe
from factmodel.probes import generate, render
from factmodel.status import status
from tests.gate.test_layers import _edit
from tests.test_status_measurement import ENTITY, _cli, _model, _rule

AREAS = "physical/entities/areas.yaml"
KEYS_END = "  current_row_rule: null\nevidence:"
RULE = "prior_year IS NULL"
NO_RULE = (
    "employment: employment holds more than one row per thing (versions: {}) and has no "
    "current-row rule"
)
HARD_CASE = Path(__file__).parent / "fixtures" / "hard-cases" / "versions-without-rule"


def _keys(root: Path, text: str, rel: str = ENTITY) -> None:
    """Add lines to the ``keys`` block of an entity."""
    _edit(root, KEYS_END, f"  current_row_rule: null\n{text}evidence:", rel)


def _codes(root: Path) -> list[str]:
    return [issue.code for issue in inspect_model(root).issues]


def _ties_sql(root: Path) -> str:
    model = load_model(root)
    docs, _ = generate(model.entities, model.sources, {"stats-db": "sqlite"})
    (doc,) = [d for d in docs if d["probe_kind"] == "current_row_ties"]
    return render(Probe.model_validate(doc), "sqlite") or ""


def test_the_vocabulary_holds_the_three_values() -> None:
    assert vocabulary.load()["entity_versions"] == ("none", "per_change", "per_snapshot")


def test_an_entity_without_the_keys_is_valid_and_states_nothing(tmp_path: Path) -> None:
    root = _model(tmp_path, reviewed=False)
    assert run_gate(root).passed
    keys = load_model(root).entities["employment"].keys
    assert (keys.versions, keys.version_of, keys.versioned) == (None, None, False)
    assert status(root).versions == []


@pytest.mark.parametrize("value", ["none", "per_change", "per_snapshot"])
def test_an_entity_with_a_value_of_the_vocabulary_is_valid(tmp_path: Path, value: str) -> None:
    root = _model(tmp_path, reviewed=False)
    _keys(root, f"  versions: {value}\n")
    assert run_gate(root).passed
    keys = load_model(root).entities["employment"].keys
    assert keys.versions == value
    assert keys.versioned is (value != "none")


def test_a_value_outside_the_vocabulary_fails_the_schema(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _keys(root, "  versions: per_load\n")
    assert _codes(root) == ["schema"]
    with pytest.raises(ValueError, match="entity_versions"):
        Keys(primary=["a"], versions="per_load")


def test_version_of_needs_versions(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _keys(root, "  version_of:\n  - area_code\n")
    assert _codes(root) == ["schema"]


def test_version_of_is_refused_with_versions_none(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _keys(root, "  versions: none\n  version_of:\n  - area_code\n")
    assert _codes(root) == ["schema"]


def test_version_of_names_fields_of_the_entity(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _keys(root, "  versions: per_change\n  version_of:\n  - area_code\n  - nope\n")
    (issue,) = inspect_model(root).issues
    assert (issue.stage, issue.code) == ("references", "missing_field")
    assert "'nope'" in issue.message


def test_version_of_may_not_be_empty_or_repeat_a_field(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _keys(root, "  versions: per_change\n  version_of: []\n")
    assert _codes(root) == ["schema"]
    _edit(root, "  version_of: []\n", "  version_of: [area_code, area_code]\n", ENTITY)
    assert _codes(root) == ["schema"]


def test_the_ties_probe_groups_by_the_primary_key_without_version_of(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _rule(root, RULE)
    _edit(
        root,
        f'current_row_rule: "{RULE}"\n',
        f'current_row_rule: "{RULE}"\n  versions: per_change\n',
        ENTITY,
    )
    assert 'GROUP BY "t"."area_code", "t"."industry_code", "t"."year"' in _ties_sql(root)


def test_the_ties_probe_groups_by_version_of(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _rule(root, RULE)
    stated = "  versions: per_change\n  version_of:\n  - area_code\n  - industry_code\n"
    _edit(root, f'current_row_rule: "{RULE}"\n', f'current_row_rule: "{RULE}"\n{stated}', ENTITY)
    sql = _ties_sql(root)
    assert 'GROUP BY "t"."area_code", "t"."industry_code" HAVING' in sql
    assert '"year"' not in sql


def test_version_of_wins_over_a_unique_key(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _rule(root, RULE)
    stated = (
        "  unique:\n  - [area_code, year]\n  versions: per_snapshot\n  version_of: [area_code]\n"
    )
    _edit(root, f'current_row_rule: "{RULE}"\n', f'current_row_rule: "{RULE}"\n{stated}', ENTITY)
    assert 'GROUP BY "t"."area_code" HAVING' in _ties_sql(root)


@pytest.mark.parametrize("value", ["per_change", "per_snapshot"])
def test_status_lists_a_versioned_entity_without_a_rule(tmp_path: Path, value: str) -> None:
    root = _model(tmp_path, reviewed=False)
    _keys(root, f"  versions: {value}\n")
    assert run_gate(root).passed  # report only
    assert status(root).versions == [NO_RULE.format(value)]
    out = _cli("status", "--root", str(root))
    assert "layer entities whose versions and current-row rule do not fit: 1\n" in out
    assert f"  {NO_RULE.format(value)}\n" in out
    assert "  - settle the 1 layer entities whose versions and current-row rule do not fit" in out


def test_status_does_not_list_a_rule_with_versions_none(tmp_path: Path) -> None:
    """A table with soft-deleted rows: one row per thing, and a rule that leaves rows out."""
    root = _model(tmp_path, reviewed=False)
    _rule(root, RULE)
    _edit(
        root,
        f'current_row_rule: "{RULE}"\n',
        f'current_row_rule: "{RULE}"\n  versions: none\n',
        ENTITY,
    )
    assert run_gate(root).passed
    assert status(root).versions == []
    out = _cli("status", "--root", str(root))
    assert "layer entities whose versions and current-row rule do not fit: 0\n" in out
    assert "settle the" not in out


def test_the_hard_case_lists_the_entity_without_a_rule_only() -> None:
    """``areas`` states ``none`` and has a rule; ``employment`` states ``per_snapshot`` and
    has none."""
    keys = load_model(HARD_CASE).entities["areas"].keys
    assert (keys.versions, keys.current_row_rule) == ("none", "area_title IS NOT NULL")
    assert status(HARD_CASE).versions == [NO_RULE.format("per_snapshot")]


def test_status_lists_nothing_where_the_two_fit_or_nothing_is_stated(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _rule(root, RULE)  # a rule and no statement
    _keys(root, "  versions: none\n", AREAS)  # one row per thing and no rule
    assert status(root).versions == []
    _edit(
        root,
        f'current_row_rule: "{RULE}"\n',
        f'current_row_rule: "{RULE}"\n  versions: per_change\n',
        ENTITY,
    )
    assert status(root).versions == []
    out = _cli("status", "--root", str(root))
    assert "layer entities whose versions and current-row rule do not fit: 0\n" in out
    assert "settle the" not in out


def test_status_lists_only_the_entities_a_layer_reads(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _keys(root, "  versions: per_change\n", "physical/entities/industries.yaml")
    assert status(root).versions == []


def test_status_lists_a_draft_layer_too(tmp_path: Path) -> None:
    root = _model(tmp_path, reviewed=False)
    _keys(root, "  versions: per_change\n")
    assert status(root).versions == [NO_RULE.format("per_change")]


def test_lookup_prints_the_versions_of_an_entity(tmp_path: Path) -> None:
    root = _model(tmp_path)
    out = _cli("lookup", "--root", str(root), "--entity", "employment")
    assert "versions: not stated\n" in out
    _keys(root, "  versions: per_change\n  version_of:\n  - area_code\n  - industry_code\n")
    out = _cli("lookup", "--root", str(root), "--entity", "employment")
    assert "versions: per_change of area_code, industry_code\n" in out
    _keys(root, "  versions: none\n", AREAS)
    assert "versions: none\n" in _cli("lookup", "--root", str(root), "--entity", "areas")


def test_a_named_key_that_repeats_hints_at_versions_and_one_that_does_not_is_silent() -> None:
    assert propose.NamedKey("t", ("a",), 10, 10, 4).repeats
    assert not propose.NamedKey("t", ("a",), 10, 10, 10).repeats
    assert not propose.NamedKey("t", ("a",), 10, 0, 0).repeats  # every row holds a null
    assert "keys.versions" in propose.VERSIONS_HINT
