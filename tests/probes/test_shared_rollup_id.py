"""Rollups that get one probe ID and are not the same rollup get no probe and no result.

An underscore of a measure ID or of a relationship key becomes a hyphen in the ID, and the layer
is not in it. The last of such rollups wrote the one file, and its result stood for all of them.
"""

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel import cli
from factmodel import status as status_module
from factmodel.model.loader import inspect_model
from factmodel.probes import GENERATED_HEADER, fingerprint
from tests.probes.test_join_that_compares_nothing import _cli, _probe_files, runner

FIXTURE = Path(__file__).parents[1] / "fixtures" / "hard-cases" / "layer-minimal"
GOOD = "substr(areas.area_code, 1, 2) = areas.area_code AND length(areas.area_code) > 2"
TWO_FIELDS = "areas.area_title = areas.area_code"
PLAIN, PLUS = "employment.employment", "employment.employment + 3"
S, U = "areas.in-state", "areas.in_state"
ONE, BOTH = {"in-state": GOOD}, {"in-state": GOOD, "in_state": GOOD}
ROWS = [("10", 10), ("101", 4), ("102", 6)]
ID = "rollup-jobs-total-areas-in-state"
JOBS = "rollup-jobs-areas-in-state"
ENTITY = "physical/entities/areas.yaml"
READS_TWO = (
    "  skipped areas.in_state: the hierarchy reads more than one field of areas (area_code, "
    "area_title), so the one grain field of a rollup cannot stand for both the parent and the child"
)
Measures = list[tuple[str, str, str]]  # measure, expression, hierarchy
DIFFERENT: Measures = [("jobs_total", PLUS, S), ("jobs-total", PLAIN, S)]


def _edit(path: Path, **values: Any) -> None:
    doc = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump(doc | values, sort_keys=False))


def _relationships(root: Path, joins: dict[str, str]) -> None:
    more = {
        "to": "areas",
        "meaning": "The state of an area.",
        "mechanism": "inferred_join",
        "cardinality": "many_to_one",
        "evidence": ["ev-confirmed"],
    }
    _edit(root / ENTITY, relationships=[{"key": k, "join": j, **more} for k, j in joins.items()])


def _measures(root: Path, layer: str, measures: Measures, **rollup: str) -> None:
    path = root / "semantic" / layer / "layer.yaml"
    first = yaml.safe_load(path.read_text())["measures"][0]
    first.pop("rollups", None)
    made = [
        {
            **first,
            "id": i,
            "expression": e,
            "rollups": [{"hierarchy": h, "field": "area_code", **rollup}],
        }
        for i, e, h in measures
    ]
    _edit(path, id=layer, consumer=f"{layer}-sql", measures=made)


def _model(
    tmp_path: Path, joins: dict[str, str], layers: dict[str, Measures], name: str = "m"
) -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURE, root)
    _edit(root / "sources/stats-db.yaml", engine="sqlite")
    _relationships(root, joins)
    for layer in layers:
        folder = root / "semantic" / layer
        if layer != "employment":
            shutil.copytree(root / "semantic/employment", folder)
            _edit(folder / "consumer.yaml", id=f"{layer}-sql", layers=[layer])
    for layer, measures in layers.items():
        _measures(root, layer, measures)
    _cli("project", "--root", str(root))
    _cli("check", "--root", str(root))
    return root


def _generate(root: Path, *options: str) -> list[str]:
    out = _cli("probe", "generate", "--root", str(root), *options).splitlines()
    _cli("check", "--root", str(root))
    return out


def _rollups(root: Path) -> set[str]:
    return {name for name in _probe_files(root) if name.startswith("rollup-")}


def _counts(root: Path) -> dict[str, tuple[int, int, int, int]]:
    """Of each layer: measured, out of range, not run, no probe applies."""
    return {
        layer.id: (
            layer.count("measured"),
            layer.count("out of range"),
            layer.count("not run"),
            layer.count("no probe applies"),
        )
        for layer in status_module.measurement(inspect_model(root).model)
    }


