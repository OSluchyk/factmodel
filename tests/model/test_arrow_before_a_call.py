"""A JSON arrow with a call on its right, in a predicate (D-017).

sqlglot takes the columns left of such an arrow for the name of a schema, as in the call
``a.f.ABS(0)``. So a predicate lost them: no field was held against its entity, a name without its
entity passed, and the dbt export wrote the column where its dimension belongs. Such a predicate is
read as its twin, the same text with the right operand in parentheses. A join and a measure
expression are read as before: other code reads their text by itself.
"""

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import sqlglot
import yaml
from sqlglot import exp
from sqlglot.parser import Parser
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.export import dbt
from factmodel.model import joins
from tests.export import test_roles
from tests.gate.test_roles_of_an_entity import NOW, TO_NOW

ROOT = Path(__file__).resolve().parents[2]
CHINOOK = ROOT / "examples" / "chinook"
ARROWS = ["->", "->>", "#>", "#>>", "?"]
RIGHT = [  # what sqlglot reads as a call right of an arrow
    "ABS(0)",
    "MYFUNC(1)",
    "TRUNCATE(1.5)",  # the first word of a statement
    "CAST('a' AS TEXT)",
    "COALESCE(seat.kind, 1)",
    "IF(seat.kind = 1, 'a', 'b')",
    "CASE WHEN seat.kind = 1 THEN 'a' END",
    "ROW_NUMBER() OVER (ORDER BY seat.kind)",
    "[1]",
    "{'a': 1}",
    "CURRENT_DATE",
    "LOCALTIME",
    "seat.kind -> 'a'",
    "seat.kind::TEXT",
    "seat.kind::MAP<TEXT, INT>",
    "CASE WHEN seat.kind::STRUCT<a INT, b INT> IS NULL THEN 1 END",
]
LEFT = [
    "card.issued",
    '"card"."issued"',
    "card.a.b",
    "issued",
    "CAST(card.issued AS JSON)",
    "COALESCE(card.issued, seat.kind)",
    "card.issued -> 'k'",
    "card.issued[1]",
]
runner = CliRunner()


def _columns(tree: exp.Expr) -> list[str]:
    return [column.sql() for column in tree.find_all(exp.Column)]


@pytest.mark.parametrize("right", RIGHT)
def test_the_text_is_read_as_its_twin(right: str) -> None:
    for arrow in ARROWS:
        for left in LEFT:
            read = joins._tree(f"seat.until = {left} {arrow} {right}", "predicate")
            assert read == sqlglot.parse_one(f"seat.until = {left} {arrow} ({right})")


@pytest.mark.parametrize(
    ("condition", "twin"),
    [
        ("{} -> ABS(0) + 1 = seat.until", "{} -> (ABS(0)) + 1 = seat.until"),
        ("{} -> ABS(0) -> LOWER('a') = 1", "{} -> (ABS(0)) -> (LOWER('a')) = 1"),
        ("{} -> ABS({} -> LOWER('a')) = 1", "{} -> (ABS({} -> (LOWER('a')))) = 1"),
        ("({} -> ABS(0))[1] = 1", "({} -> (ABS(0)))[1] = 1"),
        ("F(x -> {} -> ABS(x)) = 1", "F(x -> {} -> (ABS(x))) = 1"),
        ("F(seat.until, issued ->> ABS(0)) = 1", "F(seat.until, issued ->> (ABS(0))) = 1"),
        ("F((x, y) -> {} -> ABS(x), 1) = 1", "F((x, y) -> {} -> (ABS(x)), 1) = 1"),
        ("seat.until = ? AND {} ? ABS(0)", "seat.until = ? AND {} ? (ABS(0))"),
        ("{} -> ARRAY[1] -> ABS(0) = 1", "{} -> ARRAY[1] -> (ABS(0)) = 1"),
        ("F(x -> {} -> x -> ABS(0)) = 1", "F(x -> {} -> x -> (ABS(0))) = 1"),
        ("JSON_OBJECT({} -> ABS(0), 1) = 1", "JSON_OBJECT({} -> (ABS(0)), 1) = 1"),
        ("seat.until IN {} -> ABS(0)", "seat.until IN {} -> (ABS(0))"),
        ("{} IS NULL -> ABS(0)", "{} IS NULL -> (ABS(0))"),
        ("{} -> ABS(0) COLLATE x = 1", "{} -> (ABS(0)) COLLATE x = 1"),
        ("{} -> 'a' = {} -> ABS(0)", "{} -> 'a' = {} -> (ABS(0))"),
    ],
)
def test_where_the_right_operand_ends(condition: str, twin: str) -> None:
    text, twin = (one.replace("{}", "card.issued") for one in (condition, twin))
    assert joins._tree(text, "predicate") == sqlglot.parse_one(twin)


