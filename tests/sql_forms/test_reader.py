"""The reader of the shared set of SQL forms refuses an entry that could go wrong in silence, and
a result is written and read back as ``tests/engines.py`` says. The entries here are the test's
own; ``test_sql_forms.py`` alone reads the file of the set."""

import math
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests import engines
from tests.sql_forms import reader
from tests.sql_forms.reader import Check, Mark, Outcomes

QUERY = """
- name: one-half
  kind: query
  about: "A half."
  sql: "SELECT 1 / 2"
  result: {sqlite: "0.5", postgres: "0.5", duckdb: "0.5"}
  outcome: {sqlite: pass, postgres: pass, duckdb: empty}
  marks:
    - {path: render, engine: duckdb, gives: "0", reason: "It drops the fraction."}
"""
PAIR = """
- name: two-sides
  kind: pair
  about: "Two sides."
  consumer: "SELECT 1 AS x"
  reference: "SELECT 2 AS x"
  mode: same_rows
  expect: empty
  outcomes:
    sqlite: {local: fail, script: fail}
    duckdb: {local: fail, script: error}
  marks:
    - {path: script, engine: sqlite, gives: {script: pass}, reason: "It counts only."}
"""
REFERENCE = """
- name: every-version
  kind: reference
  about: "Every version."
  model: visits
  sql: "SELECT COUNT(*) FROM person"
  result: {sqlite: "3", duckdb: "3"}
  finding: {kind: without the rule, text: "person: no rule"}
  mark:
    gives: {kind: unverified, text: "person: not sure"}
    reason: "It cannot tell."
"""


def _problem(text: str) -> str:
    cases, problems = reader.read(text)
    assert not cases
    (problem,) = problems
    return problem


