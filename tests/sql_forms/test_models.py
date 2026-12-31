"""What factmodel says of a reference is read where it stands (``findings.py``), and a case that is
wrong does not change what the others of its model get (``models.py``)."""

from pathlib import Path

import pytest

from factmodel.equivalence.trace import Trace
from factmodel.gate.runner import SKIP, GateReport, NotChecked, StageResult, run_gate
from tests import engines
from tests.sql_forms import findings, models
from tests.sql_forms.models import CONSUMER, MODELS, Built

NO_RULE = "person: it is read, and no condition is on a field of its current-row rule"


def test_a_trace_with_two_texts_is_no_finding() -> None:
    assert findings.of_trace(Trace(True)) == ()
    one = Trace(True, entity_no_rule=("a: b",))
    assert findings.of_trace(one) == ("entity_no_rule: a: b",)
    two = Trace(True, entity_no_rule=("a: b", "c: d"))
    other = Trace(True, entity_no_rule=("a: b",), dropped=("e: f",))
    assert len(findings.of_trace(two)) == len(findings.of_trace(other)) == 2


def test_a_line_of_the_status_counts_under_its_layer() -> None:
    lines = [
        "layers that read an entity in a role: 1",
        "  visits (draft): references that name no role 1",
        "    without the rule: a-case: of a role",
        f"{findings.BY_RULE}: 2",
        "  other (draft): references without the rule 1",
        "    without the rule: a-case: of another layer",
        "  visits (draft): references without the rule 2",
        "    without the rule: a-case: person",
        "    without the rule: not-a-case: person",
        "    without the rule: b: a-case: is an entity here",
        "hazards (permanent, not issues): 1",
        "  H-0001: a-case: elsewhere",
    ]
    found = findings.of_status(lines, "visits", "a-case")
    assert found[1] == "without the rule: a-case: person"
    # a line somewhere else is no line of a finding, and not silence either
    assert [line.partition(" [in ")[0] for line in found] == [
        "without the rule: a-case: of another layer",
        "without the rule: a-case: person",
        "H-0001: a-case: elsewhere",
    ]
    assert " [in " in found[0] and " [in " in found[2]


def test_a_number_of_the_status_is_no_item() -> None:
    assert findings.of_status(["open findings: 0", f"{findings.BY_RULE}: 1"], "visits", "0") == ()


def test_a_line_of_the_gate_names_a_whole_item() -> None:
    notes = (
        "that the reference of 2 passing items (a-case, b) reads the rows of the rule (D-075)",
        "that 1 item (c) reads another thing (D-062)",
    )
    note = [NotChecked("layers", "layer.yaml", what, "why") for what in notes]
    report = GateReport((StageResult("layers", "PASS", (), tuple(note)),))
    named = findings.asks(findings.Finding(findings.UNVERIFIED, "x"), findings.CHECK, "a-case")
    assert findings.of_gate(report, "a-case") == named
    assert findings.of_gate(report, "case") == ()
    assert findings.of_gate(report, "c") not in ((), named)


def test_a_gate_that_reads_no_reference_is_no_silence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = "SELECT COUNT(*) FROM person WHERE valid_to IS NULL"
    built = Built("visits", "sqlite", tmp_path, {"one": sql, "two": sql})
    assert built.says(findings.CHECK, "one") == ()

    def on_other_files(root: Path) -> GateReport:
        (root / built.of.consumer).write_text(f"{CONSUMER}# changed\n", encoding="utf-8")
        return run_gate(root)

    monkeypatch.setattr(models, "run_gate", on_other_files)
    with pytest.raises(AssertionError, match="does not read the run that counts two as passed"):
        built.says(findings.CHECK, "two")
    skipped = GateReport((StageResult("layers", SKIP, ()),))
    assert findings.not_read(skipped, "visits") == ["the stage of the layers did not run"]


def test_a_wrong_case_leaves_the_others(tmp_path: Path) -> None:
    built = Built(
        "visits",
        "sqlite",
        tmp_path,
        {
            "no-table": "SELECT COUNT(*) FROM nowhere",
            "no-row": "SELECT person.sk FROM person WHERE person.valid_to IS NULL AND sk > 99",
            "no-rule": "SELECT COUNT(*) FROM person",
        },
    )
    with pytest.raises(
        AssertionError, match="no-table reads nowhere, not known to be a table of visits"
    ):
        built.says(findings.CHECK, "no-table")
    with pytest.raises(AssertionError, match="no accepted run counts no-row as passed"):
        built.says(findings.CHECK, "no-row")
    finding = findings.Finding(findings.NO_RULE, NO_RULE)
    for place in findings.PLACES:
        assert built.says(place, "no-rule") == findings.asks(finding, place, "no-rule")


