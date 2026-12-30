"""A join in which no condition reads both ends (#194): the commands name it and go on.

Such a join holds filters of one end and constants alone, so it says nothing of which rows
belong together. ``fact probe generate`` ended in a traceback on it, and ``fact status`` showed
no element of any layer.
"""

import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.model import joins
from factmodel.model.loader import inspect_model
from factmodel.model.types import Entity
from factmodel.probes import Skipped, generate, probe_id
from factmodel.status import Element, LayerMeasure, status
from tests import test_status_measurement as measured
from tests.gate.test_layers import _edit

ROOT = Path(__file__).parents[2]
runner = CliRunner()

# neither end is held against the other
NOTHING = [
    "a.kind = 0 AND b.kind = 0",
    "a.kind = 0 AND b.kind = 0 AND 1 = 1",
    "(a.kind = 0 AND (b.kind = 0))",
    "a.kind IS NOT NULL AND NOT b.kind IS NULL",
    "(a.kind = 0 OR a.id = 1) AND b.kind IN (0, 1)",
    "a.id = a.kind AND b.id = b.kind",  # the equality form, each condition inside one table
]
# one condition reads both ends, in the forms D-017, D-051 and D-054 count
SOMETHING = [
    "a.id = b.id",
    "b.id = a.id",
    "a.id = b.id AND a.kind = 0 AND b.kind = 0",
    "a.id = b.id AND 1 = 1",
    "a.id >= b.id AND a.kind < b.kind",
    "a.kind = 0 AND (a.id = b.id OR b.kind = 0)",
    "a.id = b.id + a.kind",
    "a.id IS NOT DISTINCT FROM b.id",
]
SELF_NOTHING = [
    "a.kind = 0",
    "a.kind = 0 AND a.id IS NOT NULL",
    "a.kind = 0 AND 0 = a.kind",  # a filter on each row, the source on the left
    "a.kind = 0 AND 1 = 1",
]
SELF_SOMETHING = ["a.kind = a.id", "a.kind = a.id AND a.kind <> 0", "a.id > a.kind + 1"]

TWO_ENDS = (
    "no condition of the join compares a with b; write one that reads a field of each, "
    "such as a.<field> = b.<field>"
)
ONE_TABLE = (
    "no condition of the join compares one row of a with another; write one that reads a field "
    "of the source row on the left and one of the target row on the right, such as "
    "a.<field> = a.<field>"
)


def _entity(eid: str, join: str | None = None, **rel: Any) -> Entity:
    doc: dict[str, Any] = {
        "kind": "entity",
        "id": eid,
        "physical_name": eid,
        "source": "db",
        "grain": f"one row per {eid}",
        "class": "data",
        "status": "draft",
        "keys": {"primary": ["id"]},
        "evidence": ["ev-catalog"],
        "fields": [
            {"name": n, "type": "INTEGER", "nullable": True, "meaning": f"The {n}."}
            for n in ("id", "kind")
        ],
    }
    if join is not None:
        doc["relationships"] = [
            {
                "key": "link",
                "to": rel.pop("to", "b"),
                "join": join,
                "meaning": "A link.",
                "mechanism": "inferred_join",
                "cardinality": rel.pop("cardinality", "many_to_one"),
                "evidence": ["ev-catalog"],
                **rel,
            }
        ]
    return Entity.model_validate(doc)


def _generate(join: str | None, **rel: Any) -> tuple[dict[str, dict[str, Any]], list[Skipped]]:
    entities = {"a": _entity("a", join, **rel), "b": _entity("b")}
    docs, skipped = generate(entities, {}, {"db": "sqlite"})
    return {d["id"]: d for d in docs}, skipped


@pytest.mark.parametrize("cardinality", ["many_to_one", "many_to_many", "unknown"])
@pytest.mark.parametrize("join", NOTHING)
def test_generate_names_the_join_and_writes_every_other_probe(join: str, cardinality: str) -> None:
    docs, skipped = _generate(join, cardinality=cardinality)
    assert skipped == [Skipped("a.link", TWO_ENDS)]
    without_the_join, _ = _generate(None)
    assert docs == without_the_join
    assert docs  # the row counts and the keys of both entities


@pytest.mark.parametrize("join", SELF_NOTHING)
def test_a_self_reference_that_compares_no_two_rows_is_named(join: str) -> None:
    docs, skipped = _generate(join, to="a")
    assert skipped == [Skipped("a.link", ONE_TABLE)]
    assert docs == _generate(None)[0]