def _changed(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    return text.replace(old, new)


def test_an_entry_becomes_its_checks() -> None:
    (query, pair), problems = reader.read(QUERY + PAIR)
    assert not problems
    assert query.name == "one-half"
    assert query.consumer == query.reference == "SELECT 1 / 2"
    assert (query.mode, query.expect) == ("same_rows", None)
    assert query.checks == (
        Check("render", "sqlite", "0.5"),
        Check("render", "postgres", "0.5"),
        Check("render", "duckdb", "0.5", Mark("0", "It drops the fraction.")),
        Check("script", "sqlite", Outcomes("pass", "pass")),
        Check("script", "postgres", Outcomes("pass", "pass")),
        Check("script", "duckdb", Outcomes("empty", "empty")),
    )
    assert (pair.consumer, pair.reference) == ("SELECT 1 AS x", "SELECT 2 AS x")
    assert (pair.mode, pair.expect) == ("same_rows", "empty")
    # a mark on the outcomes may name one side; the other is what the case holds
    assert pair.checks == (
        Check(
            "script",
            "sqlite",
            Outcomes("fail", "fail"),
            Mark(Outcomes("fail", "pass"), "It counts only."),
        ),
        Check("script", "duckdb", Outcomes("fail", "error")),
    )


def test_a_reference_becomes_its_checks() -> None:
    (case,), problems = reader.read(REFERENCE)
    assert not problems
    assert (case.model, case.mode, case.expect) == ("visits", "same_rows", None)
    assert case.consumer == case.reference == "SELECT COUNT(*) FROM person"
    why = "the reference misses the rule that picks its rows: person: no rule"
    error = Outcomes(f"error: {why}", f"error: {why}")
    passes = Mark(Outcomes("pass", "pass"), "It cannot tell.")
    counted = "the accepted run counts 'every-version' as passed, and its reference misses the rule"
    # one mark of the entry marks each check whose answer follows from the finding
    assert case.checks == (
        Check("render", "sqlite", "3"),
        Check("render", "duckdb", "3"),
        Check("script", "sqlite", error, passes),
        Check("script", "duckdb", error, passes),
        Check(
            "model",
            "trace",
            ("entity_no_rule: person: no rule",),
            Mark(("entity_rule_unverified: person: not sure",), "It cannot tell."),
        ),
        Check(
            "model",
            "status",
            ("without the rule: every-version: person: no rule",),
            Mark(("unverified: every-version: person: not sure",), "It cannot tell."),
        ),
        Check(
            "model",
            "check",
            (f"missing_current_rule: {counted} that picks its rows: person: no rule",),
            Mark(("a not checked line of D-075 names the item",), "It cannot tell."),
        ),
    )


def _marked(finding: str, gives: str, model: str = "visits") -> set[str]:
    """The checks that the mark marks, when these are the finding of the case and of the mark."""
    text = _changed(REFERENCE, '{kind: without the rule, text: "person: no rule"}', finding)
    text = _changed(text, '{kind: unverified, text: "person: not sure"}', gives)
    (case,), problems = reader.read(_changed(text, "model: visits", f"model: {model}"))
    assert not problems
    return {f"{c.path}-{c.engine}" for c in case.checks if c.mark is not None}


def test_a_mark_leaves_a_check_that_both_findings_answer_alike() -> None:
    places = {"model-trace", "model-status", "model-check"}
    script = {"script-sqlite", "script-duckdb"}
    none, unverified = "{kind: none}", '{kind: unverified, text: "a"}'
    repeats = '{kind: repeats rows, text: "a"}'
    # the item passes for both
    assert _marked(none, unverified) == places
    # the same kind with another text; the line of the gate does not hold the text
    assert _marked(unverified, '{kind: unverified, text: "b"}') == places - {"model-check"}
    assert _marked(repeats, '{kind: repeats rows, text: "b"}') == script | places - {"model-status"}
    # a layer that reads no entity by a rule is not in that block of fact status
    assert _marked(repeats, none, "invoices") == script | places - {"model-status"}


def test_one_wrong_entry_leaves_the_others() -> None:
    cases, problems = reader.read(QUERY + QUERY + PAIR)
    assert [case.name for case in cases] == ["one-half", "two-sides"]
    assert problems == ["entry 2 (one-half): another entry has this name"]


QUERY_SQL = '"SELECT 1 / 2"'
ABOUT = 'about: "A half."'
REASON = 'reason: "It drops the fraction."'
MARK = f'{{path: render, engine: duckdb, gives: "0", {REASON}}}'


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("name: one-half", "name: One half", "its name"),
        ("name: one-half", "name: " + "a" * 65, "its name"),
        ("name: one-half", "name: [one-half]", "its name"),
        ("kind: query", "kind: table", "kind is 'table'"),
        (f"  {ABOUT}\n", "", "lacks about"),
        (ABOUT, "about: ''", "about is empty"),
        (ABOUT, f"{ABOUT}\n  engine: duckdb", "unknown key engine"),
        ('sqlite: "0.5", ', "", "result lacks sqlite"),
        ("{sqlite: pass, ", "{", "outcome lacks sqlite"),
        ("duckdb: empty", "duckdb: passed", "outcome.duckdb is 'passed'"),
        ("duckdb: empty", "duckdb: empty, mysql: pass", "unknown key mysql"),
        # a value that YAML reads as another one, or can cut
        (QUERY_SQL, "SELECT 1 / 2", "write it in quotes or as a block"),
        ('sqlite: "0.5"', "sqlite: 0.5", "write it in quotes or as a block"),
        ('sqlite: "0.5"', "sqlite: NULL", "write it in quotes or as a block"),
        ('sqlite: "0.5"', "sqlite: true", "write it in quotes or as a block"),
        ('sqlite: "0.5"', "sqlite: 2026-13-45", "write it in quotes or as a block"),
        (QUERY_SQL, "&a SELECT 1 / 2 #cut", "write it in quotes or as a block"),
        ('sqlite: "0.5"', 'sqlite: !!int "0.5"', "it has the tag"),
        (ABOUT, "about: !!bool x", "write it in quotes or as a block"),
        (ABOUT, f"{ABOUT}\n  {ABOUT}", "a key stands twice"),
        ('sqlite: "0.5"', "sqlite: no rows", "write it in quotes or as a block"),
        ('sqlite: "0.5"', 'sqlite: "half"', "is not a written result"),
        ('sqlite: "0.5"', 'sqlite: "1e9999999999999999999"', "is not a written result"),
        ('sqlite: "0.5"', 'sqlite: "true"', "a boolean as 1 or 0"),
        ('sqlite: "0.5"', 'sqlite: "error 42883"', "no error of sqlite"),
        ('postgres: "0.5"', 'postgres: "error ProgrammingError"', "no error of postgres"),
        # the marks
        (', gives: "0"', "", "a mark lacks gives"),
        (f", {REASON}", "", "a mark lacks reason"),
        (REASON, "reason: ''", "a reason is empty"),
        (REASON, 'reason: "It is #12."', "holds '#1'"),
        (REASON, 'reason: "See http://x.y"', "holds 'http'"),
        (ABOUT, 'about: "From our issue-tracker."', "holds 'tracker'"),
        # YAML would cut this one before the number is seen
        (ABOUT, "about: A half, as in #12", "write it in quotes or as a block"),
        ('gives: "0"', "gives: 0", "write it in quotes or as a block"),
        # the same number, written another way
        ('gives: "0"', 'gives: "0.50"', "gives what the case holds"),
        ("path: render", "path: export", "the path of a mark is 'export'"),
        (MARK, f"{MARK}\n    - {MARK}", "two marks name render on duckdb"),
    ],
)
def test_a_query_that_is_refused(old: str, new: str, said: str) -> None:
    problem = _problem(_changed(QUERY, old, new))
    assert problem.startswith("entry 1 (") and said in problem


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("mode: same_rows", "mode: same_predicate", "mode is 'same_predicate'"),
        ("expect: empty", "expect: rows", "expect is 'rows'"),
        ("local: fail, script: error", "local: fail", "outcomes.duckdb lacks script"),
        ("local: fail, script: error", "script: error", "outcomes.duckdb lacks local"),
        ("local: fail, script: error", "local: fail, script: pass", "not pass"),
        ("local: fail, script: error", "local: error, script: fail", "not fail"),
        ("local: fail, script: error", "local: wrong, script: error", "'wrong'"),
        ("duckdb: {", "oracle: {", "unknown key oracle"),
        ("engine: sqlite", "engine: postgres", "names script on postgres, which this case has not"),
        ("path: script", "path: render", "names render on sqlite, which this case has not"),
        ("gives: {script: pass}", "gives: {script: fail}", "gives what the case holds"),
        ("gives: {script: pass}", "gives: {}", "gives what the case holds"),
        ("gives: {script: pass}", "gives: pass", "gives is no mapping"),
    ],
)
def test_a_pair_that_is_refused(old: str, new: str, said: str) -> None:
    problem = _problem(_changed(PAIR, old, new))
    assert problem.startswith("entry 1 (two-sides)") and said in problem


