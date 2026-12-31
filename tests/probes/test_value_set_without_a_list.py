"""D-084: a field without a list of values keeps no measurement of its ``value_set`` probe.

The gate compared a cited record with the probe file of the model. Such a field gets no probe, so
its old measurement stood while the old file was there, and for good once it was removed.
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import LoadIssue, inspect_model, load_model
from factmodel.probes import GENERATED_HEADER, probe_id
from tests.gate.test_layers import _edit
from tests.model.helpers import dump
from tests.probes.helpers import build_model
from tests.probes.test_join_that_compares_nothing import _cli
from tests.probes.test_join_without_an_equality import STATES as GENERATED
from tests.probes.test_join_without_an_equality import _issues, _named, _tree, each_state

ROOT = Path(__file__).parents[2]
ANNUAL = "physical/entities/annual.yaml"
VERSION = "physical/entities/customer_version.yaml"
PROBE = "value-set-annual-own-code"
OLD = "ev-value-set-annual-own-code-2026-10-27"
NEW = "ev-value-set-annual-own-code-2026-11-28"
CITED = f"  - {OLD}\n  - {NEW}\n"
VALUES = "  values:\n" + "".join(f"  - '{value}'\n" for value in "01234589")
TWIN = (
    "- name: Own_Code\n  type: VARCHAR\n  nullable: false\n"
    f"  meaning: The ownership code, a second time.\n{VALUES}  evidence:\n  - ev-doc-own4\n"
)
BOTH = [("probe_gone", ANNUAL, OLD), ("probe_gone", ANNUAL, NEW)]


def _qcew(tmp_path: Path) -> Path:
    root = tmp_path / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    return root


def _no_list(root: Path) -> None:
    _edit(root, VALUES, "", ANNUAL)


def _without_a_list(tmp_path: Path) -> Path:
    root = _qcew(tmp_path)
    _no_list(root)
    return root


def _add_twin(root: Path, cited: str = "") -> None:
    """``Own_Code`` after ``own_code``: its probe has the same ID."""
    _edit(root, "- name: industry_code\n", f"{TWIN}{cited}- name: industry_code\n", ANNUAL)


def _stamp(root: Path) -> None:
    """The record of 2026-11-28 names the fingerprint of the probe as it is."""
    name = f"evidence/probes/{PROBE}@2026-11-28.yaml"
    scratch = root.parent / "scratch"
    shutil.copytree(root, scratch)
    _cli("migrate", "--stamp-probe-fingerprints", "--root", str(scratch))
    shutil.copyfile(scratch / name, root / name)
    assert "probe_fingerprint" in (root / name).read_text(encoding="utf-8")


def _line(root: Path) -> int:
    """The line of the key ``evidence`` of ``annual.own_code``."""
    text = (root / ANNUAL).read_text(encoding="utf-8")
    return text[: text.index("  evidence:", text.index("- name: own_code\n"))].count("\n") + 1


def _at(root: Path) -> set[tuple[int, int]]:
    issues: tuple[LoadIssue, ...] = _issues(root)
    return {(issue.line, issue.column) for issue in issues}


@each_state
@pytest.mark.parametrize("stamped", [False, True], ids=["no fingerprint", "a fingerprint"])
def test_a_field_without_its_list_does_not_keep_the_measurement(
    tmp_path: Path, state: str, stamped: bool
) -> None:
    root = _qcew(tmp_path)
    if stamped:
        _stamp(root)
    _no_list(root)
    GENERATED[state](root)
    assert (root / f"probes/{PROBE}.yaml").is_file() is (state == "none")
    before = _tree(root)
    assert _named(root) == BOTH
    assert _tree(root) == before
    assert _at(root) == {(_line(root), 3)}
    for issue in _issues(root):
        assert "annual.own_code" in issue.message
        assert "values" in issue.message
        assert issue.hint == "remove the citation; the record itself stays"


@each_state
def test_a_list_that_changed_before_has_no_other_issue(tmp_path: Path, state: str) -> None:
    """With no generation the file on disk is the one of the list between the two."""
    root = _qcew(tmp_path)
    _stamp(root)
    _edit(root, "  - '9'\n", "", ANNUAL)
    GENERATED["full"](root)
    assert _named(root) == [("probe_changed", ANNUAL, OLD), ("probe_changed", ANNUAL, NEW)]
    _edit(root, VALUES.replace("  - '9'\n", ""), "", ANNUAL)
    GENERATED[state](root)
    assert _named(root) == BOTH


@each_state
def test_taking_the_citations_off_ends_the_failure(tmp_path: Path, state: str) -> None:
    root = _without_a_list(tmp_path)
    _edit(root, CITED, "", ANNUAL)
    GENERATED[state](root)
    assert _issues(root) == ()


@each_state
@pytest.mark.parametrize("file", [f"probes/{PROBE}.yaml", "mine/codes.yaml"])
def test_a_probe_written_by_hand_speaks_for_its_id(tmp_path: Path, state: str, file: str) -> None:
    """It is known by its ID: its file may have another name and stand outside ``probes/``."""
    root = _without_a_list(tmp_path)
    _edit(root, f"{GENERATED_HEADER}\n", "", f"probes/{PROBE}.yaml")
    (root / "mine").mkdir()
    (root / f"probes/{PROBE}.yaml").rename(root / file)
    GENERATED[state](root)
    assert _issues(root) == ()


@each_state
@pytest.mark.parametrize("cited", ["", CITED], ids=["not cited there", "cited there too"])
def test_a_field_with_the_same_probe_id_does_not_count(
    tmp_path: Path, state: str, cited: str
) -> None:
    root = _qcew(tmp_path)
    _add_twin(root, cited)
    _no_list(root)
    GENERATED[state](root)
    assert (root / f"probes/{PROBE}.yaml").is_file()
    assert _named(root) == BOTH
    assert _at(root) == {(_line(root), 3)}


@each_state
def test_a_citation_on_another_field_is_not_judged(tmp_path: Path, state: str) -> None:
    """On a field whose probe has the same ID, and on one with another ID and no list."""
    root = _without_a_list(tmp_path)
    _edit(root, CITED, "", ANNUAL)
    _add_twin(root, CITED)
    area = "  - ev-null-rate-annual-area-fips-2026-10-27\n"
    _edit(root, area, area + CITED, ANNUAL)
    GENERATED[state](root)
    assert _issues(root) == ()


@each_state
def test_an_entity_with_the_same_probe_id_does_not_count(tmp_path: Path, state: str) -> None:
    """``annual_own.code`` and ``annual.own_code`` share an ID; the first has no list, no source."""
    root = _qcew(tmp_path)
    other = "physical/entities/annual_own.yaml"
    doc = load(root / ANNUAL).data
    (code,) = (field for field in doc["fields"] if field["name"] == "own_code")
    code = {k: v for k, v in code.items() if k != "values"} | {"name": "code", "evidence": [OLD]}
    kept = {k: doc[k] for k in ("kind", "grain", "class", "status", "evidence")}
    more = {"id": "annual_own", "physical_name": "annual_own", "keys": {"primary": ["code"]}}
    (root / other).write_text(dump(kept | more | {"fields": [code]}), encoding="utf-8")
    assert inspect_model(root).left_out() == []
    GENERATED[state](root)
    assert (root / f"probes/{PROBE}.yaml").is_file()
    assert _named(root) == [("probe_gone", other, OLD)]


@pytest.mark.parametrize("stamped", [False, True], ids=["no fingerprint", "a fingerprint"])
def test_a_record_of_another_kind_is_not_judged(tmp_path: Path, stamped: bool) -> None:
    """The ``null_rate`` of a field without a list, once no layer reads the field."""
    root = _qcew(tmp_path)
    null_rates = {f"ev-null-rate-annual-own-code-{day}" for day in ("2026-10-27", "2026-11-28")}
    if stamped:
        _cli("migrate", "--stamp-probe-fingerprints", "--root", str(root))
    (root / "semantic/employment-wages").rename(tmp_path / "outside")
    probe = root / "probes/null-rate-annual-area-fips.yaml"
    assert probe.is_file()
    GENERATED["full"](root)
    assert not probe.exists()
    assert "ev-null-rate-annual-area-fips" in (root / ANNUAL).read_text(encoding="utf-8")
    assert [name for name in _named(root) if name[1] == ANNUAL] == []
    # a field that loses both: only the records of its list are named
    _no_list(root)
    GENERATED["full"](root)
    assert not (root / "probes/null-rate-annual-own-code.yaml").exists()
    assert null_rates <= set(load(root / ANNUAL).data["fields"][1]["evidence"])
    assert [name for name in _named(root) if name[1] == ANNUAL] == BOTH


@pytest.mark.parametrize(
    ("counts", "cited"),
    [((0, 0, 0, 0), False), ((1, 1, 1, 1), False), ((1, 0, 0, 1), True)],
    ids=["read no row", "out of range", "in range"],
)
def test_intake_of_the_old_probe_can_cite_its_result_again(
    tmp_path: Path, counts: tuple[int, ...], cited: bool
) -> None:
    """Until ``fact probe generate`` removes the file of the list the field had."""
    root = _without_a_list(tmp_path)
    _edit(root, CITED, "", ANNUAL)
    keys = ("distinct_values", "outside_values", "outside_rows", "rows_read")
    run = {
        "source": "qcew-duckdb-real",
        "pin": "duckdb:qcew@2026-12-15",
        "environment": "local",
        "data_quality": "representative",
        "ran_on": "2026-12-15",
    }
    line = {"probe": PROBE, "measurement": dict(zip(keys, counts, strict=True))}
    results = tmp_path / "results.jsonl"
    results.write_text(f"{json.dumps(run)}\n{json.dumps(line)}\n", encoding="utf-8")
    _cli("probe", "intake", str(results), "--root", str(root))
    new = "ev-value-set-annual-own-code-2026-12-15"
    assert new in load_model(root).evidence
    assert _named(root) == ([("probe_gone", ANNUAL, new)] if cited else [])


@each_state
def test_a_retracted_record_is_not_named(tmp_path: Path, state: str) -> None:
    root = _without_a_list(tmp_path)
    path = root / f"evidence/probes/{PROBE}@2026-10-27.yaml"
    doc = load(path).data
    (record,) = doc["records"]
    record |= {"status": "retracted", "named_error": "Read on a copy.", "superseded_by": NEW}
    path.write_text(dump(doc), encoding="utf-8")
    load_model(root)
    GENERATED[state](root)
    assert _named(root) == [("probe_gone", ANNUAL, NEW)]


@pytest.mark.parametrize(
    "values", ["  values: []\n", "  values:\n"], ids=["an empty list", "no value"]
)
def test_a_key_without_values_fails_the_schema(tmp_path: Path, values: str) -> None:
    root = _qcew(tmp_path)
    _edit(root, VALUES, values, ANNUAL)
    codes = {stage.name: [i.code for i in stage.issues] for stage in run_gate(root).stages}
    assert len(codes["schema"]) == 1
    assert codes["evidence"] == []


@pytest.mark.parametrize("change", ["a file that does not load", "an ID twice"])
def test_nothing_is_judged_while_the_model_lacks_a_file(tmp_path: Path, change: str) -> None:
    """As for a join (D-076): a file that is not read may be a probe written by hand."""
    root = _without_a_list(tmp_path)
    area = "physical/entities/area_titles.yaml"
    new = "id: annual\n" if change == "an ID twice" else "id: area_titles\nnosuch: 1\n"
    _edit(root, "id: area_titles\n", new, area)
    assert inspect_model(root).left_out()
    assert "probe_gone" not in {issue.code for issue in _issues(root)}


# a small model: ``customer_version`` gets a field that cites a record of a probe


def _shop(tmp_path: Path, field: dict[str, Any], probe: str) -> Path:
    root = build_model(tmp_path)
    path = root / "evidence/catalog.yaml"
    doc = load(path).data
    measured = {"distinct_values": 2, "outside_values": 0, "outside_rows": 0}
    doc["records"].append(
        {
            "id": "ev-values",
            "source": "shop",
            "pin": "sqlite:shop@2026-10-23",
            "measurement": measured,
            "status": "confirmed",
            "read_on": "2026-10-23",
            "probe": probe,
            "environment": "local",
            "data_quality": "representative",
        }
    )
    path.write_text(dump(doc), encoding="utf-8")
    path = root / VERSION
    doc = load(path).data
    base = {"type": "INTEGER", "nullable": False, "meaning": "A code.", "evidence": ["ev-values"]}
    doc["fields"].append(base | field)
    path.write_text(dump(doc), encoding="utf-8")
    assert inspect_model(root).left_out() == []
    return root


GONE = [("probe_gone", VERSION, "ev-values")]
LONG = "TheCodeOfTheVersion" * 3
FIELDS: list[tuple[dict[str, Any], str]] = [
    ({"name": "EmailHash"}, "value-set-customer-version-email-hash"),
    ({"name": "email_hash"}, "value-set-customer-version-email-hash"),
    ({"name": "code", "path": "Own.code"}, "value-set-customer-version-own-code"),
    ({"name": LONG}, probe_id("value_set", "customer_version", LONG)),
]


@pytest.mark.parametrize(("field", "probe"), FIELDS, ids=["camel case", "_", "nested", "cut"])
def test_the_id_is_the_one_the_command_gives(
    tmp_path: Path, field: dict[str, Any], probe: str
) -> None:
    """A nested field of SQLite gets no probe with a list either: the field alone decides."""
    assert len(probe) <= 64
    root = _shop(tmp_path, field, probe)
    assert _named(root) == GONE
    if "path" not in field:
        doc = load(root / VERSION).data
        doc["fields"][-1]["values"] = [1, 2]
        (root / VERSION).write_text(dump(doc), encoding="utf-8")
        GENERATED["full"](root)
        assert (root / f"probes/{probe}.yaml").is_file()
        assert _issues(root) == ()


def test_a_record_of_another_id_is_not_named(tmp_path: Path) -> None:
    root = _shop(tmp_path, {"name": "EmailHash"}, "value-set-customer-version-emailhash")
    assert _issues(root) == ()


def test_an_entity_without_a_dialect_is_judged(tmp_path: Path) -> None:
    root = _shop(tmp_path, *FIELDS[0])
    _edit(root, "source: shop\n", "", VERSION)
    skipped = "skipped customer_version: the entity names no source with a dialect"
    assert skipped in _cli("probe", "generate", "--root", str(root))
    assert _named(root) == GONE


def test_a_dialect_nobody_knows_does_not_count(tmp_path: Path) -> None:
    """It ends the command, and stops the rule of a join (D-076). The gate passes such a source."""
    root = _shop(tmp_path, *FIELDS[0])
    _edit(root, "engine: sqlite\n", "engine: sqlite\ndialect: nosuch\n", "sources/shop.yaml")
    assert _named(root) == GONE
