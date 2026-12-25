"""An entity of a layer whose rows a join picks: ``rows: picked_by_join`` (D-053).

The tables: a visit finds the version of its person that held on the day, by a range of dates;
a visit also stores the key of that version; a clinic keeps versions too and is read by its
current-row rule. Person 1 lived in MA and moved to TX, so visits 1 and 2 belong to MA though
the current version says TX. One layer reads the person as of the day and the clinic as it is.
"""

import csv
import json
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import lookup, vocabulary
from factmodel.cli import app
from factmodel.core import fan_out
from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import harness
from factmodel.export import ossie
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model
from factmodel.model.types import LayerEntity
from factmodel.status import repeated, status
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _link, _measure

CASE = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases" / "layer-minimal"
DAY = "2026-12-24"
RULE = "valid_to IS NULL"
AS_OF = "visit.to-version"
BY_KEY = "visit.to-stored-version"
CLINIC = "visit.to-clinic"
RANGE = (
    "visit.person_id = person.person_id AND visit.day >= person.valid_from "
    "AND (person.valid_to IS NULL OR visit.day < person.valid_to)"
)
ON = {
    AS_OF: RANGE,
    BY_KEY: "visit.person_sk = person.sk",
    CLINIC: "visit.clinic_id = clinic.clinic_id AND clinic.valid_to IS NULL",
}
PICKED = {"entity": "person", "rows": "picked_by_join", "current_row_rule": None}
COPIED = {"entity": "person", "current_row_rule": RULE}
# joins an entity by its relationship, with the rule the layer lists for it and nothing else
CONSUMER = f"""
ON = {ON!r}

def compile(request, layer):
    rules = {{e.entity: e.current_row_rule for e in layer.entities}}
    concept = {{c.id: c.field for c in layer.concepts}}[request["by"]]
    target = concept.partition(".")[0]
    ref = next(j for j in layer.joins if target + "." in ON[j])
    rule = rules[target]
    on = ON[ref] + (f" AND {{target}}.{{rule}}" if rule else "")
    return (
        f"SELECT {{concept}}, SUM(visit.amount) FROM visit LEFT JOIN {{target}} ON {{on}} "
        f"GROUP BY {{concept}}"
    )
"""
REFERENCES = {
    "by-state-of-the-day": (
        "state",
        f"SELECT person.state, SUM(visit.amount) FROM visit LEFT JOIN person ON {RANGE} "
        "GROUP BY person.state",
    ),
    "by-clinic-now": (
        "clinic",
        "SELECT clinic.name, SUM(visit.amount) FROM visit LEFT JOIN clinic "
        f"ON {ON[CLINIC]} GROUP BY clinic.name",
    ),
}
ROWS = """
CREATE TABLE person (sk INTEGER, person_id INTEGER, valid_from INTEGER, valid_to INTEGER,
 state TEXT);
CREATE TABLE clinic (clinic_id INTEGER, valid_from INTEGER, valid_to INTEGER, name TEXT);
CREATE TABLE visit (id INTEGER, person_id INTEGER, person_sk INTEGER, clinic_id INTEGER,
 day INTEGER, amount INTEGER);
INSERT INTO person VALUES (1, 1, 0, 30, 'MA'), (2, 1, 30, NULL, 'TX'), (3, 2, 0, NULL, 'CA');
INSERT INTO clinic VALUES (1, 0, 50, 'Old name'), (1, 50, NULL, 'New name');
INSERT INTO visit VALUES (1, 1, 1, 1, 5, 100), (2, 1, 1, 1, 20, 10), (3, 1, 2, 1, 40, 1000),
 (4, 2, 3, 1, 60, 1);
"""
# answers for a count of persons over the join from their visits (D-060)
MANY_VISITS = {
    "kind": "hazard",
    "id": "H-0001",
    "title": "A person has many visits",
    "status": "active",
    "description": "Count the persons before the visits are joined.",
    "applies_to": ["visit"],
    "evidence": ["ev-confirmed"],
}
OF_THE_DAY = [("CA", 1), ("MA", 110), ("TX", 1000)]
runner = CliRunner()


