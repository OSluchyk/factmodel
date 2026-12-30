"""The list of what changed for a consumer between two releases, printed by ``fact check
--release --previous``: pairs of QCEW releases whose difference is known by construction, one
pair per class, give that class and no other; two equal releases give an empty list that says
what it means."""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel import __version__
from factmodel.cli import app
from factmodel.export import dbt, ossie
from factmodel.io.yaml_strict import load
from factmodel.release import changes
from factmodel.release.build import build
from factmodel.release.check import check
from factmodel.repo import dump_yaml
from factmodel.schemas.build import SCHEMA_VERSION
from tests.export.test_dbt_joins import _copy

ROOT = Path(__file__).resolve().parents[2]
LAYER = "semantic/employment-wages/layer.yaml"
QTRLY = "physical/entities/qtrly.yaml"
runner = CliRunner()
FIELD = "field qtrly.oty_month3_emplvl_chg (named by measure oty_employment_change)"


@pytest.fixture(scope="module")
def first(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("releases")
    root = tmp / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root, ignore=shutil.ignore_patterns("out"))
    build(root, tmp / "v1", "0.1.0", "2026-10-27")
    return tmp / "v1"


def _next(first: Path, tmp_path: Path, file: str, edit: Callable[[dict[str, Any]], None]) -> Path:
    out = tmp_path / "v2"
    shutil.copytree(first, out)
    data = load(out / file).data
    edit(data)
    (out / file).write_text(dump_yaml(data), encoding="utf-8")
    return out


def _measure(data: dict[str, Any], name: str) -> dict[str, Any]:
    return next(m for m in data["measures"] if m["id"] == name)


def _remove(data: dict[str, Any]) -> None:
    data["measures"] = [m for m in data["measures"] if m["id"] != "establishments"]


def _expression(data: dict[str, Any]) -> None:
    _measure(data, "total_wages")["expression"] = "qtrly.taxable_qtrly_wages"


def _required(data: dict[str, Any]) -> None:
    next(c for c in data["concepts"] if c["id"] == "disclosed_oty")["required"] = True


def _cardinality(data: dict[str, Any]) -> None:
    next(r for r in data["relationships"] if r["key"] == "to-industry")["cardinality"] = (
        "many_to_many"
    )


def _hazard(data: dict[str, Any]) -> None:
    measure = _measure(data, "total_wages")
    measure["hazards"] = [*measure["hazards"], "H-0001"]


def _status(data: dict[str, Any]) -> None:
    data["status"] = "draft"


def _add(data: dict[str, Any]) -> None:
    data["measures"].append({**_measure(data, "total_wages"), "id": "total_wages_again"})


def _reword(data: dict[str, Any]) -> None:
    _measure(data, "total_wages")["meaning"] = "Wages paid in the quarter, in total."


def _respace(data: dict[str, Any]) -> None:
    _measure(data, "employment_avg")["expression"] = (
        "(qtrly.month1_emplvl+qtrly.month2_emplvl+qtrly.month3_emplvl)/3.0"
    )


CASES = [
    (LAYER, _remove, changes.REMOVED, "measure establishments"),
    (LAYER, _expression, changes.MEANING, "measure total_wages"),
    (LAYER, _required, changes.MEANING, "concept disclosed_oty"),
    (QTRLY, _cardinality, changes.MEANING, "join qtrly.to-industry"),
    (LAYER, _hazard, changes.HAZARD, "measure total_wages"),
    (LAYER, _status, changes.STATUS, "layer"),
    (LAYER, _add, changes.ADDED, "measure total_wages_again"),
    (LAYER, _reword, changes.TEXT, "measure total_wages"),
    (LAYER, _respace, changes.TEXT, "measure employment_avg"),
]


@pytest.mark.parametrize(("file", "edit", "kind", "element"), CASES)
def test_a_pair_built_for_one_class_gives_that_class_and_no_other(
    first: Path, tmp_path: Path, file: str, edit: Any, kind: str, element: str
) -> None:
    _, _, found = changes.compare(_next(first, tmp_path, file, edit), first)
    assert [(c.kind, c.element) for c in found] == [(kind, element)]


@pytest.mark.parametrize(
    ("before", "after", "kind"),
    [
        (None, {"repeated_rows": 2}, changes.MEANING),
        ({"repeated_rows": 2}, None, changes.MEANING),
        ({"orphans_left": 1}, {"orphans_left": 1, "repeated_rows": 2}, changes.MEANING),
        ({"repeated_rows": 2}, {"repeated_rows": 3}, changes.OTHER),
        (None, {"orphans_left": 1}, changes.OTHER),
    ],
)
def test_rows_newly_stated_to_meet_more_than_one_are_another_meaning_of_the_join(
    first: Path, tmp_path: Path, before: Any, after: Any, kind: str
) -> None:
    """The key changes what the cardinality promises (D-056); its number does not."""

    def state(bound: Any) -> Callable[[dict[str, Any]], None]:
        def edit(data: dict[str, Any]) -> None:
            link = next(r for r in data["relationships"] if r["key"] == "to-industry")
            link.pop("expected", None)
            if bound:
                link["expected"] = {**bound, "reason": "Known."}

        return edit

    old = _next(first, tmp_path / "old", QTRLY, state(before))
    new = _next(first, tmp_path / "new", QTRLY, state(after))
    _, _, found = changes.compare(new, old)
    assert [(c.kind, c.element, c.what.split(".")[0]) for c in found] == [
        (kind, "join qtrly.to-industry", "expected")
    ]


def _rows(picks: str | None) -> Callable[[dict[str, Any]], None]:
    def edit(data: dict[str, Any]) -> None:
        item = next(e for e in data["entities"] if e["entity"] == "industry_titles")
        item.pop("rows", None)
        if picks:
            item["rows"] = picks

    return edit