def _take_in(root: Path) -> None:
    """One result for each rollup probe of the model, from the rows of ``ROWS``."""
    lines: list[dict[str, Any]] = [
        {
            "source": "stats-db",
            "pin": "sqlite:stats@2026-12-30",
            "environment": "prod",
            "data_quality": "representative",
            "ran_on": "2026-12-30",
        }
    ]
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH ':memory:' AS stats")
    db.execute("CREATE TABLE stats.employment(area_code, industry_code, year, employment)")
    db.executemany("INSERT INTO stats.employment VALUES (?, 'i', 2026, ?)", ROWS)
    for pid, probe in sorted(inspect_model(root).model.probes.items()):
        if probe.probe_kind == "rollup":
            cursor = db.execute(probe.sql)
            names = [d[0] for d in cursor.description]
            result = dict(zip(names, cursor.fetchone(), strict=True))
            lines.append(
                {"probe": pid, "measurement": result, "probe_fingerprint": fingerprint(probe)}
            )
    db.close()
    path = root.parent / f"{root.name}.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    _cli("probe", "intake", str(path), "--root", str(root))


NONE_OF = (
    "measured 0, inferred only 0, read no row 0, out of range 0, not run 7, no probe applies {none}"
)


def _status_lines(root: Path) -> dict[str, str]:
    """The counts ``fact status`` prints for each layer."""
    lines = [x for x in _cli("status", "--root", str(root)).splitlines() if " elements; " in x]
    return {x.split()[0]: x.split("; ")[1] for x in lines}