FINDING = 'finding: {kind: without the rule, text: "person: no rule"}'
SQL = '"SELECT COUNT(*) FROM person"'


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("name: every-version", "name: Every-Version", "its name"),
        ("name: every-version", "name: two words", "its name"),
        ("  model: visits\n", "", "lacks model"),
        ("model: visits", "model: persons", "model is 'persons'"),
        ("kind: without the rule", "kind: dropped", "finding.kind is 'dropped'"),
        (FINDING, "finding: {kind: without the rule}", "finding lacks text"),
        (FINDING, "finding: {kind: without the rule, text: ''}", "finding.text is not one line"),
        (FINDING, 'finding: {kind: unverified, text: "a\\nb"}', "finding.text is not one line"),
        (FINDING, 'finding: {kind: none, text: "a"}', "finding has the unknown key text"),
        (FINDING, "finding: none", "finding is no mapping"),
        ('sqlite: "3", ', "", "result lacks sqlite"),
        ('sqlite: "3", ', 'sqlite: "3", postgres: "3", ', "unknown key postgres"),
        ("model: visits", "model: visits-two-schemas", "unknown key sqlite"),
        (SQL, '"SELECT 1; SELECT 2"', "exactly one statement"),
        (SQL, '"VALUES (1)"', "is no SELECT or set operation"),
        (SQL, '"DELETE FROM person"', "is no SELECT or set operation"),
        (SQL, '"SELECT 1 INTO t"', "writes, defines"),
        (SQL, '"WITH x AS (DELETE FROM person RETURNING sk) SELECT * FROM x"', "writes, defines"),
        (SQL, "SELECT COUNT(*) FROM person", "write it in quotes or as a block"),
        (SQL, "\"SELECT 1 FROM person WHERE state = '\\ud800'\"", "half of a character"),
        # the mark
        (
            '{kind: unverified, text: "person: not sure"}',
            '{kind: without the rule, text: "person: no rule"}',
            "gives what the case holds",
        ),
        ('{kind: unverified, text: "person: not sure"}', "{kind: unverified}", "gives lacks text"),
        ('    reason: "It cannot tell."\n', "", "the mark lacks reason"),
        ('reason: "It cannot tell."', "reason: ''", "a reason is empty"),
        ('reason: "It cannot tell."', 'reason: "It is #12."', "holds '#1'"),
        ("  mark:", "  marks:", "unknown key marks"),
    ],
)
def test_a_reference_that_is_refused(old: str, new: str, said: str) -> None:
    problem = _problem(_changed(REFERENCE, old, new))
    assert problem.startswith("entry 1 (") and said in problem