@pytest.mark.parametrize(
    ("before", "after", "said"),
    [
        (None, "current", None),
        ("current", None, None),
        (None, "picked_by_join", ("current", "picked_by_join")),
        ("current", "all_versions", ("current", "all_versions")),
        ("all_versions", "picked_by_join", ("all_versions", "picked_by_join")),
        ("picked_by_join", None, ("picked_by_join", "current")),
    ],
)
def test_what_picks_the_rows_of_an_entity_is_its_meaning(
    first: Path, tmp_path: Path, before: str | None, after: str | None, said: Any
) -> None:
    """An item without the key says the default (D-053), so writing the default is no change."""
    old = _next(first, tmp_path / "old", LAYER, _rows(before))
    new = _next(first, tmp_path / "new", LAYER, _rows(after))
    _, _, found = changes.compare(new, old)
    expected = [(changes.MEANING, "entity industry_titles", "rows", *said)] if said else []
    assert [(c.kind, c.element, c.what, c.before, c.after) for c in found] == expected


def test_two_equal_releases_give_an_empty_list_that_says_what_it_means(
    first: Path, tmp_path: Path
) -> None:
    old, new, found = changes.compare(_next(first, tmp_path, LAYER, lambda data: None), first)
    assert found == []
    text = changes.render(old, new, found)
    assert text[1] == "      no change of the classes compared"
    assert text[2].startswith("      not compared: the data and every probe result; ")
    assert len(text) == 3


def test_another_expression_under_the_same_id_is_named_with_both(
    first: Path, tmp_path: Path
) -> None:
    old, new, found = changes.compare(_next(first, tmp_path, LAYER, _expression), first)
    text = changes.render(old, new, found)
    assert "            was: qtrly.total_qtrly_wages" in text
    assert "            now: qtrly.taxable_qtrly_wages" in text


def test_another_order_of_a_list_is_no_change(first: Path, tmp_path: Path) -> None:
    def reorder(data: dict[str, Any]) -> None:
        data["measures"].reverse()
        data["concepts"].reverse()
        data["entities"].reverse()

    assert changes.compare(_next(first, tmp_path, LAYER, reorder), first)[2] == []


def test_a_table_of_the_older_form_does_not_change_the_list(first: Path, tmp_path: Path) -> None:
    out = tmp_path / "v2"
    shutil.copytree(first, out)
    table = out / "semantic" / "employment-wages" / "generated" / "joins.tsv"
    lines = table.read_text(encoding="utf-8").splitlines()
    table.write_text("\n".join("\t".join(x.split("\t")[:6]) for x in lines), encoding="utf-8")
    assert changes.compare(out, first)[2] == []


def test_a_folder_that_is_no_release_is_not_compared(first: Path, tmp_path: Path) -> None:
    with pytest.raises(changes.ChangesError, match=r"^the previous release: VERSION does not read"):
        changes.compare(first, tmp_path)


def _untested(data: dict[str, Any]) -> None:
    reason = "No corpus item reads it."
    data["untested"].append({"kind": "measure", "id": "total_wages", "reason": reason})


def _field_type(data: dict[str, Any]) -> None:
    next(f for f in data["fields"] if f["name"] == "oty_month3_emplvl_chg")["type"] = "VARCHAR"


def _key_stated(data: dict[str, Any]) -> None:
    assert "expected" not in data["keys"]
    data["keys"]["expected"] = {"max": 1, "reason": "One key is known to repeat."}


def _key_changed(data: dict[str, Any]) -> None:
    data["keys"]["primary"] = data["keys"]["primary"][:-1]


def _hazard_applies(data: dict[str, Any]) -> None:
    assert "annual" not in data["applies_to"]
    data["applies_to"].append("annual")


MORE = [
    (LAYER, _untested, changes.OTHER, "measure total_wages"),
    (QTRLY, _field_type, changes.MEANING, FIELD),
    (QTRLY, _key_stated, changes.OTHER, "entity qtrly"),
    (QTRLY, _key_changed, changes.MEANING, "entity qtrly"),
    ("registers/hazards/H-0002.yaml", _hazard_applies, changes.HAZARD, "entity annual"),
]


@pytest.mark.parametrize(("file", "edit", "kind", "element"), MORE)
def test_what_a_layer_reads_from_other_files_is_compared(
    first: Path, tmp_path: Path, file: str, edit: Any, kind: str, element: str
) -> None:
    _, _, found = changes.compare(_next(first, tmp_path, file, edit), first)
    assert [(c.kind, c.element) for c in found] == [(kind, element)]


def test_a_layer_that_left_and_a_layer_that_came_are_named(first: Path, tmp_path: Path) -> None:
    def rename(data: dict[str, Any]) -> None:
        data["id"] = "wages"

    _, _, found = changes.compare(_next(first, tmp_path, LAYER, rename), first)
    assert [(c.kind, c.layer, c.element) for c in found] == [
        (changes.REMOVED, "employment-wages", "layer"),
        (changes.ADDED, "wages", "layer"),
    ]


def test_an_id_that_repeats_stops_the_comparison(first: Path, tmp_path: Path) -> None:
    def twice(data: dict[str, Any]) -> None:
        data["measures"].append(_measure(data, "total_wages"))

    out = _next(first, tmp_path, LAYER, twice)
    with pytest.raises(changes.ChangesError, match="id total_wages repeats"):
        changes.compare(out, first)
    assert changes.lines(out, first) == [
        "CHANGES  not compared: employment-wages measures: id total_wages repeats"
    ]


def _in_a_role(data: dict[str, Any]) -> None:
    """The layer reads ``qtrly`` in one role, and no join of it needs to say so."""
    (item,) = (e for e in data["entities"] if e["entity"] == "qtrly")
    item["role"] = "quarter"


def _join_with_ends(data: dict[str, Any]) -> None:
    data["joins"][0] = {"join": data["joins"][0]}