def _log_writes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the files the package writes from now on, also of one removed later."""
    written: list[str] = []
    write = Path.write_bytes
    text = Path.write_text
    opened = Path.open

    def write_bytes(path: Path, *args: Any, **more: Any) -> int:
        written.append(path.name)
        return write(path, *args, **more)

    def write_text(path: Path, *args: Any, **more: Any) -> int:
        written.append(path.name)
        return text(path, *args, **more)

    def open_(path: Path, mode: str = "r", *args: Any, **more: Any) -> Any:
        if set(mode) & set("wax+"):
            written.append(path.name)
        return opened(path, mode, *args, **more)

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    monkeypatch.setattr(Path, "write_text", write_text)
    monkeypatch.setattr(Path, "open", open_)
    return written


def _named(measure: str, layer: str = "employment") -> str:
    return f"measure {measure} of layer {layer}"


def _why(pid: str, own: str, *others: str) -> str:
    return (
        f"{own}: the rollup probe ID {pid} is also that of {', '.join(others)}, and they are not "
        "all the same rollup, so no probe is written under it; give one of them another measure "
        "ID or relationship key"
    )


def _skipped(hierarchy: str, pid: str, own: str, *others: str) -> str:
    return f"  skipped {hierarchy}: {_why(pid, own, *others)}"


HYPHEN, UNDERSCORE = _named("jobs-total"), _named("jobs_total")
OF_TWO = [
    _skipped(S, ID, HYPHEN, f"{UNDERSCORE} over {S}"),
    _skipped(S, ID, UNDERSCORE, f"{HYPHEN} over {S}"),
]
OF_KEYS = [
    _skipped(S, JOBS, _named("jobs"), f"{_named('jobs')} over {U}"),
    _skipped(U, JOBS, _named("jobs"), f"{_named('jobs')} over {S}"),
]
SECOND = _named("jobs", "employment2")
NONE = (0, 0, 7, 2)
CASES = [
    pytest.param(ONE, {"employment": DIFFERENT}, 21, OF_TWO, 2, id="F1"),
    pytest.param(ONE, {"employment": DIFFERENT[::-1]}, 21, OF_TWO, 2, id="F2: the other order"),
    pytest.param(
        BOTH,
        {"employment": [("jobs", PLAIN, S), ("jobs", PLAIN, U)]},
        23,
        OF_KEYS,
        2,
        id="F5: two keys",
    ),
    pytest.param(
        {"in-state": GOOD, "in_state": TWO_FIELDS},
        {"employment": [("jobs", PLAIN, S), ("jobs", PLUS, U)]},
        23,
        [READS_TWO, *OF_KEYS],
        2,
        id="F6: one of them gets no probe",
    ),
    pytest.param(
        ONE,
        {"employment": [("jobs", PLUS, S), ("jobs", PLAIN, S)]},
        21,
        [_skipped(S, JOBS, _named("jobs"), f"a second {_named('jobs')} over {S}")],
        1,
        id="F7: one measure ID twice in a layer",
    ),
    pytest.param(
        ONE,
        {"employment": [("jobs", PLUS, S)], "employment2": [("jobs", PLAIN, S)]},
        21,
        [
            _skipped(S, JOBS, _named("jobs"), f"{SECOND} over {S}"),
            _skipped(S, JOBS, SECOND, f"{_named('jobs')} over {S}"),
        ],
        1,
        id="F8: two layers",
    ),
]


@pytest.mark.parametrize(("joins", "layers", "probes", "lines", "none"), CASES)
def test_different_rollups_with_one_id_get_no_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    joins: dict[str, str],
    layers: dict[str, Measures],
    probes: int,
    lines: list[str],
    none: int,
) -> None:
    root = _model(tmp_path, joins, layers)
    counts = dict.fromkeys(layers, (0, 0, 7, none))
    assert _counts(root) == counts

    written = _log_writes(monkeypatch)
    out = _generate(root)
    assert written
    assert not [name for name in written if name.startswith("rollup-")]
    facts = "1 fact" if len(lines) == 1 else f"{len(lines)} facts"
    assert out[0].startswith(f"{probes} probes, ")
    assert out[0].endswith(f" {facts} skipped")
    assert sorted(x for x in out if x.startswith("  skipped ")) == sorted(lines)
    if probes == 21:
        assert out[0] == f"21 probes, 21 written, {facts} skipped"
    assert _rollups(root) == set()
    assert len(_probe_files(root)) == 21
    assert _counts(root) == counts
    assert _status_lines(root) == dict.fromkeys(layers, NONE_OF.format(none=none))


@pytest.mark.parametrize("options", [("--source", "stats-db"), ("--set", "volatile")])
def test_an_option_of_the_command_changes_nothing_of_it(
    tmp_path: Path, options: tuple[str, ...]
) -> None:
    root = _model(tmp_path, ONE, {"employment": DIFFERENT})
    out = _generate(root, *options)
    assert [x for x in out if x.startswith("  skipped ")] == OF_TWO
    assert _rollups(root) == set()


def _second_source(root: Path) -> None:
    """Put the layer ``other`` on an entity of a source of its own."""
    source = yaml.safe_load((root / "sources/stats-db.yaml").read_text())
    (root / "sources/other-db.yaml").write_text(yaml.safe_dump(source | {"id": "other-db"}))
    entity = yaml.safe_load((root / "physical/entities/employment.yaml").read_text())
    text = yaml.safe_dump(entity | {"id": "staff", "source": "other-db"}, sort_keys=False)
    text = text.replace("employment.", "staff.").replace("stats.employment", "other.staff")
    text = text.replace("stats.staff", "other.staff")
    (root / "physical/entities/staff.yaml").write_text(text)
    layer = root / "semantic/other/layer.yaml"
    doc = yaml.safe_load(layer.read_text())
    doc["measures"][0]["grain"]["entity"] = "staff"
    doc["measures"][0]["expression"] = "staff.employment"
    doc["entities"] = [{"entity": "staff", "current_row_rule": None}]
    for part in ("joins", "concepts", "hazards"):
        doc.pop(part)
    layer.write_text(yaml.safe_dump(doc, sort_keys=False))


def test_with_source_the_id_is_judged_on_the_whole_model(tmp_path: Path) -> None:
    """The two rollups stand on entities of two sources. A file of one source alone would be
    written again by each run of the command with the other source."""
    layers: dict[str, Measures] = {
        "employment": [("jobs", PLAIN, S)],
        "other": [("jobs", PLAIN, S)],
    }
    root = _model(tmp_path, ONE, layers)
    _second_source(root)
    other = _named("jobs", "other")
    lines = {
        "stats-db": _skipped(S, JOBS, _named("jobs"), f"{other} over {S}"),
        "other-db": _skipped(S, JOBS, other, f"{_named('jobs')} over {S}"),
    }
    for source, line in lines.items():
        out = _cli("probe", "generate", "--root", str(root), "--source", source).splitlines()
        assert [x for x in out if f"ID {JOBS}" in x] == [line]
        assert _rollups(root) == set()


def test_a_call_for_one_source_leaves_the_old_file_of_another(tmp_path: Path) -> None:
    layers: dict[str, Measures] = {"employment": [("jobs", PLAIN, S)], "other": [("own", PLAIN, S)]}
    root = _model(tmp_path, ONE, layers)
    _second_source(root)
    _cli("probe", "generate", "--root", str(root))
    path = root / "probes" / f"{JOBS}.yaml"
    assert path.is_file()

    layer = root / "semantic/other/layer.yaml"
    layer.write_text(layer.read_text().replace("id: own\n", "id: jobs\n"))
    _cli("probe", "generate", "--root", str(root), "--source", "other-db")
    assert path.is_file()
    assert [line[-1] for line in _status_lines(root).values()] == ["1", "1"]
    why = _why(JOBS, _named("jobs"), f"{_named('jobs', 'other')} over {S}")
    out = _cli("probe", "generate", "--root", str(root), "--source", "stats-db").splitlines()
    assert [x for x in out if x.startswith("  removed ")] == [
        f"  removed probes/{JOBS}.yaml: {why}"
    ]
    assert not path.exists()


def test_a_file_written_before_is_removed_and_its_result_counts_for_none(tmp_path: Path) -> None:
    root = _model(tmp_path, ONE, {"employment": [("jobs-total", PLAIN, S)]})
    _generate(root)
    _take_in(root)
    assert _counts(root) == {"employment": (1, 0, 7, 0)}

    _measures(root, "employment", DIFFERENT)
    assert _counts(root) == {"employment": NONE}
    out = _generate(root)
    reason = OF_TWO[0].removeprefix(f"  skipped {S}: ")
    assert [x for x in out if "removed" in x] == [f"  removed probes/{ID}.yaml: {reason}"]
    assert len(_probe_files(root)) == 21
    assert _counts(root) == {"employment": NONE}


@pytest.mark.parametrize("join", [GOOD, TWO_FIELDS], ids=["F4", "F9: a hierarchy of two fields"])
def test_a_file_written_by_hand_is_kept_and_counts_for_none(tmp_path: Path, join: str) -> None:
    root = _model(tmp_path, ONE, {"employment": [("jobs-total", PLAIN, S)]})
    _generate(root)
    _take_in(root)
    path = root / "probes" / f"{ID}.yaml"
    path.write_text(path.read_text().removeprefix(GENERATED_HEADER + "\n"))
    written = path.read_bytes()

    _measures(root, "employment", DIFFERENT)
    _relationships(root, {"in-state": join})
    assert _counts(root) == {"employment": NONE}
    out = _generate(root)
    assert [x for x in out if x.startswith("  skipped ")] == OF_TWO
    assert not [x for x in out if "removed" in x]
    assert path.read_bytes() == written
    assert _counts(root) == {"employment": NONE}


def test_the_reason_of_a_shared_id_stays_off_another_file_of_the_hierarchy(tmp_path: Path) -> None:
    """Three layers, two of them with the same rollup: the ID tests none of the three."""
    layers: dict[str, Measures] = {
        "employment": [("before", PLAIN, S)],
        "employment3": [("jobs", PLAIN, S)],
        "employment2": [("jobs", PLAIN, S)],
    }
    root = _model(tmp_path, ONE, layers)
    _generate(root)
    assert _rollups(root) == {"rollup-before-areas-in-state.yaml", f"{JOBS}.yaml"}

    _measures(root, "employment", [("jobs", PLUS, S)])
    out = _generate(root)
    first, second, third = (_named("jobs", x) for x in sorted(layers))
    assert [x for x in out if x.startswith("  skipped ")] == [
        _skipped(S, JOBS, first, f"{second} over {S}", f"{third} over {S}"),
        _skipped(S, JOBS, second, f"{first} over {S}", f"{third} over {S}"),
        _skipped(S, JOBS, third, f"{first} over {S}", f"{second} over {S}"),
    ]
    assert [x for x in out if x.startswith("  removed ")] == [
        "  removed probes/rollup-before-areas-in-state.yaml: "
        "no fact of the model gets this probe now",
        f"  removed probes/{JOBS}.yaml: "
        + _why(JOBS, first, f"{second} over {S}", f"{third} over {S}"),
    ]
    assert _counts(root) == dict.fromkeys(layers, (0, 0, 7, 1))


SAME = [
    pytest.param(
        {"employment": [("jobs_total", PLAIN, S), ("jobs-total", PLAIN, S)]},
        "23 probes, 22 written, 0 facts skipped",
        {f"{ID}.yaml"},
        (2, 0, 7, 0),
        id="C2: two measures, one expression",
    ),
    pytest.param(
        {"employment": [("jobs", PLAIN, S)], "employment2": [("jobs", PLAIN, S)]},
        "23 probes, 22 written, 0 facts skipped",
        {f"{JOBS}.yaml"},
        (1, 0, 7, 0),
        id="C3: two layers, one expression",
    ),
    pytest.param(
        {"employment": [("jobs", PLUS, S), ("jobs_all", PLAIN, S)]},
        "23 probes, 23 written, 0 facts skipped",
        {f"{JOBS}.yaml", "rollup-jobs-all-areas-in-state.yaml"},
        (1, 1, 7, 0),
        id="C1: two IDs",
    ),
]


@pytest.mark.parametrize(("layers", "first", "files", "counts"), SAME)
def test_the_same_rollup_keeps_its_one_probe(
    tmp_path: Path,
    layers: dict[str, Measures],
    first: str,
    files: set[str],
    counts: tuple[int, int, int, int],
) -> None:
    root = _model(tmp_path, ONE, layers)
    assert _generate(root) == [first]
    assert _rollups(root) == files
    _take_in(root)
    assert _counts(root) == dict.fromkeys(layers, counts)


@pytest.mark.parametrize(
    ("expression", "counts"), [(PLAIN, (1, 0, 7, 0)), (PLUS, (0, 0, 7, 1))], ids=["C5", "differs"]
)
def test_rollups_that_get_no_probe_are_compared_by_their_texts(
    tmp_path: Path, expression: str, counts: tuple[int, int, int, int]
) -> None:
    layers: dict[str, Measures] = {
        "employment": [("jobs", PLAIN, S)],
        "employment2": [("jobs", PLAIN, S)],
    }
    root = _model(tmp_path, ONE, layers)
    _generate(root)
    _take_in(root)
    path = root / "probes" / f"{JOBS}.yaml"
    path.write_text(path.read_text().removeprefix(GENERATED_HEADER + "\n"))
    _relationships(root, {"in-state": TWO_FIELDS})
    _measures(root, "employment2", [("jobs", expression, S)])
    _generate(root)
    assert path.is_file()
    assert _counts(root) == dict.fromkeys(layers, counts)


def _item(root: Path, layer: str, grain: list[str] | None = None, **rollup: str) -> None:
    """Change the one measure of a layer: its grain fields, or keys of its rollup."""
    path = root / "semantic" / layer / "layer.yaml"
    measures = yaml.safe_load(path.read_text())["measures"]
    measures[0]["grain"]["fields"] = grain or measures[0]["grain"]["fields"]
    measures[0]["rollups"][0] |= rollup
    _edit(path, measures=measures)


def _suppressed(root: Path, layer: str, predicate: str) -> None:
    path = root / "semantic" / layer / "layer.yaml"
    concept = {"id": "hidden", "meaning": "A hidden row.", "predicate": predicate}
    concepts = yaml.safe_load(path.read_text())["concepts"]
    _edit(path, concepts=[*concepts, concept])


@pytest.mark.parametrize("join", [GOOD, TWO_FIELDS], ids=["a probe", "no probe"])
@pytest.mark.parametrize("part", ["field", "suppressed", "grain"])
def test_each_part_of_a_rollup_makes_it_another_one(tmp_path: Path, join: str, part: str) -> None:
    layers: dict[str, Measures] = {
        "employment": [("jobs", PLAIN, S)],
        "employment2": [("jobs", PLAIN, S)],
    }
    root = _model(tmp_path, {"in-state": join}, layers)
    _suppressed(root, "employment2", "employment.employment = 0")
    assert not [x for x in _generate(root) if f"ID {JOBS}" in x]
    if part == "grain":
        _item(root, "employment2", ["year", "area_code"])
    else:
        _item(root, "employment2", **{part: "year" if part == "field" else "hidden"})
    out = _generate(root)
    assert len([x for x in out if x.startswith("  skipped ") and f"ID {JOBS}" in x]) == 2
    assert _rollups(root) == set()


def test_with_source_the_entities_of_another_source_are_read_too(tmp_path: Path) -> None:
    """Both rollups are written alike, and the concept they name is another one in each layer."""
    layers: dict[str, Measures] = {
        "employment": [("jobs", PLAIN, S)],
        "employment2": [("jobs", PLAIN, S)],
        "other": [("jobs_other", PLAIN, S)],
    }
    root = _model(tmp_path, ONE, layers)
    _second_source(root)
    for layer, predicate in (("employment", "= 0"), ("employment2", "= 1")):
        _suppressed(root, layer, f"employment.employment {predicate}")
        _item(root, layer, suppressed="hidden")
        path = root / "semantic" / layer / "layer.yaml"
        entities = yaml.safe_load(path.read_text())["entities"]
        _edit(path, entities=[*entities, {"entity": "staff", "current_row_rule": None}])
    out = _cli("probe", "generate", "--root", str(root), "--source", "other-db").splitlines()
    assert [x for x in out if f"ID {JOBS}" in x] == [
        _skipped(S, JOBS, _named("jobs"), f"{SECOND} over {S}"),
        _skipped(S, JOBS, SECOND, f"{_named('jobs')} over {S}"),
    ]


def test_a_reason_that_names_no_shared_id_is_said_as_before(tmp_path: Path) -> None:
    """Two measures over a hierarchy that is not there: one line for each, as on any model."""
    gone = "areas.gone"
    root = _model(tmp_path, ONE, {"employment": [("jobs", PLAIN, S)]})
    _measures(root, "employment", [("jobs", PLAIN, gone), ("people", PLAIN, gone)])
    out = _cli("probe", "generate", "--root", str(root)).splitlines()
    line = f"  skipped {gone}: the rollup's entity, hierarchy or dialect is unknown"
    assert [x for x in out if x.startswith("  skipped ")] == [line, line]


BRACKETS = f"({PLAIN})"
FIELDS = ["area_code", "industry_code", "year"]
# the second layer as measured, which writes the rollup in another way than the first
SPELLINGS = [
    pytest.param(BRACKETS, FIELDS, id="U1: brackets"),
    pytest.param(PLAIN, FIELDS[::-1], id="U2: grain fields in another order"),
]
TWO_LAYERS = [
    _skipped(S, JOBS, _named("jobs"), f"{SECOND} over {S}"),
    _skipped(S, JOBS, SECOND, f"{_named('jobs')} over {S}"),
]


def _jobs(root: Path, layer: str, expression: str, grain: list[str], name: str = "jobs") -> None:
    _measures(root, layer, [(name, expression, S)])
    _item(root, layer, grain)


def _upgraded(tmp_path: Path, expression: str, grain: list[str]) -> Path:
    """A model as a version before D-090 left it: two spellings, one measured probe. That version
    wrote the query of the second layer, which is the probe of two layers written like it."""
    both = [("jobs", expression, S)]
    root = _model(tmp_path, ONE, {"employment": both, "employment2": both})
    for layer in ("employment", "employment2"):
        _jobs(root, layer, expression, grain)
    _generate(root)
    _take_in(root)
    assert _counts(root) == dict.fromkeys(("employment", "employment2"), (1, 0, 7, 0))
    _jobs(root, "employment", PLAIN, FIELDS)
    _cli("project", "--root", str(root))
    return root


def _facts(root: Path) -> dict[Path, bytes]:
    """The evidence and the entities, which cite it."""
    return {
        p: p.read_bytes()
        for folder in ("evidence", "physical")
        for p in (root / folder).rglob("*.yaml")
    }


def _by_layer(
    first: tuple[int, int, int, int], second: tuple[int, int, int, int]
) -> dict[str, tuple[int, int, int, int]]:
    return {"employment": first, "employment2": second}


MEASURED, NOT_RUN, NO_PROBE = (1, 0, 7, 0), (0, 0, 8, 0), (0, 0, 7, 1)


@pytest.mark.parametrize(("expression", "grain"), SPELLINGS)
def test_two_spellings_lose_their_measurement_and_get_it_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expression: str, grain: list[str]
) -> None:
    root = _upgraded(tmp_path, expression, grain)
    path = root / "probes" / f"{JOBS}.yaml"
    probe, files, facts = path.read_bytes(), _probe_files(root), _facts(root)
    print_ = fingerprint(inspect_model(root).model.probes[JOBS])
    assert any(JOBS.encode() in text for text in facts.values())
    assert _counts(root) == _by_layer(NO_PROBE, NO_PROBE)
    assert _probe_files(root) == files

    written = _log_writes(monkeypatch)
    (root.parent / "log").write_text("the log works")
    lines = dict.fromkeys(("employment", "employment2"), NONE_OF.format(none=1))
    assert _status_lines(root) == lines
    out = _cli("probe", "generate", "--root", str(root)).splitlines()
    assert "log" in written
    assert path.name not in written
    assert _status_lines(root) == lines
    reason = TWO_LAYERS[0].removeprefix(f"  skipped {S}: ")
    assert out == [
        "21 probes, 0 written, 2 facts skipped",
        *TWO_LAYERS,
        f"  removed probes/{JOBS}.yaml: {reason}",
    ]
    assert _probe_files(root) == {k: v for k, v in files.items() if k != path.name}
    assert _facts(root) == facts
    assert _counts(root) == _by_layer(NO_PROBE, NO_PROBE)

    # both as the measured one was written
    _jobs(root, "employment", expression, grain)
    _cli("project", "--root", str(root))
    _generate(root)
    assert path.read_bytes() == probe
    assert fingerprint(inspect_model(root).model.probes[JOBS]) == print_
    assert _facts(root) == facts
    assert _counts(root) == _by_layer(MEASURED, MEASURED)


@pytest.mark.parametrize(("expression", "grain"), SPELLINGS)
def test_written_alike_in_the_other_way_the_rollup_is_run_again(
    tmp_path: Path, expression: str, grain: list[str]
) -> None:
    root = _upgraded(tmp_path, expression, grain)
    _cli("probe", "generate", "--root", str(root))
    _jobs(root, "employment2", PLAIN, FIELDS)
    _cli("project", "--root", str(root))
    _cli("probe", "generate", "--root", str(root))
    assert _counts(root) == _by_layer(NOT_RUN, NOT_RUN)
    check = runner.invoke(cli.app, ["check", "--root", str(root)])
    assert check.exit_code == 1
    assert "probe_changed" in check.output

    _take_in(root)
    _cli("check", "--root", str(root))
    assert _counts(root) == _by_layer(MEASURED, MEASURED)


@pytest.mark.parametrize(("expression", "grain"), SPELLINGS)
def test_with_an_id_of_its_own_only_the_new_probe_is_run(
    tmp_path: Path, expression: str, grain: list[str]
) -> None:
    root = _upgraded(tmp_path, expression, grain)
    _cli("probe", "generate", "--root", str(root))
    _jobs(root, "employment", PLAIN, FIELDS, "people")
    _cli("project", "--root", str(root))
    _generate(root)
    assert _rollups(root) == {f"{JOBS}.yaml", "rollup-people-areas-in-state.yaml"}
    assert _counts(root) == _by_layer(NOT_RUN, MEASURED)


def test_what_generation_drops_makes_no_other_rollup(tmp_path: Path) -> None:
    """Spaces, and the place of the field of the rollup in the grain."""
    layers: dict[str, Measures] = {
        "employment": [("jobs", PLAIN, S)],
        "employment2": [("jobs", "employment . employment", S)],
    }
    root = _model(tmp_path, ONE, layers)
    _item(root, "employment2", ["industry_code", "area_code", "year"])
    _cli("project", "--root", str(root))
    assert _generate(root) == ["23 probes, 22 written, 0 facts skipped"]
    assert _rollups(root) == {f"{JOBS}.yaml"}


def test_one_measure_with_two_rollups_of_one_id_gets_no_probe(tmp_path: Path) -> None:
    """F5 as one measure: its two items name two relationships."""
    root = _model(tmp_path, BOTH, {"employment": [("jobs", PLAIN, S)]})
    path = root / "semantic/employment/layer.yaml"
    measures = yaml.safe_load(path.read_text())["measures"]
    measures[0]["rollups"].append({"hierarchy": U, "field": "area_code"})
    _edit(path, measures=measures)
    _cli("project", "--root", str(root))
    out = _generate(root)
    assert out[0] == "23 probes, 23 written, 2 facts skipped"
    assert [x for x in out if x.startswith("  skipped ")] == OF_KEYS
    assert _rollups(root) == set()
    assert _status_lines(root) == {"employment": NONE_OF.format(none=2)}


def test_settling_the_id_takes_away_no_other_reason(tmp_path: Path) -> None:
    """A join in which no condition reads both ends gets no probe, also with one rollup alone. A
    file written by hand is no probe of it, before and after the ID is settled."""
    layers: dict[str, Measures] = {
        "employment": [("jobs", PLAIN, S)],
        "employment2": [("jobs", PLAIN, S)],
    }
    root = _model(tmp_path, ONE, layers)
    _generate(root)
    _take_in(root)
    path = root / "probes" / f"{JOBS}.yaml"
    path.write_text(path.read_text().removeprefix(GENERATED_HEADER + "\n"))
    written = path.read_bytes()
    assert _counts(root) == _by_layer(MEASURED, MEASURED)
    evidence = yaml.safe_load((root / ENTITY).read_text())["relationships"]

    nothing = [evidence[0] | {"join": "areas.area_code <> '10'"}]
    _edit(root / ENTITY, relationships=nothing)
    _measures(root, "employment2", [("jobs", PLUS, S)])
    generate = ("probe", "generate", "--root", str(root))
    assert _cli(*generate).count(f"ID {JOBS}") == 2
    assert _counts(root) == _by_layer(NO_PROBE, NO_PROBE)

    _measures(root, "employment2", [("jobs", PLAIN, S)])
    assert f"ID {JOBS}" not in _cli(*generate)
    assert path.read_bytes() == written
    assert _counts(root) == _by_layer(NO_PROBE, NO_PROBE)

    _edit(root / ENTITY, relationships=evidence)
    _cli(*generate)
    assert path.read_bytes() == written
    assert _counts(root) == _by_layer(MEASURED, MEASURED)