@pytest.mark.parametrize(
    ("model", "engine", "source"),
    [
        ("visits", "sqlite", "sqlite_master"),
        ("visits", "duckdb", "sqlite_master"),
        ("visits-two-schemas", "duckdb", "pg_class"),
        ("visits-two-schemas", "duckdb", "'{file}'"),
        ("visits-two-schemas", "duckdb", "read_csv('{file}')"),
        ("visits-two-schemas", "duckdb", "(DESCRIBE raw.dim_person)"),
        ("visits-two-schemas", "duckdb", "raw.dim_person WHERE get_block_size('x') IS NULL"),
    ],
)
def test_a_reference_reads_the_tables_of_its_model_alone(
    model: str, engine: str, source: str, tmp_path: Path
) -> None:
    """Each source answers on its engine, and the trace finds nothing: no check would fail."""
    file = tmp_path / "rows.csv"
    file.write_text("id\n1\n2\n3\n4\n", encoding="utf-8")
    sql = f"SELECT COUNT(*) FROM {source.format(file=file)}"
    built = Built(model, engine, tmp_path, {"outside": sql})
    assert built.database and engines.run(engine, sql, tmp_path)[0][0] > 0
    assert built.says(findings.TRACE, "outside") == built.says(findings.STATUS, "outside") == ()
    asked = (built.rows, built.outcomes, lambda item: built.says(findings.CHECK, item))
    for ask in asked:
        with pytest.raises(
            AssertionError, match=f"outside reads .*, not known to be a table of {model} "
        ):
            ask("outside")


@pytest.mark.parametrize(
    ("model", "engine", "sql", "rows"),
    [
        ("visits", "sqlite", "SELECT COUNT(*) FROM VISIT", 4),
        ("visits-main-schema", "sqlite", "SELECT COUNT(*) FROM main.person", 3),
        ("visits-two-schemas", "duckdb", "SELECT COUNT(*) FROM raw.dim_person", 2),
        ("visits-two-schemas", "duckdb", "SELECT COUNT(*) FROM person", 3),
        ("invoices", "duckdb", "WITH X AS (SELECT * FROM invoice) SELECT COUNT(*) FROM x", 4),
    ],
)
def test_a_table_of_the_model_is_read_by_each_of_its_names(
    model: str, engine: str, sql: str, rows: int, tmp_path: Path
) -> None:
    assert Built(model, engine, tmp_path, {"one": sql}).rows("one") == [(rows,)]


def test_only_a_layer_with_a_rule_stands_in_the_status(tmp_path: Path) -> None:
    for name, of in MODELS.items():
        built = Built(name, of.engines[0], tmp_path / name, {"one": "SELECT 1"})
        says = any(line.startswith(findings.BY_RULE) for line in built._status)
        assert says == of.by_rule, name
        assert not of.by_rule or built.model.layers[of.layer].status == "draft"


def test_a_reference_that_one_engine_does_not_answer_is_no_case(tmp_path: Path) -> None:
    """The trace gives the error that the finding asks before the engine is read."""
    rows = {
        "refused": "SELECT json_valid(state), sqlite_version() FROM person",
        "no-row": "SELECT person.sk FROM person WHERE typeof(sk) = 'integer'",
    }
    built = Built("visits", "duckdb", tmp_path, rows)
    for item in ("refused", "no-row"):
        with pytest.raises(AssertionError, match=f"{item} is no case on duckdb"):
            built.outcomes(item)


def test_the_trace_and_the_status_make_no_database(tmp_path: Path) -> None:
    built = Built("visits", "sqlite", tmp_path, {"one": "SELECT COUNT(*) FROM person"})
    assert built.says(findings.TRACE, "one") and built.says(findings.STATUS, "one")
    assert [path.name for path in tmp_path.iterdir()] == ["model"]
    assert built.rows("one") == [(3,)]
