"""A JSON arrow with a call on its right, in a join and in a predicate (D-017).

sqlglot takes the columns left of such an arrow for the name of a schema, as in the call
``a.f.ABS(0)``. So a join or a predicate lost them: no field was held against its entity, a name
without its entity passed, and a probe kept the entity id where its alias belongs. Such a text is
read as its twin, the same text with the right operand in parentheses.
"""

import json
import os
import re
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
import yaml
from sqlalchemy import create_engine, text
from sqlglot import exp
from sqlglot.parser import Parser
from typer.testing import CliRunner

from factmodel.adapters.sql import measure
from factmodel.cli import app
from factmodel.core import roles
from factmodel.export import dbt
from factmodel.model import joins
from factmodel.model.types import Entity, Probe, Relationship
from factmodel.probes import generate
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _link
from tests.export import test_roles
from tests.gate.test_roles_of_an_entity import NOW, TO_NOW

ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "tests" / "fixtures" / "hard-cases" / "layer-minimal"
CHINOOK = ROOT / "examples" / "chinook"
PG_DSN = os.environ.get("FACT_PG_DSN")
KEYS = "seat.holder_id = card.holder_id AND "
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


@pytest.mark.parametrize("what", ["join", "predicate"])
@pytest.mark.parametrize("right", RIGHT)
def test_the_text_is_read_as_its_twin(right: str, what: str) -> None:
    for arrow in ARROWS:
        for left in LEFT:
            read = joins._tree(f"seat.until = {left} {arrow} {right}", what)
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
    assert joins._tree(text) == sqlglot.parse_one(twin)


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
    for what in ("join", "predicate"):
        assert joins._tree(text, what) == sqlglot.parse_one(text)


def test_a_measure_expression_is_read_as_before() -> None:
    """Its export reads the text by itself, so what the gate would accept it would write wrong."""
    text = "seat.until * CAST(card.issued ->> LOWER('a') AS INT)"
    assert joins.parse(text, "expression").columns == (("seat", "until"),)
    assert joins.parse(text, "predicate").columns == (("seat", "until"), ("card", "issued"))


