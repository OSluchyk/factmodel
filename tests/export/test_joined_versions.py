"""The version of a person that a visit finds by its day, in the dbt export (D-069, #17).

MetricFlow makes a join of one field with one field. Any other join that picks the rows of an
entity is made in a dbt model that the export writes, and the tests run its text: ``_ask`` joins
two semantic models as MetricFlow does. The tables are those of ``test_roles_of_an_entity``.
"""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel.core import roles
from factmodel.export import Export, ExportError, dbt
from factmodel.model import joins
from factmodel.model.loader import Model, load_model
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _link
from tests.export.test_roles import (
    STORED,
    _ask,
    _ends,
    _models,
    _parses,
    _rows_of,
    record,
    visits,
)
from tests.gate.test_roles_of_an_entity import AT, TO_AT, TO_NOW, VISITS
from tests.gate.test_rows_picked_by_a_join import (
    AS_OF,
    LAYER,
    OF_THE_DAY,
    PERSON,
    RANGE,
    VISIT,
    _change,
    _write,
    url,
)

__all__ = ["url"]  # a fixture

PICKED = {k: v for k, v in AT.items() if k != "role"}
BY_STATE = [{"id": "state", "meaning": "The state.", "field": "person.state"}]
KNOWN = {"duplicate_keys": 1, "reason": "Known."}
COUNTS = {"max_fan_out": 1, "rows_read": 4, "repeated_rows": 0}
THE_JOIN = """\
select "visit"."id" as key_of_visit, "person_at_visit".*
from {{ ref('visit') }} "visit"
join {{ ref('person') }} "person_at_visit"
  on "visit"."person_id" = "person_at_visit"."person_id" \
AND "visit"."day" >= "person_at_visit"."valid_from" \
AND ("person_at_visit"."valid_to" IS NULL OR "visit"."day" < "person_at_visit"."valid_to")
"""
FOREIGN = (
    "entity person_at_visit: key_of_visit has type foreign on purpose, not primary or unique: {}. "
    "MetricFlow refuses a query that reads another field of person_at_visit through visit; for "
    "that, {} and export again"
).format


def _measured(model: Model, key: str = "visit", join: str = "to-version", **counts: int) -> Model:
    """The model with a result of both probes the key of a dbt model needs."""
    record(model.root, f"key-duplicates-{key}", {"duplicate_keys": 0, "rows_read": 4})
    record(model.root, f"fan-out-{key}-{join}", COUNTS | counts)
    return load_model(model.root)


def _with_join(join: str, cardinality: str = "many_to_one") -> Any:
    """An edit of ``visit`` that writes the join to the version of the day another way."""

    def edit(data: dict[str, Any]) -> None:
        data["relationships"][0] |= {"join": join, "cardinality": cardinality}

    return edit


def _key_with_braces(data: dict[str, Any]) -> None:
    data["fields"].append(data["fields"][0] | {"name": "{{n}}"})
    data["keys"]["primary"] = ["{{n}}"]


def _by_state(data: dict[str, Any]) -> None:
    data["concepts"] = BY_STATE


def _why(result: Export) -> str:
    (why,) = result.left_out
    return why.partition(": not exported")[2]


def test_the_version_of_the_day_is_joined_in_a_dbt_model(tmp_path: Path, url: str) -> None:
    model = _measured(visits(tmp_path, joins=[TO_AT, TO_NOW]))
    result = dbt.export(model, "visits")
    assert result.left_out == []
    assert result.files["person_at_visit.sql"] == THE_JOIN
    assert (
        "entity person_at_visit: read through the dbt model person_at_visit, which keeps the row "
        "that visit.to-version finds for each row of visit; add person_at_visit.sql to the project"
    ) in result.warnings
    assert not [w for w in result.warnings if "foreign" in w]
    ends = _ends(result)
    assert ends["person_at_visit"] == {"person_at_visit": ("primary", "key_of_visit")}
    assert ends["visit"]["person_at_visit"] == ("foreign", "id")
    assert _models(result)["person_at_visit"]["config"]["meta"]["factmodel_role_of"] == "person"
    assert _ask(result, url, "amount", "person_at_visit.state") == OF_THE_DAY
    assert _ask(result, url, "amount", "current_person.state") == [("CA", 1), ("TX", 1110)]
    _parses(result, tmp_path)