def test_a_mark_with_nothing_in_it_is_refused() -> None:
    head, _, _ = REFERENCE.partition("  mark:")
    assert "the mark is no mapping" in _problem(head + "  mark:\n")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM main.person UNION SELECT * FROM person",
        "WITH x AS (SELECT sk FROM person) SELECT sk FROM x",
    ],
)
def test_a_reference_reads_the_tables_of_its_model(sql: str) -> None:
    (case,), problems = reader.read(_changed(REFERENCE, SQL, f'"{sql}"'))
    assert not problems
    assert case.reference == sql


def test_a_pair_names_an_engine() -> None:
    head, _, _ = PAIR.partition("  outcomes:")
    assert "outcomes names no engine" in _problem(head + "  outcomes: {}\n")


@pytest.mark.parametrize(
    "text", ["", "a: 1\n", "- [\n", "[]\n", pytest.param("[" * 3000, id="deep")]
)
def test_a_file_that_is_no_list_of_cases(text: str) -> None:
    assert _problem(text).startswith("the file ")


def _with(sql: str) -> str:
    return _changed(QUERY, QUERY_SQL, "|-\n    " + sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'a;b' AS x -- one; statement",
        "SELECT 1 UNION ALL SELECT 2",
        "VALUES (NULL, NULL)",
        "WITH t AS (SELECT 1 AS a), u AS (SELECT a FROM t) SELECT * FROM u, t",
        "WITH t AS (VALUES (1)) SELECT * FROM t UNION ALL SELECT * FROM t",
        "WITH t AS (SELECT 1 AS a) SELECT 1 WHERE EXISTS (SELECT * FROM t)",
        "WITH RECURSIVE t AS (SELECT 1 AS a UNION ALL SELECT a + 1 FROM t WHERE a < 3) "
        "SELECT * FROM t",
        "SELECT * FROM (VALUES (1), (2)) AS t(a) WHERE a IN (1, 2)",
        "WITH RECURSIVE u AS (SELECT 1 AS a), t AS (SELECT a FROM u) SELECT * FROM t",
        "WITH RECURSIVE t AS (SELECT 1 AS a UNION (WITH u AS (SELECT a FROM t WHERE a < 3) "
        "SELECT a + 1 FROM u)) SELECT * FROM t",
        "SELECT * FROM UNNEST([1, 2]) AS t(a)",
        "SELECT * FROM (SELECT [1] AS a) AS s, LATERAL UNNEST(s.a) AS t",
        'SELECT "table" FROM (SELECT 1 AS "table") AS t',
        "SELECT 1 UNION (WITH t AS (SELECT 1 AS a) SELECT * FROM t)",
        "SELECT t.table FROM (SELECT 1 AS table) AS t",
        "SELECT * FROM (SELECT 1 AS a) AS s, LATERAL (SELECT s.a) AS t",
    ],
)
def test_a_statement_that_is_permitted(sql: str) -> None:
    (case,), problems = reader.read(_with(sql))
    assert not problems
    assert case.consumer == sql


