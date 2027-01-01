"""``fact probe generate`` removes the files it wrote for facts that get no such probe now (#237).

Such a file holds the query of the fact as it was. It was run with the others, its result was
cited from the changed fact, and ``fact status`` called that fact measured.
"""

import shutil
from pathlib import Path

import pytest

from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.model.loader import inspect_model
from factmodel.probes import GENERATED_HEADER
from tests import test_status_measurement as measured
from tests.gate.test_layers import _edit
from tests.probes import test_join_that_compares_nothing as chinook
from tests.probes.helpers import build_model
from tests.probes.test_join_that_compares_nothing import _cli, _probe_files, runner

ROOT = Path(__file__).parents[2]
# reads both tables, and gets no probe: one of its equalities is inside track
ONE_SIDED = "track.GenreId = genre.GenreId AND track.GenreId = track.MediaTypeId"
NOT_AN_EQUALITY = "the join is not an equality between the two ends"
GONE = "no fact of the model gets this probe now"
OF_THE_JOIN = {"fan-out-track-to-genre.yaml", "join-match-track-to-genre.yaml"}
ORDER = "physical/entities/order.yaml"
VERSION = "physical/entities/customer_version.yaml"


def _removed(out: str) -> dict[str, str]:
    """The files the command says it removed, each with its reason."""
    lines = [x.removeprefix("  removed ") for x in out.splitlines() if x.startswith("  removed ")]
    return {
        name.removeprefix("probes/"): why for name, _, why in (x.partition(": ") for x in lines)
    }


def _generate(root: Path, *args: str) -> tuple[set[str], dict[str, str]]:
    """Run the command: the files that went, and those it says it removed. The two agree."""
    before = _probe_files(root).keys()
    out = _cli("probe", "generate", "--root", str(root), *args)
    gone = set(before - _probe_files(root).keys())
    said = _removed(out)
    assert gone == said.keys()
    return gone, said


def _shop(tmp_path: Path) -> Path:
    root = build_model(tmp_path)
    _cli("probe", "generate", "--root", str(root))
    return root


def test_a_join_that_gets_no_probe_any_more_is_not_measured_by_its_old_files(
    tmp_path: Path,
) -> None:
    root = chinook._chinook(tmp_path, ONE_SIDED)
    entity = root / "physical" / "entities" / "track.yaml"
    model = {p: p.read_bytes() for p in (root / "evidence").rglob("*.yaml")}
    model[entity] = entity.read_bytes()
    before = {(e.kind, e.id): e.measure for e in chinook._layer(root).elements}
    assert before["join", chinook.REF] == "measured"

    gone, said = _generate(root)
    assert gone == OF_THE_JOIN
    assert set(said.values()) == {NOT_AN_EQUALITY}
    after = {(e.kind, e.id): e.measure for e in chinook._layer(root).elements}
    assert after == before | {("join", chinook.REF): "no probe applies"}

    # its records and the citations of them stay, and the gate names both citations (D-076)
    assert {p: p.read_bytes() for p in model} == model
    issues = {s.name: s.issues for s in run_gate(root).stages}
    assert issues["references"] == ()
    assert [issue.code for issue in issues["evidence"]] == ["probe_gone", "probe_gone"]


def test_a_join_that_gets_its_probe_again_gets_the_same_files(tmp_path: Path) -> None:
    """A text that does not read for a while costs nothing: a file is made of the model alone,
    and the results of it are in the model still."""
    root = chinook._chinook(tmp_path, chinook.GENRE)
    committed = _probe_files(root)
    _edit(root, f"join: {chinook.GENRE}", "join: track.GenreId =", "physical/entities/track.yaml")
    gone, _ = _generate(root)
    assert gone == OF_THE_JOIN
    _edit(root, "join: track.GenreId =", f"join: {chinook.GENRE}", "physical/entities/track.yaml")
    assert _generate(root) == (set(), {})
    assert _probe_files(root) == committed
    assert {e.measure for e in chinook._layer(root).elements} == {"measured"}