def test_a_visit_that_finds_no_version_stays_in_the_total(tmp_path: Path, url: str) -> None:
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        conn.execute("INSERT INTO visit VALUES (5, 9, 9, 1, 5, 7), (6, 1, 1, 1, -4, 50)")
    result = dbt.export(_measured(visits(tmp_path, joins=[TO_AT, TO_NOW])), "visits")
    assert _ask(result, url, "amount", "person_at_visit.state") == [*OF_THE_DAY, (None, 57)]


# --- whether a visit finds one version ----------------------------------------------------------


def test_a_one_to_one_join_picks_the_rows_too(tmp_path: Path, url: str) -> None:
    visit = _with_join(RANGE, "one_to_one")
    result = dbt.export(_measured(visits(tmp_path, joins=[TO_AT, TO_NOW], visit=visit)), "visits")
    assert result.files["person_at_visit.sql"] == THE_JOIN
    assert _ask(result, url, "amount", "person_at_visit.state") == OF_THE_DAY


BY_KEY = "the key_duplicates probe of visit"
BY_JOIN = "the fan_out probe of visit.to-version"


@pytest.mark.parametrize(
    ("held", "missing", "verb"),
    [
        ([], f"{BY_KEY} and {BY_JOIN}", "are"),
        (["fan-out-visit-to-version"], BY_KEY, "is"),
        (["key-duplicates-visit"], BY_JOIN, "is"),
    ],
    ids=["none", "join", "key"],
)
def test_a_join_that_is_not_measured_gives_no_key(
    held: list[str], missing: str, verb: str, tmp_path: Path
) -> None:
    """``many_to_one`` is a statement: two versions of a day would count a visit twice. So would
    two visits of one key, and the ``fan_out`` of the join does not see them. A probe that is
    written and has no result says nothing."""
    model = _measured(visits(tmp_path, joins=[TO_AT, TO_NOW]))
    for probe in {"fan-out-visit-to-version", "key-duplicates-visit"} - {*held}:
        (model.root / f"evidence/probes/{probe}@2026-12-24.yaml").unlink()
    result = dbt.export(load_model(model.root), "visits")
    assert _ends(result)["person_at_visit"] == {"person_at_visit": ("foreign", "key_of_visit")}
    because = f"it may repeat ({missing} {verb} not measured)"
    assert FOREIGN(because, f"take in a result of {missing}") in result.warnings
    assert _models(result)["person_at_visit"]["primary_entity"] == "person_at_visit"
    _parses(result, tmp_path)


def test_a_join_that_finds_two_versions_gives_no_key(tmp_path: Path) -> None:
    model = visits(tmp_path, joins=[TO_AT, TO_NOW])
    result = dbt.export(_measured(model, max_fan_out=2, repeated_rows=1), "visits")
    assert _ends(result)["person_at_visit"] == {"person_at_visit": ("foreign", "key_of_visit")}
    assert (
        FOREIGN(
            "the model knows that it repeats (probe fan-out-visit-to-version measured max_fan_out "
            "2)",
            "write visit.to-version so that it finds one row at most, measure it",
        )
        in result.warnings
    )


def test_a_join_with_rows_known_to_find_two_versions_gives_no_key(tmp_path: Path) -> None:
    """A measurement within the stated number is in range, and the rows repeat."""

    def visit(data: dict[str, Any]) -> None:
        data["relationships"][0]["expected"] = {"repeated_rows": 1, "reason": "Known."}

    model = visits(tmp_path, joins=[TO_AT, TO_NOW], visit=visit)
    result = dbt.export(_measured(model, max_fan_out=2, repeated_rows=1), "visits")
    assert _ends(result)["person_at_visit"] == {"person_at_visit": ("foreign", "key_of_visit")}
    (note,) = [w for w in result.warnings if "foreign on purpose" in w]
    assert "(visit.to-version states expected.repeated_rows: 1)" in note