def _versioned(entity: dict[str, Any], rule: str | None = RULE) -> dict[str, Any]:
    keys = {"current_row_rule": rule, "versions": "per_change"}
    keys["version_of"] = [f"{entity['id']}_id"]  # type: ignore[assignment]
    return entity | {"keys": entity["keys"] | keys}


def _write(root: Path, name: str, doc: dict[str, Any]) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _change(root: Path, name: str, edit: Callable[[dict[str, Any]], object]) -> None:
    doc = yaml.safe_load((root / name).read_text(encoding="utf-8"))
    edit(doc)
    _write(root, name, doc)


LAYER = "semantic/visits/layer.yaml"
VISIT = "physical/entities/visit.yaml"
PERSON = "physical/entities/person.yaml"


def _model(tmp_path: Path, person: dict[str, Any] = PICKED, join: str = AS_OF) -> Path:
    root = tmp_path / "model"
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("expected", "generated"))
    shutil.rmtree(root / "physical" / "entities")
    shutil.rmtree(root / "semantic" / "employment")
    shutil.rmtree(root / "registers")
    _change(
        root,
        "sources/stats-db.yaml",
        lambda s: s.update(engine="sqlite", adapter="sql", dsn_env="FACT_TEST_VISITS_DSN"),
    )
    _write(
        root,
        VISIT,
        _entity(
            "visit",
            ["id", "person_id", "person_sk", "clinic_id", "day", "amount"],
            _link("to-version", "person", ON[AS_OF], "many_to_one"),
            _link("to-stored-version", "person", ON[BY_KEY], "many_to_one"),
            _link("to-every-version", "person", "visit.person_id = person.person_id", "unknown"),
            _link("to-clinic", "clinic", ON[CLINIC], "many_to_one"),
        ),
    )
    _write(
        root,
        PERSON,
        _versioned(_entity("person", ["sk", "person_id", "valid_from", "valid_to", "state"])),
    )
    clinic = _entity("clinic", ["clinic_id", "valid_from", "valid_to", "name"])
    clinic["keys"]["primary"] = ["clinic_id", "valid_from"]
    _write(root, "physical/entities/clinic.yaml", _versioned(clinic))
    _write(
        root,
        LAYER,
        {
            "kind": "layer",
            "id": "visits",
            "purpose": "Visits by the state of the person on the day and by the clinic now.",
            "consumer": "visits-sql",
            "status": "draft",
            "entities": [
                {"entity": "visit", "current_row_rule": None},
                person,
                {"entity": "clinic", "current_row_rule": RULE},
            ],
            "joins": [join, CLINIC],
            "concepts": [
                {"id": "state", "meaning": "The state.", "field": "person.state"},
                {"id": "clinic", "meaning": "The clinic.", "field": "clinic.name"},
            ],
            "measures": [_measure("amount", "visit.amount", "sum", "id")],
        },
    )
    _write(
        root,
        "semantic/visits/consumer.yaml",
        {
            "kind": "consumer",
            "id": "visits-sql",
            "meaning": "Turns a request into SQL.",
            "layers": ["visits"],
            "corpus": {"location": "corpus"},
            "interface": "consumers/visits/compile.py:compile",
        },
    )
    (root / "consumers" / "visits").mkdir(parents=True)
    (root / "consumers" / "visits" / "compile.py").write_text(CONSUMER, encoding="utf-8")
    for item_id, (by, reference) in REFERENCES.items():
        item = {"id": item_id, "request": {"by": by}, "reference": reference, "mode": "same_rows"}
        _write(root, f"semantic/visits/corpus/{item_id}.yaml", item)
    return root


