"""D-076: a cited record of a generated probe is judged against the model as it is now.

The gate compared a record with the probe file of the model. A join that changed kept its old
measurement until the file was written again, and for good when the new join gets no probe.
"""

import itertools
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlglot

from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import LoadIssue, load_model
from factmodel.model.types import Entity, Probe
from factmodel.probes import GENERATED_HEADER, build, fingerprint, generate, unchecked_rule_doc
from factmodel.probes.cited import same_definition
from factmodel.status import status
from tests import test_status_measurement as measured
from tests.gate.test_layers import _edit
from tests.model.helpers import dump
from tests.probes import test_probe_fingerprint as shop
from tests.probes.test_join_that_compares_nothing import NOTHING, SOMETHING, _chinook, _cli
from tests.probes.test_old_generated_probes import ONE_SIDED

ROOT = Path(__file__).parents[2]
TRACK = "physical/entities/track.yaml"
GENRE = "track.GenreId = genre.GenreId"
OTHER_FIELD = "track.MediaTypeId = genre.GenreId"
MATCH = "ev-join-match-track-to-genre-2026-10-23"
FAN = "ev-fan-out-track-to-genre-2026-10-23"
KEY = "ev-key-duplicates-track-2026-10-23"
OF_THE_JOIN = ("join-match-track-to-genre", "fan-out-track-to-genre")

# the last command that wrote the probe files after a change of the model, or none
STATES: dict[str, Callable[[Path], object]] = {
    "none": lambda root: None,
    "volatile": lambda root: _cli("probe", "generate", "--set", "volatile", "--root", str(root)),
    "full": lambda root: _cli("probe", "generate", "--root", str(root)),
}
each_state = pytest.mark.parametrize("state", STATES)


def _unnamed(root: Path) -> None:
    """Take the fingerprint off every record, as an older release wrote them."""
    for path in (root / "evidence").rglob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        path.write_text(re.sub(r"(?m)^ *probe_fingerprint: .*\n", "", text), encoding="utf-8")


def _issues(root: Path) -> tuple[LoadIssue, ...]:
    (stage,) = run_gate(root, only="evidence").stages
    return stage.issues


def _named(root: Path) -> set[tuple[str, str, str]]:
    """(code, file, record) of each issue of the stage."""
    return {(i.code, i.file, i.message.split()[1]) for i in _issues(root)}


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# --- the three edits of Chinook, whichever command ran last


@each_state
@pytest.mark.parametrize(
    ("old", "new", "named"),
    [
        (GENRE, ONE_SIDED, {("probe_gone", TRACK, MATCH), ("probe_gone", TRACK, FAN)}),
        (GENRE, OTHER_FIELD, {("probe_changed", TRACK, MATCH)}),
        (
            GENRE,
            f"{GENRE} AND 0",
            {("probe_changed", TRACK, MATCH), ("probe_changed", TRACK, FAN)},
        ),
        ("primary:\n  - TrackId", "primary:\n  - GenreId", {("probe_changed", TRACK, KEY)}),
        ("", "", set()),
    ],
    ids=[
        "a join that gets no probe",
        "another join",
        "a join that matches nothing",
        "another key",
        "no change",
    ],
)
def test_the_verdict_does_not_depend_on_the_last_generation(
    tmp_path: Path, state: str, old: str, new: str, named: set[tuple[str, str, str]]
) -> None:
    root = _chinook(tmp_path, GENRE)
    _edit(root, old, new, TRACK)
    STATES[state](root)
    before = _tree(root)
    assert _named(root) == named
    assert _tree(root) == before


def test_a_join_that_changed_twice_does_not_lose_its_failure(tmp_path: Path) -> None:
    root = _chinook(tmp_path, OTHER_FIELD)
    STATES["full"](root)
    _edit(root, OTHER_FIELD, ONE_SIDED, TRACK)
    STATES["full"](root)
    assert _named(root) == {("probe_gone", TRACK, MATCH), ("probe_gone", TRACK, FAN)}
    for issue in _issues(root):
        assert "the fact gets no such probe now: the join is not an equality" in issue.message
        assert issue.hint is not None and issue.hint.startswith("remove the citation")