def test_a_measurement_of_another_join_counts_for_nothing(tmp_path: Path) -> None:
    model = _measured(visits(tmp_path, joins=[TO_AT, TO_NOW]))
    _change(model.root, VISIT, _with_join(RANGE.replace("visit.day <", "visit.day <=")))
    result = dbt.export(load_model(model.root), "visits")
    assert _ends(result)["person_at_visit"] == {"person_at_visit": ("foreign", "key_of_visit")}


def test_a_measurement_of_another_key_counts_for_nothing(tmp_path: Path) -> None:
    model = _measured(visits(tmp_path, joins=[TO_AT, TO_NOW]))
    _change(model.root, VISIT, lambda data: data["keys"].update(primary=["person_id"]))
    result = dbt.export(load_model(model.root), "visits")
    assert _ends(result)["person_at_visit"] == {"person_at_visit": ("foreign", "key_of_visit")}


def test_two_open_versions_say_nothing_about_the_day(tmp_path: Path) -> None:
    """The rule of the entity picks no row here, so its probe has no say over the key."""
    result = dbt.export(_measured(visits(tmp_path, joins=[TO_AT, TO_NOW], ties=1)), "visits")
    assert _ends(result)["person_at_visit"] == {"person_at_visit": ("primary", "key_of_visit")}


# --- the text of the join -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "join",
    [
        "(person.valid_to IS NULL OR person.valid_to > visit.day) AND person.valid_from <= "
        "visit.day AND person.person_id = visit.person_id",
        "visit.person_id = person.person_id AND visit.day BETWEEN person.valid_from AND "
        "COALESCE(person.valid_to - 1, 999)",
        "visit.person_id = person.person_id AND visit.person_sk = person.sk",
        "(visit.person_id = person.person_id AND visit.day >= person.valid_from AND visit.day < "
        "person.valid_to) OR (visit.person_id = person.person_id AND person.valid_to IS NULL AND "
        "visit.day >= person.valid_from)",
        f"{RANGE} AND visit.amount <> 10 AND person.state <> 'O''Fallon' /* not ten */",
        f"{RANGE} AND person.state <> 'O''Fallon'; -- not this one",
        "visit.person_id = person.person_id AND LOWER(visit.person_sk) = LOWER(person.sk); -- c",
        'visit.person_id = person.person_id AND visit."person_sk" = person."sk"; -- c',
        "visit.person_id = person.person_id AND visit.day / 10 >= person.valid_from / 10 AND "
        "(person.valid_to IS NULL OR visit.day / 10 < person.valid_to / 10)",
    ],
    ids=[
        "turned",
        "between",
        "two fields",
        "or",
        "filters",
        "an ending",
        "a function",
        "quotes",
        "arithmetic",
    ],
)
@pytest.mark.parametrize("item", [AT, PICKED], ids=["role", "no role"])
def test_any_condition_picks_the_rows_it_picks_in_the_source(
    item: dict[str, Any], join: str, tmp_path: Path, url: str
) -> None:
    joins = [TO_AT if "role" in item else AS_OF]
    layer = {} if "role" in item else {"layer": _by_state}
    model = visits(tmp_path, item, joins=joins, visit=_with_join(join), **layer)
    result = dbt.export(_measured(model), "visits")
    assert result.left_out == []
    query = "SELECT person.state, SUM(visit.amount) FROM visit LEFT JOIN person ON {} GROUP BY 1"
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        on = join.partition(";")[0]
        right = sorted(conn.execute(query.format(on)).fetchall(), key=repr)
    name = item.get("role", "person")
    assert _ask(result, url, "amount", f"{name}.state") == right
    assert _ends(result)[name] == {name: ("primary", "key_of_visit")}


def test_a_filter_that_the_layer_applies_leaves_a_function_an_expression(
    tmp_path: Path, url: str
) -> None:
    """The text of the condition that is left, ``LOWER(a.x) = LOWER(b.y)``, looks like the
    equality of two fields."""
    join = "LOWER(visit.person_sk) = LOWER(person.sk) AND visit.amount <> 10; -- c"

    def visit(data: dict[str, Any]) -> None:
        _with_join(join)(data)
        data["keys"]["current_row_rule"] = "amount <> 10"

    def layer(data: dict[str, Any]) -> None:
        item = next(e for e in data["entities"] if e["entity"] == "visit")
        item["current_row_rule"] = "amount <> 10"

    model = visits(tmp_path, AT, joins=[TO_AT], visit=visit, layer=layer)
    result = dbt.export(_measured(model), "visits")
    assert result.left_out == []
    assert not [w for w in result.warnings if "LOWER(" in w]
    assert _ends(result)["person_at_visit"] == {"person_at_visit": ("primary", "key_of_visit")}