@pytest.mark.parametrize(
    ("sql", "said"),
    [
        ("SELECT 1;", "exactly one statement"),
        ("SELECT 1; SELECT 2", "exactly one statement"),
        ("-- nothing", "exactly one statement"),
        ("SELECT (1", "does not parse"),
        ("SELECT 'a", "does not parse"),
        pytest.param("SELECT " + "(" * 3000 + "1" + ")" * 3000, "nested too deep", id="deep"),
        ("CREATE TABLE t (a INTEGER)", "is no SELECT"),
        ("DROP TABLE t", "is no SELECT"),
        ("INSERT INTO t VALUES (1)", "is no SELECT"),
        ("(SELECT 1)", "is no SELECT"),
        ("SELECT 1 INTO t", "writes, defines"),
        ("WITH x AS (INSERT INTO t VALUES (1) RETURNING a) SELECT a FROM x", "writes, defines"),
        ("WITH x AS (DELETE FROM t) SELECT 1", "writes, defines"),
        ("SELECT * FROM pg_class", "reads pg_class"),
        ("SELECT 1 WHERE EXISTS (SELECT * FROM pg_class)", "reads pg_class"),
        ("SELECT 1 IN pg_class", "IN with a name behind it"),
        ("SELECT * FROM 'file.csv'", "reads "),
        ("SELECT * FROM read_text('file.csv')", "reads "),
        ("SELECT * FROM (SELECT 1) AS s, LATERAL read_text('file.csv')", "LATERAL before a name"),
        ("SELECT 1 = ANY(TABLE pg_class)", "the word TABLE"),
        ("SELECT (TABLE /* a */ pg_class /* b */)", "the word TABLE"),
        ("SELECT * FROM (table pg_class) AS t", "the word TABLE"),
        # the name of a CTE, but not the CTE
        ("WITH t AS (SELECT 1) SELECT * FROM s.t", "reads s.t"),
        ("WITH t AS (SELECT * FROM t) SELECT * FROM t", "reads t"),
        ("WITH t AS (SELECT * FROM u), u AS (SELECT 1) SELECT * FROM t", "reads u"),
        # DuckDB can take each of these for a table of the database
        (
            "WITH RECURSIVE t AS (SELECT COUNT(*) FROM u), u AS (SELECT 1) SELECT * FROM t",
            "reads u",
        ),
        (
            "WITH RECURSIVE u AS (SELECT COUNT(*) FROM u) SELECT * FROM u",
            "reads u",
        ),
        (
            "WITH RECURSIVE u AS (SELECT COUNT(*) FROM u UNION ALL SELECT 1) SELECT * FROM u",
            "reads u",
        ),
        (
            "WITH RECURSIVE u AS (SELECT 1 AS a UNION ALL BY NAME SELECT COUNT(*) AS a "
            "FROM u) SELECT * FROM u",
            "reads u",
        ),
        (
            "WITH RECURSIVE u AS (SELECT 1 INTERSECT SELECT COUNT(*) FROM u) SELECT * FROM u",
            "reads u",
        ),
        (
            "WITH u AS (SELECT 1 UNION SELECT COUNT(*) FROM u) SELECT * FROM u",
            "reads u",
        ),
        # the text that runs has no WITH here
        ("SELECT 1 UNION WITH t AS (SELECT 1) SELECT 2 UNION SELECT * FROM t", "reads t"),
        ("WITH pg_class AS (SELECT 1) SELECT 1", "no plain word or a system table"),
        ("WITH SQLITE_MASTER AS (SELECT 1) SELECT 1", "no plain word or a system table"),
        ("WITH duckdb_tables AS (SELECT 1) SELECT 1", "no plain word or a system table"),
        ("WITH pragma_database_list AS (SELECT 1) SELECT 1", "no plain word or a system table"),
        ("WITH dbstat AS (SELECT 1) SELECT 1", "no plain word or a system table"),
        ("WITH json_each AS (SELECT 1) SELECT 1", "no plain word or a system table"),
        ('WITH "x.csv" AS (SELECT 1) SELECT 1', "no plain word or a system table"),
        (
            "WITH RECURSIVE t AS (SELECT COUNT(*) FROM pg_class), pg_class AS (SELECT 1) "
            "SELECT * FROM t",
            "no plain word or a system table",
        ),
        ("SELECT * FROM (WITH t AS (SELECT 1) SELECT * FROM t) AS s, t", "reads t"),
    ],
)
def test_a_statement_that_is_refused(sql: str, said: str) -> None:
    assert said in _problem(_with(sql))