@each_state
def test_taking_the_citations_off_ends_the_failure(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    _edit(root, f"  - {FAN}\n  - {MATCH}\n", "", TRACK)
    STATES[state](root)
    assert _issues(root) == ()


def test_a_record_of_the_fact_as_it_is_stands_beside_an_older_file(tmp_path: Path) -> None:
    """The file was written for a join that was taken back since."""
    root = _chinook(tmp_path, OTHER_FIELD)
    STATES["full"](root)
    _edit(root, OTHER_FIELD, GENRE, TRACK)
    assert _issues(root) == ()


@each_state
def test_a_newer_citation_stands_whichever_command_ran_last(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, OTHER_FIELD)
    files = tmp_path / "files"
    shutil.copytree(root / "probes", files)
    STATES["full"](root)
    new = fingerprint(load_model(root).probes[OF_THE_JOIN[0]])
    shutil.rmtree(root / "probes")
    shutil.copytree(files, root / "probes")
    path = root / "evidence" / "newer.yaml"
    record = load_model(root).evidence[MATCH].model_dump(mode="json", exclude_none=True)
    record |= {"id": "ev-newer", "read_on": "2026-10-24", "probe_fingerprint": new}
    path.write_text(dump({"kind": "evidence", "records": [record]}), encoding="utf-8")
    _edit(root, f"  - {MATCH}\n", f"  - {MATCH}\n  - ev-newer\n", TRACK)
    STATES[state](root)
    assert _issues(root) == ()


# --- each kind that measures the text of a fact


def _values_gone(root: Path) -> None:
    def change(doc: dict[str, Any]) -> None:
        del next(f for f in doc["fields"] if f["name"] == "EmailHash")["values"]

    shop._edit(root, "customer", change)


def _rule_gone(root: Path) -> None:
    shop._edit(root, "customer_version", lambda doc: doc["keys"].pop("current_row_rule"))


def _rule_does_not_read(root: Path) -> None:
    shop._edit(root, "customer_version", lambda d: d["keys"].update(current_row_rule="a = (1"))


def _many(root: Path) -> None:
    shop._edit(root, "order", lambda d: d["relationships"][0].update(cardinality="many_to_many"))


def _compares_nothing(root: Path) -> None:
    join = "order.CustomerId > 0 AND customer.CustomerId > 0"
    shop._edit(root, "order", lambda d: d["relationships"][0].update(join=join))


@pytest.mark.parametrize("named", [True, False], ids=["fingerprint", "no fingerprint"])
@pytest.mark.parametrize("generated", [False, True], ids=["old files", "generated again"])
@pytest.mark.parametrize(
    ("change", "gone"),
    [
        (_values_gone, {shop.VALUES}),
        (_rule_gone, {shop.RULE}),
        (_rule_does_not_read, {shop.RULE}),
        (_many, {"fan-out-order-to-customer"}),
        (_compares_nothing, {shop.JOIN, "fan-out-order-to-customer"}),
    ],
)
def test_a_record_of_the_text_of_a_fact_that_gets_no_such_probe_fails(
    tmp_path: Path,
    change: Callable[[Path], None],
    gone: set[str],
    generated: bool,
    named: bool,
) -> None:
    root = shop._measured(tmp_path)
    if not named:
        for path in (root / "evidence" / "probes").glob("*.yaml"):
            doc = load(path).data
            for record in doc["records"]:
                del record["probe_fingerprint"]
            path.write_text(dump(doc), encoding="utf-8")
    assert _issues(root) == ()
    change(root)
    if generated:
        STATES["full"](root)
        assert not any((root / "probes" / f"{pid}.yaml").exists() for pid in gone)
    assert {(code, ref) for code, _, ref in _named(root)} == {
        ("probe_gone", f"ev-{pid}-{shop.DAY}") for pid in gone
    }


def _rollup_model(tmp_path: Path, measure: str = "employment") -> tuple[Path, str]:
    """A model with a rollup of the measure and a cited record of its probe, and the probe's ID."""
    root = measured._model(tmp_path, reviewed=False)
    measured._rollup(root)
    _edit(root, "- id: employment\n", f"- id: {measure}\n", measured.LAYER)
    STATES["full"](root)
    (pid,) = (p.id for p in load_model(root).probes.values() if p.probe_kind == "rollup")
    record = measured._record("ev-rollup", pid, measured.ROLLUP, "2026-11-20")
    record["probe_fingerprint"] = fingerprint(load_model(root).probes[pid])
    measured._records(root, "rollup", [record])
    path = root / "physical" / "entities" / "industries.yaml"
    doc = load(path).data
    doc["relationships"][0]["evidence"].append("ev-rollup")
    path.write_text(dump(doc), encoding="utf-8")
    assert _issues(root) == ()
    return root, pid


ROLLUPS = "  rollups:\n  - {hierarchy: industries.parent, field: industry_code}\n"


@each_state
@pytest.mark.parametrize("measure", ["employment", "m" * 48], ids=["a name", "a long name"])
def test_a_rollup_that_its_measure_does_not_declare_any_more_fails(
    tmp_path: Path, measure: str, state: str
) -> None:
    """The ID of a probe with a long name is cut and ends in a digest."""
    root, pid = _rollup_model(tmp_path, measure)
    assert pid.endswith("-industries-parent") == (measure == "employment")
    _edit(root, ROLLUPS, "", measured.LAYER)
    STATES[state](root)
    assert (root / "probes" / f"{pid}.yaml").exists() == (state == "none")
    assert {(code, ref) for code, _, ref in _named(root)} == {("probe_gone", "ev-rollup")}


UNRESOLVED = "target sets and unresolved links get no probe in v1"
NO_HIERARCHY = "a rollup needs a resolved single-target hierarchy"
NOT_ASKED = "nothing in the fact asks for it"


def _reasons(root: Path) -> dict[str, str]:
    """The reason of each ``probe_gone``, by the record."""
    gone = [i for i in _issues(root) if i.code == "probe_gone"]
    return {i.message.split()[1]: i.message.partition("such probe now: ")[2] for i in gone}


def _two_measures(tmp_path: Path) -> Path:
    """Two measures over one hierarchy, and a cited record of each probe of its relationship."""
    root, _ = _rollup_model(tmp_path)
    layer = root / measured.LAYER
    doc = load(layer).data
    (one,) = (m for m in doc["measures"] if m["id"] == "employment")
    doc["measures"].append(one | {"id": "jobs"})
    layer.write_text(dump(doc), encoding="utf-8")
    STATES["full"](root)
    model = load_model(root)
    cited = {
        "ev-match": "join-match-industries-parent",
        "ev-fan": "fan-out-industries-parent",
        "ev-jobs": "rollup-jobs-industries-parent",
    }
    old = model.evidence["ev-rollup"].model_dump(mode="json", exclude_none=True)
    records = [
        old | {"id": ref, "probe": pid, "probe_fingerprint": fingerprint(model.probes[pid])}
        for ref, pid in cited.items()
    ]
    measured._records(root, "hierarchy", records)
    path = root / "physical" / "entities" / "industries.yaml"
    entity = load(path).data
    entity["relationships"][0]["evidence"] += list(cited)
    path.write_text(dump(entity), encoding="utf-8")
    assert _issues(root) == ()
    return root


@each_state
def test_each_probe_that_is_gone_has_its_own_reason(tmp_path: Path, state: str) -> None:
    root = _two_measures(tmp_path)
    path = root / "physical" / "entities" / "industries.yaml"
    doc = load(path).data
    doc["relationships"][0]["status"] = "unresolved"
    path.write_text(dump(doc), encoding="utf-8")
    STATES[state](root)
    assert _reasons(root) == {
        "ev-match": UNRESOLVED,
        "ev-fan": UNRESOLVED,
        "ev-rollup": NO_HIERARCHY,
        "ev-jobs": NO_HIERARCHY,
    }


@each_state
def test_each_measure_over_one_hierarchy_has_its_own_reason(tmp_path: Path, state: str) -> None:
    """The join keeps its probe; its ``fan_out`` is gone for a reason that no rollup has."""
    root = _two_measures(tmp_path)
    layer = root / measured.LAYER
    doc = load(layer).data
    for measure in doc["measures"]:
        measure["expression"] += " +" if measure["id"] == "employment" else " + ("
    layer.write_text(dump(doc), encoding="utf-8")
    path = root / "physical" / "entities" / "industries.yaml"
    entity = load(path).data
    entity["relationships"][0]["cardinality"] = "many_to_many"
    path.write_text(dump(entity), encoding="utf-8")
    STATES[state](root)
    reasons = _reasons(root)
    assert reasons.keys() == {"ev-fan", "ev-rollup", "ev-jobs"}
    assert reasons["ev-fan"] == NOT_ASKED
    assert reasons["ev-rollup"].startswith("measure employment: a text does not read")
    assert reasons["ev-jobs"].startswith("measure jobs: a text does not read")
    # a measure that declares no rollup does not get the reason of the other
    (one,) = (m for m in doc["measures"] if m["id"] == "employment")
    del one["rollups"]
    layer.write_text(dump(doc), encoding="utf-8")
    reasons = _reasons(root)
    assert reasons["ev-rollup"] == NOT_ASKED
    assert reasons["ev-jobs"].startswith("measure jobs: a text does not read")


@each_state
def test_a_probe_of_measures_named_alike_has_the_reason_of_each(tmp_path: Path, state: str) -> None:
    """Layers can name a measure alike, and their rollups share a probe: the reason is that of
    the measures that ask for it, not that the first of them does not."""
    root, _ = _rollup_model(tmp_path)
    layer = root / measured.LAYER
    doc = load(layer).data
    (one,) = (m for m in doc["measures"] if m["id"] == "employment")
    without = {k: v for k, v in one.items() if k != "rollups"}
    first = layer.with_name("aaa.yaml")
    first.write_text(dump(doc | {"id": "aaa", "measures": [without]}), encoding="utf-8")
    assert _issues(root) == ()
    path = root / "physical" / "entities" / "industries.yaml"
    entity = load(path).data
    entity["relationships"][0]["status"] = "unresolved"
    path.write_text(dump(entity), encoding="utf-8")
    STATES[state](root)
    assert _reasons(root) == {"ev-rollup": NO_HIERARCHY}
    # each measure has a reason of its own, and the message has both
    del entity["relationships"][0]["status"]
    path.write_text(dump(entity), encoding="utf-8")
    for file, end in ((first, " +"), (layer, " + (")):
        broken = one | {"expression": one["expression"] + end}
        file.write_text(dump(doc | {"id": file.stem, "measures": [broken]}), encoding="utf-8")
    STATES[state](root)
    assert _reasons(root)["ev-rollup"].count("a text does not read") == 2


@each_state
def test_a_field_does_not_get_the_reason_of_a_relationship(tmp_path: Path, state: str) -> None:
    """A field that lists no values any more, with the name of an unresolved relationship."""
    root, _ = _rollup_model(tmp_path)
    old = load_model(root).evidence["ev-rollup"].model_dump(mode="json", exclude_none=True)
    del old["probe_fingerprint"]
    values = old | {"id": "ev-vals", "probe": "value-set-industries-parent"}
    measured._records(root, "hierarchy", [values])
    path = root / "physical" / "entities" / "industries.yaml"
    entity = load(path).data
    entity["fields"].append(
        {
            "name": "parent",
            "type": "text",
            "nullable": True,
            "meaning": "The parent.",
            "evidence": ["ev-vals"],
        }
    )
    entity["relationships"][0]["status"] = "unresolved"
    path.write_text(dump(entity), encoding="utf-8")
    STATES[state](root)
    assert _reasons(root) == {"ev-vals": NOT_ASKED, "ev-rollup": NO_HIERARCHY}


@each_state
@pytest.mark.parametrize(
    ("entity", "declared", "stops"),
    [("industry_titles", True, 0), ("industry_titles", False, 2), ("qtrly", False, 0)],
    ids=["the hierarchy has none", "and no rollup", "the grain has none"],
)
def test_the_dialect_of_a_rollup_is_the_one_of_the_grain(
    tmp_path: Path, entity: str, declared: bool, stops: int, state: str
) -> None:
    """A code list read from a document has no dialect, and the rollup over it has its probe."""
    root = tmp_path / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    path = root / "physical" / "entities" / f"{entity}.yaml"
    doc = load(path).data
    del doc["source"]
    path.write_text(dump(doc), encoding="utf-8")
    if not declared:
        for layer in (root / "semantic").rglob("layer.yaml"):
            text = layer.read_text(encoding="utf-8").splitlines(keepends=True)
            kept = [x for x in text if "hierarchy: industry_titles.parent" not in x]
            layer.write_text("".join(kept), encoding="utf-8")
    STATES[state](root)
    gone = [i for i in _issues(root) if i.file.startswith("physical/")]
    assert len(gone) == stops, gone
    assert {i.code for i in gone} <= {"probe_gone"}


@each_state
def test_a_rollup_of_a_measure_that_is_not_in_the_model_is_not_judged(
    tmp_path: Path, state: str
) -> None:
    """Nothing in the model says which measure the ID names, so it may be of any origin."""
    root, pid = _rollup_model(tmp_path)
    _edit(root, "- id: employment\n", "- id: jobs\n", measured.LAYER)
    STATES[state](root)
    assert _issues(root) == ()
    listed = status(root).not_judged
    assert [line.split(":")[0] for line in listed] == [f"ev-rollup of probe {pid}"]


@pytest.mark.parametrize("pid", ["rollup-track-to-genre", "rollup-mine-track-to-genre"])
def test_a_probe_written_by_hand_under_a_like_name_stops_nothing_when_it_goes(
    tmp_path: Path, pid: str
) -> None:
    root = _chinook(tmp_path, GENRE)
    file = root / "probes" / f"{OF_THE_JOIN[0]}.yaml"
    text = file.read_text(encoding="utf-8").removeprefix(GENERATED_HEADER + "\n")
    mine = root / "probes" / f"{pid}.yaml"
    mine.write_text(text.replace(f"id: {OF_THE_JOIN[0]}\n", f"id: {pid}\n"), encoding="utf-8")
    (path,) = (root / "evidence").rglob(f"{OF_THE_JOIN[0]}@*.yaml")
    record = path.relative_to(root).as_posix()
    _edit(root, f"probe: {OF_THE_JOIN[0]}\n", f"probe: {pid}\n", record)
    assert _issues(root) == ()
    mine.unlink()
    assert _issues(root) == ()
    (line,) = status(root).not_judged
    assert line.startswith(f"{MATCH} of probe {pid}: no fact of the model has")


# --- facts whose probes have one ID


def _twin(root: Path, join: str, first: bool = False, evidence: str = "ev-track-to-genre") -> None:
    """Another relationship of track, ``to_genre``: its probes have the IDs of ``to-genre``."""
    path = root / TRACK
    doc = load(path).data
    (rel,) = (r for r in doc["relationships"] if r["key"] == "to-genre")
    twin = rel | {"key": "to_genre", "join": join, "evidence": [evidence]}
    doc["relationships"].insert(0 if first else len(doc["relationships"]), twin)
    path.write_text(dump(doc), encoding="utf-8")


@each_state
@pytest.mark.parametrize("first", [True, False], ids=["written first", "written last"])
@pytest.mark.parametrize(
    ("new", "named"),
    [
        (ONE_SIDED, {("probe_gone", TRACK, MATCH), ("probe_gone", TRACK, FAN)}),
        (OTHER_FIELD, {("probe_changed", TRACK, MATCH)}),
        (GENRE, set()),
    ],
    ids=["no probe", "another join", "no change"],
)
def test_a_relationship_does_not_stand_for_another_with_the_same_probe_id(
    tmp_path: Path, new: str, named: set[tuple[str, str, str]], first: bool, state: str
) -> None:
    root = _chinook(tmp_path, new)
    _twin(root, GENRE, first)
    STATES[state](root)
    assert _named(root) == named
    assert status(root).not_judged == []


@each_state
@pytest.mark.parametrize("twin", ["to_genre", "to-genre"])
def test_a_citation_that_moved_to_another_relationship_is_listed(
    tmp_path: Path, twin: str, state: str
) -> None:
    """``to-genre`` was renamed and changed, and another relationship has its probe ID now."""
    root = _chinook(tmp_path, ONE_SIDED)
    _twin(root, GENRE)
    doc = load(root / TRACK).data
    keys = {"to-genre": "genre-of", "to_genre": twin}
    for rel in doc["relationships"]:
        rel["key"] = keys.get(rel["key"], rel["key"])
    (root / TRACK).write_text(dump(doc), encoding="utf-8")
    STATES[state](root)
    assert _issues(root) == ()
    of_the_twin = f"it measured track.{twin}, and it is cited on track.genre-of"
    assert status(root).not_judged == [
        f"{ref} of probe {pid}: {of_the_twin}"
        for ref, pid in ((FAN, OF_THE_JOIN[1]), (MATCH, OF_THE_JOIN[0]))
    ]


@pytest.mark.parametrize(
    ("section", "value"),
    [
        ("relationships", {"key": "to-genre", "evidence": [MATCH]}),
        ("relationships", [[{"evidence": [MATCH]}]]),
        ("relationships", [{"key": ["x"], "evidence": [MATCH]}]),
        ("fields", {"evidence": [MATCH]}),
        ("anchor_reference", [{"field": "TrackId", "evidence": [MATCH]}]),
        ("evidence", {"evidence": [MATCH]}),
        ("id", ["x"]),
    ],
)
def test_a_file_of_another_shape_does_not_stop_the_stage(
    tmp_path: Path, section: str, value: Any
) -> None:
    root = _chinook(tmp_path, GENRE)
    doc = load(root / TRACK).data
    doc[section] = value
    (root / TRACK).write_text(dump(doc), encoding="utf-8")
    assert _issues(root) == ()


@each_state
def test_the_other_relationship_keeps_its_own_measurement(tmp_path: Path, state: str) -> None:
    """``to-genre`` changed and cites nothing; ``to_genre`` cites the record of its own query."""
    root = _chinook(tmp_path, ONE_SIDED)
    _edit(root, f"  - {FAN}\n  - {MATCH}\n", "", TRACK)
    _twin(root, GENRE, evidence=MATCH)
    STATES[state](root)
    assert _issues(root) == ()


@each_state
@pytest.mark.parametrize(
    ("about", "stops", "listed"),
    [("track.to-genre", 1, 0), ("track.to_genre", 0, 0), ("track", 0, 1), (None, 0, 1)],
)
def test_a_finding_says_which_fact_it_is_about(
    tmp_path: Path, about: str | None, stops: int, listed: int, state: str
) -> None:
    """The gate does not stop a citation that may be about either, and ``fact status`` names it."""
    root = _chinook(tmp_path, ONE_SIDED)
    _edit(root, f"  - {FAN}\n  - {MATCH}\n", "", TRACK)
    _twin(root, GENRE)
    finding = {
        "kind": "finding",
        "id": "F-0900",
        "title": "t",
        "status": "open",
        "opened_on": "2026-10-24",
        "description": "d",
        "evidence": [MATCH],
    } | ({"about": [about]} if about else {})
    path = root / "registers" / "findings" / "F-0900.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump(finding), encoding="utf-8")
    STATES[state](root)
    assert [i.code for i in _issues(root)] == ["probe_gone"] * stops
    lines = status(root).not_judged
    assert len(lines) == listed
    for line in lines:
        assert line.startswith(f"{MATCH} of probe {OF_THE_JOIN[0]}: it holds for some of the facts")
        assert "track.to-genre, track.to_genre" in line
    # when neither fact gets the probe, it does not matter which one is meant
    doc = load(root / TRACK).data
    doc["relationships"][-1]["join"] = ONE_SIDED
    (root / TRACK).write_text(dump(doc), encoding="utf-8")
    assert [i.code for i in _issues(root)] == ["probe_gone"]


@each_state
def test_a_field_does_not_stand_for_another_with_the_same_probe_id(
    tmp_path: Path, state: str
) -> None:
    root = shop._measured(tmp_path)
    ref = f"ev-{shop.VALUES}-{shop.DAY}"

    def change(doc: dict[str, Any]) -> None:
        old = next(f for f in doc["fields"] if f["name"] == "EmailHash")
        assert ref in old["evidence"]
        doc["fields"].append(old | {"name": "email_hash", "evidence": ["ev-other"]})
        del old["values"]
        record = {"id": "ev-other", "source": "shop", "pin": "shop@2026-11-20", "quote": "q"}
        doc.setdefault("records", []).append(
            record | {"status": "confirmed", "read_on": "2026-11-20"}
        )

    shop._edit(root, "customer", change)
    STATES[state](root)
    assert ("probe_gone", ref) in {(code, name) for code, _, name in _named(root)}


@each_state
def test_a_table_does_not_stand_for_another_with_the_same_probe_id(
    tmp_path: Path, state: str
) -> None:
    root = shop._measured(tmp_path)
    ref = f"ev-{shop.RULE}-{shop.DAY}"
    path = root / "physical" / "entities" / "customer_version.yaml"
    doc = load(path).data
    assert doc["id"] == "customer_version"
    other = doc | {"id": "customer-version", "evidence": ["ev-other"], "relationships": []}
    other["fields"] = [{k: v for k, v in f.items() if k != "evidence"} for f in doc["fields"]]
    record = {"id": "ev-other", "source": "shop", "pin": "shop@2026-11-20", "quote": "q"}
    other["records"] = [record | {"status": "confirmed", "read_on": "2026-11-20"}]
    path.with_name("customer-version.yaml").write_text(dump(other), encoding="utf-8")
    _rule_gone(root)
    STATES[state](root)
    assert {(code, name) for code, _, name in _named(root)} == {("probe_gone", ref)}


@each_state
def test_a_rollup_of_another_layer_with_the_same_probe_id_is_listed(
    tmp_path: Path, state: str
) -> None:
    """Both layers name the measure alike, and the citation on the hierarchy names neither."""
    root, pid = _rollup_model(tmp_path)
    layer = root / measured.LAYER
    text = layer.read_text(encoding="utf-8")
    other = root / "semantic" / "other" / "layer.yaml"
    other.parent.mkdir()
    other.write_text(re.sub(r"(?m)^id: .*$", "id: other", text, count=1), encoding="utf-8")
    assert _issues(root) == ()
    assert status(root).not_judged == []
    _edit(root, ROLLUPS, "", measured.LAYER)
    STATES[state](root)
    assert _issues(root) == ()
    (line,) = status(root).not_judged
    assert line.startswith(f"ev-rollup of probe {pid}: it holds for some of the facts")
    _edit(root, ROLLUPS, "", "semantic/other/layer.yaml")
    STATES[state](root)
    assert {(code, ref) for code, _, ref in _named(root)} == {("probe_gone", "ev-rollup")}


# --- a count of a field or a table


@each_state
def test_the_null_rate_of_a_field_no_layer_reads_any_more_stands(
    tmp_path: Path, state: str
) -> None:
    root = _chinook(tmp_path, GENRE)
    layer = "semantic/customer-purchases/layer.yaml"
    country = (
        "- id: country\n  meaning: The billing country of the invoice.\n"
        "  field: invoice.BillingCountry\n"
    )
    _edit(root, country, "", layer)
    STATES[state](root)
    file = root / "probes" / "null-rate-invoice-billing-country.yaml"
    assert file.exists() == (state != "full")
    assert _issues(root) == ()
    # the same field in another table is another field
    _edit(
        root, "physical_name: Invoice\n", "physical_name: Bill\n", "physical/entities/invoice.yaml"
    )
    of_the_field = "ev-null-rate-invoice-billing-country-2026-10-23"
    assert of_the_field in {ref for _, _, ref in _named(root)}


@pytest.mark.parametrize("file", [True, False], ids=["old file", "no file"])
def test_the_row_count_of_a_table_that_gets_no_probe_any_more_stands(
    tmp_path: Path, file: bool
) -> None:
    """The entity names no source now, so no probe is written for it."""
    root = shop._measured(tmp_path)
    shop._edit(root, "customer", lambda doc: doc.pop("source"))
    if not file:
        (root / "probes" / "row-count-customer.yaml").unlink()
    ref = f"ev-row-count-customer-{shop.DAY}"
    assert ref in load_model(root).entities["customer"].evidence
    assert _issues(root) == ()
    listed = [line for line in status(root).not_judged if line.startswith(f"{ref} ")]
    assert len(listed) == 1
    assert "the entity has no SQL dialect" in listed[0]


@each_state
@pytest.mark.parametrize("files", [True, False], ids=["files kept", "files moved"])
@pytest.mark.parametrize("join", [GENRE, ONE_SIDED, OTHER_FIELD])
@pytest.mark.parametrize("named", [True, False], ids=["fingerprint", "no fingerprint"])
def test_the_file_of_a_probe_does_not_hide_that_a_record_is_not_judged(
    tmp_path: Path, join: str, files: bool, named: bool, state: str
) -> None:
    """The table names no source, so no command can make the probe of its join."""
    root = _chinook(tmp_path, join)
    _edit(root, "source: chinook-sqlite\ngrain:", "grain:", TRACK)
    if not named:
        _unnamed(root)
    STATES[state](root)
    for pid in OF_THE_JOIN:
        file = root / "probes" / f"{pid}.yaml"
        assert file.exists()
        if not files:
            file.unlink()
    assert _issues(root) == ()
    lines = [line for line in status(root).not_judged if line.startswith((MATCH, FAN))]
    assert lines == [
        f"{ref} of probe {pid}: the entity has no SQL dialect, so no probe can be made to "
        "compare it with"
        for ref, pid in ((FAN, OF_THE_JOIN[1]), (MATCH, OF_THE_JOIN[0]))
    ]


def _newer(root: Path, **more: Any) -> None:
    """A record of the join as it is now, made after the probe files were written again."""
    record = load_model(root).evidence[MATCH].model_dump(mode="json", exclude_none=True)
    named = fingerprint(load_model(root).probes[OF_THE_JOIN[0]])
    record |= {"id": "ev-newer", "read_on": "2026-10-24", "probe_fingerprint": named} | more
    path = root / "evidence" / "newer.yaml"
    path.write_text(dump({"kind": "evidence", "records": [record]}), encoding="utf-8")


@pytest.mark.parametrize("files", [True, False], ids=["files kept", "files moved"])
def test_a_newer_record_that_is_not_judged_does_not_hide_an_older_one(
    tmp_path: Path, files: bool
) -> None:
    root = _chinook(tmp_path, OTHER_FIELD)
    STATES["full"](root)
    _newer(root)
    _edit(root, f"  - {MATCH}\n", f"  - {MATCH}\n  - ev-newer\n", TRACK)
    assert _issues(root) == ()
    assert status(root).not_judged == []
    _edit(root, "source: chinook-sqlite\ngrain:", "grain:", TRACK)
    if not files:
        (root / "probes" / f"{OF_THE_JOIN[0]}.yaml").unlink()
    assert _issues(root) == ()
    lines = status(root).not_judged
    for ref in (MATCH, "ev-newer"):
        assert any(x.startswith(f"{ref} of probe") and "no SQL dialect" in x for x in lines)


def test_a_record_with_no_fingerprint_beside_a_file_of_another_query_is_listed(
    tmp_path: Path,
) -> None:
    root = _chinook(tmp_path, OTHER_FIELD)
    _unnamed(root)
    assert _issues(root) == ()
    listed = [line for line in status(root).not_judged if line.startswith(MATCH)]
    assert len(listed) == 1 and "the file of the probe holds another query" in listed[0]


@pytest.mark.parametrize(
    ("ref", "place"),
    [
        ("ev-null-rate-track-genre-id-2026-10-23", "track.MediaTypeId"),
        (KEY, "genre"),
        ("ev-row-count-track-2026-10-23", "genre"),
    ],
)
def test_a_count_cited_on_another_field_or_table_is_listed(
    tmp_path: Path, ref: str, place: str
) -> None:
    root = _chinook(tmp_path, GENRE)
    eid, _, name = place.partition(".")
    path = root / "physical" / "entities" / f"{eid}.yaml"
    doc = load(path).data
    node = next(f for f in doc["fields"] if f["name"] == name) if name else doc
    node.setdefault("evidence", []).append(ref)
    path.write_text(dump(doc), encoding="utf-8")
    assert _issues(root) == ()
    (line,) = status(root).not_judged
    assert line.startswith(f"{ref} of probe") and line.endswith(f"and it is cited on {place}")


@pytest.mark.parametrize("named", [True, False], ids=["fingerprint", "no fingerprint"])
def test_a_rule_that_the_generator_refuses_since_an_upgrade_stops_nothing(
    tmp_path: Path, named: bool
) -> None:
    """Up to 0.9.0 a rule could read a column that has the name of another entity."""
    root = shop._measured(tmp_path)
    rule = "customer.code = 'A'"
    shop._edit(root, "customer_version", lambda d: d["keys"].update(current_row_rule=rule))
    model = load_model(root)
    doc = unchecked_rule_doc(model.entities["customer_version"], "sqlite")
    assert doc is not None
    file = root / "probes" / f"{shop.RULE}.yaml"
    file.write_text(f"{GENERATED_HEADER}\n{dump(doc)}", encoding="utf-8")
    ref = f"ev-{shop.RULE}-{shop.DAY}"
    old = model.evidence[ref].probe_fingerprint
    assert old is not None
    now = fingerprint(Probe.model_validate(doc))
    for path in (root / "evidence").rglob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(old, now), encoding="utf-8")
    if not named:
        _unnamed(root)
    assert _issues(root) == ()
    (line,) = (x for x in status(root).not_judged if x.startswith(ref))
    assert "wrote this probe before and writes none now" in line and "rule has no probe" in line
    # another rule of this form is another fact
    rule = "customer.code = 'B'"
    shop._edit(root, "customer_version", lambda d: d["keys"].update(current_row_rule=rule))
    assert {(code, name) for code, _, name in _named(root)} == {("probe_gone", ref)}