def test_a_long_text_takes_as_many_steps_as_a_short_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Literal arrows beside one call: the text is parsed twice, not once for each of its parts."""
    text = " AND ".join([*[f"card.f{i} ->> 'k' = 1" for i in range(40)], "card.f -> ABS(0) = 1"])
    parsed = []
    parse = Parser.parse
    monkeypatch.setattr(Parser, "parse", lambda *given: parsed.append(1) or parse(*given))
    assert len(_columns(joins._tree(text))) == 41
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


def test_a_role_reads_the_columns_of_both_texts_the_same() -> None:
    """A join with a negated part before a comparison keeps its text, and each column gets the name
    of its role there, also a column left of such an arrow."""
    join = "seat.until NOT IN (1) < card.issued -> ABS(0)"
    rel = Relationship.model_construct(key="k", to="card", join=join)
    assert roles._between(rel, "seat", "a", "b") == "a.until NOT IN (1) < b.issued -> ABS(0)"


def test_a_role_keeps_the_text_of_a_join_with_such_an_arrow() -> None:
    """The dbt export and the trace hold the text of a join against that of a rule or a query."""
    join = "seat.id = card.card_id AND card.issued -> ABS(0) = 1"
    rel = Relationship.model_construct(key="k", to="card", join=join)
    assert roles._between(rel, "seat", "a", "b") == "a.id = b.card_id AND b.issued -> ABS(0) = 1"


@pytest.mark.parametrize("right", ["LOWER('a')", "(LOWER('a'))"])
@pytest.mark.parametrize("written", ["LOWER('a')", "(LOWER('a'))"])
def test_dbt_leaves_out_a_condition_that_the_rule_applies(
    right: str, written: str, tmp_path: Path
) -> None:
    rule = f"person.state -> {right} = 1"
    join = f"visit.person_id = person.person_id AND person.state -> {written} = 1"

    def person(entity: dict[str, Any]) -> None:
        entity["keys"]["current_row_rule"] = rule

    def visit(entity: dict[str, Any]) -> None:
        test_roles._to_current(entity)["join"] = join

    now = NOW | {"current_row_rule": rule}
    model = test_roles.visits(tmp_path, now, joins=[TO_NOW], person=person, visit=visit)
    ends = test_roles._ends(dbt.export(model, "visits"))["visit"]
    assert ends["current_person_person_id"] == ("foreign", "person_id")


# --- fact check and fact probe generate ---------------------------------------------------------


def _write(root: Path, name: str, doc: dict[str, Any]) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _entities(join: str) -> list[dict[str, Any]]:
    link = _link("to-card", "card", join, "one_to_one")
    return [
        _entity("seat", ["id", "holder_id", "until", "kind"], link),
        _entity("card", ["card_id", "holder_id", "issued", "fee"]),
    ]


def _found(root: Path, join: str) -> tuple[list[str], list[str]]:
    """What ``fact check`` says about the join, and what ``fact probe generate`` prints."""
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("expected", "generated"))
    for folder in ("physical/entities", "semantic", "registers"):
        shutil.rmtree(root / folder, ignore_errors=True)
    for entity in _entities(join):
        _write(root, f"physical/entities/{entity['id']}.yaml", entity)
    check = runner.invoke(app, ["check", "--root", str(root)])
    made = runner.invoke(app, ["probe", "generate", "--root", str(root)])
    assert made.exception is None or isinstance(made.exception, SystemExit)
    codes = ("[bad_join]", "[missing_field]", "[nothing_compared]")
    said = [" ".join(line.split()) for line in check.output.splitlines() if "seat.yaml" in line]
    return [line for line in said if any(code in line for code in codes)], made.output.splitlines()


@pytest.mark.parametrize(
    ("join", "message"),
    [
        ("seat.until = card.nofield -> <ABS(0)>", "entity 'card' has no field 'nofield'"),
        ('seat.until = "card"."nofield" #>> <ABS(0)>', "entity 'card' has no field 'nofield'"),
        ("seat.until = card.nofield -> <ABS(0)>; -- c", "entity 'card' has no field 'nofield'"),
        ("seat.until = card.nofield -> <seat.kind -> 'a'>", "entity 'card' has no field 'nofield'"),
        ("COALESCE(seat.until, card.nofield ? <[1]>) = 5", "entity 'card' has no field 'nofield'"),
        (
            "JSON_OBJECT(card.nofield -> <ABS(0)>, seat.until) = 'x'",
            "entity 'card' has no field 'nofield'",
        ),
        ("seat.until = issued -> <ABS(0)>", "column 'issued' must be <entity>.<field>"),
        (
            "COALESCE(seat.until, issued ->> <ABS(0)>) = 5",
            "column 'issued' must be <entity>.<field>",
        ),
        ("seat.until = card.a.b -> <ABS(0)>", "column 'card.a.b' must be <entity>.<field>"),
        ("seat.until = card.issued -> <ABS(0)>", None),
    ],
)
def test_check_and_generate_say_what_they_say_of_the_twin(
    join: str, message: str | None, tmp_path: Path
) -> None:
    right = re.search("<(.*)>", join)[1]  # type: ignore[index]
    own, twin = (KEYS + join.replace(f"<{right}>", one) for one in (right, f"({right})"))
    said, printed = _found(tmp_path / "model", own)
    of_twin, printed_of_twin = _found(tmp_path / "model", twin)
    assert said == [line.replace(repr(twin), repr(own)) for line in of_twin]
    assert printed == [line.replace(repr(twin), repr(own)) for line in printed_of_twin]
    assert len(said) == (0 if message is None else 1)
    assert message is None or message in said[0]


# --- the probes and what they measure -----------------------------------------------------------


def _probes(join: str, dialect: str) -> dict[str, Probe]:
    read = {doc["id"]: Entity.model_validate(doc) for doc in _entities(join)}
    docs, _ = generate(read, {}, {"stats-db": dialect})
    return {doc["probe_kind"]: Probe.model_validate(doc) for doc in docs}


def test_a_probe_names_the_alias_left_of_the_arrow() -> None:
    probes = _probes(f"{KEYS}seat.until = card.issued -> ABS(0)", "duckdb")
    fan_out = sqlglot.parse_one(probes["fan_out"].sql, read="duckdb")
    group = fan_out.find(exp.Group)
    assert group is not None
    assert [part.sql("duckdb") for part in group.expressions] == [
        '"t"."holder_id"',
        '"t"."issued" -> (ABS(0))',
    ]
    for probe in probes.values():
        assert '"card".' not in probe.sql and '"seat".' not in probe.sql


def test_a_self_reference_keeps_its_two_sides() -> None:
    join = "seat.kind = seat.id AND seat.until -> ABS(0) = seat.until"
    (source, target) = joins.parts(join, "seat", "seat").pairs[1]
    assert (_columns(source), _columns(target)) == (["seat.until"], ["seat.until"])
    assert joins.condition(join, "seat", "seat", "s", "t").sql("duckdb") == (
        "s.kind = t.id AND (s.until -> (ABS(0))) = t.until"
    )


ROWS = [
    "CREATE TABLE seat (id INTEGER, holder_id INTEGER, until INTEGER, kind INTEGER)",
    "CREATE TABLE card (card_id INTEGER, holder_id INTEGER, issued JSON, fee INTEGER)",
    "INSERT INTO seat VALUES (1, 1, 50, 7), (2, 2, 60, 7)",
    "INSERT INTO card VALUES (1, 1, '{\"a\": 50}', 10), (2, 2, '{\"a\": 99}', 10)",
]


@pytest.fixture(params=["sqlite", "duckdb", "postgres"])
def database(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    """The engine and the address of a database with two seats and two cards."""
    if request.param == "sqlite":
        with sqlite3.connect(tmp_path / "x.sqlite") as con:
            for statement in ROWS:
                con.execute(statement)
        yield "sqlite", f"sqlite:///{tmp_path}/x.sqlite"
    elif request.param == "duckdb":
        with duckdb.connect(str(tmp_path / "x.duckdb")) as con:
            for statement in ROWS:
                con.execute(statement)
        yield "duckdb", f"duckdb:///{tmp_path}/x.duckdb"
    else:
        if not PG_DSN:
            pytest.skip("needs FACT_PG_DSN")
        dsn = PG_DSN.replace("postgresql://", "postgresql+psycopg://", 1)
        schema = f"arrow_{uuid.uuid4().hex[:12]}"
        engine = create_engine(dsn)
        with engine.begin() as con:
            con.execute(text(f"CREATE SCHEMA {schema}"))
            con.execute(text(f"SET LOCAL search_path TO {schema}"))
            for statement in ROWS:
                con.exec_driver_sql(statement)
        yield "postgres", f"{dsn}{'&' if '?' in dsn else '?'}options=-csearch_path%3D{schema}"
        with engine.begin() as con:
            con.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


@pytest.mark.parametrize(
    ("condition", "match", "fan_out"),
    [
        ("seat.until = CAST(card.issued ->> LOWER('A') AS INT)", [2, 1, 1, 2], [1, 2]),
        ("50 = CAST(card.issued ->> LOWER('A') AS INT)", [2, 1, 0, 1], [1, 1]),
        (
            "seat.until = CAST(card.issued ->> CASE WHEN card.fee = 10 THEN 'a' END AS INT)",
            [2, 1, 1, 2],
            [1, 2],
        ),
    ],
)
def test_what_the_probes_measure(
    condition: str, match: list[int], fan_out: list[int], database: tuple[str, str]
) -> None:
    engine, url = database
    made = _probes(KEYS + condition, engine)
    probes = {kind: made[kind] for kind in ("join_match", "fan_out")}
    rows = measure(url, [(probe.id, probe.sql) for probe in probes.values()])
    measured = [list(row["measurement"].values()) for row in rows]
    assert dict(zip(probes, measured, strict=True)) == {"join_match": match, "fan_out": fan_out}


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