# --- a written result --------------------------------------------------------------------------

ROWS: list[tuple[list[tuple[Any, ...]], str]] = [
    ([], "no rows"),
    ([(None, True, False)], "NULL, true, false"),
    ([(1,), (-20,), (0,)], "1\n-20\n0"),
    ([(Decimal(10**5000),)], "1" + "0" * 5000),
    ([(Decimal("1.50"), Decimal("0E-20"))], "1.50, 0E-20"),
    ([(0.1, 1.0, 1e300, 1e-07)], "0.1, 1.0, 1e+300, 1e-07"),
    ([("1", "NULL", "it's", "a, b\nc", "")], "'1', 'NULL', 'it''s', 'a, b\nc', ''"),
    ([(math.inf, -math.inf)], "inf, -inf"),
]


@pytest.mark.parametrize(("rows", "text"), ROWS)
def test_a_result_is_written_and_read_back(rows: list[tuple[Any, ...]], text: str) -> None:
    assert engines.write(rows) == text
    assert engines.same("duckdb", text, rows)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "1,2",
        "1 ,2",
        "1, ",
        "1\n",
        "1\n2, 3",
        "+1",
        "01",
        "-0",
        ".5",
        "5.",
        "'a",
        "a",
        "Null",
        "1E+131072",
        "1E+999999999999",
    ],
)
def test_a_text_that_is_no_written_result(text: str) -> None:
    with pytest.raises(ValueError):
        engines.read("duckdb", text)