@pytest.mark.parametrize("files", [True, False], ids=["files kept", "files moved"])
@pytest.mark.parametrize(
    ("cited", "newer", "code"),
    [
        ("both", "rule", None),
        ("old", "rule", "probe_changed"),
        ("old", "other", "probe_gone"),
        ("both", "other", "probe_gone"),
    ],
)
def test_records_of_a_refused_rule_are_held_against_the_query_of_that_rule(
    tmp_path: Path, cited: str, newer: str, code: str | None, files: bool
) -> None:
    """The rule changed under release 0.9.0 and was measured again: the older citation may stay
    beside the newer one, and does not stand alone (D-033, item 5)."""
    root = shop._measured(tmp_path)
    ref = f"ev-{shop.RULE}-{shop.DAY}"
    rule = "customer.code = 'A'"
    shop._edit(root, "customer_version", lambda d: d["keys"].update(current_row_rule=rule))
    model = load_model(root)
    doc = unchecked_rule_doc(model.entities["customer_version"], "sqlite")
    assert doc is not None
    if newer == "other":  # nothing holds the query of the rule: it changed to this form
        doc["sql"] = doc["sql"].replace("'A'", "'B'")
    file = root / "probes" / f"{shop.RULE}.yaml"
    file.write_text(f"{GENERATED_HEADER}\n{dump(doc)}", encoding="utf-8")
    record = model.evidence[ref].model_dump(mode="json", exclude_none=True)
    record |= {
        "id": "ev-newer",
        "read_on": "2026-12-01",
        "probe_fingerprint": fingerprint(Probe.model_validate(doc)),
    }
    path = root / "evidence" / "newer.yaml"
    path.write_text(dump({"kind": "evidence", "records": [record]}), encoding="utf-8")
    if cited == "both":
        shop._edit(root, "customer_version", lambda d: _beside(d, ref, "ev-newer"))
    if not files:
        file.unlink()
    codes = {c for c, _, name in _named(root) if name == ref}
    assert codes == ({code} if code else set())
    listed = {line.split(" ")[0] for line in status(root).not_judged}
    assert listed == ({ref, "ev-newer"} if code is None else set())


