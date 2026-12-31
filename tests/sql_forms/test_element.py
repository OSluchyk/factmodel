"""An ``element`` of the shared set of SQL forms: the reader refuses one that could go wrong in
silence, and ``exports.py`` sees the faults that ``reader.py`` names in the file of an export. The
entries here are the test's own; ``test_sql_forms.py`` alone reads the file of the set."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from factmodel.export import Export, dbt, ossie
from factmodel.model.loader import load_model
from tests import engines
from tests.sql_forms import exports, reader
from tests.sql_forms.reader import Case, Check, Element, Exported, Mark, Outcomes

ENTRY = """
- name: one-element
  kind: element
  about: "A sum."
  columns: {a: INTEGER, b: "DECIMAL(18, 2)", c: TEXT}
  rows:
    - ["1", "-2.50", "'it''s'"]
    - ["NULL", "+3", "NULL"]
  measure: {aggregation: sum, expression: "item.a / item.b"}
  default_filters:
    - "item.a > 0 OR item.a IS NULL"
    - "item.c <> '-- no comment'"
  applies: "item.b < 1"
  result: {sqlite: "-0.4", postgres: "-0.4", duckdb: "-0.4"}
  outcome: {sqlite: pass, postgres: pass, duckdb: pass}
  export: {dbt: exported}
  marks:
    - {path: dbt, engine: postgres, gives: "0", reason: "It drops the fraction."}
"""
MEASURE = 'measure: {aggregation: sum, expression: "item.a / item.b"}'
FILTERS = """  default_filters:
    - "item.a > 0 OR item.a IS NULL"
    - "item.c <> '-- no comment'"