def test_the_names_of_the_join_are_quoted(tmp_path: Path) -> None:
    """As in the probe that measured it: a name may be a word of SQL or hold a capital letter."""

    def visit(data: dict[str, Any]) -> None:
        data["fields"].append(data["fields"][0] | {"name": "Order"})
        _with_join(f"{RANGE} AND visit.Order = person.sk")(data)

    result = dbt.export(visits(tmp_path, joins=[TO_AT], visit=visit), "visits")
    assert result.files["person_at_visit.sql"].endswith(
        ' AND "visit"."Order" = "person_at_visit"."sk"\n'
    )


def test_the_join_is_written_for_the_database_of_the_source(tmp_path: Path) -> None:
    model = visits(tmp_path, joins=[TO_AT])
    _change(model.root, "sources/stats-db.yaml", lambda data: data.update(dialect="bigquery"))
    text = dbt.export(load_model(model.root), "visits").files["person_at_visit.sql"]
    assert text == THE_JOIN.replace('"', "`")
    _change(model.root, VISIT, lambda data: data["keys"].update(primary=["person_id", "day"]))
    result = dbt.export(load_model(model.root), "visits")
    assert "cast(`visit`.`person_id` as STRING)" in result.files["person_at_visit.sql"]
    assert "cast(person_id as STRING)" in _ends(result)["visit"]["person_at_visit"][1]


def test_an_id_with_a_hyphen_is_read_as_a_name(tmp_path: Path) -> None:
    both = "old-visit.person_id = person.person_id AND old-visit.person_sk = person.sk"
    old = _entity("old-visit", ["id", "person_id", "person_sk"])
    old["relationships"] = [_link("to-version", "person", both, "many_to_one")]

    def layer(data: dict[str, Any]) -> None:
        item = {"entity": "old-visit", "current_row_rule": None}
        join = {"join": "old-visit.to-version", "to": "person_at_visit"}
        data.update(entities=[item, AT], joins=[join], measures=[], concepts=[])

    model = visits(tmp_path, joins=[TO_AT])
    _write(model.root, "physical/entities/old-visit.yaml", old)
    _change(model.root, LAYER, layer)
    result = dbt.export(load_model(model.root), "visits")
    assert result.files["person_at_visit.sql"] == (
        'select "old-visit"."id" as key_of_old_visit, "person_at_visit".*\n'
        """from {{ ref('old-visit') }} "old-visit"\n"""
        """join {{ ref('person') }} "person_at_visit"\n"""
        '  on "old-visit"."person_id" = "person_at_visit"."person_id" '
        'AND "old-visit"."person_sk" = "person_at_visit"."sk"\n'
    )


def test_a_key_of_several_fields_is_one_value(tmp_path: Path, url: str) -> None:
    def visit(data: dict[str, Any]) -> None:
        data["keys"]["primary"] = ["person_id", "day"]

    result = dbt.export(_measured(visits(tmp_path, joins=[TO_AT, TO_NOW], visit=visit)), "visits")
    one = "replace(cast({} as TEXT), '|', '||') || '|,' || replace(cast({} as TEXT), '|', '||')"
    value = one.format('"visit"."person_id"', '"visit"."day"')
    text = result.files["person_at_visit.sql"]
    assert text.startswith(f"select {value} as key_of_visit, ")
    assert _ends(result)["visit"]["person_at_visit"] == ("foreign", one.format("person_id", "day"))
    assert _ask(result, url, "amount", "person_at_visit.state") == OF_THE_DAY