def test_another_alias_in_the_probe_of_a_rule_is_not_another_rule(tmp_path: Path) -> None:
    """Up to 0.9.0 every probe of a rule read its table as ``t``, also when the rule names it."""
    root = shop._measured(tmp_path)
    rule = "customer_version.IsCurrent = 1"
    ref = f"ev-{shop.RULE}-{shop.DAY}"

    def write(text: str) -> None:
        shop._edit(root, "customer_version", lambda d: d["keys"].update(current_row_rule=text))

    write(rule)
    model = load_model(root)
    doc = unchecked_rule_doc(model.entities["customer_version"], "sqlite")
    assert doc is not None
    held = Probe.model_validate(doc)
    file = root / "probes" / f"{shop.RULE}.yaml"
    file.write_text(f"{GENERATED_HEADER}\n{dump(doc)}", encoding="utf-8")
    old = model.evidence[ref].probe_fingerprint
    assert old is not None
    for path in (root / "evidence").rglob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(old, fingerprint(held)), encoding="utf-8")
    assert _issues(root) == ()
    (line,) = status(root).not_judged
    assert line.startswith(ref) and "in another form now, and the fact did not change" in line
    write(f"{rule} AND 0")
    assert {(code, name) for code, _, name in _named(root)} == {("probe_changed", ref)}