@pytest.mark.parametrize(
    ("join", "to"), [*((j, "b") for j in SOMETHING), *((j, "a") for j in SELF_SOMETHING)]
)
def test_a_join_with_one_condition_that_reads_both_ends_keeps_its_probes(
    join: str, to: str
) -> None:
    docs, skipped = _generate(join, to=to)
    assert skipped == []
    assert {"join-match-a-link", "fan-out-a-link"} <= docs.keys()
    assert joins.nothing_compared(join, "a", to) is None


@pytest.mark.parametrize("join", ["LOWER(a.id) = LOWER(b.id)", "(a.id = b.id)"])
def test_a_join_the_loader_refuses_is_not_said_to_compare_nothing(join: str) -> None:
    """Read as the equality form, such a text names no entity on a side: ``LOWER(a``."""
    assert joins.nothing_compared(join, "a", "b") is None


def test_a_stated_number_of_repeated_rows_does_not_give_the_join_a_probe() -> None:
    expected = {"repeated_rows": 3, "reason": "Known."}
    docs, skipped = _generate(NOTHING[0], expected=expected)
    assert skipped == [Skipped("a.link", TWO_ENDS)]
    assert not {"join-match-a-link", "fan-out-a-link"} & docs.keys()


def test_a_first_period_is_no_comparison() -> None:
    _, skipped = _generate("a.kind = 0", to="a", first_period="id")
    assert skipped == [Skipped("a.link", ONE_TABLE)]


# the CLI, on a copy of Chinook whose layer is reviewed and holds the join

REF = "track.to-genre"
GENRE = "track.GenreId = genre.GenreId"
REASON = joins.nothing_compared("track.GenreId = 1 AND genre.GenreId = 1", "track", "genre")