def _issues(root: Path) -> list[tuple[str, str]]:
    """(code, message) of the layers stage; no stage before it may fail. The files that
    ``fact project`` writes are not there, so the stages that compare them are not asked."""
    report = run_gate(root)
    failed = [s for s in report.failed if s not in ("generated-fresh", "derived-not-authored")]
    assert failed in ([], ["layers"]), list(report.lines())
    return [(i.code, i.message) for s in report.stages if s.name == "layers" for i in s.issues]


def _status(root: Path) -> dict[str, str]:
    (layer,) = status(root).layers
    return {e.name: e.measure for e in layer.elements}


# --- a layer that is allowed ------------------------------------------------------------------


@pytest.mark.parametrize("join", [AS_OF, BY_KEY])
def test_a_join_to_one_row_may_pick_the_rows(tmp_path: Path, join: str) -> None:
    assert _issues(_model(tmp_path, join=join)) == []


def test_a_one_to_one_join_may_pick_the_rows(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _change(root, VISIT, lambda e: e["relationships"][0].update(cardinality="one_to_one"))
    assert _issues(root) == []


def test_a_value_outside_the_vocabulary_is_refused() -> None:
    assert "picked_by_join" in vocabulary.load()["layer_rows"]
    with pytest.raises(ValueError, match="layer_rows"):
        LayerEntity(entity="person", rows="as_of", current_row_rule=None)


@pytest.mark.parametrize("rule", [RULE, None])
def test_rows_by_the_rule_is_what_an_item_without_the_key_says(
    tmp_path: Path, rule: str | None
) -> None:
    """The default written out gives the same findings, lookup and export as no key."""
    found = []
    for name, more in (("without", {}), ("with", {"rows": "current"})):
        root = _model(tmp_path / name, {"entity": "person", "current_row_rule": rule} | more)
        model = load_model(root)
        export = ossie.export(model, "visits")
        found.append((_issues(root), lookup.layer(model, "visits"), export.files, _status(root)))
    assert found[0] == found[1]
    assert [code for code, _ in found[0][0]] == ([] if rule else ["current_row_rule"])


# --- a layer that is not ------------------------------------------------------------------------


def _joins(*refs: str) -> Callable[[Path], None]:
    return lambda root: _change(root, LAYER, lambda d: d.update(joins=list(refs)))


def _no_rule(root: Path) -> None:
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=None))


def _relationship(**keys: Any) -> Callable[[Path], None]:
    return lambda root: _change(root, VISIT, lambda d: d["relationships"][0].update(keys))


def _target_set(root: Path) -> None:
    both = {"person": ON[AS_OF], "clinic": ON[CLINIC]}
    _relationship(to=["person", "clinic"], discriminator="day", join=both)(root)
    _joins(AS_OF)(root)


def _from_the_other_side(root: Path) -> None:
    """The relationship is written on the versions: the person is its source, not its target."""
    link = _link("of-visit", "visit", ON[BY_KEY], "one_to_one")
    _change(root, PERSON, lambda d: d.update(relationships=[link]))
    _joins("person.of-visit", CLINIC)(root)


def _second_source(root: Path) -> None:
    """A second entity reaches the person: no path is doubled, and two joins pick its rows."""
    call = _entity(
        "call", ["id", "person_sk"], _link("to-person", "person", "call.person_sk = person.sk", M)
    )
    _write(root, "physical/entities/call.yaml", call)
    _change(
        root,
        LAYER,
        lambda d: d["entities"].append({"entity": "call", "current_row_rule": None}),
    )
    _joins(AS_OF, CLINIC, "call.to-person")(root)