@pytest.mark.parametrize("files", [True, False], ids=["files kept", "files moved"])
def test_a_rule_of_a_key_that_the_dialect_cannot_read_fails(tmp_path: Path, files: bool) -> None:
    """No release wrote this probe for the dialect, though a record names its query."""
    root = shop._measured(tmp_path)
    path = root / "physical" / "entities" / "customer_version.yaml"
    doc = load(path).data
    field = {"name": "code", "path": "info.code", "type": "TEXT", "nullable": False}
    doc["fields"].append(field | {"meaning": "c"})
    doc["keys"]["unique"] = [["info.code"]]
    path.write_text(dump(doc), encoding="utf-8")
    model = load_model(root)
    probes, _ = generate(model.entities, model.sources, {"shop": "bigquery"}, layers=model.layers)
    (new,) = (p for p in probes if p["id"] == shop.RULE)
    ref = f"ev-{shop.RULE}-{shop.DAY}"
    old = model.evidence[ref].probe_fingerprint
    assert old is not None
    named = fingerprint(Probe.model_validate(new))
    for file in (root / "evidence").rglob("*.yaml"):
        text = file.read_text(encoding="utf-8")
        file.write_text(text.replace(old, named), encoding="utf-8")
    file = root / "probes" / f"{shop.RULE}.yaml"
    file.write_text(f"{GENERATED_HEADER}\n{dump(new)}", encoding="utf-8")
    if not files:
        file.unlink()
    assert ("probe_gone", ref) in {(code, name) for code, _, name in _named(root)}