"""
APPLIES = 'applies: "item.b < 1"'
MARK = 'gives: "0"'


def _changed(*changes: tuple[str, str]) -> str:
    text = ENTRY
    for old, new in changes:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def _case(*changes: tuple[str, str]) -> Case:
    (case,), problems = reader.read(_changed(*changes))
    assert not problems
    return case


def _element(*changes: tuple[str, str]) -> Element:
    element = _case(*changes).element
    assert element is not None
    return element


BARE = ((FILTERS, ""), (f"  {APPLIES}\n", ""), ("dbt: exported", "dbt: exported, ossie: exported"))


def test_an_entry_becomes_its_statement_and_its_checks() -> None:
    case = _case()
    assert case.consumer == case.reference
    assert case.consumer == (
        "SELECT SUM(item.a / item.b) FROM ("
        "SELECT CAST(1 AS INTEGER) AS id, CAST(1 AS INTEGER) AS a, "
        "CAST(-2.50 AS DECIMAL(18, 2)) AS b, CAST('it''s' AS TEXT) AS c UNION ALL "
        "SELECT CAST(2 AS INTEGER) AS id, CAST(NULL AS INTEGER) AS a, "
        "CAST(+3 AS DECIMAL(18, 2)) AS b, CAST(NULL AS TEXT) AS c) AS item "
        "WHERE (item.a > 0 OR item.a IS NULL) AND (item.c <> '-- no comment') AND (item.b < 1)"
    )
    held = Exported("exported", "-0.4")
    assert case.checks[:2] == (
        Check("render", "sqlite", "-0.4"),
        Check("render", "postgres", "-0.4"),
    )
    assert case.checks[3] == Check("script", "sqlite", Outcomes("pass", "pass"))
    mark = Mark(Exported("exported", "0"), "It drops the fraction.")
    assert case.checks[6:] == (Check("dbt", "postgres", held, mark), Check("dbt", "duckdb", held))


def test_an_element_with_no_filter_goes_through_both_exports() -> None:
    case = _case(*BARE)
    assert [(c.path, c.engine) for c in case.checks[6:]] == [
        ("dbt", "postgres"),
        ("dbt", "duckdb"),
        ("ossie", "sqlite"),
        ("ossie", "postgres"),
        ("ossie", "duckdb"),
    ]


def test_a_formula_stands_as_it_is_and_no_measure_counts_the_rows() -> None:
    formula = _case(*BARE, (MEASURE, 'formula: "SUM(item.a) / 2"'))
    assert formula.consumer.startswith("SELECT SUM(item.a) / 2 FROM (")
    count = _case(*BARE, (f"  {MEASURE}\n", ""))
    assert count.consumer.startswith("SELECT COUNT(item.id) FROM (")


def test_a_named_default_filter_is_one_condition() -> None:
    element = _element((APPLIES, "applies: {default_filter: 2}"))
    assert element.applies == "item.c <> '-- no comment'"
    assert element.conditions == element.filters and len(element.filters) == 2
    assert element.without_named().conditions == ("item.a > 0 OR item.a IS NULL",)
    named = _element()
    assert len(named.conditions) == 3
    assert named.without_named().conditions == named.filters


@pytest.mark.parametrize(
    "literal", [".5", "-.5", "1.", "+1.", "1.e2", "-.5E-1", "1.5e+2", "- 5", "NULL", "null", "''"]
)
def test_a_value_of_a_row_that_is_taken(literal: str) -> None:
    element = _element((ROW, f"""["1", "{literal}", "NULL"]"""))
    assert element.rows[0][1] == literal


@pytest.mark.parametrize(
    "kind", ["DECIMAL", "DECIMAL(7)", "DECIMAL(7,3)", "DECIMAL( 7 , 3 )", "DECIMAL (7, 3)"]
)
def test_a_type_that_is_taken(kind: str) -> None:
    assert _element(("DECIMAL(18, 2)", kind)).columns[1] == ("b", kind)


def _refused(*changes: tuple[str, str]) -> str:
    cases, problems = reader.read(_changed(*changes))
    assert not cases
    (problem,) = problems
    assert problem.startswith("entry 1 (one-element)")
    return problem


EXPRESSION = '"item.a / item.b"'
ROW = """["1", "-2.50", "'it''s'"]"""


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        (MEASURE, f"{MEASURE}\n  sql: 'SELECT 1'", "unknown key sql"),
        ("{a: INTEGER", "{id: INTEGER", "the column 'id'"),
        ("{a: INTEGER", "{seen_on: INTEGER", "the column 'seen_on'"),
        ("{a: INTEGER", "{A: INTEGER", "the column 'A'"),
        ("{a: INTEGER", "{_a: INTEGER", "the column '_a'"),
        ("{a: INTEGER", "{b: INTEGER", "a key stands twice"),
        ("{a: INTEGER", "{sqlform_a: INTEGER", "starts the ids of the test"),
        ("a: INTEGER", "a: DATE", "the type of a is 'DATE'"),
        ("a: INTEGER", "a: INTEGER) AS x, CAST(1 AS INTEGER", "the type of a"),
        ("DECIMAL(18, 2)", "DECIMAL(18, x)", "the type of b"),
        (f"\n    - {ROW}\n", " []\n    #", "it has no row"),
        (ROW, '["1", "2"]', "row 1 has 2 values for 3 columns"),
        (ROW, '["1", "2", "3", "4"]', "row 1 has 4 values for 3 columns"),
        (ROW, '"1, 2, 3"', "row 1 is no list"),
        ('["1", ', "[29, ", "write it in quotes or as a block"),
        ('["1", ', "[null, ", "write it in quotes or as a block"),
        ('["1", ', '["1 + 1", ', "row 1 has '1 + 1'"),
        ('["1", ', "[\"'a' || 'b'\", ", "row 1 has"),
        ('["1", ', '["--1", ', "row 1 has '--1'"),
        ('["1", ', '[".", ', "row 1 has '.'"),
        ('["1", ', '["-.e1", ', "row 1 has '-.e1'"),
        ('["1", ', '["1.2.3", ', "row 1 has '1.2.3'"),
        ('["1", ', '["1e", ', "row 1 has '1e'"),
        ('["1", ', "[\"'sqlform_value'\", ", "starts the ids of the test"),
        (MEASURE, f"{MEASURE}\n  formula: 'SUM(item.a)'", "a measure and a formula"),
        ("aggregation: sum", "aggregation: count_distinct", "the aggregation is 'count_distinct'"),
        ("aggregation: sum", "aggregation: none", "the aggregation is 'none'"),
        (EXPRESSION, "item.a", "write it in quotes or as a block"),
        (EXPRESSION, '"item.a +"', "does not parse"),
        (EXPRESSION, '"item.a, item.b"', "does not parse"),
        (EXPRESSION, '"item.a) + (item.b"', "does not parse"),
        (EXPRESSION, '""', "is empty or has a comment"),
        (EXPRESSION, '"item.a; item.b"', "is not one expression"),
        (EXPRESSION, '"item.a;"', "is not one expression"),
        (EXPRESSION, '"item.a AS x"', "is not one expression"),
        (EXPRESSION, '"SELECT item.a"', "is not one expression"),
        (EXPRESSION, '"(SELECT item.a)"', "is not one expression"),
        (EXPRESSION, '"item.a -- b"', "has a comment"),
        (EXPRESSION, '"item.a /* b */"', "has a comment"),
        (EXPRESSION, '"/* b */ item.a"', "has a comment"),
        (EXPRESSION, '"other.a"', "reads other.a"),
        (EXPRESSION, '"x.item.a"', "reads x.item.a"),
        (EXPRESSION, '"a"', "reads a,"),
        (EXPRESSION, '"item.z"', "reads item.z"),
        (EXPRESSION, '"item.seen_on"', "reads item.seen_on"),
        (EXPRESSION, '"item.*"', "reads item.*"),
        (EXPRESSION, '"1 / 2"', "reads no field"),
        (EXPRESSION, "\"item.a || 'SQLFORM_'\"", "starts the ids of the test"),
        ('"item.b < 1"', '"item.b < 1 -- c"', "applies is empty or has a comment"),
        ('"item.b < 1"', '"item.b IN (SELECT a FROM pg_class)"', "reads a,"),
        ('"item.b < 1"', '"item.b IN (SELECT 1 FROM pg_class)"', "reads pg_class"),
        ('"item.b < 1"', '"item.b IN pg_class"', "reads pg_class"),
        ('"item.b < 1"', "{default_filter: 0}", "is '0', not one of 1, 2"),
        ('"item.b < 1"', "{default_filter: 3}", "is '3', not one of 1, 2"),
        ('"item.b < 1"', "{filter: 1}", "applies lacks default_filter"),
        ('"item.a > 0 OR item.a IS NULL"', '"a > 0"', "default filter 1 reads a,"),
        (FILTERS, '  default_filters: "item.a > 0"\n', "default_filters is no list"),
        ('sqlite: "-0.4", ', "", "result lacks sqlite"),
        ("{sqlite: pass, ", "{", "outcome lacks sqlite"),
        ("{dbt: exported}", "{}", "export lacks dbt"),
        ("dbt: exported", "dbt: written", "export.dbt is 'written'"),
        ("dbt: exported", "dbt: exported, ossie: exported", "unknown key ossie"),
        ("path: dbt, engine: postgres", "path: dbt, engine: sqlite", "this case has not"),
        (MARK, 'gives: "-0.40"', "gives what the case holds"),
        (MARK, 'gives: "exported"', "is not a written result"),
        (MARK, "gives: 0", "write it in quotes or as a block"),
        (MARK, 'gives: "not applied, gives x"', "is not a written result"),
    ],
)
def test_an_element_that_is_refused(old: str, new: str, said: str) -> None:
    assert said in _refused((old, new))


def test_an_error_of_python_names_the_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    def parse(*_: Any, **__: Any) -> None:
        raise IndexError("list index out of range")

    monkeypatch.setattr(reader.sqlglot, "parse", parse)
    cases, problems = reader.read(ENTRY)
    assert not cases
    assert problems == [
        "entry 1 (one-element): it does not read: IndexError('list index out of range')"
    ]


def test_a_character_that_yaml_cannot_have() -> None:
    cases, (problem,) = reader.read(_changed(("A sum.", "\\U00110000")))
    assert not cases
    assert problem.startswith("the file does not read: ")


def test_the_states_that_an_element_can_have() -> None:
    no_named = (f"  {APPLIES}\n", "")
    not_applied = ("dbt: exported", "dbt: not applied")
    assert "export.dbt is 'not applied'" in _refused(no_named, not_applied)
    assert "export lacks ossie" in _refused(*BARE[:2])
    ossie_too = ("dbt: exported", "dbt: exported, ossie: not applied")
    assert "export.ossie is 'not applied'" in _refused(*BARE[:2], ossie_too)
    # each says what the case holds
    assert "what the case holds" in _refused(not_applied, (MARK, "gives: not applied"))
    left_out = ("dbt: exported", "dbt: left out")
    assert "what the case holds" in _refused(left_out, (MARK, "gives: left out"))


@pytest.mark.parametrize(
    ("text", "gives"),
    [
        ("left out", Exported("left out")),
        ("not applied", Exported("not applied")),
        ('"not applied, gives 2"', Exported("not applied", "2")),
        *((fault, Exported(fault)) for fault in reader.FAULTS),
    ],
)
def test_what_a_mark_of_an_export_can_give(text: str, gives: Exported) -> None:
    (check,) = [c for c in _case((MARK, f"gives: {text}")).checks if c.mark]
    assert check.mark is not None and check.mark.gives == gives


# --- the file of an export ---------------------------------------------------------------------

COLUMNS = (("a", "INTEGER"), ("b", "INTEGER"))
ROWS = (("1", "2"), ("4", "NULL"), ("6", "3"))
SUM = Element(COLUMNS, ROWS, "sum", "item.a")
FORMULA = Element(COLUMNS, ROWS, "none", "SUM(item.a) + MAX(item.b) + LENGTH('sqlform_part_1')")
FILTERED = Element(COLUMNS, ROWS, "sum", "item.a", ("item.b > 1",))
NAMED = Element(COLUMNS, ROWS, "sum", "item.a", ("item.b > 1",), "item.a > 1")
WITHOUT = "{{ Dimension('item__item_b') }} > 1"  # the filter of NAMED without its predicate
NOTE = "metric sqlform_value: the predicate of sqlform_named is not applied, because of a reason"
Change = Callable[[Any, list[str]], None]


def _given(
    element: Element, target: str, change: Change, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> str:
    """What the check sees on DuckDB when the export writes a file that ``change`` has edited."""
    module: Any = {"dbt": dbt, "ossie": ossie}[target]
    real = module.export

    def export(*given: Any) -> Export:
        out: Export = real(*given)
        ((name, text),) = out.files.items()
        document = YAML(typ="safe", pure=True).load(text)
        change(document, out.warnings)
        out.files[name] = exports.yaml_of(document)
        return out

    monkeypatch.setattr(module, "export", export)
    return str(exports.BY_TARGET[target](element, "duckdb", folder))


def _metric(document: Any) -> Any:
    (metric,) = [m for m in document["metrics"] if m["label"] == "sqlform_value"]
    return metric


def _measure(document: Any) -> Any:
    return document["semantic_models"][0]["measures"][0]


def _nothing(document: Any, notes: list[str]) -> None:
    pass


def _no_metric(document: Any, notes: list[str]) -> None:
    document["metrics"] = []


def _no_metric_with_a_note(document: Any, notes: list[str]) -> None:
    document["metrics"] = []
    notes.append("measure sqlform_value: not exported: why")


def _note_of_another(document: Any, notes: list[str]) -> None:
    document["metrics"] = []
    notes.append("measure sqlform_value_2: not exported: why")


def _entity_in_the_measure(document: Any, notes: list[str]) -> None:
    _measure(document)["expr"] = "item.a"


def _other_aggregate(document: Any, notes: list[str]) -> None:
    _measure(document)["agg"] = "max"


def _no_dimensions(document: Any, notes: list[str]) -> None:
    document["semantic_models"][0]["dimensions"] = []


def _bare_filter(document: Any, notes: list[str]) -> None:
    _metric(document)["filter"] = "b > 1"


def _no_filter(document: Any, notes: list[str]) -> None:
    del _metric(document)["filter"]


def _template(document: Any, notes: list[str]) -> None:
    _metric(document)["filter"] += " AND 'x' <> '{{ x }}'"


def _no_measure(document: Any, notes: list[str]) -> None:
    document["semantic_models"][0]["measures"] = []


def _boolean_in_the_measure(document: Any, notes: list[str]) -> None:
    _measure(document)["expr"] = False


def _boolean_in_the_formula(document: Any, notes: list[str]) -> None:
    _metric(document)["type_params"]["expr"] = False


def _boolean_in_a_dimension(document: Any, notes: list[str]) -> None:
    for dimension in document["semantic_models"][0]["dimensions"]:
        dimension["expr"] = False


def _boolean_filter(document: Any, notes: list[str]) -> None:
    _metric(document)["filter"] = False


def _filter_of_the_formula(document: Any, notes: list[str]) -> None:
    _metric(document)["filter"] = WITHOUT


def _filter_of_an_input(document: Any, notes: list[str]) -> None:
    _metric(document)["type_params"]["metrics"][0]["filter"] = WITHOUT


def _note_of_another_concept(document: Any, notes: list[str]) -> None:
    _metric(document)["filter"] = WITHOUT
    notes.append(NOTE.replace("sqlform_named", "sqlform_filter_1"))


def _metric_that_is_not_there(document: Any, notes: list[str]) -> None:
    document["metrics"] = [m for m in document["metrics"] if m["label"] != "sqlform_part_2"]


def _column_in_the_formula(document: Any, notes: list[str]) -> None:
    _metric(document)["type_params"]["expr"] += " + MAX(a)"


def _inputs_named(*names: str, quote: str = "") -> Change:
    """The metrics that the formula reads get these names, in the formula too. Only the first place
    of each is changed there: a second one stands in a literal."""

    def change(document: Any, notes: list[str]) -> None:
        params = _metric(document)["type_params"]
        for one, name in zip(params["metrics"], names, strict=True):
            (metric,) = [m for m in document["metrics"] if m["name"] == one["name"]]
            params["expr"] = params["expr"].replace(one["name"], f"{quote}{name}{quote}", 1)
            one["name"] = metric["name"] = name

    return change


def _twice(part: str) -> Change:
    """The file has another part of the same name before the first one."""

    def change(document: Any, notes: list[str]) -> None:
        (semantic,) = document["semantic_models"]
        parts = document["metrics"] if part == "metrics" else semantic[part]
        other = {"label": "x"} if part == "metrics" else {"expr": "0"}
        parts.insert(0, {**parts[0], **other})

    return change


def _metric_behind_a_table(document: Any, notes: list[str]) -> None:
    params = _metric(document)["type_params"]
    params["expr"] = "src." + params["expr"]


def _cumulative_input(document: Any, notes: list[str]) -> None:
    document["metrics"][0]["type"] = "cumulative"


def _one_filter_of_two(document: Any, notes: list[str]) -> None:
    document["metrics"][0]["filter"] = WITHOUT


def _dropped_with_no_note(document: Any, notes: list[str]) -> None:
    _metric(document)["filter"] = WITHOUT


def _not_applied(document: Any, notes: list[str]) -> None:
    if _metric(document)["filter"] != WITHOUT:  # the export of the element with its predicate
        _metric(document)["filter"] = WITHOUT
        notes.append(NOTE)


def _not_applied_with_the_note(note: str) -> Change:
    def change(document: Any, notes: list[str]) -> None:
        if _metric(document)["filter"] != WITHOUT:
            _metric(document)["filter"] = WITHOUT
            notes.append(note)

    return change


def _not_applied_with_another_filter(document: Any, notes: list[str]) -> None:
    if _metric(document)["filter"] != WITHOUT:
        _metric(document)["filter"] = WITHOUT.replace("1", "2")
        notes.append(NOTE)


def _not_applied_with_another_measure(document: Any, notes: list[str]) -> None:
    if _metric(document)["filter"] != WITHOUT:
        _not_applied(document, notes)
        _measure(document)["expr"] = "a * 2"


@pytest.mark.parametrize(
    ("element", "change", "given"),
    [
        (SUM, _nothing, "11"),
        (FORMULA, _nothing, "28"),
        (FILTERED, _nothing, "7"),
        (NAMED, _nothing, "6"),
        (SUM, _no_metric, reader.NO_NOTE),
        (SUM, _note_of_another, reader.NO_NOTE),
        (SUM, _no_metric_with_a_note, "left out"),
        (SUM, _entity_in_the_measure, "error BinderException"),
        (SUM, _other_aggregate, "6"),
        (SUM, _no_measure, reader.UNKNOWN_MEASURE),
        (SUM, _boolean_in_the_measure, reader.NOT_TEXT),
        (FORMULA, _boolean_in_the_formula, reader.NOT_TEXT),
        (FILTERED, _boolean_in_a_dimension, reader.NOT_TEXT),
        (FILTERED, _boolean_filter, reader.NOT_TEXT),
        (FORMULA, _filter_of_the_formula, reader.TWO_FILTERS),
        (FORMULA, _filter_of_an_input, reader.TWO_FILTERS),
        (NAMED, _note_of_another_concept, "7"),
        (FILTERED, _no_dimensions, reader.UNKNOWN_DIMENSION),
        (FILTERED, _bare_filter, reader.NO_DIMENSION),
        (FILTERED, _no_filter, reader.NO_DIMENSION),
        (FILTERED, _template, reader.TEMPLATE_MARK),
        (FORMULA, _metric_that_is_not_there, reader.UNKNOWN_METRIC),
        (FORMULA, _column_in_the_formula, reader.UNKNOWN_METRIC),
        (FORMULA, _inputs_named("number", "b"), "28"),
        (FORMULA, _inputs_named("number", "b", quote='"'), "28"),
        (replace(FORMULA, filters=("item.b > 2",)), _nothing, "23"),
        (FORMULA, _metric_behind_a_table, reader.UNKNOWN_METRIC),
        (FORMULA, _twice("metrics"), reader.ONE_NAME),
        (SUM, _twice("measures"), reader.ONE_NAME),
        (FILTERED, _twice("dimensions"), reader.ONE_NAME),
        (FORMULA, _one_filter_of_two, reader.TWO_FILTERS),
        (NAMED, _dropped_with_no_note, "7"),
        (NAMED, _not_applied, "not applied"),
        (NAMED, _not_applied_with_the_note(f"measure a: b\n{NOTE}"), "not applied"),
        (NAMED, _not_applied_with_the_note(NOTE.replace("_named", "_named_2")), "7"),
        (NAMED, _not_applied_with_the_note(NOTE.replace("sqlform_n", "x_sqlform_n")), "7"),
        (NAMED, _not_applied_with_the_note(NOTE.replace("sqlform_n", "x.sqlform_n")), "7"),
        (NAMED, _not_applied_with_the_note(NOTE.replace("_named", "_named.x")), "7"),
        (NAMED, _not_applied_with_the_note(NOTE.replace("_named", "_named-2")), "7"),
        (NAMED, _not_applied_with_the_note(NOTE.replace(" is not", "\nis not")), "7"),
        (NAMED, _not_applied_with_the_note(NOTE.replace("is not", "is\nnot")), "7"),
        (NAMED, _not_applied_with_another_filter, reader.ANOTHER_FILTER),
        (NAMED, _not_applied_with_another_measure, "not applied, gives 14"),
    ],
)
def test_what_the_check_of_dbt_sees(
    element: Element, change: Change, given: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _given(element, "dbt", change, tmp_path, monkeypatch) == given


def _second_dialect(document: Any, notes: list[str]) -> None:
    texts = document["semantic_model"][0]["metrics"][0]["expression"]["dialects"]
    texts.append({"dialect": "SNOWFLAKE", "expression": "1"})


def _another_dialect(document: Any, notes: list[str]) -> None:
    metric = document["semantic_model"][0]["metrics"][0]
    metric["expression"]["dialects"][0]["dialect"] = "SNOWFLAKE"


def _boolean_in_the_text(document: Any, notes: list[str]) -> None:
    metric = document["semantic_model"][0]["metrics"][0]
    metric["expression"]["dialects"][0]["expression"] = False


def _no_ossie_metric(document: Any, notes: list[str]) -> None:
    document["semantic_model"][0]["metrics"] = []


def _no_ossie_metric_with_a_note(document: Any, notes: list[str]) -> None:
    _no_ossie_metric(document, notes)
    notes.append("metric sqlform_value: not exported: why")


@pytest.mark.parametrize(
    ("element", "change", "given"),
    [
        (SUM, _nothing, "11"),
        (FORMULA, _nothing, "28"),
        (SUM, _second_dialect, reader.OTHER_DIALECTS),
        (SUM, _another_dialect, reader.OTHER_DIALECTS),
        (SUM, _boolean_in_the_text, reader.NOT_TEXT),
        (SUM, _no_ossie_metric, reader.NO_NOTE),
        (SUM, _no_ossie_metric_with_a_note, "left out"),
    ],
)
def test_what_the_check_of_ossie_sees(
    element: Element, change: Change, given: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _given(element, "ossie", change, tmp_path, monkeypatch) == given


@pytest.mark.parametrize("quote", ["", '"'])
@pytest.mark.parametrize("formula", ["{}", "{} + 1", "1 + {}", "({} * 2)"])
@pytest.mark.parametrize(
    "name",
    ["number", "comment", "if", "show", "interval", "current_date", "current_user", "null"],
)
def test_a_metric_with_the_name_of_a_column(
    name: str, formula: str, quote: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The measure is wrong, 0 in place of the column, and the column must not stand in for it."""

    def change(document: Any, notes: list[str]) -> None:
        _inputs_named(name)(document, notes)
        _metric(document)["type_params"]["expr"] = formula.format(f"{quote}{name}{quote}")
        _measure(document)["expr"] = "0"

    element = Element((("a", "INTEGER"), (name, "INTEGER")), (("1", "5"),), "none", "SUM(item.a)")
    given = _given(element, "dbt", change, tmp_path, monkeypatch)
    assert given == str({"{}": 0, "({} * 2)": 0}.get(formula, 1))