M = "many_to_one"
REFUSED: dict[str, tuple[Callable[[Path], None], str]] = {
    "the entity has no rule": (_no_rule, "'person' has no current-row rule"),
    "no join reaches it": (_joins(CLINIC), "no join of the layer reaches 'person'"),
    "it is the source of the join": (
        _from_the_other_side,
        "no join of the layer reaches 'person'",
    ),
    "two joins reach it": (_second_source, "'visit.to-version', 'call.to-person' reach 'person'"),
    "many_to_many": (_relationship(cardinality="many_to_many"), "is many_to_many"),
    "one_to_many": (_relationship(cardinality="one_to_many"), "is one_to_many"),
    "unknown": (_joins("visit.to-every-version", CLINIC), "is unknown"),
    "a set of targets": (_target_set, "has a set of targets"),
}


@pytest.mark.parametrize("name", REFUSED)
def test_a_join_that_does_not_pick_one_row_fails(tmp_path: Path, name: str) -> None:
    edit, text = REFUSED[name]
    root = _model(tmp_path)
    edit(root)
    ((code, message),) = _issues(root)
    assert code == "rows_not_picked"
    assert text in message


def test_an_entity_listed_twice_needs_a_role_on_each_item(tmp_path: Path) -> None:
    """Two ways to read one entity under one name say nothing (D-053, item 8)."""
    root = _model(tmp_path)
    _change(root, LAYER, lambda d: d["entities"].append(COPIED))
    message = "'person' is listed 2 times, here with no role"
    assert _issues(root) == [("role_conflict", message)] * 2