def test_an_older_citation_beside_one_of_another_fact_is_listed(tmp_path: Path) -> None:
    """``to-genre`` cites its measurement and an older one; a copy of it reads another field."""
    root = _chinook(tmp_path, GENRE)
    _newer(root, id="ev-older", read_on="2026-10-01", probe_fingerprint="sha256:" + "0" * 64)
    doc = load(root / TRACK).data
    (rel,) = (r for r in doc["relationships"] if r["key"] == "to-genre")
    rel["evidence"] = [MATCH, "ev-older"]
    (root / TRACK).write_text(dump(doc), encoding="utf-8")
    assert _issues(root) == ()
    assert status(root).not_judged == []
    doc["relationships"].append(
        rel | {"key": "to-kind", "join": OTHER_FIELD, "evidence": [MATCH, "ev-older"]}
    )
    (root / TRACK).write_text(dump(doc), encoding="utf-8")
    assert _issues(root) == ()
    assert [line.split(" ")[0] for line in status(root).not_judged] == [MATCH, "ev-older"]


def _beside(node: Any, ref: str, new: str) -> None:
    """Cite ``new`` in each list that cites ``ref``."""
    if isinstance(node, list) and ref in node:
        node.append(new)
    for item in node.values() if isinstance(node, dict) else node:
        if isinstance(item, dict | list):
            _beside(item, ref, new)