def _cli(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _chinook(tmp_path: Path, join: str) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    _edit(root, f"join: {GENRE}", f"join: {join}", "physical/entities/track.yaml")
    return root


def _layer(root: Path) -> LayerMeasure:
    (layer,) = status(root).layers
    return layer


def _probe_files(root: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in (root / "probes").glob("*.yaml")}


@pytest.mark.parametrize(
    "join",
    [
        "track.GenreId = 1 AND genre.GenreId = 1",
        "track.GenreId = 1 AND genre.GenreId = 1 AND 1 = 1",
        "track.GenreId = track.GenreId AND genre.GenreId = genre.GenreId",
    ],
)
def test_status_shows_every_other_element_as_before(tmp_path: Path, join: str) -> None:
    before = _layer(ROOT / "examples" / "chinook")
    root = _chinook(tmp_path, join)
    after = _layer(root)
    gone = {("join", REF), ("key", "genre(GenreId)")}
    kept = [e for e in before.elements if (e.kind, e.id) not in gone]
    assert len(kept) == len(before.elements) - 2
    assert [e for e in after.elements if e.id != REF] == kept
    # its old probes and their results are in the model still, and say nothing of it now
    assert (root / "probes" / "join-match-track-to-genre.yaml").is_file()
    assert [e for e in after.elements if e.id == REF] == [
        Element("join", REF, "no probe applies", (), REASON or "")
    ]
    assert [(u.part, u.reason) for u in after.unread] == [
        (f"target key of join {REF}", "the join compares no field of it")
    ]
    out = _cli("status", "--root", str(root))
    assert f"    no probe applies: join {REF} ({REASON})\n" in out
    assert "fact probe generate: stops" not in out


def test_the_command_writes_the_other_probes_and_names_the_join(tmp_path: Path) -> None:
    root = _chinook(tmp_path, "track.GenreId = 1 AND genre.GenreId = 1")
    committed = _probe_files(root)
    for path in (root / "probes").glob("*.yaml"):
        path.unlink()
    out = _cli("probe", "generate", "--root", str(root))
    assert f"1 fact skipped\n  skipped {REF}: {REASON}\n" in out
    of_the_join = {"join-match-track-to-genre.yaml", "fan-out-track-to-genre.yaml"}
    assert _probe_files(root) == {k: v for k, v in committed.items() if k not in of_the_join}


def _qcew(tmp_path: Path, tail: str) -> tuple[Path, str, str, set[tuple[str, str]]]:
    """A copy of QCEW whose rollups go over a hierarchy with ``<entity>.<key> <tail>`` as its
    join: the folder, the hierarchy, its new join and its rollups as elements of the layer."""
    root = tmp_path / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    model = inspect_model(root).model
    rollups = [
        (measure.id, rollup.hierarchy)
        for layer in model.layers.values()
        for measure in layer.measures or []
        for rollup in measure.rollups or []
    ]
    hierarchy = rollups[0][1]
    entity, rel = model.relationships[hierarchy]
    assert isinstance(rel.join, str) and rel.to == entity.id
    join = f"{entity.id}.{entity.keys.primary[0]} {tail}"
    (path,) = [
        p
        for p in (root / "physical" / "entities").glob("*.yaml")
        if f"\nid: {entity.id}\n" in p.read_text(encoding="utf-8")
    ]
    _edit(root, f"join: {rel.join}", f'join: "{join}"', path.relative_to(root).as_posix())
    return (
        root,
        hierarchy,
        join,
        {("rollup", f"{m} over {h}") for m, h in rollups if h == hierarchy},
    )


def _elements(root: Path) -> dict[tuple[str, str], Element]:
    return {(e.kind, e.id): e for layer in status(root).layers for e in layer.elements}


def test_a_rollup_over_such_a_hierarchy_is_named_once_and_has_no_probe(tmp_path: Path) -> None:
    before = _elements(ROOT / "examples" / "qcew")
    root, hierarchy, join, over = _qcew(tmp_path, "<> '10'")
    entity = hierarchy.partition(".")[0]
    reason = joins.nothing_compared(join, entity, entity)
    assert reason is not None
    after = _elements(root)
    assert over <= before.keys()
    for key in over:  # its old probe and the result are in the model still
        assert before[key].measure == "measured"
        assert (after[key].measure, after[key].reason) == ("no probe applies", reason)
    others = after.keys() - over - {("join", hierarchy)}
    assert {k: after[k].measure for k in others} == {k: before[k].measure for k in others}
    committed = {p.stem for p in (root / "probes").glob("rollup-*.yaml")}
    of_them = {probe_id(k, *e.replace(" over ", " ").replace(".", "-").split()) for k, e in over}
    assert of_them < committed  # QCEW holds rollups over another hierarchy too
    for stem in committed:
        (root / "probes" / f"{stem}.yaml").unlink()
    out = _cli("probe", "generate", "--root", str(root))
    assert out.count(f"  skipped {hierarchy}: {reason}\n") == 1
    assert {p.stem for p in (root / "probes").glob("rollup-*.yaml")} == committed - of_them


def test_status_goes_on_past_a_rollup_over_a_hierarchy_that_does_not_read(tmp_path: Path) -> None:
    root, _, _, over = _qcew(tmp_path, "<> 'x")
    assert over <= _elements(root).keys()


# a rollup over a hierarchy between two tables, which the gate allows, on a hard case

IN_INDUSTRY = "join: employment.industry_code = industries.industry_code"
# the parent code is computed from the code, so a rollup over it has a probe
COMPUTED = "join: substr(employment.industry_code, 1, 2) = industries.industry_code"
ROLLUP = ("rollup", "employment over employment.in-industry")


def _with_rollup(tmp_path: Path) -> Path:
    root = measured._model(tmp_path)
    line = "  suppressed: not_applicable\n"
    rollups = "  rollups:\n  - {hierarchy: employment.in-industry, field: industry_code}\n"
    _edit(root, line, line + rollups, measured.LAYER)
    _edit(root, IN_INDUSTRY, COMPUTED, measured.ENTITY)
    return root


def test_a_rollup_over_two_tables_that_are_not_compared_has_no_probe(tmp_path: Path) -> None:
    root = _with_rollup(tmp_path)
    probe = root / "probes" / "rollup-employment-employment-in-industry.yaml"
    _cli("probe", "generate", "--root", str(root))
    assert probe.is_file()
    assert _elements(root)[ROLLUP].measure == "not run"
    probe.unlink()

    join = "employment.industry_code = '10' AND industries.industry_code = '10'"
    _edit(root, COMPUTED, f"join: {join}", measured.ENTITY)
    reason = joins.nothing_compared(join, "employment", "industries")
    assert reason is not None
    out = _cli("probe", "generate", "--root", str(root))
    assert out.count(f"  skipped employment.in-industry: {reason}\n") == 1
    assert not probe.exists()
    element = _elements(root)[ROLLUP]
    assert (element.measure, element.reason) == ("no probe applies", reason)


def test_status_goes_on_past_a_rollup_over_a_target_set(tmp_path: Path) -> None:
    """The gate refuses such a hierarchy. It holds a join per target, so no text to judge."""
    root = _with_rollup(tmp_path)
    _edit(
        root,
        f"to: industries\n  {COMPUTED}",
        "to: [industries, areas]\n  join:\n"
        "    industries: employment.industry_code = industries.industry_code\n"
        "    areas: employment.industry_code = areas.area_code",
        measured.ENTITY,
    )
    assert _elements(root)[ROLLUP] == Element(*ROLLUP, "no probe applies")