@pytest.mark.parametrize("edit", [_in_a_role, _join_with_ends])
def test_a_layer_that_names_roles_stops_the_comparison(
    first: Path, tmp_path: Path, edit: Callable[[dict[str, Any]], None]
) -> None:
    """The type of a field the layer reads changes too. The list knows an entity by its id, so it
    would say that nothing changed."""
    old, new = _next(first, tmp_path / "a", LAYER, edit), _next(first, tmp_path / "b", LAYER, edit)
    data = load(new / QTRLY).data
    _field_type(data)
    (new / QTRLY).write_text(dump_yaml(data), encoding="utf-8")
    why = "layer employment-wages names roles, and the list does not tell them apart"
    assert changes.lines(new, old) == [f"CHANGES  not compared: the previous release: {why}"]
    assert changes.lines(new, first) == [f"CHANGES  not compared: the release: {why}"]
    assert changes.lines(first, old) == [f"CHANGES  not compared: the previous release: {why}"]
    said, reason = changes.notes(new, old)
    assert reason == f"the previous release: {why}" and "not compared" in said


def test_releases_of_two_schema_major_versions_are_not_compared(
    first: Path, tmp_path: Path
) -> None:
    out = _next(first, tmp_path, LAYER, lambda data: None)
    version = (out / "VERSION").read_text(encoding="utf-8")
    (out / "VERSION").write_text(
        version.replace(f"schema_version: {SCHEMA_VERSION}", "schema_version: 9.0.0"),
        encoding="utf-8",
    )
    major = SCHEMA_VERSION.split(".")[0]
    assert changes.lines(out, first) == [
        f"CHANGES  not compared: schema major versions differ ({major} and 9): "
        "releases are not compared across them"
    ]


def test_what_the_list_does_not_compare_gives_an_empty_list(first: Path, tmp_path: Path) -> None:
    """A changed evidence record, a field no measure, concept, join, current-row rule or key
    names, a removed corpus item and a derived file of another form are not in the list."""
    out = tmp_path / "v2"
    shutil.copytree(first, out)
    entity = load(out / QTRLY).data
    named = {name for e, name in _named(load(out / LAYER).data) if e == "qtrly"}
    spare = next(f for f in entity["fields"] if f["name"] not in named)
    spare["type"] = "VARCHAR"
    (out / QTRLY).write_text(dump_yaml(entity), encoding="utf-8")
    record = sorted((out / "evidence").rglob("*.yaml"))[0]
    record.write_text(record.read_text(encoding="utf-8") + "# read again\n", encoding="utf-8")
    sorted((out / "semantic" / "employment-wages" / "corpus").iterdir())[0].unlink()
    (out / "semantic" / "employment-wages" / "generated" / "joins.tsv").unlink()
    old, new, found = changes.compare(out, first)
    assert found == []
    assert changes.render(old, new, found)[1] == "      no change of the classes compared"


def _named(layer: dict[str, Any]) -> set[tuple[str, str]]:
    named: set[tuple[str, str]] = set()
    for item in [*layer["concepts"], *layer["measures"]]:
        named |= changes._refs(item)
    return named


def _lines(out: Path, previous: Path) -> tuple[int, list[str]]:
    result = runner.invoke(app, ["check", "--release", str(out), "--previous", str(previous)])
    return result.exit_code, result.stdout.splitlines()


def test_the_command_prints_the_list_before_the_verdict_and_keeps_the_verdict(
    first: Path, tmp_path: Path
) -> None:
    code, printed = _lines(_next(first, tmp_path, LAYER, _expression), first)
    at = printed.index(
        f"CHANGES  for a consumer since release 0.1.0 (framework {__version__}, "
        f"schemas {SCHEMA_VERSION}); they do not change the verdict"
    )
    assert printed[at + 1 : at + 5] == [
        "      same ID, other meaning (1)",
        "        employment-wages: measure total_wages: expression",
        "            was: qtrly.total_qtrly_wages",
        "            now: qtrly.taxable_qtrly_wages",
    ]
    assert printed[-2].startswith("      not compared: ")
    assert (code, printed[-1]) == (0, "gate: pass")


def test_the_command_prints_the_list_when_the_release_stage_fails(
    first: Path, tmp_path: Path
) -> None:
    out = _next(first, tmp_path, LAYER, _status)
    (out / "registers" / "findings" / "F-0013.yaml").unlink()
    code, printed = _lines(out, first)
    assert "FAIL  release (1)" in printed
    assert "        employment-wages: layer: status" in printed
    assert (code, printed[-1]) == (1, "gate: fail")


def test_without_a_previous_release_no_list_is_printed(first: Path) -> None:
    result = runner.invoke(app, ["check", "--release", str(first)])
    assert "CHANGES" not in result.stdout
    assert check(first).listed == ()


def test_a_release_an_older_framework_wrote_is_compared(first: Path, tmp_path: Path) -> None:
    """VERSION names another framework; the join table has the form it wrote (D-046)."""
    out = _next(first, tmp_path, LAYER, _add)
    older = tmp_path / "v0"
    shutil.copytree(first, older)
    version = (older / "VERSION").read_text(encoding="utf-8")
    (older / "VERSION").write_text(
        version.replace(f"framework_version: {__version__}", "framework_version: 0.3.1"),
        encoding="utf-8",
    )
    table = older / "semantic" / "employment-wages" / "generated" / "joins.tsv"
    rows = table.read_text(encoding="utf-8").splitlines()
    table.write_text("\n".join("\t".join(r.split("\t")[:6]) for r in rows) + "\n", encoding="utf-8")
    listed = check(out, older).listed
    assert listed[1] == (
        f"      this is release 0.1.0 (framework {__version__}, schemas {SCHEMA_VERSION}); "
        "only authored files are compared"
    )
    assert listed[2:4] == (
        "      added (1)",
        "        employment-wages: measure total_wages_again: new in the layer",
    )


def _entity_hazard(data: dict[str, Any]) -> None:
    data["hazards"] = [*data.get("hazards", []), "H-0001"]


def _named_field(data: dict[str, Any], name: str = "oty_month3_emplvl_chg") -> dict[str, Any]:
    return next(f for f in data["fields"] if f["name"] == name)


def _field_hazard(data: dict[str, Any]) -> None:
    _named_field(data)["hazards"] = ["H-0001"]