@pytest.mark.parametrize(
    ("first", "second"),
    [(("a", "b|c"), ("a|b", "c")), (("a|", "b"), ("a", "|b")), (("a|,", "b"), ("a", ",|,b"))],
)
def test_two_keys_of_several_fields_are_never_one_text(
    first: tuple[str, str], second: tuple[str, str], tmp_path: Path, url: str
) -> None:
    """Two visits of one text would each find the version of both."""

    def visit(data: dict[str, Any]) -> None:
        for name in ("site", "no"):
            data["fields"].append(data["fields"][0] | {"name": name, "type": "TEXT"})
        data["keys"]["primary"] = ["site", "no"]

    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        conn.executescript("ALTER TABLE visit ADD site TEXT; ALTER TABLE visit ADD no TEXT")
        conn.execute("UPDATE visit SET site = id, no = id")
        conn.execute("UPDATE visit SET site = ?, no = ? WHERE id = 1", first)
        conn.execute("UPDATE visit SET site = ?, no = ? WHERE id = 2", second)
    result = dbt.export(_measured(visits(tmp_path, joins=[TO_AT, TO_NOW], visit=visit)), "visits")
    assert _ask(result, url, "amount", "person_at_visit.state") == OF_THE_DAY


def test_the_key_takes_no_name_of_a_field(tmp_path: Path) -> None:
    def person(data: dict[str, Any]) -> None:
        data["fields"].append(data["fields"][0] | {"name": "Key_of_visit"})

    result = dbt.export(visits(tmp_path, joins=[TO_AT, TO_NOW], person=person), "visits")
    assert 'select "visit"."id" as key_of_visit_2, "p' in result.files["person_at_visit.sql"]
    assert [*_ends(result)["person_at_visit"].values()] == [("foreign", "key_of_visit_2")]


# --- what the dbt model reads and how it is named -----------------------------------------------


def test_an_entity_with_no_role_gets_a_dbt_model_of_a_free_name(tmp_path: Path, url: str) -> None:
    model = _measured(visits(tmp_path, PICKED, joins=[AS_OF], layer=_by_state))
    result = dbt.export(model, "visits")
    assert set(result.files) == {"visits.yml", "person_at_visit.sql"}
    assert _models(result)["person"]["model"] == "ref('person_at_visit')"
    assert "factmodel_role_of" not in _models(result)["person"]["config"]["meta"]
    assert _ask(result, url, "amount", "person.state") == OF_THE_DAY
    _parses(result, tmp_path / "one")
    _write(model.root, "physical/entities/other.yaml", _entity("person_at_visit", ["id"]))
    result = dbt.export(load_model(model.root), "visits")
    assert set(result.files) == {"visits.yml", "person_at_visit_rows.sql"}
    assert _models(result)["person"]["model"] == "ref('person_at_visit_rows')"