@pytest.mark.parametrize(
    "text",
    [
        "seat.until = card.issued -> 'a'",
        "seat.until = '{\"a\": 1}' -> 'a'",
        "seat.until = card.issued -> 'a' -> 'b'",
        "seat.until = card.issued -> 'a'::TEXT",
        "seat.until = card.issued -> seat.kind",
        "seat.until = card.issued -> -1 /* c */",
        "seat.until = card.issued -> (ABS(0))",
        "seat.until = card.issued -> ARRAY['a']",
        "seat.until = ABS(card.nofield.foo())",
        "seat.until = card.issued::TEXT",
        # the arrow of a lambda, also where its body is a call
        "LIST_TRANSFORM([40], x -> x + card.issued) = seat.until",
        "COALESCE(seat.until, issued -> 'a') = 5",
        "COALESCE(seat.until, issued -> ABS(0)) = 5",
        # the call after the point takes the columns for a schema, with and without the parentheses
        "seat.until = (card.issued -> ABS(0)).foo()",
        # no column stands left of the arrow
        "seat.until = '{}' -> ABS(0)",
        "seat.until = '[1]' -> seat.kind -> 'a'",
        "seat.until = JSON_EXTRACT(card.issued, LOWER('a'))",
        # two statements
        "seat.until = card.issued; 1",
    ],
)
def test_any_other_text_is_read_as_sqlglot_reads_it(text: str) -> None:
    assert joins._tree(text, "predicate") == sqlglot.parse_one(text)


@pytest.mark.parametrize("what", ["join", "expression"])
def test_a_join_and_a_measure_expression_are_read_as_before(what: str) -> None:
    """Other code reads their text by itself: what the gate would accept it would write wrong."""
    text = "seat.until = CAST(card.issued ->> LOWER('a') AS INT)"
    assert joins._tree(text, what) == sqlglot.parse_one(text)
    assert joins.parse(text, what).columns == (("seat", "until"),)
    assert joins.parse(text, "predicate").columns == (("seat", "until"), ("card", "issued"))


