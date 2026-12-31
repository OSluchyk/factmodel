"""What the run, the gate and the commands say of a reference that leaves out the current-row rule
of an entity its layer lists once, with no role (D-075).

Three versions of two persons, and four visits worth 1,111. The consumer writes the same query as
the reference, so only the reading of the reference tells that both are wrong.
"""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel import migrate
from factmodel.equivalence import harness
from factmodel.gate.runner import run_gate
from factmodel.gate.stages.layers import PINNED_RULED
from factmodel.status import status
from tests.equivalence.test_reference_without_its_picking_join import _cli
from tests.gate.test_roles_of_an_entity import NOW, _item, _with_roles
from tests.gate.test_rows_picked_by_a_join import LAYER, PERSON, RULE, _change, _write, url

__all__ = ["url"]  # a fixture

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
WITHOUT = "person: it is read, and no condition is on a field of its current-row rule"
OTHERWISE = (
    "person: it is read, and its current-row rule is not applied to the table as the model has it"
)
DELETED = "deleted_at IS NULL"
REVIEWED = ("--layer", "visits")


def _asks(rule: str = "") -> dict[str, str]:
    """The two questions of the record, each with ``rule`` as its condition."""
    where = f" WHERE {rule}" if rule else ""
    return {
        "people": f"SELECT COUNT(person.person_id) FROM person{where}",
        "money": "SELECT person.state, SUM(visit.amount) FROM visit JOIN person "
        f"ON person.person_id = visit.person_id{where} GROUP BY person.state",
    }


def _write_asks(root: Path, asks: dict[str, str]) -> None:
    for old in (root / "semantic/visits/corpus").iterdir():
        old.unlink()
    for name, query in asks.items():
        _item(root, name, query)
    text = f"def compile(request, layer):\n    return {asks!r}[request['asks']]\n"
    (root / "consumers" / "visits" / "compile.py").write_text(text, encoding="utf-8")


def _by_rule(tmp_path: Path, asks: dict[str, str]) -> Path:
    item = {"entity": "person", "current_row_rule": RULE}
    root = _with_roles(tmp_path, item, joins=["visit.to-current"])
    state = {"id": "state", "meaning": "The state.", "field": "person.state"}
    _change(root, LAYER, lambda d: d.update(concepts=[state]))
    _write_asks(root, asks)
    return root


def _with_deleted_rows(tmp_path: Path, url: str, asks: dict[str, str]) -> Path:
    """One row per person row, and one of them is marked as deleted: no versions (D-042)."""
    root = _by_rule(tmp_path, asks)

    def edit(doc: dict[str, Any]) -> None:
        doc["fields"].append({**doc["fields"][-1], "name": "deleted_at"})
        doc["keys"] = {"primary": ["sk"], "versions": "none", "current_row_rule": DELETED}

    _change(root, PERSON, edit)
    _change(root, LAYER, lambda d: d["entities"][1].update(current_row_rule=DELETED))
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        conn.execute("ALTER TABLE person ADD COLUMN deleted_at INTEGER")
        conn.execute("UPDATE person SET deleted_at = 7 WHERE sk = 1")
    return root


def _equivalence(root: Path, code: int = 0) -> str:
    return _cli("equivalence", "run", "--root", str(root), *REVIEWED, code=code)


def _accept(root: Path) -> None:
    _equivalence(root)
    _cli("equivalence", "accept", "--root", str(root), *REVIEWED)
    _change(root, LAYER, lambda d: d.update(status="reviewed"))
    _cli("project", "--root", str(root))