def test_the_join_reads_the_rows_of_the_role_it_comes_from(tmp_path: Path, url: str) -> None:
    """The visits of a layer that reads them by a rule, and the version of the day of each."""

    def visit(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = "amount > 5"

    def layer(data: dict[str, Any]) -> None:
        data["entities"][0] |= {"role": "big_visit", "current_row_rule": "amount > 5"}
        (amount,) = [m for m in data["measures"] if m["id"] == "amount"]
        amount |= {"expression": "big_visit.amount", "time": {"field": "big_visit.day"}}
        amount["time"]["granularity"] = "day"
        amount["grain"]["entity"] = "big_visit"
        data["measures"] = [amount]

    joins = [TO_AT | {"from": "big_visit"}]
    model = _measured(visits(tmp_path, AT, joins=joins, visit=visit, layer=layer))
    result = dbt.export(model, "visits")
    text = result.files["person_at_visit.sql"]
    assert text.startswith('select "big_visit"."id" as key_of_big_visit, "person_at_visit".*\n')
    assert """from {{ ref('big_visit') }} "big_visit"\n""" in text
    keeps = "keeps the row that visit.to-version finds for each row of big_visit; add"
    assert len([note for note in result.warnings if keeps in note]) == 1
    assert _ask(result, url, "amount", "person_at_visit.state") == [("MA", 110), ("TX", 1000)]


@pytest.mark.parametrize("visit_first", [True, False])
@pytest.mark.parametrize("role", [None, "visit_then"])
def test_a_version_found_from_a_version(
    role: str | None, visit_first: bool, tmp_path: Path, url: str
) -> None:
    """A line finds the revision of its visit, and that revision the person of its day. Two lines
    find one revision, so the key of the visit would stand twice in the dbt model of the person."""
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        conn.execute("CREATE TABLE line (no, visit_id, amount, units)")
        conn.execute("INSERT INTO line VALUES (1, 1, 100, 3), (2, 1, 100, 4), (3, 3, 1000, 5)")
    name = role or "visit"
    on = "line.visit_id = visit.id AND line.amount = visit.amount"

    def visit(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = "day > 0"

    def layer(data: dict[str, Any]) -> None:
        item = VISITS | {"rows": "picked_by_join"} | ({"role": role} if role else {})
        both = [item, AT] if visit_first else [AT, item]
        data["entities"] = [*both, {"entity": "line", "current_row_rule": None}]
        (amount,) = [m for m in data["measures"] if m["id"] == "amount"]
        amount |= {"id": "units", "expression": "line.units"}
        amount["grain"] = {"entity": "line", "fields": ["no"]}
        amount["time"] = {"field": "line.no", "granularity": "day"}
        data["measures"] = [amount]

    model = visits(tmp_path, AT, joins=[TO_AT], visit=visit)
    line = _entity("line", ["no", "visit_id", "amount", "units"])
    line["relationships"] = [_link("to-visit", "visit", on, "many_to_one")]
    _write(model.root, "physical/entities/line.yaml", line)
    _change(model.root, LAYER, layer)
    joins = [{"join": "line.to-visit", "to": name}, TO_AT | {"from": name}]
    _change(model.root, LAYER, lambda data: data.update(joins=joins))
    # the key of the visit has no say: the line that found the revision names it
    record(model.root, "key-duplicates-visit", {"duplicate_keys": 1, "rows_read": 4})
    record(model.root, "fan-out-visit-to-version", COUNTS)
    model = _measured(load_model(model.root), "line", "to-visit")
    result = dbt.export(model, "visits")
    assert result.left_out == []
    assert _ends(result)[name] == {
        name: ("primary", "key_of_line"),
        "person_at_visit": ("foreign", "key_of_line"),
    }
    assert [*_ends(result)["person_at_visit"].values()] == [("primary", f"key_of_{name}")]
    text = result.files["person_at_visit.sql"]
    assert text.startswith(f'select "{name}".key_of_line as key_of_{name}, "person_at_visit".*\n')
    file = role or "visit_at_line"
    assert f"from {{{{ ref('{file}') }}}} \"{name}\"\n" in text
    of_visit, of_person = (_rows_of(result, _models(result)[n]) for n in (name, "person_at_visit"))
    query = (
        f"select p.state, sum(l.units) from line l left join {of_visit} v on l.no = v.key_of_line "
        f"left join {of_person} p on v.key_of_line = p.key_of_{name} group by p.state"
    )
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        assert sorted(conn.execute(query).fetchall()) == [("MA", 7), ("TX", 5)]
    own = model.root / "evidence/probes/fan-out-visit-to-version@2026-12-24.yaml"
    held = own.read_text()
    own.unlink()
    result = dbt.export(load_model(model.root), "visits")
    assert _ends(result)[name][name] == ("primary", "key_of_line")
    assert [*_ends(result)["person_at_visit"].values()] == [("foreign", f"key_of_{name}")]
    own.write_text(held)
    (model.root / "evidence/probes/key-duplicates-line@2026-12-24.yaml").unlink()
    result = dbt.export(load_model(model.root), "visits")
    assert _ends(result)[name][name] == ("foreign", "key_of_line")
    assert [*_ends(result)["person_at_visit"].values()] == [("foreign", f"key_of_{name}")]
    said = "(the key_duplicates probe of line is not measured)"
    assert len([note for note in result.warnings if said in note]) == 2


# --- what stays out -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("edits", "why"),
    [
        (
            {"visit": _with_join(RANGE, "one_to_many")},
            "visit.to-version is one_to_many, and a join that picks rows finds one at most",
        ),
        (
            {"visit": lambda d: d["keys"].update(primary=[])},
            "visit.to-version picks its rows, and no key of visit names one row of it",
        ),
        (
            {"visit": lambda d: d["keys"].update(expected=KNOWN)},
            "visit.to-version picks its rows, and no key of visit names one row of it",
        ),
        (
            {"visit": _with_join(f"{RANGE} AND person.state <> '{{{{ x }}}}'")},
            "visit.to-version picks its rows, and dbt would read its braces as Jinja",
        ),
        (
            {"visit": _key_with_braces},
            "visit.to-version picks its rows, and dbt would read its braces as Jinja",
        ),
        (
            {"visit": lambda d: d.pop("source")},
            "visit.to-version picks its rows from another source than that of visit",
        ),
    ],
    ids=["many", "no key", "known", "braces", "braces of the key", "source"],
)
def test_a_join_that_no_dbt_model_can_make_leaves_the_entity_out(
    edits: dict[str, Any], why: str, tmp_path: Path
) -> None:
    result = dbt.export(visits(tmp_path, AT, joins=[TO_AT], **edits), "visits")
    assert _why(result).endswith(f": {why}")
    assert "person_at_visit" not in _models(result)
    assert "person_at_visit.sql" not in result.files


def test_a_key_measured_to_repeat_names_no_row(tmp_path: Path) -> None:
    """Two visits of one key would each find the version of both."""
    model = visits(tmp_path, AT, joins=[TO_AT])
    record(model.root, "key-duplicates-visit", {"duplicate_keys": 0, "rows_read": 4})
    assert dbt.export(load_model(model.root), "visits").left_out == []
    record(model.root, "key-duplicates-visit", {"duplicate_keys": 1, "rows_read": 4})
    assert _why(dbt.export(load_model(model.root), "visits")).endswith(
        ": visit.to-version picks its rows, and no key of visit names one row of it (probe "
        "key-duplicates-visit measured duplicate_keys 1)"
    )


def test_a_layer_with_a_set_of_targets_is_refused(tmp_path: Path) -> None:
    def visit(data: dict[str, Any]) -> None:
        both = {"person": RANGE, "clinic": "visit.clinic_id = clinic.clinic_id"}
        more = {"to": [*both], "discriminator": "day", "join": both}
        data["relationships"][0] |= more

    model = visits(tmp_path, PICKED, joins=[AS_OF], visit=visit, layer=_by_state)
    with pytest.raises(ExportError, match=r"join visit\.to-version does not read: a target set"):
        dbt.export(model, "visits")


def test_a_join_from_an_entity_that_is_left_out_picks_nothing(tmp_path: Path) -> None:
    rule = "ROW_NUMBER() OVER (PARTITION BY id ORDER BY day) = 1"

    def visit(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = rule

    def layer(data: dict[str, Any]) -> None:
        data["entities"][0]["current_row_rule"] = rule

    result = dbt.export(visits(tmp_path, AT, joins=[TO_AT], visit=visit, layer=layer), "visits")
    assert len(result.left_out) == 2
    assert result.left_out[1].endswith(
        ": visit.to-version picks its rows, and visit is not exported"
    )
    assert _models(result) == {}


def test_a_join_from_an_entity_outside_the_layer_picks_nothing(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        data.update(entities=data["entities"][1:], measures=[], concepts=BY_STATE)

    result = dbt.export(visits(tmp_path, PICKED, joins=[AS_OF], layer=layer), "visits")
    assert _why(result).endswith(": visit.to-version picks its rows, and visit is not exported")


@pytest.mark.parametrize("first", ["visit", "person_at_visit", "line"])
def test_entities_that_pick_each_other_are_left_out(first: str, tmp_path: Path) -> None:
    """The gate stops the layer; the export of a draft does not guess where to begin. The line
    waits for the circle and is no part of it, wherever it stands in the layer."""

    def person(data: dict[str, Any]) -> None:
        back = "person.person_id = visit.person_id AND person.valid_from <= visit.day"
        data["relationships"] = [_link("to-visit", "visit", back, "many_to_one")]

    def visit(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = "day > 0"
        on = "visit.id = line.visit_id AND line.no > visit.day"
        data["relationships"].append(_link("to-line", "line", on, "many_to_one"))

    model = visits(tmp_path, AT, joins=[TO_AT])
    line = _entity("line", ["no", "visit_id"])
    line["keys"]["current_row_rule"] = "no > 0"
    _write(model.root, "physical/entities/line.yaml", line)

    def layer(data: dict[str, Any]) -> None:
        picked = {"rows": "picked_by_join", "current_row_rule": None}
        items = {"visit": VISITS | picked, "person_at_visit": AT}
        items["line"] = {"entity": "line"} | picked
        data["entities"] = [items.pop(first), *items.values()]
        back = {"join": "person.to-visit", "from": "person_at_visit"}
        data["joins"] = [TO_AT, back, "visit.to-line"]

    for path, edit in ((PERSON, person), (VISIT, visit), (LAYER, layer)):
        _change(model.root, path, edit)
    result = dbt.export(load_model(model.root), "visits")
    why = {w.partition(":")[0].removeprefix("entity "): w for w in result.left_out}
    circle = ("person_at_visit", "visit")
    (begun,) = [name for name in circle if "whose rows are picked from" in why[name]]
    (other,) = {*circle} - {begun}
    refs = {"visit": "person_at_visit.to-visit", "person_at_visit": "visit.to-version"}
    said = f": {refs[begun]} comes from an entity whose rows are picked from {begun}"
    assert why[begun].endswith(said)
    assert why[other].endswith(f": {refs[other]} picks its rows, and {begun} is not exported")
    assert why["line"].endswith(": visit.to-line picks its rows, and visit is not exported")
    assert _models(result) == {}


def test_two_joins_are_named_before_a_circle(tmp_path: Path) -> None:
    def person(data: dict[str, Any]) -> None:
        back = "person.person_id = visit.person_id AND person.valid_from <= visit.day"
        data["relationships"] = [_link("to-visit", "visit", back, "many_to_one")]

    def visit(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = "day > 0"

    def layer(data: dict[str, Any]) -> None:
        picked = VISITS | {"rows": "picked_by_join", "current_row_rule": None}
        data["entities"] = [AT, picked]

    joins = [STORED, TO_AT, {"join": "person.to-visit", "from": "person_at_visit"}]
    edits = {"person": person, "visit": visit, "layer": layer}
    result = dbt.export(visits(tmp_path, AT, joins=joins, **edits), "visits")
    two = "visit.to-stored-version and visit.to-version pick its rows; leave one of them"
    assert [why for why in result.left_out if two in why and "entity person_at_visit" in why]
    assert not [why for why in result.left_out if "comes from an entity" in why]


# --- the names of a join in a role --------------------------------------------------------------


def test_a_join_by_a_nested_field_keeps_it_in_a_role(tmp_path: Path) -> None:
    """``visit.payload.sk`` is a field of ``visit``; read as SQL it is one of ``payload``."""

    def visit(data: dict[str, Any]) -> None:
        nested = {"name": "sk", "path": "payload.sk", "type": "INTEGER"}
        data["fields"].append(data["fields"][0] | nested)
        _with_join("visit.payload.sk = person.sk")(data)

    model = visits(tmp_path, AT, joins=[TO_AT], visit=visit)
    seen, layer = roles.view(model, model.layers["visits"])
    (ref,) = layer.join_names
    assert seen.relationships[ref][1].join == "visit.payload.sk = person_at_visit.sk"
    assert _ends(dbt.export(model, "visits"))["visit"]["person_at_visit"][1] == "payload.sk"


@pytest.mark.parametrize(
    ("join", "source", "read"),
    [
        ("old-visit.id = person.sk", "old-visit", "near.id = far.sk"),
        ("person.sk = old-visit.a.id AND old-visit.n = 1.5", "old-visit", "{} AND near.n = 1.5"),
        ("person.boss = person.id", "person", "near.boss = far.id"),
    ],
    ids=["hyphen", "turned", "itself"],
)
def test_an_equality_takes_other_names_as_a_text(join: str, source: str, read: str) -> None:
    said = joins.equality(join, source, "person", "near", "far")
    assert said == read.format("far.sk = near.a.id")