def test_an_anchor_that_moved_to_another_field_is_listed(tmp_path: Path) -> None:
    root = _chinook(tmp_path, GENRE)
    path = root / "physical" / "entities" / "invoice.yaml"
    doc = load(path).data
    ref = "ev-null-rate-invoice-customer-id-2026-10-23"
    doc["anchor_reference"]["evidence"].append(ref)
    path.write_text(dump(doc), encoding="utf-8")
    assert status(root).not_judged == []
    doc["anchor_reference"]["field"] = "InvoiceId"
    path.write_text(dump(doc), encoding="utf-8")
    assert _issues(root) == ()
    assert any(line.startswith(f"{ref} of probe") for line in status(root).not_judged)


def test_a_record_with_no_fingerprint_and_no_file_is_listed(tmp_path: Path) -> None:
    root = _chinook(tmp_path, GENRE)
    _unnamed(root)
    assert [line for line in status(root).not_judged if line.startswith(MATCH)] == []
    assert MATCH in status(root).no_fingerprint
    (root / "probes" / f"{OF_THE_JOIN[0]}.yaml").unlink()
    assert _issues(root) == ()
    assert f"{MATCH} of probe {OF_THE_JOIN[0]}: it names no fingerprint and the model holds " in (
        "\n".join(status(root).not_judged)
    )


# --- a probe written by hand