def _field_repeated(data: dict[str, Any]) -> None:
    _named_field(data)["repeated"] = True


def _field_values(data: dict[str, Any]) -> None:
    _named_field(data)["values"] = [0, 1]


def _field_meaning(data: dict[str, Any]) -> None:
    _named_field(data)["meaning"] = "The change, in other words."


def _entity_status(data: dict[str, Any]) -> None:
    data["status"] = "deprecated" if data["status"] != "deprecated" else "draft"


def _industry(data: dict[str, Any]) -> dict[str, Any]:
    return next(r for r in data["relationships"] if r["key"] == "to-industry")


def _discriminator(data: dict[str, Any]) -> None:
    _industry(data)["discriminator"] = "own_code"


def _relationship_status(data: dict[str, Any]) -> None:
    _industry(data)["status"] = "unresolved"


def _mechanism(data: dict[str, Any]) -> None:
    relationship = _industry(data)
    relationship["mechanism"] = (
        "derivation" if relationship["mechanism"] != "derivation" else "inferred_join"
    )


def _join_field(data: dict[str, Any]) -> None:
    _named_field(data, "industry_code")["type"] = "INTEGER"


def _retired(data: dict[str, Any]) -> None:
    data["status"] = "retired"


def _no_longer_applies(data: dict[str, Any]) -> None:
    data["applies_to"].remove("qtrly")
    data["applies_to"].append("industry_titles")


def _rewritten(data: dict[str, Any]) -> None:
    data["description"] = "Another description of the same hazard."


def _dialect(data: dict[str, Any]) -> None:
    data["dialect"] = "postgres"


H2 = "registers/hazards/H-0002.yaml"
READ_BY_A_LAYER = [
    (QTRLY, _entity_hazard, [(changes.HAZARD, "entity qtrly")]),
    (QTRLY, _field_hazard, [(changes.HAZARD, FIELD)]),
    (QTRLY, _field_repeated, [(changes.MEANING, FIELD)]),
    (QTRLY, _field_values, [(changes.MEANING, FIELD)]),
    (QTRLY, _field_meaning, [(changes.TEXT, FIELD)]),
    (QTRLY, _entity_status, [(changes.OTHER, "entity qtrly")]),
    (QTRLY, _discriminator, [(changes.MEANING, "join qtrly.to-industry")]),
    (QTRLY, _relationship_status, [(changes.OTHER, "join qtrly.to-industry")]),
    (QTRLY, _mechanism, [(changes.OTHER, "join qtrly.to-industry")]),
    (H2, _retired, [(changes.OTHER, "hazard H-0002")]),
    (
        H2,
        _no_longer_applies,
        [(changes.HAZARD, "entity industry_titles"), (changes.OTHER, "entity qtrly")],
    ),
    (H2, _rewritten, [(changes.TEXT, "hazard H-0002")]),
]


@pytest.mark.parametrize(("file", "edit", "expected"), READ_BY_A_LAYER)
def test_a_change_of_what_a_layer_reads_is_never_silent(
    first: Path, tmp_path: Path, file: str, edit: Any, expected: list[tuple[str, str]]
) -> None:
    _, _, found = changes.compare(_next(first, tmp_path, file, edit), first)
    assert sorted({(c.kind, c.element) for c in found}) == sorted(expected)


def test_a_field_a_join_names_is_compared(first: Path, tmp_path: Path) -> None:
    _, _, found = changes.compare(_next(first, tmp_path, QTRLY, _join_field), first)
    assert [(c.kind, c.what) for c in found] == [(changes.MEANING, "type")]
    assert found[0].element.startswith("field qtrly.industry_code (named by ")
    assert "join qtrly.to-industry" in found[0].element


def test_another_dialect_of_the_source_of_an_entity_is_listed(first: Path, tmp_path: Path) -> None:
    source = load(first / QTRLY).data["source"]
    out = _next(first, tmp_path, f"sources/{source}.yaml", _dialect)
    _, _, found = changes.compare(out, first)
    assert found
    assert {(c.kind, c.what) for c in found} == {(changes.MEANING, f"source {source}: dialect")}


def _hazards_as_a_map(data: dict[str, Any]) -> None:
    _measure(data, "total_wages")["hazards"] = [{"id": "H-0001"}]


def _untested_as_a_text(data: dict[str, Any]) -> None:
    data["untested"] = ["total_wages"]


def _nested_deep(data: dict[str, Any]) -> None:
    _measure(data, "total_wages")["expression"] = (
        "(" * 3000 + "qtrly.total_qtrly_wages" + ")" * 3000
    )


@pytest.mark.parametrize("edit", [_hazards_as_a_map, _untested_as_a_text, _nested_deep])
def test_a_file_the_list_does_not_read_keeps_the_stages_and_the_verdict(
    first: Path, tmp_path: Path, edit: Any
) -> None:
    """Whatever the list cannot read, the report is the one without the list plus one line."""
    out = _next(first, tmp_path, LAYER, edit)
    code, printed = _lines(out, first)
    alone = runner.invoke(app, ["check", "--release", str(out)])
    said = [line for line in printed if line.startswith("CHANGES") or line.startswith("       ")]
    assert len(said) <= 1 or said[0].startswith("CHANGES  for a consumer")
    assert any(line.startswith("CHANGES  ") for line in printed)
    assert code == alone.exit_code
    assert printed[-1] == alone.stdout.splitlines()[-1]
    assert [line for line in printed if line[:4] in ("PASS", "FAIL", "SKIP")] == [
        line for line in alone.stdout.splitlines() if line[:4] in ("PASS", "FAIL", "SKIP")
    ]


def test_an_error_of_the_list_is_one_line(first: Path, tmp_path: Path, monkeypatch: Any) -> None:
    def fails(*_: Any) -> None:
        raise RecursionError("too deep")

    monkeypatch.setattr(changes, "compare", fails)
    assert changes.lines(first, tmp_path) == [
        "CHANGES  not compared: a file of one of the two releases has a form the comparison "
        "does not read (RecursionError)"
    ]


