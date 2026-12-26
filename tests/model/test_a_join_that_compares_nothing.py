"""A join compares its two ends (D-067): the ``references`` stage refuses one in which no
condition reads a field of both, wherever it stands in the model, and the texts the record
gives in its place keep the rows and get the probes."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.sql import measure
from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.model import joins
from factmodel.model.loader import LoadIssue, inspect_model, load_model
from factmodel.model.types import Probe
from factmodel.probes import generate, render
from tests.model.helpers import write_model
from tests.probes.test_join_that_compares_nothing import (
    NOTHING,
    SELF_NOTHING,
    SELF_SOMETHING,
    SOMETHING,
)

A = "physical/entities/a.yaml"
LINK: dict[str, Any] = {
    "key": "link",
    "to": "b",
    "join": "a.id = b.id",
    "meaning": "A link.",
    "mechanism": "inferred_join",
    "cardinality": "many_to_one",
    "evidence": ["ev-catalog"],
}


def _entity(eid: str, **more: Any) -> dict[str, Any]:
    return {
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
            {"name": n, "type": "INTEGER", "nullable": n != "id", "meaning": f"The {n}."}
            for n in ("id", "kind")
        ],
        **more,
    }


def _model(tmp_path: Path, **rel: Any) -> Path:
    """Entities ``a``, ``b`` and ``c``, and one relationship of ``a``. No layer reads any."""
    link = {key: value for key, value in {**LINK, **rel}.items() if value is not None}
    record = {
        "id": "ev-catalog",
        "source": "db",
        "pin": "sqlite:db@2026-11-01",
        "quote": "catalog read",
        "status": "confirmed",
        "read_on": "2026-11-01",
    }
    return write_model(
        tmp_path / "model",
        [
            {
                "kind": "model-config",
                "id": "test",
                "framework_version": "0.0.1",
                "profile": "statistics",
            },
            {
                "kind": "source",
                "id": "db",
                "title": "A database",
                "source_kind": "warehouse",
                "access_mode": "agent_read",
                "engine": "sqlite",
            },
            {"kind": "evidence", "records": [record]},
            _entity("a", relationships=[link]),
            _entity("b"),
            _entity("c"),
        ],
    )


def _only(root: Path) -> LoadIssue:
    issues = inspect_model(root).issues
    assert len(issues) == 1, [str(i) for i in issues]
    return issues[0]


def _line(root: Path, issue: LoadIssue) -> str:
    return (root / A).read_text(encoding="utf-8").splitlines()[issue.line - 1]


@pytest.mark.parametrize("join", NOTHING)
def test_a_join_in_which_no_condition_reads_both_ends_is_refused(tmp_path: Path, join: str) -> None:
    root = _model(tmp_path, join=join)
    issue = _only(root)
    assert (issue.stage, issue.code, issue.file) == ("references", "nothing_compared", A)
    assert issue.message == (
        f"join {join!r}: no condition of the join compares a with b; "
        "write one that reads a field of each, such as a.<field> = b.<field>"
    )
    assert "keep the conditions" in issue.hint
    assert "CASE WHEN <condition on the source> THEN <value> END = <target>.<field>" in issue.hint


@pytest.mark.parametrize("join", SOMETHING)
def test_a_join_with_one_condition_that_reads_both_ends_passes(tmp_path: Path, join: str) -> None:
    root = _model(tmp_path, join=join)
    assert inspect_model(root).issues == ()


@pytest.mark.parametrize("join", SELF_NOTHING)
def test_a_self_reference_holds_one_row_against_another(tmp_path: Path, join: str) -> None:
    issue = _only(_model(tmp_path, to="a", join=join))
    assert (issue.stage, issue.code) == ("references", "nothing_compared")
    assert "no condition of the join compares one row of a with another" in issue.message


@pytest.mark.parametrize("join", SELF_SOMETHING)
def test_a_self_reference_that_compares_two_rows_passes(tmp_path: Path, join: str) -> None:
    assert inspect_model(_model(tmp_path, to="a", join=join)).issues == ()


def test_each_join_of_a_target_set_is_read(tmp_path: Path) -> None:
    texts = {"b": "a.id = b.id", "c": "a.kind = 1 AND c.kind = 1"}
    root = _model(tmp_path, to=["b", "c"], discriminator="kind", join=texts)
    issue = _only(root)
    assert issue.code == "nothing_compared"
    assert "no condition of the join compares a with c" in issue.message
    assert _line(root, issue).strip() == "c: a.kind = 1 AND c.kind = 1"


def test_an_unresolved_link_states_a_join_that_compares_or_none(tmp_path: Path) -> None:
    unknown = {"status": "unresolved", "evidence": None, "missing": "Which b an a belongs to."}
    assert _only(_model(tmp_path / "stated", join=NOTHING[0], **unknown)).code == "nothing_compared"
    assert inspect_model(_model(tmp_path / "omitted", join=None, **unknown)).issues == ()


def test_a_wrong_field_is_named_beside_it(tmp_path: Path) -> None:
    issues = inspect_model(_model(tmp_path, join="a.kind = 1 AND b.nothing = 1")).issues
    assert {i.code for i in issues} == {"nothing_compared", "missing_field"}


@pytest.mark.parametrize(
    ("join", "message"),
    [("a.kind = 1", "must use 'a' and 'b'"), ("a.kind = 1 AND c.kind = 1", "must use 'a' and 'b'")],
)
def test_a_join_that_leaves_an_end_out_is_named_once(
    tmp_path: Path, join: str, message: str
) -> None:
    issue = _only(_model(tmp_path, join=join))
    assert issue.code == "bad_join"
    assert message in issue.message


def test_the_gate_and_the_projection_refuse_it_and_say_what_to_write(tmp_path: Path) -> None:
    root = _model(tmp_path, join=NOTHING[0])
    failed = {s.name: [i.code for i in s.issues] for s in run_gate(root).stages if s.issues}
    assert failed == {"references": ["nothing_compared"]}
    for command in ("check", "project"):
        result = CliRunner().invoke(app, [command, "--root", str(root)])
        assert result.exit_code == 1, result.output
        said = " ".join(result.output.split())
        assert "such as a.<field> = b.<field>" in said
        assert "let the source name the row" in said
    assert not (root / "generated").exists()


ROWS = """
CREATE TABLE a (id INTEGER PRIMARY KEY, kind INTEGER);
CREATE TABLE b (id INTEGER PRIMARY KEY, kind INTEGER);
INSERT INTO a VALUES (1, 1), (2, 1), (3, 2), (4, NULL), (5, 0);
INSERT INTO b VALUES (1, 1), (2, 2), (3, 1), (4, NULL);
"""


def _rows(tmp_path: Path) -> Path:
    db = tmp_path / "db.sqlite"
    conn = sqlite3.connect(db)
    try:
        conn.executescript(ROWS)
    finally:
        conn.close()
    return db


def _met(db: Path, join: str) -> list[tuple[int, int]]:
    conn = sqlite3.connect(db)
    try:
        query = f"SELECT a.id, b.id FROM a JOIN b ON {join} ORDER BY 1, 2"
        return conn.execute(query).fetchall()
    finally:
        conn.close()


def _counted(tmp_path: Path, db: Path, join: str) -> dict[str, dict[str, Any]]:
    """What the two probes of the join count, by probe kind."""
    model = load_model(_model(tmp_path, join=join))
    docs, skipped = generate(model.entities, model.sources, {"db": "sqlite"})
    assert skipped == []
    probes = {d["probe_kind"]: Probe.model_validate(d) for d in docs if d["fact"] == "a.link"}
    assert set(probes) == {"join_match", "fan_out"}
    queries = [(kind, render(probe, "sqlite") or "") for kind, probe in probes.items()]
    return {r["probe"]: r["measurement"] for r in measure(f"sqlite:///{db}", queries)}


def _named(value: int, field: str) -> str:
    """The source names the value: what a join to one fixed row adds to its conditions."""
    return f"CASE WHEN a.kind > 0 THEN {value} END = b.{field}"


# what D-067 gives in place of a join: the rows both find, and what its two probes count
@pytest.mark.parametrize(
    ("refused", "added", "rows", "match", "fan_out"),
    [
        (  # the fixed row by its key
            "a.kind > 0 AND b.id = 1",
            _named(1, "id"),
            [(1, 1), (2, 1), (3, 1)],
            {"source_rows": 3, "orphans_left": 0, "orphans_right": 0, "target_rows": 1},
            1,
        ),
        (  # by a field that is no key: the value stands on one row, and another one on two
            "a.kind > 0 AND b.kind = 2",
            _named(2, "kind"),
            [(1, 2), (2, 2), (3, 2)],
            {"source_rows": 3, "orphans_left": 0, "orphans_right": 0, "target_rows": 1},
            1,
        ),
        (  # the fixed value stands on two rows, and the probe says so
            "a.kind > 0 AND b.kind = 1",
            _named(1, "kind"),
            [(1, 1), (1, 3), (2, 1), (2, 3), (3, 1), (3, 3)],
            {"source_rows": 3, "orphans_left": 0, "orphans_right": 0, "target_rows": 2},
            2,
        ),
        (  # no row holds the fixed value: every source row is without a target
            "a.kind > 0 AND b.kind = 7",
            _named(7, "kind"),
            [],
            {"source_rows": 3, "orphans_left": 3, "orphans_right": 0, "target_rows": 0},
            0,
        ),
        (  # one value on both ends, on two rows of the target
            "a.kind = 1 AND b.kind = 1",
            "a.kind = b.kind",
            [(1, 1), (1, 3), (2, 1), (2, 3)],
            {"source_rows": 2, "orphans_left": 0, "orphans_right": 0, "target_rows": 2},
            2,
        ),
        (  # and on one
            "a.kind = 2 AND b.kind = 2",
            "a.kind = b.kind",
            [(3, 2)],
            {"source_rows": 1, "orphans_left": 0, "orphans_right": 0, "target_rows": 1},
            1,
        ),
    ],
)
def test_what_to_write_keeps_the_rows_and_gets_the_probes(
    tmp_path: Path,
    refused: str,
    added: str,
    rows: list[tuple[int, int]],
    match: dict[str, int],
    fan_out: int,
) -> None:
    written = f"{refused} AND {added}"
    db = _rows(tmp_path)
    assert _met(db, refused) == _met(db, written) == rows
    assert _only(_model(tmp_path / "refused", join=refused)).code == "nothing_compared"
    counted = _counted(tmp_path / "written", db, written)
    assert counted["join_match"] == match
    assert counted["fan_out"]["max_fan_out"] == fan_out


@pytest.mark.parametrize(
    ("kept", "orphans_left", "fan_out"),
    [
        ("a.kind > 0 AND b.kind = 2", 0, 1),
        ("b.kind = 2", 1, 1),  # the row with kind 0 counts as one without a target
        ("a.kind > 0", 0, 2),  # the two rows with kind 1 count, which no row of a meets
    ],
)
def test_a_filter_that_is_dropped_changes_what_the_probes_count(
    tmp_path: Path, kept: str, orphans_left: int, fan_out: int
) -> None:
    db = _rows(tmp_path)
    join = f"{kept} AND {_named(2, 'kind')}"
    assert _met(db, join) == [(1, 2), (2, 2), (3, 2)]
    counted = _counted(tmp_path, db, join)
    assert counted["join_match"]["orphans_left"] == orphans_left
    assert counted["fan_out"]["max_fan_out"] == fan_out


def test_the_text_of_a_fixed_row_keeps_the_source_on_the_left_of_a_self_reference(
    tmp_path: Path,
) -> None:
    """The hint is one text for both forms: a self-reference reads the source on the left."""
    text = "a.kind > 0 AND 1 = a.id AND CASE WHEN a.kind > 0 THEN 1 END = a.id"
    assert inspect_model(_model(tmp_path, to="a", join=text)).issues == ()
    assert joins.condition(text, "a", "a", "s", "t").sql() == (
        "s.kind > 0 AND 1 = t.id AND CASE WHEN s.kind > 0 THEN 1 END = t.id"
    )