@pytest.mark.parametrize(
    ("text", "rows", "same"),
    [
        # a number is held by its value (D-030)
        ("1", [(1.0,)], True),
        ("1.0000", [(1,)], True),
        ("1", [(True,)], True),
        ("0.3333333333333333", [(Decimal("0.33333333333333333333"),)], True),
        ("333.3333333333333", [(333.3333435058594,)], False),
        # a column of SQLite that mixes the two kinds of number
        ("333.3333333333333\n2", [(2,), (333.3333333333333,)], True),
        # there a whole number keeps its last digit, whichever way it is written
        ("9007199254740993.0\n0.5\n3", [(9007199254740993,), (0.5,), (3,)], True),
        ("9007199254740993.0\n0.5\n3", [(9007199254740992,), (0.5,), (3,)], False),
        ("9007199254740992.0\n0.5", [(9007199254740993,), (0.5,)], False),
        ("1e+300\n1", [(1e300,), (1,)], True),
        ("1e+16\n0.5", [(1e16,), (0.5,)], True),
        ("1e+16\n0.5", [(10**16 + 1,), (0.5,)], False),
        ("nan\n-inf\n1", [(math.nan,), (-math.inf,), (1,)], True),
        ("1" + "0" * 30 + ".0\n0.5", [(1e30,), (0.5,)], True),
        ("1E+30\n0.5", [(1e30,), (0.5,)], True),
        ("1" + "0" * 30 + ".5", [(0.5,)], False),
        # beyond the range of a double, and more digits than a double has
        ("1E+1000\n1", [(0.5,), (1,)], False),
        ("333.33333333333333333\n2", [(333.3333333333333,), (2,)], False),
        # rows are a multiset
        ("2\n1\n1", [(1,), (2,), (1,)], True),
        ("2\n1\n1", [(1,), (2,), (2,)], False),
        ("2, 2", [(2,)], False),
        ("no rows", [(None,)], False),
        ("NULL", [], False),
        # a text is that text only
        ("'1'", [(1,)], False),
        ("1", [("1",)], False),
        ("'NULL'", [(None,)], False),
        ("'a'", [("A",)], False),
    ],
)
def test_a_written_result_against_a_returned_one(
    text: str, rows: list[tuple[Any, ...]], same: bool
) -> None:
    assert engines.same("duckdb", text, rows) is same


def test_an_error_is_held_by_its_code() -> None:
    failed = engines.run("duckdb", "SELECT nothing")
    assert engines.write(failed) == "error BinderException"
    assert engines.same("duckdb", "error BinderException", failed)
    assert not engines.same("duckdb", "error ParserException", failed)
    assert not engines.same("duckdb", "NULL", failed)
    assert not engines.same("duckdb", "error BinderException", [(None,)])


@pytest.mark.parametrize(
    ("engine", "sql"),
    [
        ("sqlite", "SELECT x'61'"),
        ("duckdb", "SELECT DATE '2026-01-01'"),
        ("duckdb", "SELECT INTERVAL 1 DAY"),
        ("duckdb", "SELECT [1]"),
        # the driver gives a bit string as a Python text
        ("duckdb", "SELECT '101'::BIT"),
        ("duckdb", "SELECT union_value(num := 1)"),
    ],
)
def test_a_value_with_no_written_form_stops(engine: str, sql: str) -> None:
    with pytest.raises(engines.NotWritten, match=f"{engine} returns a value"):
        engines.run(engine, sql)


@pytest.mark.parametrize(
    ("value", "column_type"),
    [("$1.00", 790), ("101", 1560), (1, 3802), (True, 114), (None, 114)],
    ids=["money", "bit", "a number in jsonb", "a boolean in json", "a null in json"],
)
def test_a_type_of_postgres_with_no_written_form(value: object, column_type: int) -> None:
    with pytest.raises(engines.NotWritten, match="postgres returns a value"):
        engines._check_type("postgres", value, column_type)


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_a_database_is_named_without_its_folder(engine: str, tmp_path: Path) -> None:
    address, variables = engines.empty_database(engine, tmp_path)
    assert address == f"{engine}:///empty.{engine}"
    assert list(variables.values()) == [f"empty.{engine}"]
    assert [path.name for path in tmp_path.iterdir()] == [f"empty.{engine}"]


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_a_query_reads_a_file_and_does_not_change_it(engine: str, tmp_path: Path) -> None:
    folder = tmp_path / "two words %20 #1"
    folder.mkdir()
    address, variables = engines.database(
        engine, folder, "CREATE TABLE t (a INTEGER); INSERT INTO t VALUES (1), (2)"
    )
    assert address == f"{engine}:///rows.{engine}"
    assert list(variables.values()) == [f"rows.{engine}"]
    assert [path.name for path in folder.iterdir()] == [f"rows.{engine}"]
    assert isinstance(engines.run(engine, "DELETE FROM t", folder), engines.Failed)
    assert engines.run(engine, "SELECT SUM(a) FROM t", folder) == [(3,)]