def test_an_entity_file_that_is_gone_is_listed_as_removed(first: Path, tmp_path: Path) -> None:
    out = _next(first, tmp_path, LAYER, lambda data: None)
    (out / QTRLY).unlink()
    _, _, found = changes.compare(out, first)
    assert {(c.kind, c.element) for c in found if c.kind == changes.REMOVED} == {
        (changes.REMOVED, "entity qtrly"),
        (changes.REMOVED, "join qtrly.to-area"),
        (changes.REMOVED, "join qtrly.to-industry"),
    }


def test_a_field_that_several_elements_name_is_listed_once(first: Path, tmp_path: Path) -> None:
    def edit(data: dict[str, Any]) -> None:
        field = _named_field(data, "disclosure_code")
        field["values"] = [*field.get("values", []), "-x"]

    _, _, found = changes.compare(_next(first, tmp_path, QTRLY, edit), first)
    assert [(c.kind, c.what, c.after) for c in found] == [
        (changes.MEANING, "values: item added", '"-x"')
    ]
    named = found[0].element.removeprefix("field qtrly.disclosure_code (named by ").split(", ")
    assert len(named) > 1 and all(n.split(" ")[0] in ("concept", "measure") for n in named)


def test_a_text_that_left_a_list_is_shown_in_quotes(first: Path, tmp_path: Path) -> None:
    def edit(data: dict[str, Any]) -> None:
        concept = next(c for c in data["concepts"] if c["id"] == "ownership")
        assert isinstance(concept["values"][0], str)
        concept["values"] = concept["values"][1:]

    values = next(c for c in load(first / LAYER).data["concepts"] if c["id"] == "ownership")[
        "values"
    ]
    _, _, found = changes.compare(_next(first, tmp_path, LAYER, edit), first)
    assert [(c.what, c.before, c.after) for c in found] == [
        ("values: item removed", f'"{values[0]}"', None)
    ]


Edit = Callable[[dict[str, Any]], None]


def _nest(path: str, first: bool) -> Edit:
    """Puts a nested field beside the top-level field that has the same name."""

    def edit(data: dict[str, Any]) -> None:
        name = path.split(".")[-1]
        at = data["fields"].index(_named_field(data, name))
        field = {"name": name, "path": path, "type": "VARCHAR", "nullable": True}
        data["fields"].insert(at if first else at + 1, field | {"meaning": "As sent."})

    return edit


def _retype(address: str) -> Edit:
    def edit(data: dict[str, Any]) -> None:
        (field,) = [f for f in data["fields"] if (f.get("path") or f["name"]) == address]
        assert field["type"] == "VARCHAR"
        field["type"] = "INTEGER"

    return edit


def _all(*edits: Edit) -> Edit:
    def edit(data: dict[str, Any]) -> None:
        for one in edits:
            one(data)

    return edit


def _pair(
    first: Path, tmp_path: Path, both: Edit, then: Edit, file: str = QTRLY
) -> list[changes.Change]:
    """The changes between two releases that both hold one edit, the newer one another too."""
    old = _next(first, tmp_path / "old", file, both)
    return changes.compare(_next(old, tmp_path / "new", QTRLY, then), old)[2]


ORDERS = pytest.mark.parametrize("nested_first", [True, False], ids=["before", "after"])
PATHS = pytest.mark.parametrize(
    "path", ["meta.industry_code", "a.b.c.d.industry_code", "order.not.industry_code"]
)


@ORDERS
@PATHS
def test_a_nested_field_of_the_same_name_hides_no_change(
    first: Path, tmp_path: Path, path: str, nested_first: bool
) -> None:
    """The address of a field is its path, and its name when it is not nested (D-050)."""
    plain = _pair(first, tmp_path / "plain", lambda data: None, _retype("industry_code"))
    assert [(c.kind, c.what, c.before, c.after) for c in plain] == [
        (changes.MEANING, "type", "VARCHAR", "INTEGER")
    ]
    nest = _nest(path, nested_first)
    assert _pair(first, tmp_path / "named", nest, _retype("industry_code")) == plain
    assert _pair(first, tmp_path / "unnamed", nest, _retype(path)) == []


@ORDERS
@PATHS
def test_a_nested_field_a_join_names_is_compared(
    first: Path, tmp_path: Path, path: str, nested_first: bool
) -> None:
    def join(data: dict[str, Any]) -> None:
        _industry(data)["join"] = f"qtrly.{path} = industry_titles.industry_code"

    both = _all(_nest(path, nested_first), join)
    assert _pair(first, tmp_path / "named", both, _retype(path)) == [
        changes.Change(
            changes.MEANING,
            "employment-wages",
            f"field qtrly.{path} (named by join qtrly.to-industry)",
            "type",
            "VARCHAR",
            "INTEGER",
        )
    ]
    (other,) = _pair(first, tmp_path / "other", both, _retype("industry_code"))
    assert other.element.startswith("field qtrly.industry_code (named by ")
    assert "join " not in other.element


@ORDERS
@pytest.mark.parametrize(
    "names",
    [
        {"field": "qtrly.meta.industry_code"},
        {"distinct": ["qtrly.meta.industry_code"]},
        {"predicate": "qtrly.meta.industry_code = qtrly.own_code"},
    ],
    ids=lambda names: next(iter(names)),
)
def test_a_nested_field_a_concept_names_is_compared(
    first: Path, tmp_path: Path, names: dict[str, Any], nested_first: bool
) -> None:
    def concept(data: dict[str, Any]) -> None:
        data["concepts"].append({"id": "sent_industry", "meaning": "As sent.", **names})

    nested = _next(first, tmp_path / "v1", QTRLY, _nest("meta.industry_code", nested_first))
    found = _pair(nested, tmp_path, concept, _retype("meta.industry_code"), LAYER)
    assert [(c.kind, c.element, c.what) for c in found] == [
        (
            changes.MEANING,
            "field qtrly.meta.industry_code (named by concept sent_industry)",
            "type",
        )
    ]