def test_a_long_text_takes_as_many_steps_as_a_short_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Literal arrows beside one call: the text is parsed twice, not once for each of its parts."""
    text = " AND ".join([*[f"card.f{i} ->> 'k' = 1" for i in range(40)], "card.f -> ABS(0) = 1"])
    parsed = []
    parse = Parser.parse
    monkeypatch.setattr(Parser, "parse", lambda *given: parsed.append(1) or parse(*given))
    assert len(_columns(joins._tree(text, "predicate"))) == 41
    assert len(parsed) == 2


def test_the_places_of_the_columns_are_those_in_the_text() -> None:
    text = 'seat.until = "card"."issued" -> ABS(seat.kind -> LOWER(\'card.x\')) AND card.fee > 1'
    found = joins.predicate(text)
    assert found.text == text
    assert [text[start:end] for start, end, *_ in found.places] == [
        "seat.until",
        '"card"."issued"',
        "seat.kind",
        "card.fee",
    ]


@pytest.mark.parametrize(
    "condition",
    [
        "JSON_EXTRACT(person.state, LOWER('$.a')) = 1",
        "UPPER(JSON_EXTRACT_SCALAR(person.state, LOWER('$.a'))) IS NOT NULL",
        "person.state -> LOWER('a') = 1",
    ],
)
def test_dbt_keeps_the_key_of_a_join_that_repeats_the_rule(condition: str, tmp_path: Path) -> None:
    """A join and a rule are read the same way, so the join is one equality beside a condition of
    the rule, also where the rule has an arrow before a call and the join has none."""
    rule = f"{condition} AND person.state ->> LOWER('b') = 1"

    def person(entity: dict[str, Any]) -> None:
        entity["keys"]["current_row_rule"] = rule

    def visit(entity: dict[str, Any]) -> None:
        join = f"visit.person_id = person.person_id AND {condition}"
        test_roles._to_current(entity)["join"] = join

    now = NOW | {"current_row_rule": rule}
    model = test_roles.visits(tmp_path, now, joins=[TO_NOW], person=person, visit=visit)
    ends = test_roles._ends(dbt.export(model, "visits"))["visit"]
    assert ends["current_person_person_id"] == ("foreign", "person_id")


@pytest.mark.parametrize("right", ["LOWER('a')", "(LOWER('a'))"])
def test_a_rollup_probe_names_the_alias_in_its_marker(right: str, tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    path = root / "semantic" / "employment-wages" / "layer.yaml"
    body = path.read_text(encoding="utf-8")
    assert "predicate: qtrly.disclosure_code = 'N'" in body
    marker = f"qtrly.disclosure_code ->> {right} = 'N'"
    path.write_text(body.replace("qtrly.disclosure_code = 'N'", marker), encoding="utf-8")
    made = runner.invoke(app, ["probe", "generate", "--root", str(root)])
    assert made.exit_code == 0, made.output
    files = list((root / "probes").glob("rollup-employment-month3-*.yaml"))
    assert files
    for file in files:
        sql = yaml.safe_load(file.read_text(encoding="utf-8"))["sql"]
        assert '"p"."disclosure_code" ->> (LOWER(' in sql
        assert '"c"."disclosure_code" ->> (LOWER(' in sql
        assert '"qtrly".' not in sql


# --- a concept predicate and its exports --------------------------------------------------------


def _layer(root: Path, predicate: str) -> tuple[list[str], dict[str, tuple[int, str, Any]]]:
    """What the gate says about a predicate, and the exit code, output and files of each export."""
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(CHINOOK, root)
    path = root / "semantic" / "customer-purchases" / "layer.yaml"
    body = path.read_text(encoding="utf-8").replace("status: reviewed\n", "status: draft\n", 1)
    item = "- entity: invoice_line\n"
    body = body.replace(item, f"{item}  default_filters: [odd]\n", 1)
    concept = f"- id: odd\n  meaning: A filter.\n  predicate: {json.dumps(predicate)}\n"
    path.write_text(body.replace("concepts:\n", f"concepts:\n{concept}", 1), encoding="utf-8")
    check = runner.invoke(app, ["check", "--root", str(root)])
    said = [line for line in check.output.splitlines() if "[bad_expression]" in line]
    exports = {}
    for target in ("dbt", "ossie"):
        out = root.parent / "out" / target
        shutil.rmtree(out, ignore_errors=True)
        given = ["export", "--target", target, "--layer", "customer-purchases"]
        done = runner.invoke(app, [*given, "--out", str(out), "--root", str(root)])
        files = {file.name: yaml.safe_load(file.read_text("utf-8")) for file in out.glob("*.y*ml")}
        exports[target] = (done.exit_code, done.output, files)
    return said, exports


@pytest.mark.parametrize(
    ("predicate", "message"),
    [
        ("CAST(invoice_line.UnitPrice ->> <LOWER('a')> AS INT) = 1", None),
        ("invoice_line.Quantity / (invoice_line.UnitPrice -> <ABS(0)>) = 1", None),
        ("(invoice_line.Quantity / invoice_line.UnitPrice) -> <ABS(0)> = 1", None),
        ("(2 / 3) -> <ABS(0)> = invoice_line.Quantity / invoice_line.UnitPrice", None),
        ("invoice_line.Quantity = UnitPrice -> <ABS(0)>", "column 'UnitPrice' must be"),
        ("invoice_line.Quantity = invoice_line.nofield -> <ABS(0)>", "nofield is not a field"),
    ],
)
def test_a_predicate_is_checked_and_exported_as_its_twin(
    predicate: str, message: str | None, tmp_path: Path
) -> None:
    right = re.search("<(.*)>", predicate)[1]  # type: ignore[index]
    own, twin = (predicate.replace(f"<{right}>", one) for one in (right, f"({right})"))
    said, exports = _layer(tmp_path / "model", own)
    of_twin, exports_of_twin = _layer(tmp_path / "model", twin)

    def as_own(value: Any) -> Any:
        return json.loads(json.dumps(value).replace(json.dumps(f"({right})")[1:-1], right))

    assert said == as_own(of_twin)
    assert (message is None) == (not said)
    assert message is None or all(message in line for line in said)
    for target, (code, output, files) in exports_of_twin.items():
        assert exports[target] == (code, as_own(output), as_own(files))
        assert (code == 0) == (message is None)
    if message is None:
        dbt = json.dumps(exports["dbt"][2])
        assert "{{ Dimension('invoice_line__unitprice') }}" in dbt
        assert "invoice_line.UnitPrice" not in dbt