@each_state
def test_a_probe_written_by_hand_speaks_for_its_own_kind(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    files = [root / "probes" / f"{pid}.yaml" for pid in OF_THE_JOIN]
    for file in files:
        text = file.read_text(encoding="utf-8")
        file.write_text(text.removeprefix(GENERATED_HEADER + "\n"), encoding="utf-8")
    fan = files[1].read_text(encoding="utf-8")
    STATES[state](root)
    assert all(file.exists() for file in files)
    assert _issues(root) == ()

    files[1].write_text(f"{GENERATED_HEADER}\n{fan}", encoding="utf-8")
    STATES[state](root)
    assert _named(root) == {("probe_gone", TRACK, FAN)}


# --- what the gate cannot tell


def _as_an_older_release_wrote_them(root: Path) -> set[str]:
    """Take the count of D-032 out of the probes and stamp their records, as in a model of 0.8.0
    after ``fact migrate --stamp-probe-fingerprints``. Returns the records of those probes."""
    counts = {
        "key_duplicates": '"duplicate_keys", (SELECT COUNT(*) FROM',
        "fan_out": '"max_fan_out", (SELECT COUNT(*) FROM',
        "join_match": '"orphans_right", (SELECT COUNT(*) FROM',
    }
    model = load_model(root)
    prints: dict[str, tuple[str, str]] = {}
    for path in (root / "probes").glob("*.yaml"):
        doc = load(path).data
        head, found, tail = doc["sql"].partition(counts.get(doc["probe_kind"], "\n"))
        if not found:
            continue
        old = fingerprint(model.probes[doc["id"]])
        kept = found.partition(",")[0]
        rest = tail.partition('"rows_read"')[2] if '"rows_read"' in tail else ""
        doc["sql"] = f"{head}{kept}{rest}"
        path.write_text(f"{GENERATED_HEADER}\n{dump(doc)}", encoding="utf-8")
        prints[doc["id"]] = old, fingerprint(Probe.model_validate(doc))
    for path in root.rglob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        for old, new in prints.values():
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")
    return {r.id for r in model.evidence.values() if r.probe in prints}


def test_a_generator_that_writes_other_words_stops_nothing(tmp_path: Path) -> None:
    root = _chinook(tmp_path, GENRE)
    assert status(root).not_judged == []
    old = _as_an_older_release_wrote_them(root)
    assert len(old) == 33
    assert _issues(root) == ()
    listed = status(root).not_judged
    assert {line.split()[0] for line in listed} == old
    assert all("in another form now, and the fact did not change" in line for line in listed)
    assert f"  {listed[0]}" in status(root).lines()

    # a changed fact is still told from the words
    _edit(root, GENRE, OTHER_FIELD, TRACK)
    assert _named(root) == {("probe_changed", TRACK, MATCH)}
    _edit(root, OTHER_FIELD, GENRE, TRACK)

    # the limit of D-033: once the files are written again, nothing holds the old words
    STATES["full"](root)
    assert {(code, ref) for code, _, ref in _named(root)} == {("probe_changed", r) for r in old}


def test_a_record_of_an_id_that_no_fact_has_stops_nothing_and_is_listed(tmp_path: Path) -> None:
    root = shop._measured(tmp_path)
    pid = "value-set-customer-region"
    record = load_model(root).evidence[f"ev-{shop.VALUES}-{shop.DAY}"]
    doc = record.model_dump(mode="json", exclude_none=True) | {"id": "ev-own", "probe": pid}
    path = root / "evidence" / "own.yaml"
    path.write_text(dump({"kind": "evidence", "records": [doc]}), encoding="utf-8")
    shop._edit(root, "customer", lambda d: d["evidence"].append("ev-own"))
    assert _issues(root) == ()
    (line,) = status(root).not_judged
    assert line.startswith(f"ev-own of probe {pid}: no fact of the model has")


@pytest.mark.parametrize(("example", "count"), [("qcew", 74), ("tpch", 32)])
def test_a_record_without_a_fingerprint_is_counted_as_before(example: str, count: int) -> None:
    root = ROOT / "examples" / example
    assert _issues(root) == ()
    found = status(root)
    assert len(found.no_fingerprint) == count
    assert found.not_judged == []


def test_a_fact_that_a_broken_file_hides_is_not_gone(tmp_path: Path) -> None:
    root, _ = _rollup_model(tmp_path)
    path = root / measured.LAYER
    path.write_text(path.read_text(encoding="utf-8") + "no_such_key: 1\n", encoding="utf-8")
    assert _issues(root) == ()


# --- the same fact in other words, and another fact


def _probes(join: str = "a.id = b.id", **more: Any) -> dict[str, Probe]:
    """The probes of an entity with a key, a rule and values, joined with another one."""

    def entity(eid: str, **keys: Any) -> dict[str, Any]:
        return {
            "kind": "entity",
            "id": eid,
            "physical_name": eid,
            "source": "db",
            "grain": "one row",
            "class": "data",
            "status": "draft",
            "keys": {"primary": ["id", "kind"]} | keys,
            "evidence": ["ev-catalog"],
            "fields": [
                {"name": n, "type": "INTEGER", "nullable": True, "meaning": f"The {n}."}
                for n in ("id", "kind")
            ],
        }

    a = entity("a", **more.get("keys", {}))
    a["physical_name"] = more.get("table", "a")
    a["fields"][1]["values"] = more.get("values", [1, 2])
    a["relationships"] = [
        {
            "key": "link",
            "to": more.get("to", "b"),
            "join": join,
            "meaning": "A link.",
            "mechanism": "inferred_join",
            "cardinality": "many_to_one",
            "evidence": ["ev-catalog"],
            **({"expected": more["expected"]} if "expected" in more else {}),
        }
    ]
    entities = {"a": Entity.model_validate(a), "b": Entity.model_validate(entity("b"))}
    docs, _ = generate(entities, {}, {"db": "sqlite"})
    return {doc["id"]: Probe.model_validate(doc) for doc in docs}


def _rules(*texts: str) -> list[dict[str, Probe]]:
    return [_probes(keys={"current_row_rule": t, "version_of": ["id"]}) for t in texts]


FACTS = {
    "joins": [
        _probes(join)
        for join in [
            *(j for j in SOMETHING if j not in NOTHING),
            "a.kind = b.id",
            "a.id = b.id AND a.kind = b.kind",
            "a.kind = b.kind AND a.id = b.id",
            "a.id = b.id AND a.kind = 1",
            "a.id = b.id AND 1 = 0",
            "a.id = b.id AND 0",
            "a.id = b.id AND 1",
            "a.id = b.id AND NULL",
            "a.id = b.id AND a.kind",
            "a.id = b.id AND FALSE",
            "a.id = b.id AND a.kind >= b.kind",
            "a.id = b.id AND a.kind > b.kind",
            "a.id = b.id AND (a.kind = 0 OR b.kind = 0)",
            "a.id = b.id AND (a.kind = 0 OR b.kind = 1)",
        ]
    ],
    "joins of a table with itself": [
        _probes(join, to="a")
        for join in ["a.kind = a.id", "a.id = a.kind", "a.id > a.kind + 1", "a.kind + 1 > a.id"]
    ],
    "keys": [
        _probes(keys={"primary": key}) for key in (["id"], ["kind"], ["id", "kind"], ["kind", "id"])
    ],
    "values": [_probes(values=values) for values in ([1], [1, 2], [2, 1], [1, 3], ["1"])],
    "rules": _rules(
        "kind = 1",
        "kind = 2",
        "kind IS NULL",
        "kind IS NOT NULL",
        "kind = 1 AND 0",
        "kind = 1 AND 1",
        "0",
        "kind = 1 AND id > 0",
        "id > 0 AND kind = 1",
        "kind = 1 OR id > 0",
        "kind = (SELECT MAX(o.kind) FROM b AS o WHERE o.id = a.id)",
        "kind = (SELECT MIN(o.kind) FROM b AS o WHERE o.id = a.id)",
        "EXISTS (SELECT 1 FROM b AS o WHERE o.id = a.id)",
        "NOT EXISTS (SELECT 1 FROM b AS o WHERE o.id = a.id)",
        "CASE WHEN kind = 1 THEN id END = 1",
        "CASE WHEN kind = 1 THEN 1 ELSE id END = 1",
    ),
    "tables": [_probes(table=table) for table in ("a", "c", "main.a")],
    "bounds": [
        _probes(expected={"reason": "Known.", **bound})
        for bound in ({"orphans_left": 1}, {"orphans_left": 3}, {"repeated_rows": 2})
    ],
}


@pytest.mark.parametrize("facts", FACTS.values(), ids=FACTS.keys())
def test_two_facts_are_never_one_in_other_words(facts: list[dict[str, Probe]]) -> None:
    compared = 0
    for one, two in itertools.permutations(facts, 2):
        for pid in one.keys() & two.keys():
            if fingerprint(one[pid]) != fingerprint(two[pid]):
                compared += 1
                assert not same_definition(one[pid], two[pid]), (one[pid].sql, two[pid].sql)
    assert compared


def test_two_rollups_are_never_one_in_other_words() -> None:
    def probe(join: str, equal: list[str], value: str, hidden: str | None) -> Probe:
        query = build.rollup(
            "a",
            sqlglot.condition(join),
            "id",
            equal,
            sqlglot.parse_one(value),
            sqlglot.condition(hidden) if hidden else None,
        )
        doc = {"kind": "probe", "id": "r", "probe_kind": "rollup", "entity": "a", "fact": "a.up"}
        sql = query.sql(dialect="sqlite", identify=True)
        return Probe.model_validate(doc | {"dialect": "sqlite", "sql": sql})

    join, value = "c.id = p.id + 1", "t.n"
    rollups = [
        probe(join, ["y", "z"], value, "t.k = 'N'"),
        probe("p.id = c.id + 1", ["y", "z"], value, "t.k = 'N'"),
        probe(join, ["z", "y"], value, "t.k = 'N'"),
        probe(join, ["y"], value, "t.k = 'N'"),
        probe(join, ["y", "z"], "t.m", "t.k = 'N'"),
        probe(join, ["y", "z"], "t.n * 2", "t.k = 'N'"),
        probe(join, ["y", "z"], "CASE WHEN t.k = 'N' THEN 2 ELSE t.n END", "t.k = 'N'"),
        probe(join, ["y", "z"], value, "t.k = 'M'"),
        probe(join, ["y", "z"], value, None),
    ]
    for one, two in itertools.permutations(rollups, 2):
        assert not same_definition(one, two), (one.sql, two.sql)


def test_one_fact_with_a_count_more_or_less() -> None:
    probe = _probes("a.id = b.id AND a.kind = 1")["join-match-a-link"]
    sql = probe.sql.partition(', (SELECT COUNT(*) FROM "b" AS "t") AS "target_rows"')
    assert sql[1]
    older = probe.model_copy(update={"sql": sql[0]})
    assert fingerprint(older) != fingerprint(probe)
    assert same_definition(older, probe) and same_definition(probe, older)
    other = older.model_copy(update={"sql": sql[0].replace('"kind" = 1', '"kind" = 2')})
    assert not same_definition(other, probe)


def test_sql_that_does_not_parse_is_no_other_wording() -> None:
    probe = _probes()["row-count-a"]
    assert not same_definition(probe.model_copy(update={"sql": "SELECT ("}), probe)