@pytest.mark.parametrize("key", ["join", "predicate"])
@pytest.mark.parametrize(
    ("entity", "name"),
    [
        ("industry_titles", "not"),
        ("industry_titles", "select"),
        ("industry_titles", "order-date"),
        ("industry-titles", "industry_code"),
        ("2024", "industry_code"),
    ],
)
def test_a_name_sql_does_not_read_as_one_is_read_from_a_condition(
    key: str, entity: str, name: str
) -> None:
    named = changes._refs({key: f"qtrly.{name} = {entity}.{name}"})
    assert named == {("qtrly", name), (entity, name)}


def test_a_call_or_a_literal_in_a_predicate_hides_no_column() -> None:
    named = changes._refs({"predicate": "lower(qtrly.own_code) = lower(qtrly.size_code)"})
    assert named == {("qtrly", "own_code"), ("qtrly", "size_code")}
    assert changes._refs({"predicate": "qtrly.own_code = 'a.b'"}) == {("qtrly", "own_code")}


def test_every_condition_of_a_join_is_read() -> None:
    join = (
        "qtrly.industry_code = industry_titles.industry_code "
        "AND qtrly.own_code = industry_titles.meta.own_code"
    )
    assert changes._refs({"join": join}) == {
        ("qtrly", "industry_code"),
        ("industry_titles", "industry_code"),
        ("qtrly", "own_code"),
        ("industry_titles", "meta.own_code"),
    }


def test_a_nested_field_does_not_stand_for_a_field_that_left(first: Path, tmp_path: Path) -> None:
    def leave(data: dict[str, Any]) -> None:
        data["fields"].remove(_named_field(data, "industry_code"))

    (found,) = _pair(first, tmp_path, _nest("meta.industry_code", False), leave)
    assert (found.kind, found.what) == (changes.MEANING, "no longer in the entity")
    assert found.element.startswith("field qtrly.industry_code (named by ")


def _with(address: str, **keys: Any) -> Edit:
    """Adds a field that nothing in the model names."""

    def edit(data: dict[str, Any]) -> None:
        name = address.split(".")[-1]
        field = {"name": name, "type": "VARCHAR", "nullable": True, "meaning": "As sent."}
        data["fields"].append(field | ({"path": address} if address != name else {}) | keys)

    return edit


def _link(key: str, **keys: Any) -> Edit:
    def edit(data: dict[str, Any]) -> None:
        next(r for r in data["relationships"] if r["key"] == key).update(keys)

    return edit


def _targets(address: str) -> dict[str, Any]:
    return {
        "to": ["industry_titles", "size_titles"],
        "join": {
            "industry_titles": "qtrly.industry_code = industry_titles.industry_code",
            "size_titles": f"qtrly.{address} = size_titles.size_code",
        },
    }


@pytest.mark.parametrize("address", ["sent", "meta.sent"])
@pytest.mark.parametrize(
    "keys",
    [lambda a: {"discriminator": a}, lambda a: {"first_period": a}, _targets],
    ids=["discriminator", "first_period", "set of targets"],
)
def test_a_field_a_join_names_outside_one_condition_is_compared(
    first: Path, tmp_path: Path, keys: Callable[[str], dict[str, Any]], address: str
) -> None:
    both = _all(_with(address), _link("to-industry", **keys(address)))
    assert _pair(first, tmp_path / "kept", both, _retype(address)) == [
        changes.Change(
            changes.MEANING,
            "employment-wages",
            f"field qtrly.{address} (named by join qtrly.to-industry)",
            "type",
            "VARCHAR",
            "INTEGER",
        )
    ]
    # the layer has no join to the sizes
    other = _all(_with(address), _link("to-size", **keys(address)))
    assert _pair(first, tmp_path / "other", other, _retype(address)) == []


@pytest.mark.parametrize(
    ("edit", "element"),
    [
        (
            lambda data: data["concepts"].append(
                {
                    "id": "sent_values",
                    "meaning": "As sent.",
                    "values_table": {"entity": "qtrly", "columns": ["own_code", "sent"]},
                }
            ),
            "concept sent_values",
        ),
        (
            lambda data: _measure(data, "total_wages").update(
                rollups=[
                    {"hierarchy": "area_titles.in-state", "field": field}
                    for field in ("own_code", "sent")
                ]
            ),
            "measure total_wages",
        ),
    ],
    ids=["values table", "rollup"],
)
def test_a_field_of_a_values_table_or_a_rollup_is_compared(
    first: Path, tmp_path: Path, edit: Edit, element: str
) -> None:
    sent = _next(first, tmp_path / "v1", QTRLY, _with("sent"))
    found = _pair(sent, tmp_path, edit, _retype("sent"), LAYER)
    assert [(c.kind, c.element, c.what) for c in found] == [
        (changes.MEANING, f"field qtrly.sent (named by {element})", "type")
    ]


def _repeat(address: str) -> Edit:
    def edit(data: dict[str, Any]) -> None:
        (field,) = [f for f in data["fields"] if (f.get("path") or f["name"]) == address]
        field["repeated"] = not field.get("repeated", False)

    return edit


def _concept(name: str, address: str) -> Edit:
    concept = {"id": name, "meaning": "As sent.", "field": f"qtrly.{address}"}
    return lambda data: data["concepts"].append(concept)


ITEMS = _all(*map(_with, ("items", "items.part", "items.part.code", "items.price")))


@pytest.mark.parametrize("address", ["items", "items.part"])
def test_an_array_that_comes_to_hold_a_named_field_is_listed(
    first: Path, tmp_path: Path, address: str
) -> None:
    """A row then has many values of the named field, or none (D-057)."""
    fields = _next(first, tmp_path / "v1", QTRLY, ITEMS)
    concept = _concept("sent", "items.part.code")
    element = f"field qtrly.{address} (holds a field named by concept sent)"
    assert _pair(fields, tmp_path, concept, _repeat(address), LAYER) == [
        changes.Change(changes.MEANING, "employment-wages", element, "repeated", "false", "true")
    ]