@pytest.mark.parametrize("example", ["chinook", "qcew", "tpch"])
def test_a_model_that_did_not_change_loses_no_file(tmp_path: Path, example: str) -> None:
    root = tmp_path / example
    shutil.copytree(ROOT / "examples" / example, root)
    committed = _probe_files(root)
    assert committed
    assert _generate(root) == (set(), {})
    assert _probe_files(root).keys() == committed.keys()


# each kind of probe loses the fact it tests


def test_a_join_that_may_repeat_rows_loses_the_probe_that_says_it_does_not(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    _edit(root, "many_to_one", "many_to_many", ORDER)
    assert _generate(root)[1] == {"fan-out-order-to-customer.yaml": GONE}


def test_a_current_row_rule(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    ties = "current-row-ties-customer-version.yaml"
    _edit(root, "'\"IsCurrent\" = 1'", "IsCurrent = (1", VERSION)
    gone, said = _generate(root)
    assert gone == {ties}
    assert said[ties].startswith("cannot parse current-row rule: ")
    _edit(root, "IsCurrent = (1", "IsCurrent = 1", VERSION)
    assert _generate(root) == (set(), {})
    assert ties in _probe_files(root)
    _edit(root, "  current_row_rule: IsCurrent = 1\n", "", VERSION)
    assert _generate(root)[1] == {ties: GONE}


def test_a_key_and_a_set_of_values(tmp_path: Path) -> None:
    """A key on a nested field has no probe on SQLite, and the line says so. A field with no
    list of values any more has no fact to test."""
    root = build_model(tmp_path)
    name = "- name: EmailHash\n"
    values = f"{name}  values: [h1]\n"
    _edit(root, name, values, "physical/entities/customer.yaml")
    assert "value-set-customer-email-hash.yaml" not in _probe_files(root)
    _generate(root)
    assert "value-set-customer-email-hash.yaml" in _probe_files(root)
    _edit(root, values, name, "physical/entities/customer.yaml")
    _edit(root, "- CustomerId\n", "- id.CustomerId\n", "physical/entities/customer.yaml")
    assert _generate(root)[1] == {
        "key-duplicates-customer.yaml": "nested field on this dialect",
        "value-set-customer-email-hash.yaml": GONE,
    }


def test_a_field_no_layer_reads_and_a_rollup_of_a_renamed_measure(tmp_path: Path) -> None:
    root = chinook._with_rollup(tmp_path)
    measured._generate(root)
    old = "rollup-employment-employment-in-industry.yaml"
    assert old in _probe_files(root)
    _edit(root, "- id: employment\n", "- id: jobs\n", measured.LAYER)
    assert _generate(root)[1] == {old: GONE}
    assert "rollup-jobs-employment-in-industry.yaml" in _probe_files(root)

    (root / measured.LAYER).unlink()
    gone, said = _generate(root)
    assert "rollup-jobs-employment-in-industry.yaml" in gone
    assert "null-rate-employment-year.yaml" in gone
    assert set(said.values()) == {GONE}
    assert not [x for x in gone if not x.startswith(("null-rate-", "rollup-"))]


def test_an_entity_that_is_not_in_the_model_any_more(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    (root / VERSION).unlink()
    of_it = {x for x in _probe_files(root) if x.endswith("customer-version.yaml")}
    assert len(of_it) == 3
    assert _generate(root, "--source", "shop") == (set(), {})  # no file says whose it was
    assert _generate(root)[1] == dict.fromkeys(of_it, GONE)


# what the command leaves alone


def test_a_file_written_by_hand_stays(tmp_path: Path) -> None:
    root = chinook._chinook(tmp_path, ONE_SIDED)
    path = root / "probes" / "join-match-track-to-genre.yaml"
    mine = path.read_text(encoding="utf-8").replace(GENERATED_HEADER + "\n", "")
    path.write_text(mine, encoding="utf-8")
    assert _generate(root)[0] == {"fan-out-track-to-genre.yaml"}
    assert path.read_text(encoding="utf-8") == mine
    # it tests the join as it did before
    join = next(e for e in chinook._layer(root).elements if e.id == chinook.REF)
    assert join.measure == "measured"


def test_a_generated_file_someone_edited_goes_and_is_named(tmp_path: Path) -> None:
    """The header says not to edit it, and nothing in the file tells the two apart."""
    root = chinook._chinook(tmp_path, ONE_SIDED)
    path = root / "probes" / "join-match-track-to-genre.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "note: Mine.\n", encoding="utf-8")
    assert path.name in _generate(root)[1]


def test_a_generated_file_under_another_name_goes_too(tmp_path: Path) -> None:
    """The model holds the probe by the ID in the file, whatever the file is called."""
    root = chinook._chinook(tmp_path, ONE_SIDED)
    probes = root / "probes"
    (probes / "old").mkdir()
    (probes / "join-match-track-to-genre.yaml").rename(probes / "mine.yaml")
    (probes / "fan-out-track-to-genre.yaml").rename(probes / "old" / "fan-out.yaml")
    out = _cli("probe", "generate", "--root", str(root))
    assert _removed(out).keys() == {"mine.yaml", "old/fan-out.yaml"}
    assert not (probes / "mine.yaml").exists() and not (probes / "old" / "fan-out.yaml").exists()
    join = next(e for e in chinook._layer(root).elements if e.id == chinook.REF)
    assert join.measure == "no probe applies"


def test_a_file_that_stands_for_the_probe_of_its_fact_stays(tmp_path: Path) -> None:
    """A probe is matched by its kind and fact, whatever its ID, so the command writes no second
    one for the fact. Without this one the fact would have none."""
    root = _shop(tmp_path)
    path = root / "probes" / "fan-out-order-to-customer.yaml"
    text = path.read_text(encoding="utf-8")
    path.unlink()
    (root / "probes" / "one-customer.yaml").write_text(
        text.replace("id: fan-out-order-to-customer\n", "id: one-customer\n"), encoding="utf-8"
    )
    assert _generate(root) == (set(), {})
    assert path.name not in _probe_files(root)


def test_an_entity_with_no_dialect_keeps_its_files(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    _edit(root, "source: shop\n", "", VERSION)
    assert _generate(root) == (set(), {})


def _nothing_goes(root: Path) -> None:
    before = _probe_files(root)
    result = runner.invoke(app, ["probe", "generate", "--root", str(root)])
    assert result.exit_code == 1 and result.stdout == ""  # it stops before it writes (D-073)
    assert result.stderr.startswith("the model file ")
    assert _probe_files(root) == before


@pytest.mark.parametrize(
    ("rel", "line"),
    [
        (measured.LAYER, "bad: ["),
        (measured.LAYER, "no_such_key: 1"),
        (measured.LAYER, "label: x"),
        (measured.ENTITY, "bad: ["),
        (measured.ENTITY, "no_such_key: 1"),
        (measured.ENTITY, "label: x"),  # a derived key: the finding is not one of the schema
        (measured.ENTITY, "  scope_basis: x"),  # of the last relationship
    ],
)
def test_nothing_goes_while_a_file_of_the_model_does_not_load(
    tmp_path: Path, rel: str, line: str
) -> None:
    """What the file says is not in the model then, and every probe of it would look old."""
    root = measured._model(tmp_path)
    measured._generate(root)
    path = root / rel
    text = path.read_text(encoding="utf-8")
    path.write_text(f"{text}{line}\n", encoding="utf-8")
    _nothing_goes(root)
    path.write_text(text, encoding="utf-8")
    assert _generate(root) == (set(), {})


@pytest.mark.parametrize(
    ("rel", "part", "copy"),
    [
        (measured.ENTITY, "relationships", "physical/entities/employment copy.yaml"),
        (measured.LAYER, "measures", "semantic/a-copy/layer.yaml"),
    ],
)
def test_nothing_goes_while_two_files_give_one_id(
    tmp_path: Path, rel: str, part: str, copy: str
) -> None:
    """The first file by its path stands in the model, here a copy that says less."""
    root = measured._model(tmp_path)
    measured._generate(root)
    head, _, tail = (root / rel).read_text(encoding="utf-8").partition(f"\n{part}:\n")
    rest = [x for x in tail.splitlines() if not x.startswith(("-", " "))]
    (root / copy).parent.mkdir(exist_ok=True)
    (root / copy).write_text("\n".join([head, *rest, ""]), encoding="utf-8")
    assert all(file.obj is not None for file in inspect_model(root).model.files)  # both load
    _nothing_goes(root)
    (root / copy).unlink()
    assert _generate(root) == (set(), {})


def test_nothing_goes_while_two_relationships_have_one_key(tmp_path: Path) -> None:
    """The layer reads its join from the first of them, so the fields of the other look unread."""
    root = measured._model(tmp_path)
    _edit(root, "[area_code, industry_code, year]", "[industry_code, year]", measured.LAYER)
    measured._generate(root)
    other = (
        "relationships:\n- key: in-area\n  to: areas\n"
        "  join: employment.industry_code = areas.area_title\n  meaning: Another one.\n"
        "  mechanism: inferred_join\n  cardinality: many_to_one\n  evidence: [ev-confirmed]\n"
    )
    _edit(root, "relationships:\n", other, measured.ENTITY)
    _nothing_goes(root)


def test_the_null_rates_stay_while_a_part_of_a_layer_does_not_read(tmp_path: Path) -> None:
    """The part may be the one that reads their field. A probe of another kind still goes."""
    root = measured._model(tmp_path)
    measured._generate(root)
    committed = _probe_files(root)
    _edit(root, "expression: ", "expression: (", measured.LAYER)
    _edit(root, "many_to_one", "many_to_many", measured.ENTITY)
    assert _generate(root)[0] == {"fan-out-employment-in-area.yaml"}
    _edit(root, "expression: (", "expression: ", measured.LAYER)
    _edit(root, "many_to_many", "many_to_one", measured.ENTITY)
    assert _generate(root) == (set(), {})
    assert _probe_files(root) == committed


def test_a_file_that_does_not_load_stops_the_command_where_nothing_would_go(
    tmp_path: Path,
) -> None:
    root = _shop(tmp_path)
    (root / "evidence" / "more.yaml").write_text("bad: [\n", encoding="utf-8")
    _nothing_goes(root)


def test_the_set_of_a_maintenance_pack_limits_what_goes(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    _edit(root, "many_to_one", "many_to_many", ORDER)  # fan_out is not volatile
    _edit(root, "- OrderId\n", "- id.OrderId\n", ORDER)  # key_duplicates is
    assert _generate(root, "--set", "volatile")[0] == {"key-duplicates-order.yaml"}
    assert _generate(root)[0] == {"fan-out-order-to-customer.yaml"}


# one source of two


def _two_sources(tmp_path: Path) -> Path:
    """The layer model with the industries in a source of their own, and a rollup of employment
    over the hierarchy of the industries: no call for one source alone sees both."""
    root = measured._model(tmp_path)
    source = (root / "sources" / "stats-db.yaml").read_text(encoding="utf-8")
    (root / "sources" / "codes-db.yaml").write_text(
        source.replace("id: stats-db\n", "id: codes-db\n"), encoding="utf-8"
    )
    industries = "physical/entities/industries.yaml"
    _edit(root, "source: stats-db\n", "source: codes-db\n", industries)
    measured.computed_parent(root)
    line = "  suppressed: not_applicable\n"
    rollups = "  rollups:\n  - {hierarchy: industries.parent, field: industry_code}\n"
    _edit(root, line, line + rollups, measured.LAYER)
    return root


def test_a_call_for_one_source_removes_the_files_of_that_source_alone(tmp_path: Path) -> None:
    root = _two_sources(tmp_path)
    measured._generate(root)
    rollup = "rollup-employment-industries-parent.yaml"
    assert rollup in _probe_files(root)
    # alone, a source lacks facts that the other one gives; none of them is gone
    for source in ("stats-db", "codes-db"):
        assert _generate(root, "--source", source) == (set(), {})
    before = _probe_files(root)
    result = runner.invoke(
        app, ["probe", "generate", "--root", str(root), "--source", "no-such-db"]
    )
    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr == "source 'no-such-db' is not registered (or its file is invalid)\n"
    assert _probe_files(root) == before

    _edit(root, "many_to_one", "many_to_many", "physical/entities/industries.yaml")
    _edit(root, "many_to_one", "many_to_many", measured.ENTITY)
    assert _generate(root, "--source", "stats-db")[0] == {"fan-out-employment-in-area.yaml"}
    assert _generate(root)[0] == {"fan-out-industries-parent.yaml"}