def _accept_without_the_check(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """As a version of the framework before the check does."""
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_unruled", lambda item, missed: None)
        _accept(root)


def _report(root: Path) -> str:
    text = (root / "generated" / "equivalence-visits.md").read_text(encoding="utf-8")
    return text.split("## Entities read by their current-row rule (D-075)\n")[1].split("\n## ")[0]


def _not_checked(root: Path) -> list[str]:
    return [n.what for n in run_gate(root).not_checked if "D-075" in n.what]


def _counted(url: str, query: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        return sorted(conn.execute(query).fetchall())


@pytest.mark.parametrize("deleted", [False, True])
def test_no_condition_on_a_field_of_the_rule_is_an_error(
    tmp_path: Path, url: str, deleted: bool
) -> None:
    asks = _asks()
    root = _with_deleted_rows(tmp_path, url, asks) if deleted else _by_rule(tmp_path, asks)
    assert _counted(url, asks["people"]) == [(3,)]
    assert _counted(url, asks["money"]) == [("CA", 1), ("MA", 1110), ("TX", 1110)]
    assert "0 pass, 0 fail, 2 error of 2" in _equivalence(root, code=1)
    section = _report(root)
    assert f"Read by a rule: person by {DELETED if deleted else RULE}." in section
    assert "References without the rule: 2; unverified: 0" in section
    text = (root / "generated" / "equivalence-visits.md").read_text(encoding="utf-8")
    for name in asks:
        assert f"| {name} | without the rule | {WITHOUT} |" in section
    assert f"the reference misses the rule that picks its rows: {WITHOUT}" in text


@pytest.mark.parametrize("deleted", [False, True])
def test_the_rule_as_the_layer_writes_it_passes_with_no_line(
    tmp_path: Path, url: str, deleted: bool
) -> None:
    rule = DELETED if deleted else RULE
    asks = {
        **_asks(f"person.{rule}"),
        "in-on": "SELECT p.state, SUM(visit.amount) FROM visit JOIN person p ON p.person_id = "
        f"visit.person_id AND p.{rule} GROUP BY p.state",
        "in-a-cte": f"WITH now AS (SELECT * FROM person WHERE {rule}) SELECT COUNT(*) FROM now",
        "in-a-derived-table": f"SELECT COUNT(*) FROM (SELECT * FROM person WHERE {rule}) x",
    }
    root = _with_deleted_rows(tmp_path, url, asks) if deleted else _by_rule(tmp_path, asks)
    assert _counted(url, asks["people"]) == [(2,)]
    assert _counted(url, asks["money"]) == [("CA", 1), ("TX", 1110)]
    _accept(root)
    assert "gate: pass" in _cli("check", "--root", str(root))
    assert _not_checked(root) == []
    assert "References without the rule: 0; unverified: 0" in _report(root)
    (found,) = status(root).ruled
    assert found.line() == "visits (reviewed): references without the rule 0; unverified 0"
    assert not any("current-row rule" in action for action in status(root).next_actions)


@pytest.mark.parametrize("deleted", [False, True])
def test_another_form_passes_and_is_named_in_each_output(
    tmp_path: Path, url: str, deleted: bool
) -> None:
    """The last two give wrong rows. The trace does not weigh a condition."""
    field = "deleted_at" if deleted else "valid_to"
    people = "SELECT COUNT(person.person_id) FROM person WHERE "
    asks = {
        **_asks(f"COALESCE(person.{field}, 99999) = 99999"),
        "cancelled": f"{people}{field} IS NULL OR 1=1",
        "reversed": f"{people}{field} IS NOT NULL",
    }
    root = _with_deleted_rows(tmp_path, url, asks) if deleted else _by_rule(tmp_path, asks)
    assert [_counted(url, asks[k]) for k in ("people", "cancelled", "reversed")] == [
        [(2,)],
        [(3,)],
        [(1,)],
    ]
    names = "cancelled, money, people, reversed"
    said = _equivalence(root)
    assert "4 pass, 0 fail, 0 error of 4" in said and f"unverified (D-075): {names};" in said
    _accept(root)
    out = _cli("check", "--root", str(root))
    assert "gate: pass" in out
    line = (
        f"that the reference of 4 passing items ({names}) of layer 'visits' reads only the rows "
        "of an entity that its current-row rule leaves (D-075)"
    )
    assert _not_checked(root) == [line] and line in out
    lines = _cli("status", "--root", str(root)).splitlines()
    for name in asks:
        assert f"| {name} | unverified | {OTHERWISE} |" in _report(root)
        assert f"    unverified: {name}: {OTHERWISE}" in lines


@pytest.mark.parametrize(
    "query",
    [
        f"SELECT COUNT(*) FROM person WHERE {RULE} UNION ALL SELECT COUNT(*) FROM person",
        "SELECT COUNT(*) FROM person a CROSS JOIN person b WHERE a.valid_to IS NULL",
        f"SELECT COUNT(*), (SELECT COUNT(*) FROM person) FROM person WHERE {RULE}",
    ],
)
def test_a_second_read_without_the_rule_is_an_error(tmp_path: Path, url: str, query: str) -> None:
    root = _by_rule(tmp_path, {"asked": query})
    assert "0 pass, 0 fail, 1 error of 1" in _equivalence(root, code=1)
    assert f"| asked | without the rule | {WITHOUT} |" in _report(root)


def test_the_gate_stops_an_accepted_run_until_the_reference_is_corrected(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _by_rule(tmp_path, _asks())
    _accept_without_the_check(root, monkeypatch)
    out = _cli("check", "--root", str(root), code=1)
    assert "FAIL  layers" in out
    for name in _asks():
        assert (
            f"the accepted run counts '{name}' as passed, and its reference misses the rule that "
            f"picks its rows: {WITHOUT}"
        ) in out
    issues = [i for s in run_gate(root).stages for i in s.issues]
    assert [i.code for i in issues] == ["missing_current_rule"] * 2
    assert all("rule of the entity" in i.hint and i.hint.endswith("(D-075)") for i in issues)
    (line,) = [
        text for text in _cli("migrate", "--root", str(root)).splitlines() if "D-075" in text
    ]
    assert line.startswith("correct the corpus (D-075): layer visits is reviewed")
    assert "Apply the rule as the layer writes it" in line
    _write_asks(root, _asks(f"person.{RULE}"))
    _accept(root)
    assert "gate: pass" in _cli("check", "--root", str(root))
    assert "D-075" not in _cli("migrate", "--root", str(root))


def test_the_gate_stops_a_field_that_an_exists_only_gives_out(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-082: the star and the name of the field are no condition on it, as ``SELECT 1`` is none."""

    others = _asks(f"person.{RULE}")

    def asks(rule: str = "") -> dict[str, str]:
        return {
            name: f"SELECT COUNT(*) FROM visit WHERE EXISTS (SELECT {given} FROM person WHERE "
            f"person.person_id = visit.person_id AND person.state IN ('MA', 'CA'){rule})"
            for name, given in (("by-name", "person.valid_to"), ("by-star", "*"))
        }

    root = _by_rule(tmp_path, others | asks())
    assert [_counted(url, query) for query in asks().values()] == [[(4,)], [(4,)]]
    _accept_without_the_check(root, monkeypatch)
    issues = [i for s in run_gate(root).stages for i in s.issues]
    assert [(i.code, i.message) for i in issues] == [
        (
            "missing_current_rule",
            f"the accepted run counts '{name}' as passed, and its reference misses the rule that "
            f"picks its rows: {WITHOUT}",
        )
        for name in asks()
    ]
    (line,) = [
        text for text in _cli("migrate", "--root", str(root)).splitlines() if "D-075" in text
    ]
    assert line.startswith("correct the corpus (D-075): layer visits is reviewed")
    ruled = asks(f" AND person.{RULE}")
    assert [_counted(url, query) for query in ruled.values()] == [[(1,)], [(1,)]]
    _write_asks(root, others | ruled)
    _accept(root)
    assert "gate: pass" in _cli("check", "--root", str(root))
    assert "D-075" not in _cli("migrate", "--root", str(root))


@pytest.mark.parametrize(
    ("table", "other"), [("main.dim_person", "raw.dim_person"), ("main.clinic", "raw.clinic")]
)
def test_a_table_named_in_full_is_judged_beside_one_with_the_same_last_part(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch, table: str, other: str
) -> None:
    ruled = _asks(f"person.{RULE}")
    named = {
        name: query.replace("FROM person", f"FROM {table} AS person")
        for name, query in ruled.items()
    }
    wrong = named | {"people": f"SELECT COUNT(*) FROM {table}"}
    root = _by_rule(tmp_path, wrong)
    _change(root, PERSON, lambda d: d.update(physical_name=table))
    _change(root, "physical/entities/clinic.yaml", lambda d: d.update(physical_name=other))
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        conn.execute("DROP TABLE IF EXISTS clinic")
        conn.execute(f"ALTER TABLE person RENAME TO {table.split('.')[1]}")
    assert f"    without the rule: people: {WITHOUT}" in _cli("status", "--root", str(root))
    _accept_without_the_check(root, monkeypatch)
    issues = [i for s in run_gate(root).stages for i in s.issues]
    assert [i.code for i in issues] == ["missing_current_rule"]
    assert "correct the corpus (D-075): layer visits" in _cli("migrate", "--root", str(root))
    _write_asks(root, named)
    _accept(root)
    assert "gate: pass" in _cli("check", "--root", str(root))
    assert "D-075" not in _cli("migrate", "--root", str(root))
    assert _not_checked(root) == []


def test_the_rule_on_a_field_with_the_schema_of_its_table_passes_with_no_line(
    tmp_path: Path, url: str
) -> None:
    rule = "main.person.valid_to IS NULL"
    qualified = f"SELECT COUNT(*) FROM main.person WHERE {rule}"
    root = _by_rule(tmp_path, _asks("person.valid_to IS NULL") | {"qualified": qualified})
    _change(
        root,
        PERSON,
        lambda d: (d.update(physical_name="main.person"), d["keys"].update(current_row_rule=rule)),
    )
    _change(root, LAYER, lambda d: d["entities"][1].update(current_row_rule=rule))
    assert _counted(url, qualified) == [(2,)]
    _accept(root)
    assert "References without the rule: 0; unverified: 0" in _report(root)
    out = _cli("check", "--root", str(root))
    assert "gate: pass" in out and "D-075" not in out


def test_a_finding_on_the_item_answers_it(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The item stays an error, and the finding explains it. It passed in the accepted run, so the
    first run after the change names a regression, which is accepted, and the next is clean."""
    ruled = _asks(f"person.{RULE}")
    root = _by_rule(tmp_path, ruled | {"ever": _asks()["people"]})
    _change(root, "semantic/visits/consumer.yaml", lambda d: d.update(threshold=0.6))
    _accept_without_the_check(root, monkeypatch)
    _cli("check", "--root", str(root), code=1)
    finding = {
        "kind": "finding",
        "id": "F-0001",
        "title": "The question is about every version",
        "status": "open",
        "opened_on": "2026-12-28",
        "description": "It counts the versions on purpose.",
        "about": ["person"],
        "evidence": ["ev-confirmed"],
    }
    _write(root, "registers/findings/F-0001.yaml", finding)
    _change(root, "semantic/visits/corpus/ever.yaml", lambda d: d.update(finding="F-0001"))
    assert "regressions against the accepted run: ever" in _equivalence(root, code=1)
    _cli("equivalence", "accept", "--root", str(root), *REVIEWED)
    _accept(root)
    assert "gate: pass" in _cli("check", "--root", str(root))
    assert migrate.report(root).without_rule == ()


def test_a_role_and_an_entity_without_their_rules_are_two_findings(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In one reference: each has the hint of its own record, and ``fact migrate`` names the layer
    for the entity until its rule is there."""
    query = "SELECT COUNT(*) FROM person AS current_person, clinic"
    root = _with_roles(tmp_path, NOW, joins=[])
    clinic = {"entity": "clinic", "current_row_rule": RULE}
    reason = "No question asks for it yet."
    unused = [("entity", "visit"), ("concept", "state-now"), ("measure", "amount")]
    unused += [("measure", "persons")]
    untested = [{"kind": k, "id": i, "reason": reason} for k, i in unused]
    _change(root, LAYER, lambda d: d["entities"].append(clinic))
    _change(root, LAYER, lambda d: d.update(untested=untested))
    for asked, records in (
        (query, ["(D-063)", "(D-075)"]),
        (f"{query} WHERE clinic.{RULE}", ["(D-063)"]),
    ):
        _change(root, LAYER, lambda d: d.update(status="draft"))
        _write_asks(root, {"asked": asked})
        _accept_without_the_check(root, monkeypatch)
        issues = [i for s in run_gate(root).stages for i in s.issues]
        assert [i.code for i in issues] == ["missing_current_rule"] * len(records)
        assert sorted(i.hint[-7:] for i in issues) == records
        assert migrate.report(root).without_rule == (("visits",) if len(records) == 2 else ())


@pytest.mark.parametrize("rule", [RULE, "absent.valid_to IS NULL"])
def test_status_reads_a_draft_that_lists_an_entity_the_model_lacks(
    tmp_path: Path, rule: str
) -> None:
    """The entity is still to be written: the command says to run ``fact check``."""
    root = _by_rule(tmp_path, {"read": "SELECT COUNT(*) FROM visit", "it": "SELECT 1 FROM absent"})
    absent = {"entity": "absent", "current_row_rule": rule}
    _change(root, LAYER, lambda d: d["entities"].append(absent))
    out = _cli("status", "--root", str(root))
    assert "  - run fact check and fix the issues it lists" in out.splitlines()
    assert "visits (draft): references without the rule 0; unverified 0" in out
    assert "'absent'" in _cli("check", "--root", str(root), code=1)


def test_migrate_names_no_layer_of_a_model_without_such_a_reference() -> None:
    assert "D-075" not in _cli("migrate", "--root", str(EXAMPLES / "chinook"))


def test_a_corpus_named_by_a_pin_is_not_opened_and_the_gate_says_so(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _by_rule(tmp_path, _asks())
    pinned = {"location": "corpus", "pin": "questions@2026-12-28"}
    _change(root, "semantic/visits/consumer.yaml", lambda d: d.update(corpus=pinned))
    _accept_without_the_check(root, monkeypatch)
    out = _cli("check", "--root", str(root))
    assert "gate: pass" in out and "missing_current_rule" not in out
    assert _not_checked(root) == [PINNED_RULED] and PINNED_RULED in out
    (found,) = status(root).ruled
    assert found.line() == (
        "visits (reviewed): references not checked: the corpus is named by a pin and is not opened"
    )
    # a layer with no such entity has no such line
    every = {"rows": "all_versions", "current_row_rule": None}
    _change(root, PERSON, lambda d: d["keys"].update(unique=[["person_id", "valid_from"]]))
    _change(root, LAYER, lambda d: d.update(status="draft"))
    _change(root, LAYER, lambda d: d["entities"][1].update(every))
    _accept(root)
    assert _not_checked(root) == [] and status(root).ruled == []


def test_status_reads_a_draft_layer_from_the_files_alone(tmp_path: Path) -> None:
    root = _by_rule(tmp_path, {**_asks(), "other": f"{_asks()['people']} WHERE NOT valid_to > 0"})
    lines = _cli("status", "--root", str(root)).splitlines()
    at = lines.index("layers that read an entity by its current-row rule: 1")
    assert lines[at + 1 : at + 5] == [
        "  visits (draft): references without the rule 2; unverified 1",
        f"    without the rule: money: {WITHOUT}",
        f"    without the rule: people: {WITHOUT}",
        f"    unverified: other: {OTHERWISE}",
    ]
    assert any(
        line.startswith("  - correct the 2 references of layer visits that read an entity without")
        for line in lines
    )
    assert any(
        line.startswith("  - write the current-row rule of an entity as layer visits")
        for line in lines
    )
    assert not any("in a role" in line for line in lines)