@pytest.mark.parametrize(
    "edit",
    [
        _retype("items"),
        _repeat("items.price"),
        lambda data: data["fields"][-4].update(repeated=False),
    ],
    ids=["another type", "an array beside", "the default written out"],
)
def test_nothing_else_of_a_field_that_holds_a_named_one_is_compared(
    first: Path, tmp_path: Path, edit: Edit
) -> None:
    fields = _next(first, tmp_path / "v1", QTRLY, ITEMS)
    assert _pair(fields, tmp_path, _concept("sent", "items.part.code"), edit, LAYER) == []


def test_an_array_that_holds_fields_of_several_elements_names_them_all(
    first: Path, tmp_path: Path
) -> None:
    fields = _next(first, tmp_path / "v1", QTRLY, ITEMS)
    both = _all(
        _concept("sent", "items.part.code"),
        _concept("again", "items.part.code"),
        _concept("price", "items.price"),
    )
    (found,) = _pair(fields, tmp_path, both, _repeat("items"), LAYER)
    holds = "holds a field named by concept again, concept price, concept sent"
    assert found.element == f"field qtrly.items ({holds})"


def test_a_field_that_left_says_nothing_of_the_array_around_it(first: Path, tmp_path: Path) -> None:
    """The line that it left says more."""

    def leave(data: dict[str, Any]) -> None:
        data["fields"] = [f for f in data["fields"] if f.get("path") != "items.price"]

    fields = _next(first, tmp_path / "v1", QTRLY, ITEMS)
    concept = _next(fields, tmp_path / "v1n", LAYER, _concept("price", "items.price"))
    new = _next(concept, tmp_path / "v2", QTRLY, _all(_repeat("items"), leave))
    assert [(c.element, c.what) for c in changes.compare(new, concept)[2]] == [
        ("field qtrly.items.price (named by concept price)", "no longer in the entity")
    ]


@pytest.mark.parametrize("came", [True, False])
def test_an_array_that_one_release_does_not_list_is_said_to_be_so(
    first: Path, tmp_path: Path, came: bool
) -> None:
    """Nothing wrote that it was no array."""
    without = _next(first, tmp_path / "v1", QTRLY, _with("items.sku"))
    without = _next(without, tmp_path / "v1n", LAYER, _concept("sent", "items.sku"))
    listed = _next(without, tmp_path / "v2n", QTRLY, _with("items", repeated=True))
    old, new = (without, listed) if came else (listed, without)
    (found,) = changes.compare(new, old)[2]
    assert found.element == "field qtrly.items (holds a field named by concept sent)"
    said = ("(not listed)", "true")
    assert (found.what, (found.before, found.after)) == ("repeated", said if came else said[::-1])


def test_a_named_field_that_comes_to_say_it_is_no_array_is_no_change(
    first: Path, tmp_path: Path
) -> None:
    def state(data: dict[str, Any]) -> None:
        _named_field(data)["repeated"] = False

    stated = _next(first, tmp_path / "v1", QTRLY, state)
    assert changes.compare(stated, first)[2] == changes.compare(first, stated)[2] == []


def test_an_array_that_is_named_itself_is_listed_once(first: Path, tmp_path: Path) -> None:
    fields = _next(first, tmp_path / "v1", QTRLY, ITEMS)
    both = _all(_concept("sent", "items"), _concept("sent_price", "items.price"))
    (found,) = _pair(fields, tmp_path, both, _repeat("items"), LAYER)
    assert (found.element, found.what) == ("field qtrly.items (named by concept sent)", "repeated")


def _ruled(rule: str | None, **item: Any) -> Edit:
    """States the current-row rule of an entity on the item of the layer."""

    def edit(data: dict[str, Any]) -> None:
        next(e for e in data["entities"] if e["entity"] == "qtrly").update(
            {"current_row_rule": rule, **item}
        )

    return edit