@pytest.mark.parametrize(
    "formula",
    [
        "current_date",
        "MAX(current_user)",
        "interval + 1",
        "MAX(COLUMNS('b'))",
        "COUNT(*)",
        "COUNT(1)",
        "COUNT_STAR()",
        "b",
    ],
)
def test_a_formula_that_reads_the_rows(
    formula: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def change(document: Any, notes: list[str]) -> None:
        _metric(document)["type_params"]["expr"] = formula

    names = ("a", "b", "interval", "current_date", "current_user")
    columns = tuple((name, "INTEGER") for name in names)
    element = Element(columns, (("1", "5", "5", "5", "5"),) * 2, "none", "MAX(item.a)")
    assert _given(element, "dbt", change, tmp_path, monkeypatch) == reader.UNKNOWN_METRIC


def _runs(monkeypatch: pytest.MonkeyPatch, *results: engines.Result) -> list[str]:
    """The statements that the engine gets; it gives these results in turn."""
    ran: list[str] = []
    turn = iter(results)

    def run(engine: str, sql: str) -> engines.Result:
        ran.append(sql)
        return next(turn)

    monkeypatch.setattr(engines, "run", run)
    return ran


FAILS, FAILS_TOO = engines.Failed("ConversionException"), engines.Failed("BinderException")


DATED = Element((("a", "INTEGER"), ("current_date", "INTEGER")), (("1", "2"),))


def test_a_formula_over_its_metrics_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The metrics stand in the order of the formula, and one that it does not read is left out."""
    calls = {"x": "SUM(a)", "y": "MAX(a)", "z": "MIN(a)"}
    found = exports._DbtText("", "z + x * z", calls, None, "a > 1")
    ran = _runs(monkeypatch, [(1,)], [(1,)])
    assert exports._run_dbt("duckdb", SUM, found) == [(1,)]
    start = "SELECT sqlform_2 + sqlform_0 * sqlform_2 FROM (SELECT MIN(a) AS sqlform_2, "
    assert ran[1].startswith(f"{start}SUM(a) AS sqlform_0 FROM (")
    assert ran[1].endswith(") AS src WHERE a > 1) AS src")
    ran = _runs(monkeypatch, [(1,)], [(1,)])
    exports._run_dbt("duckdb", SUM, replace(found, formula="COUNT(*)"))
    assert ran[1].startswith("SELECT COUNT(*) FROM (SELECT COUNT(*) AS sqlform_none FROM (")


@pytest.mark.parametrize(
    ("over_rows", "alone"),
    [([(1,)], [(2,)]), ([(1,)], FAILS), (FAILS, FAILS_TOO), (FAILS, [(1,)])],
)
def test_another_result_over_the_metrics_alone(
    over_rows: engines.Result, alone: engines.Result, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = exports._DbtText("", "x + current_date", {"x": "SUM(a)"}, None, None)
    _runs(monkeypatch, over_rows, alone)
    with pytest.raises(exports._Fault):
        exports._run_dbt("duckdb", DATED, found)


def test_an_error_of_a_formula_that_names_no_column(monkeypatch: pytest.MonkeyPatch) -> None:
    """Here ``a`` is a metric. Two faults, one of them in a metric, can fail in two ways."""
    ran = _runs(monkeypatch, FAILS)
    found = exports._DbtText("", "f(a) * 2 + y", {"a": "SUM(a)", "y": "SUM(g(a))"}, None, None)
    assert exports._run_dbt("duckdb", SUM, found) == FAILS
    assert len(ran) == 1


@pytest.mark.parametrize(
    ("formula", "names"),
    [
        ("x * 2 + y", False),
        ("a.b(x) || 'b'", False),
        ("b(x) + id(y)", False),
        ("x + B", True),
        ('x + "b"', True),
        ("id::TEXT", True),
        ("x / COUNT( *)", True),
        ("MAX(COLUMNS('^c'))", True),
    ],
)
def test_a_formula_that_names_a_column(formula: str, names: bool) -> None:
    assert exports._names_a_column(SUM, formula) is names


@pytest.mark.parametrize(
    ("formula", "text"),
    [
        ("day + \"day\" + 'day' + DAY", "SUM(x) + SUM(x) + 'day' + SUM(x)"),
        ("CAST(day AS day) + day::day", "CAST(SUM(x) AS day) + SUM(x)::day"),
        ("day(day) /* day */ + 1 -- day", "day(SUM(x)) /* day */ + 1 -- day"),
        ('"select" + 1', "MAX(z) + 1"),
        ("DATEDIFF(day, year, day)", "DATEDIFF(SUM(x), MIN(y), SUM(x))"),
        ("'\u00e9\U0001f600'\r\n|| day", "'\u00e9\U0001f600'\r\n|| SUM(x)"),
    ],
)
def test_only_a_metric_is_replaced(formula: str, text: str) -> None:
    calls = {"day": "SUM(x)", "year": "MIN(y)", "select": "MAX(z)"}
    assert exports._over_calls(formula, calls) == text


@pytest.mark.parametrize("formula", ["month + day", '"Day"', "day.x", "x.day", "comment"])
def test_a_formula_that_reads_no_metric_of_the_file(formula: str) -> None:
    with pytest.raises(exports._Fault, match="reads more than metrics"):
        exports._over_calls(formula, {"day": "SUM(x)"})


def _alias(document: Any, notes: list[str]) -> None:
    _metric(document)["type_params"]["metrics"][0]["alias"] = "x"


def _offset(document: Any, notes: list[str]) -> None:
    _metric(document)["type_params"]["metrics"][0]["offset_window"] = "1 day"


def _non_additive(document: Any, notes: list[str]) -> None:
    _measure(document)["non_additive_dimension"] = {"name": "x"}


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_cumulative_input, "cumulative"),
        (_alias, "alias"),
        (_offset, "offset_window"),
        (_non_additive, "non_additive_dimension"),
    ],
)
def test_what_the_text_would_not_show_is_no_result(
    change: Change, said: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(AssertionError, match=said):
        _given(FORMULA, "dbt", change, tmp_path, monkeypatch)


@pytest.mark.parametrize("target", ["dbt", "ossie"])
def test_an_export_that_ends_with_an_error(
    target: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(document: Any, notes: list[str]) -> None:
        raise KeyError("a")

    given = _given(SUM, target, fails, tmp_path, monkeypatch)
    assert given == f"{reader.EXPORT_FAILS}: KeyError('a')"


def test_the_export_without_the_named_predicate_ends_with_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(document: Any, notes: list[str]) -> None:
        if _metric(document)["filter"] == WITHOUT:
            raise KeyError("a")
        _not_applied(document, notes)

    given = _given(NAMED, "dbt", fails, tmp_path, monkeypatch)
    assert given == f"{reader.EXPORT_FAILS}: without the named predicate: KeyError('a')"


@pytest.mark.parametrize(
    ("formula", "helpers"),
    [
        ("SUM(item.a) / Count(item.b)", [("sum", "item.a"), ("count", "item.b")]),
        ("SUM(item.a) / SUM(item.a)", [("sum", "item.a"), ("sum", "item.a")]),
        ('COUNT(ALL item.a) + "SUM"(item.a)', [("count", "item.a"), ("sum", "item.a")]),
        ("MAX(item.a * 2 + 1) - 1", [("max", "item.a * 2 + 1")]),
        ("COUNT(*) + SUM(1)", []),
        ("SUM(item.a) / COUNT()", [("sum", "item.a")]),
        ("COUNT(DISTINCT item.a DIV item.b) + MAX(item.a, item.b)", []),
        ("SUM(item.a) DIV 8", [("sum", "item.a")]),
        ("IF(SUM(item.a::INT) > 5, 1, 0)", [("sum", "CAST(item.a AS INT)")]),
        ("MAX(SUBSTR(item.c, 2))", [("max", "SUBSTRING(item.c, 2)")]),
        ("item.sum(item.a) + 'SUM(item.a)'", []),
    ],
)
def test_the_measures_beside_a_formula(formula: str, helpers: list[tuple[str, str]]) -> None:
    assert reader.helpers_of(formula) == helpers


@pytest.mark.parametrize(
    "formula",
    [
        "SUM(item.a DIV item.b) * 1",
        "SUM(IF(item.a > 5, item.a, 0)) + SUM(item.b)",
        "MAX(TRIM(BOTH 'x' FROM item.c)) || 'z'",
        "SUM(item.a DIV item.b) / COUNT(*)",
        "SUM(item.a ORDER BY item.b) * 1",
    ],
)
def test_a_formula_whose_measures_would_hold_another_expression(formula: str) -> None:
    quoted = "'" + formula.replace("'", "''") + "'"
    assert "does not read back as the same" in _refused(*BARE, (MEASURE, f"formula: {quoted}"))


def test_such_an_expression_can_stand_outside_the_formula() -> None:
    div = ("item.a / item.b", "item.a DIV item.b")
    assert _element(*BARE, div).expression == "item.a DIV item.b"
    assert _element(('"item.b < 1"', '"item.a DIV item.b < 1"')).applies == "item.a DIV item.b < 1"


@pytest.mark.parametrize(
    "formula",
    [
        "SUM(item.a) FILTER (WHERE item.b > 1)",
        "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY item.a)",
        "MAX(item.a) IGNORE NULLS",
        "MAX(item.c) AT TIME ZONE 'UTC'",
        "MAX(item.a) RESPECT NULLS",
        "INTERVAL item.a DAY",
        '"item"."a"',
    ],
)
def test_one_expression_that_is_taken(formula: str) -> None:
    changed = _case(*BARE, (MEASURE, f"formula: '{formula.replace(chr(39), chr(39) * 2)}'"))
    assert changed.element is not None and changed.element.expression == formula


def test_the_file_is_read_as_dbt_reads_it() -> None:
    export = Export(files={"a.yml": "expr: no\n"})
    assert exports._document(export, "a.yml") == {"expr": False}


def test_a_result_is_held_by_its_value() -> None:
    given = exports.Given("exported", [(7.0,)])
    assert given.is_as("duckdb", Exported("exported", "7"))
    assert not given.is_as("duckdb", Exported("exported", "8"))
    assert not given.is_as("duckdb", Exported("not applied", "7"))
    assert not given.is_as("duckdb", Exported("left out"))
    assert exports.Given("left out").is_as("duckdb", Exported("left out"))


def test_the_model_holds_the_text_of_the_case(tmp_path: Path) -> None:
    text = "item.c <> 'a\t\\ \u00e9\U0001f600 # : ''x'''"
    element = Element((("c", "TEXT"),), (("'x'",),), filters=(text,))
    exports._write_model(tmp_path, element)
    layer = load_model(tmp_path).layers["forms"]
    assert layer.concepts is not None and layer.concepts[0].predicate == text