def test_two_joins_from_one_entity_also_give_two_paths(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _joins(AS_OF, BY_KEY, CLINIC)(root)
    assert [code for code, _ in _issues(root)] == ["rows_not_picked", "second_path"]


@pytest.mark.parametrize(
    ("joins", "codes"),
    [((CLINIC,), ["rows_not_picked", "second_path"]), ((AS_OF, CLINIC), ["second_path"])],
)
def test_a_reference_of_an_entity_to_itself_picks_no_rows(
    tmp_path: Path, joins: tuple[str, ...], codes: list[str]
) -> None:
    """It starts from rows of the entity, so another join has to find those first. The layer
    fails for it with ``second_path`` either way (D-029)."""
    root = _model(tmp_path)
    link = _link("to-next-version", "person", "person.valid_to = person.valid_from", M)
    _change(root, PERSON, lambda d: d.update(relationships=[link]))
    _joins(*joins, "person.to-next-version")(root)
    assert [code for code, _ in _issues(root)] == codes


@pytest.mark.parametrize("rule", [RULE, "valid_to IS NOT NULL"])
def test_a_rule_beside_picked_rows_fails(tmp_path: Path, rule: str) -> None:
    """A consumer applies what the layer lists, so a rule there would drop the picked rows."""
    root = _model(tmp_path, PICKED | {"current_row_rule": rule})
    ((code, message),) = _issues(root)
    assert (code, "'person' is not null" in message) == ("current_row_rule", True)


def test_a_null_rule_alone_still_fails(tmp_path: Path) -> None:
    root = _model(tmp_path, {"entity": "person", "current_row_rule": None})
    assert [code for code, _ in _issues(root)] == ["current_row_rule"]


# --- the rows -------------------------------------------------------------------------------------


@pytest.fixture
def url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    path = tmp_path / "visits.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(ROWS)
    monkeypatch.setenv("FACT_TEST_VISITS_DSN", f"sqlite:///{path}")
    return f"sqlite:///{path}"


def _run(root: Path, url: str) -> harness.RunResult:
    model = load_model(root)
    where = {"url": url, "source": "stats-db", "dialect": "sqlite", "ran_on": DAY}
    return harness.run(root, model, "visits", **where)


def _cli(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("join", [AS_OF, BY_KEY])
def test_a_fact_reads_the_version_of_its_day_beside_a_current_one(
    tmp_path: Path, url: str, join: str
) -> None:
    root = _model(tmp_path, join=join)
    result = _run(root, url)
    assert {i.id: i.outcome for i in result.items} == dict.fromkeys(REFERENCES, "pass")
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        by_state = conn.execute(REFERENCES["by-state-of-the-day"][1] + " ORDER BY 1").fetchall()
        by_clinic = conn.execute(REFERENCES["by-clinic-now"][1]).fetchall()
    assert by_state == OF_THE_DAY
    assert by_clinic == [("New name", 1111)]


def test_the_copied_rule_loses_the_visits_of_a_closed_version(tmp_path: Path, url: str) -> None:
    """The layer as it had to be written before: the same consumer, wrong on past versions."""
    outcomes = {i.id: i.outcome for i in _run(_model(tmp_path, COPIED), url).items}
    assert outcomes == {"by-state-of-the-day": "fail", "by-clinic-now": "pass"}


def test_a_reviewed_layer_passes_every_stage_and_a_change_of_rows_ends_its_run(
    tmp_path: Path, url: str
) -> None:
    root = _model(tmp_path)
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _cli("equivalence", "accept", "--root", str(root), "--layer", "visits")
    _change(root, LAYER, lambda d: d.update(status="reviewed"))
    _cli("project", "--root", str(root))
    assert "gate: pass" in _cli("check", "--root", str(root))
    _change(root, LAYER, lambda d: d["entities"].__setitem__(1, COPIED))
    assert [code for code, _ in _issues(root)] == ["stale_accepted"]


def test_no_stage_sees_a_measure_that_reads_every_version(tmp_path: Path, url: str) -> None:
    """The limit that docs/guarantees.md states: two persons, and the measure counts three
    versions when a consumer reads it alone. The layer holds it with a reason for no corpus
    item, so no reference is wrong; one that counted ``person`` alone would be an error
    (D-062, ``tests/equivalence/test_reference_without_its_picking_join.py``)."""
    root = _model(tmp_path)
    people = _measure("people", "person.person_id", "count", "sk") | {"hazards": ["H-0001"]}
    untested = {"kind": "measure", "id": "people", "reason": "No question asks for it yet."}
    _change(root, LAYER, lambda d: d["measures"].append(people))
    _change(root, LAYER, lambda d: d.update(hazards=["H-0001"], untested=[untested]))
    _write(root, "registers/hazards/H-0001.yaml", MANY_VISITS)
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        assert conn.execute("SELECT COUNT(person.person_id) FROM person").fetchall() == [(3,)]
        assert conn.execute("SELECT COUNT(DISTINCT person_id) FROM person").fetchall() == [(2,)]
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _cli("equivalence", "accept", "--root", str(root), "--layer", "visits")
    _change(root, LAYER, lambda d: d.update(status="reviewed"))
    _cli("project", "--root", str(root))
    assert "gate: pass" in _cli("check", "--root", str(root))


def test_the_gate_does_not_measure_the_join_that_picks(tmp_path: Path) -> None:
    """The cardinality is a statement: the gate passes a draft layer whose probe found two rows,
    and the finding and ``fact status`` say so."""
    root = _model(tmp_path)
    _cli("probe", "generate", "--root", str(root))
    _intake(root, {"fan-out-visit-to-version": {"max_fan_out": 2, "rows_read": 4}})
    assert _issues(root) == []
    assert _status(root)[f"join {AS_OF}"] == "out of range"


def test_a_layer_without_the_key_keeps_its_fingerprint(tmp_path: Path) -> None:
    """The layer part hashes the file, so the key enters it only when it is written."""
    root = _model(tmp_path, COPIED)
    model = load_model(root)
    data = prints.fingerprint(root, model, "visits")
    raw = yaml.safe_load((root / LAYER).read_text(encoding="utf-8"))
    assert "rows" not in raw["entities"][1]
    assert data["layer"] == prints._hash({k: v for k, v in raw.items() if k != "status"})


# --- what the other commands say ------------------------------------------------------------------


def _intake(root: Path, results: dict[str, dict[str, int]]) -> None:
    header = {
        "source": "stats-db",
        "pin": f"sqlite:visits@{DAY}",
        "environment": "local",
        "data_quality": "representative",
        "ran_on": DAY,
    }
    lines = [header, *({"probe": k, "measurement": v} for k, v in results.items())]
    path = root.parent / "results.jsonl"
    path.write_text("\n".join(map(json.dumps, lines)) + "\n", encoding="utf-8")
    _cli("probe", "intake", str(path), "--root", str(root))


@pytest.mark.parametrize(("most", "measure"), [(1, "measured"), (2, "out of range")])
def test_status_judges_the_entity_by_the_probes_of_the_join(
    tmp_path: Path, most: int, measure: str
) -> None:
    root = _model(tmp_path)
    assert _status(root)[f"join {AS_OF}"] == "not run"
    _cli("probe", "generate", "--root", str(root))
    _intake(
        root,
        {
            "join-match-visit-to-version": {
                "source_rows": 4,
                "orphans_left": 0,
                "orphans_right": 0,
                "target_rows": 3,
            },
            "fan-out-visit-to-version": {"max_fan_out": most, "rows_read": 4},
        },
    )
    found = _status(root)
    assert found[f"join {AS_OF}"] == measure
    assert "current row rule of person" not in found
    assert "current row rule of clinic" in found


def test_status_lists_the_rule_of_an_entity_it_picks(tmp_path: Path) -> None:
    assert "current row rule of person" in _status(_model(tmp_path, COPIED))


def test_an_entity_whose_rows_are_picked_has_versions_and_a_rule_that_fit(tmp_path: Path) -> None:
    assert status(_model(tmp_path)).versions == []


def test_a_join_with_stated_repeated_rows_still_needs_an_answer(tmp_path: Path) -> None:
    """The join picks the rows, and some visits find two (D-056): the gate allows the layer and
    the pair has no answer until the layer gives one."""
    root = _model(tmp_path)
    stated = {"repeated_rows": 2, "reason": "Two versions overlap by some days."}
    _relationship(expected=stated)(root)
    assert _issues(root) == []
    model = load_model(root)
    (found,) = repeated(model)
    assert found.open == (f"amount over {AS_OF}",)
    concept = {
        "id": "one-version",
        "meaning": "One version for a person.",
        "distinct": ["person.person_id"],
        "required": True,
    }
    _change(root, LAYER, lambda d: d["concepts"].append(concept))
    model = load_model(root)
    assert all(a.answered for a in fan_out.answers(model, model.layers["visits"]))


def test_lookup_names_the_join_that_picks_the_rows(tmp_path: Path) -> None:
    lines = lookup.layer(load_model(_model(tmp_path)), "visits")
    assert f"  person = person; current row: none, rows picked by {AS_OF}; default filters: -" in (
        lines
    )
    assert f"  clinic = clinic; current row: {RULE}; default filters: -" in lines


def test_the_ossie_export_writes_no_rule_for_picked_rows(tmp_path: Path) -> None:
    (text,) = ossie.export(load_model(_model(tmp_path)), "visits", "0.2.0.dev0").files.values()
    datasets = {d["name"]: d for d in yaml.safe_load(text)["datasets"]}
    said = {name: json.loads(d["custom_extensions"][0]["data"]) for name, d in datasets.items()}
    assert said["person"]["current_row_rule"] is None
    assert said["person"]["rows"] == "picked_by_join"
    assert said["clinic"]["current_row_rule"] == RULE
    assert "rows" not in said["clinic"] and "rows" not in said["visit"]


def test_the_join_table_of_the_layer_is_the_same_either_way(tmp_path: Path) -> None:
    tables = []
    for name, person in (("picked", PICKED), ("copied", COPIED)):
        root = _model(tmp_path / name, person)
        _cli("project", "--root", str(root))
        path = root / "semantic" / "visits" / "generated" / "joins.tsv"
        with path.open(encoding="utf-8") as file:
            tables.append(list(csv.reader(file, delimiter="\t")))
    assert tables[0] == tables[1]