def _with_rule(first: Path, tmp_path: Path, address: str, rule: str) -> Path:
    def key(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = rule

    return _next(first, tmp_path / "ruled", QTRLY, _all(_with(address), key))


@pytest.mark.parametrize("address", ["sent", "meta.sent"])
def test_a_field_the_current_row_rule_names_is_compared(
    first: Path, tmp_path: Path, address: str
) -> None:
    rule = f"{address} IS NULL"
    ruled = _with_rule(first, tmp_path, address, rule)
    assert _pair(ruled, tmp_path, _ruled(rule), _retype(address), LAYER) == [
        changes.Change(
            changes.MEANING,
            "employment-wages",
            f"field qtrly.{address} (named by current-row rule of qtrly)",
            "type",
            "VARCHAR",
            "INTEGER",
        )
    ]


def test_a_field_of_the_rule_that_left_the_entity_is_listed(first: Path, tmp_path: Path) -> None:
    """The gate does not ask that the entity lists the fields of its rule."""

    def leave(data: dict[str, Any]) -> None:
        data["fields"].remove(_named_field(data, "sent"))

    ruled = _with_rule(first, tmp_path, "sent", "qtrly.sent IS NULL")
    (found,) = _pair(ruled, tmp_path, _ruled("qtrly.sent IS NULL"), leave, LAYER)
    assert (found.kind, found.what) == (changes.MEANING, "no longer in the entity")
    assert found.element == "field qtrly.sent (named by current-row rule of qtrly)"


@pytest.mark.parametrize("rows", ["all_versions", "picked_by_join"])
def test_a_layer_that_reads_by_no_rule_reads_no_field_of_it(
    first: Path, tmp_path: Path, rows: str
) -> None:
    ruled = _with_rule(first, tmp_path, "sent", "sent IS NULL")
    assert _pair(ruled, tmp_path, _ruled(None, rows=rows), _retype("sent"), LAYER) == []


def test_a_field_of_another_entity_that_the_rule_reads_is_compared(
    first: Path, tmp_path: Path
) -> None:
    """The layer needs no join to it, and does not hold it."""
    rule = "own_code IN (SELECT s.size_code FROM size_titles s WHERE s.size_title IS NOT NULL)"
    old = _next(first, tmp_path / "ruled", LAYER, _ruled(rule))
    sizes = "physical/entities/size_titles.yaml"
    new = _next(old, tmp_path / "new", sizes, _retype("size_title"))
    assert changes.compare(new, old)[2] == [
        changes.Change(
            changes.MEANING,
            "employment-wages",
            "field size_titles.size_title (named by current-row rule of qtrly)",
            "type",
            "VARCHAR",
            "INTEGER",
        )
    ]


def test_a_field_the_rule_reads_of_an_entity_that_left_the_layer_is_compared(
    first: Path, tmp_path: Path
) -> None:
    """The line about the entity does not say that the rule still reads it."""

    def leave(data: dict[str, Any]) -> None:
        data["entities"] = [e for e in data["entities"] if e["entity"] != "area_titles"]

    rule = _ruled("area_fips IN (SELECT a.area_fips FROM area_titles a WHERE a.area_title <> '')")
    old = _next(first, tmp_path / "ruled", LAYER, rule)
    left = _next(old, tmp_path / "left", LAYER, leave)
    areas = "physical/entities/area_titles.yaml"
    found = changes.compare(_next(left, tmp_path / "new", areas, _retype("area_title")), old)[2]
    assert [(c.kind, c.element, c.what) for c in found] == [
        (changes.REMOVED, "entity area_titles", "no longer in the layer"),
        (
            changes.MEANING,
            "field area_titles.area_title (named by current-row rule of qtrly)",
            "type",
        ),
    ]


def test_the_rule_and_the_key_of_the_newer_release_say_which_fields_are_read(
    first: Path, tmp_path: Path
) -> None:
    """A field that only the older ones name is read no more."""

    def keyed(address: str) -> Edit:
        return lambda data: data["keys"].update(unique=[[address]])

    names = ("rule_was", "rule_is", "key_was", "key_is")
    old = _next(first, tmp_path / "v1", QTRLY, _all(*map(_with, names), keyed("key_was")))
    old = _next(old, tmp_path / "v1r", LAYER, _ruled("rule_was IS NULL"))
    new = _next(old, tmp_path / "v2", QTRLY, _all(*map(_retype, names), keyed("key_is")))
    new = _next(new, tmp_path / "v2r", LAYER, _ruled("rule_is IS NULL"))
    found = changes.compare(new, old)[2]
    assert [c.element for c in found if c.what == "type"] == [
        "field qtrly.key_is (named by key of qtrly)",
        "field qtrly.rule_is (named by current-row rule of qtrly)",
    ]


# "x" is a text in MySQL and a name elsewhere
MYSQL = '"x" = 1 OR `valid_to` IS NULL'


@pytest.mark.parametrize(
    ("source", "rule", "found"),
    [
        ({"engine": "mysql"}, MYSQL, {("genre", "valid_to")}),
        ({"engine": "a-new-one", "dialect": "mysql"}, MYSQL, {("genre", "valid_to")}),
        ({"engine": "a-new-one"}, "valid_to IS NULL", {("genre", "valid_to")}),
        ({"engine": "mysql"}, None, set()),
        ({"engine": "mysql"}, 7, set()),
    ],
)
def test_a_rule_is_read_in_the_dialect_of_the_newer_source(
    source: dict[str, str], rule: Any, found: set[tuple[str, str]]
) -> None:
    fields = [{"name": "valid_to"}, {"name": "x"}]
    genre = {"physical_name": "genre", "source": "shop", "fields": fields}
    old, new = (
        changes.Release(Path(), {}, {}, {"genre": genre}, {}, {"shop": read})
        for read in ({"engine": "duckdb"}, source)
    )
    assert changes._rule_refs("genre", rule, old, new) == found


@pytest.mark.parametrize("address", ["sent", "meta.sent"])
@pytest.mark.parametrize(
    "keys",
    [
        lambda a: {"primary": [a]},
        lambda a: {"unique": [["area_fips"], ["own_code", a]]},
        lambda a: {"versions": "per_change", "version_of": [a]},
    ],
    ids=["primary", "unique", "version_of"],
)
def test_a_field_a_key_names_is_compared(
    first: Path, tmp_path: Path, keys: Callable[[str], dict[str, Any]], address: str
) -> None:
    def key(data: dict[str, Any]) -> None:
        data["keys"].update(keys(address))

    (found,) = _pair(first, tmp_path, _all(_with(address), key), _retype(address))
    assert (found.kind, found.what) == (changes.MEANING, "type")
    assert found.element == f"field qtrly.{address} (named by key of qtrly)"


@pytest.mark.parametrize("thing", [None, ["GenreId"]], ids=["no thing", "version_of"])
def test_another_order_of_the_unique_keys_is_text_only_and_changes_no_export(
    tmp_path: Path, thing: list[str] | None
) -> None:
    """``text only`` holds as long as no export reads the order (D-061)."""
    unique = [["GenreId"], ["Name"]]
    exported = []
    for name, keys in (("v1", unique), ("v2", unique[::-1])):

        def genre(data: dict[str, Any], keys: list[list[str]] = keys) -> None:
            data["keys"] |= {"primary": ["GenreId", "Name"], "unique": keys}
            data["keys"] |= {"versions": "per_change"} | ({"version_of": thing} if thing else {})
            # it measured the key as it was, and the gate fails a fact that cites it (D-076)
            data["evidence"].remove("ev-key-duplicates-genre-2026-10-23")

        # a draft layer needs no accepted run, so the model passes its gate
        model = _copy(tmp_path / f"of-{name}", "chinook", genre=genre, layer=_status)
        build(model.root, tmp_path / name, "0.1.0", "2026-10-27")
        exported.append([e.export(model, "customer-purchases") for e in (dbt, ossie)])
    _, _, found = changes.compare(tmp_path / "v2", tmp_path / "v1")
    assert [(c.kind, c.element, c.what) for c in found] == [
        (changes.TEXT, "entity genre", "keys.unique: same items, other order")
    ]
    assert exported[0] == exported[1]
