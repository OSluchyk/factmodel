"""The text with which the dbt export reads a field whose name is no plain name.

``unit-code`` without quotes is unit minus code: an error, or the number of two other columns.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from sqlglot import exp

from factmodel.export import Export, ExportError, dbt
from factmodel.model.loader import Model, load_model
from tests.export.test_dbt_joins import _copy, _ends, _field, _link
from tests.export.test_export import LAYERS, dbt_parse
from tests.export.test_joined_versions import _measured
from tests.export.test_roles import _to_current, visits
from tests.gate.test_roles_of_an_entity import TO_AT, TO_NOW

Edit = Callable[[dict[str, Any]], None]
QUOTED = {
    "unit-code": '"unit-code"',
    "Quantity/2": '"Quantity/2"',
    "2nd": '"2nd"',
    "1": '"1"',
    'a"b': '"a""b"',
    "unit:code": '"unit:code"',
    "unit@code": '"unit@code"',
    "unit#code": '"unit#code"',
    "$unit": '"$unit"',
    "$": '"$"',
}
# the last two hold a character outside ASCII: a letter, and an en dash
PLAIN = ["UnitCode", "unit_code", "_", "_unit", "a$", "unit$code", "order", "user"]
PLAIN += ["\u00dcnit", "unit\u2013code"]


def _with(*names: str, **paths: str) -> Edit:
    def edit(data: dict[str, Any]) -> None:
        data["fields"] += [_field(name) for name in names]
        data["fields"] += [{**_field(name), "path": path} for name, path in paths.items()]

    return edit


def _reads(*fields: str) -> Edit:
    """A concept on each field, so that the export writes a dimension for it."""

    def edit(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        for i, field in enumerate(fields):
            data["concepts"].append({"id": f"read_{i}", "meaning": "A field.", "field": field})

    return edit


def _in_role(data: dict[str, Any], role: str) -> None:
    """The layer with the genre under the name of a role."""
    (genre,) = [e for e in data["entities"] if e["entity"] == "genre"]
    genre["role"] = role
    data["joins"].remove("track.to-genre")
    data["joins"].append({"join": "track.to-genre", "to": role})
    for concept in data["concepts"]:
        if concept.get("field") == "genre.Name":
            concept["field"] = f"{role}.Name"


def _export(model: Model) -> Export:
    return dbt.export(model, LAYERS["chinook"])


def _doc(result: Export, layer: str = LAYERS["chinook"]) -> dict[str, Any]:
    return yaml.safe_load(result.files[f"{layer}.yml"])  # type: ignore[no-any-return]


def _dimensions(result: Export, table: str, kind: str = "categorical") -> dict[str, str]:
    """Name -> expression."""
    (sm,) = [sm for sm in _doc(result)["semantic_models"] if sm["name"] == table]
    return {d["name"]: d["expr"] for d in sm["dimensions"] if d["type"] == kind}


def _engine(model: Path, engine: str) -> Model:
    path = model / "sources" / "chinook-sqlite.yaml"
    text = path.read_text(encoding="utf-8")
    assert "engine: sqlite" in text
    path.write_text(text.replace("engine: sqlite", f"engine: {engine}"), encoding="utf-8")
    return load_model(model)


@pytest.mark.parametrize(("name", "text"), [*QUOTED.items(), *((name, name) for name in PLAIN)])
def test_a_name_has_quotes_only_where_it_is_not_plain(name: str, text: str, tmp_path: Path) -> None:
    result = _export(_copy(tmp_path, "chinook", track=_with(name), layer=_reads(f"track.{name}")))
    assert text in _dimensions(result, "track").values()
    assert not [w for w in result.warnings if "written as" not in w]


@pytest.mark.parametrize("connect", [sqlite3.connect, duckdb.connect])
def test_the_text_reads_the_column_beside_its_operands(connect: Any, tmp_path: Path) -> None:
    fields = ["unit-code", "Quantity/2"]
    layer = _reads(*(f"track.{field}" for field in fields))
    result = _export(_copy(tmp_path, "chinook", track=_with(*fields), layer=layer))
    read = _dimensions(result, "track")
    con = connect(":memory:")
    columns = ['"unit-code"', '"Quantity/2"', "unit", "code", "Quantity"]
    con.execute(f"CREATE TABLE t ({', '.join(f'{c} INT' for c in columns)})")
    con.execute("INSERT INTO t VALUES (7, 99, 6, 2, 6)")
    query = f"SELECT {read['unit_code']}, {read['quantity_2']} FROM t"
    assert con.execute(query).fetchall() == [(7, 99)]
    con.close()


def test_the_time_dimension_is_quoted(tmp_path: Path) -> None:
    def invoice(data: dict[str, Any]) -> None:
        data["fields"].append({**_field("invoice-date"), "type": "DATE"})

    def layer(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        for measure in data["measures"]:
            measure["time"]["field"] = "invoice.invoice-date"

    result = _export(_copy(tmp_path, "chinook", invoice=invoice, layer=layer))
    for table in ("invoice", "invoice_line"):
        assert _dimensions(result, table, "time") == {"invoice_date_period": '"invoice-date"'}


def test_a_key_and_both_ends_of_its_join_are_quoted(tmp_path: Path) -> None:
    def rename(data: dict[str, Any]) -> None:
        for field in data["fields"]:
            field["name"] = "genre-id" if field["name"] == "GenreId" else field["name"]

    def genre(data: dict[str, Any]) -> None:
        rename(data)
        data["keys"]["primary"] = ["genre-id"]

    def track(data: dict[str, Any]) -> None:
        rename(data)
        _link(data, "to-genre")["join"] = "track.genre-id = genre.genre-id"

    result = _export(_copy(tmp_path, "chinook", genre=genre, track=track, layer=_reads()))
    ends = _ends(result, "chinook")
    assert ends["genre"] == {"genre": ("primary", '"genre-id"')}
    assert ends["track"] == {
        "track": ("primary", "TrackId"),
        "genre": ("foreign", '"genre-id"'),
    }
    assert result.warnings == []


def test_a_join_to_another_key_keeps_its_name_and_types(tmp_path: Path) -> None:
    def genre(data: dict[str, Any]) -> None:
        data["fields"].append(_field("genre-code"))
        data["keys"]["unique"] = [["genre-code"]]

    def track(data: dict[str, Any]) -> None:
        data["fields"].append(_field("genre-code"))
        _link(data, "to-genre")["join"] = "track.genre-code = genre.genre-code"

    result = _export(_copy(tmp_path, "chinook", genre=genre, track=track, layer=_reads()))
    ends = _ends(result, "chinook")
    assert ends["genre"]["genre_genre_code"] == ("unique", '"genre-code"')
    assert ends["track"]["genre_genre_code"] == ("foreign", '"genre-code"')
    assert result.warnings == []


def test_each_field_of_a_key_of_several_is_quoted_by_itself(tmp_path: Path) -> None:
    def line(data: dict[str, Any]) -> None:
        _with("unit-code")(data)
        data["keys"]["primary"] = ["InvoiceLineId", "unit-code"]

    result = _export(_copy(tmp_path, "chinook", invoice_line=line, layer=_reads()))
    text = """InvoiceLineId || '|' || "unit-code\""""
    assert _ends(result, "chinook")["invoice_line"]["invoice_line"] == ("primary", text)


def test_a_note_names_the_fields_of_a_key_without_quotes(tmp_path: Path) -> None:
    def line(data: dict[str, Any]) -> None:
        data["fields"] += [{**_field("user-id"), "path": "c-x.user-id"}, _field("unit-code")]
        data["keys"]["primary"] = ["InvoiceLineId", "c-x.user-id", "unit-code"]
        data["keys"]["expected"] = {"duplicate_keys": 2, "reason": "Known."}

    result = _export(_copy(tmp_path, "chinook", invoice_line=line, layer=_reads()))
    text = """InvoiceLineId || '|' || "c-x"."user-id" || '|' || "unit-code\""""
    assert _ends(result, "chinook")["invoice_line"]["invoice_line"] == ("foreign", text)
    assert [w for w in result.warnings if "unit-code" in w] == [
        "entity invoice_line: InvoiceLineId || '|' || c-x.user-id || '|' || unit-code has type "
        "foreign on purpose, not primary or unique: the model knows that it repeats "
        "(keys.expected.duplicate_keys: 2)"
    ]


@pytest.mark.parametrize(
    ("predicate", "kept"),
    [
        (
            "invoice.unit-code = invoice.CustomerId",
            "{{ Dimension('invoice__unit_code') }} = {{ Dimension('invoice__customerid') }}",
        ),
        ('invoice."unit-code" > 1', "{{ Dimension('invoice__unit_code') }} > 1"),
    ],
)
def test_a_filter_names_the_dimension_as_before(predicate: str, kept: str, tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        data["concepts"].append({"id": "odd", "meaning": "A test.", "predicate": predicate})
        (invoice,) = [e for e in data["entities"] if e["entity"] == "invoice"]
        invoice["default_filters"] = ["odd"]

    result = _export(_copy(tmp_path, "chinook", invoice=_with("unit-code"), layer=layer))
    assert _dimensions(result, "invoice")["unit_code"] == '"unit-code"'
    assert {m["filter"] for m in _doc(result)["metrics"] if "filter" in m} == {kept}
    assert result.warnings == []


@pytest.mark.parametrize(
    ("engine", "texts"),
    [
        ("bigquery", {"ctx.`user-id`", "ctx.uid", "`c-x`.uid2"}),
        ("sqlite", {'ctx."user-id"', "ctx.uid", '"c-x".uid2'}),
    ],
)
def test_each_segment_of_a_path_is_quoted_by_itself(
    engine: str, texts: set[str], tmp_path: Path
) -> None:
    paths = {"user-id": "ctx.user-id", "uid": "ctx.uid", "uid2": "c-x.uid2"}
    layer = _reads(*(f"invoice.{path}" for path in paths.values()))
    _copy(tmp_path, "chinook", invoice=_with(**paths), layer=layer)
    result = _export(_engine(tmp_path / "chinook", engine))
    assert {t for t in _dimensions(result, "invoice").values() if "." in t} == texts


@pytest.mark.parametrize(
    ("engine", "text"),
    [
        ("bigquery", "`unit-code`"),
        ("mssql\ndialect: tsql", "[unit-code]"),
        ("postgres", '"unit-code"'),
        (None, '"unit-code"'),
    ],
)
def test_the_quotes_are_those_of_the_source(engine: str | None, text: str, tmp_path: Path) -> None:
    def invoice(data: dict[str, Any]) -> None:
        _with("unit-code")(data)
        if engine is None:
            del data["source"]

    model = _copy(tmp_path, "chinook", invoice=invoice, layer=_reads("invoice.unit-code"))
    if engine is not None:
        model = _engine(tmp_path / "chinook", engine)
    assert _dimensions(_export(model), "invoice")["unit_code"] == text


def test_only_a_name_with_quotes_needs_a_known_dialect(tmp_path: Path) -> None:
    fields = ["unit_code", "unit-code"]
    for field in fields:
        layer = _reads(f"invoice.{field}")
        _copy(tmp_path / field, "chinook", invoice=_with(field), layer=layer)
    unknown = "sqlite\ndialect: nosuch"
    plain, other = (_engine(tmp_path / field / "chinook", unknown) for field in fields)
    assert _dimensions(_export(plain), "invoice")["unit_code"] == "unit_code"
    with pytest.raises(ExportError, match="dialect 'nosuch'"):
        _export(other)


@pytest.mark.parametrize(
    ("keys", "own", "carried"),
    [
        (["visit-id"], '"visit-id"', '"visit-id"'),
        (
            ["visit-id", "day"],
            """"visit-id" || '|' || day""",
            """replace(cast("visit-id" as TEXT), '|', '||') || '|,' || """
            "replace(cast(day as TEXT), '|', '||')",
        ),
        (
            ['"id"', "day"],  # the quotes are a part of the name
            """\"\"\"id\"\"\" || '|' || day""",
            """replace(cast(\"\"\"id\"\"\" as TEXT), '|', '||') || '|,' || """
            "replace(cast(day as TEXT), '|', '||')",
        ),
    ],
)
def test_the_key_that_a_join_in_a_dbt_model_carries_is_quoted(
    keys: list[str], own: str, carried: str, tmp_path: Path
) -> None:
    def visit(data: dict[str, Any]) -> None:
        for field in data["fields"]:
            field["name"] = keys[0] if field["name"] == "id" else field["name"]
        data["keys"]["primary"] = keys

    def layer(data: dict[str, Any]) -> None:
        for measure in data["measures"]:
            fields = measure["grain"]["fields"]
            measure["grain"]["fields"] = [keys[0] if f == "id" else f for f in fields]

    model = _measured(visits(tmp_path, joins=[TO_AT, TO_NOW], visit=visit, layer=layer))
    result = dbt.export(model, "visits")
    doc = _doc(result, "visits")
    found = {sm["name"]: sm for sm in doc["semantic_models"]}
    ends = {e["name"]: (e["type"], e["expr"]) for e in found["visit"]["entities"]}
    assert ends["visit"] == ("primary", own)
    assert ends["person_at_visit"] == ("foreign", carried)
    (key,) = found["person_at_visit"]["entities"]
    assert (key["type"], key["expr"]) == ("primary", "key_of_visit")
    # the dbt model and the notes are as before: the model quotes each name, the notes none
    name = exp.to_identifier(keys[0], quoted=True).sql()
    assert f'"visit".{name}' in result.files["person_at_visit.sql"]
    assert not [w for w in result.warnings if name in w]


@pytest.mark.parametrize(
    ("field", "engine", "text"),
    [
        ("person_id", "duckdb", '"person_id"'),
        ("order", "duckdb", '"order"'),
        ("person-id", "duckdb", '"person-id"'),
        ('a"b', "duckdb", '"a""b"'),
        ("person-id", "bigquery", "`person-id`"),
        ("ctx.user-id", "duckdb", 'ctx."user-id"'),
    ],
)
def test_a_name_that_a_join_quotes_has_its_quotes_once(
    field: str, engine: str, text: str, tmp_path: Path
) -> None:
    """A join beside the current-row rule is an expression, which writes the quotes itself."""
    written = '"' + field.replace('"', '""') + '"'

    def visit(data: dict[str, Any]) -> None:
        if field != "person_id":
            nested = {"path": field} if "." in field else {}
            data["fields"].append({**_field(field.rpartition(".")[2]), **nested})
        join = f"visit.{written} = person.person_id AND person.valid_to IS NULL"
        _to_current(data)["join"] = join

    model = visits(tmp_path, visit=visit)
    source = model.sources[str(model.entities["visit"].source)]
    sources = {source.id: source.model_copy(update={"engine": engine, "dialect": None})}
    result = dbt.export(replace(model, sources={**model.sources, **sources}), "visits")
    (sm,) = [s for s in _doc(result, "visits")["semantic_models"] if s["name"] == "visit"]
    ends = {e["name"]: (e["type"], e["expr"]) for e in sm["entities"]}
    assert ends["current_person_person_id"] == ("foreign", text)


def test_the_quotes_of_a_join_are_no_part_of_the_name(tmp_path: Path) -> None:
    """Beside a field whose own name holds quotes."""

    def visit(data: dict[str, Any]) -> None:
        data["fields"].append(_field('"person_id"'))
        join = 'visit."person_id" = person.person_id AND person.valid_to IS NULL'
        _to_current(data)["join"] = join

    result = dbt.export(visits(tmp_path, visit=visit), "visits")
    (sm,) = [s for s in _doc(result, "visits")["semantic_models"] if s["name"] == "visit"]
    assert '"person_id"' in {e["expr"] for e in sm["entities"]}


@pytest.mark.parametrize("decoy", [False, True])
@pytest.mark.parametrize("role", [None, "music_genre"])
@pytest.mark.parametrize(
    ("join", "table"),
    [
        ('track."GenreId"=genre.GenreId', "7 AS GenreId"),
        ('track."GenreId" = genre.GenreId ;', "7 AS GenreId"),
        ("track.GenreId=genre.GenreId", "7 AS GenreId"),
        ('track."genre-id"=genre.GenreId', '7 AS "genre-id"'),
        ("track.info['genre']=genre.GenreId", "struct_pack(genre := 7) AS info"),
        ("track.info['genre'] = genre.GenreId ;", "struct_pack(genre := 7) AS info"),
    ],
)
def test_the_end_of_a_join_reads_what_the_join_reads(
    join: str, table: str, role: str | None, decoy: bool, tmp_path: Path
) -> None:
    """Under the name of a role the text of an expression can look like the equality form. A table
    may have a column that is named as the whole text, which must not be read."""

    def track(data: dict[str, Any]) -> None:
        data["fields"].append(_field("genre-id"))
        data["fields"].append({**_field("info"), "type": "STRUCT(genre INTEGER)"})
        _link(data, "to-genre")["join"] = join

    def layer(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        if role is not None:
            _in_role(data, role)

    _copy(tmp_path, "chinook", track=track, layer=layer)
    result = _export(_engine(tmp_path / "chinook", "duckdb"))
    (text,) = [t for n, (_, t) in _ends(result, "chinook")["track"].items() if n != "track"]
    written = join.partition("=")[0].strip().removeprefix("track.")
    if decoy:
        table += ", " + ", ".join(
            f"99 AS {exp.to_identifier(name, quoted=True).sql()}"
            for name in {written, f'"{written}"'} - {"GenreId"}
            if exp.to_identifier(name, quoted=True).sql() not in table
        )
    with duckdb.connect() as con:  # not the connection that all tests of a process share
        assert con.execute(f"SELECT {text} FROM (SELECT {table})").fetchall() == [(7,)]


@pytest.mark.parametrize("role", ["use", "in", "describe", "set"])
@pytest.mark.parametrize(
    ("join", "text"),
    [
        ("genre.GenreId=track.GenreId", "GenreId"),
        ('track."GenreId"=genre.GenreId', '"GenreId"'),
        ('genre.GenreId=track."genre-id" ;', "`genre-id`"),
    ],
)
def test_a_role_can_have_the_name_of_an_sql_word(
    join: str, text: str, role: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The text of the join under that name is no SQL, so only the join of the model is read."""

    def track(data: dict[str, Any]) -> None:
        data["fields"].append(_field("genre-id"))
        _link(data, "to-genre")["join"] = join

    def layer(data: dict[str, Any]) -> None:
        _reads()(data)
        _in_role(data, role)

    _copy(tmp_path, "chinook", track=track, layer=layer)
    result = _export(_engine(tmp_path / "chinook", "bigquery"))
    ends = _ends(result, "chinook")["track"]
    assert [t for n, (_, t) in ends.items() if n != "track"] == [text]
    assert not caplog.records


@pytest.mark.parametrize("join", ["{}", "({})", "(({})) ;", "({}) ; -- as loaded"])
@pytest.mark.parametrize(
    ("field", "text"),
    [('"up-id"', "`up-id`"), ('"GenreId"', '"GenreId"'), ('"ctx.uid"', "ctx.uid")],
)
def test_a_join_of_an_entity_with_itself_reads_the_field(
    field: str, text: str, join: str, tmp_path: Path
) -> None:
    """Between two roles. The text under their names has no parentheses around it any more."""

    def genre(data: dict[str, Any]) -> None:
        _with("up-id", uid="ctx.uid")(data)
        relationship = {
            "key": "to-parent",
            "meaning": "The genre it is a part of.",
            "mechanism": "inferred_join",
            "evidence": [data["records"][0]["id"]],
            "to": "genre",
            "cardinality": "many_to_one",
            "join": join.format(f"genre.{field}=genre.GenreId"),
        }
        data["relationships"] = [relationship]

    def layer(data: dict[str, Any]) -> None:
        _reads()(data)
        _in_role(data, "child")
        (child,) = [e for e in data["entities"] if e["entity"] == "genre"]
        data["entities"].append({**child, "role": "parent"})
        data["joins"].append({"join": "genre.to-parent", "from": "child", "to": "parent"})

    _copy(tmp_path, "chinook", genre=genre, layer=layer)
    result = _export(_engine(tmp_path / "chinook", "bigquery"))
    assert _ends(result, "chinook")["child"]["parent"] == ("foreign", text)


@pytest.mark.parametrize("role", [None, "person_at_visit"])
def test_a_join_in_parentheses_keeps_its_note_and_its_model(
    role: str | None, tmp_path: Path
) -> None:
    """Under the name of a role it looks like the equality form, with ``(visit`` for an entity."""

    def visit(data: dict[str, Any]) -> None:
        (link,) = [r for r in data["relationships"] if r["key"] == "to-version"]
        link["join"] = "(visit.person_id=person.person_id)"

    def genre(data: dict[str, Any]) -> None:
        _link(data, "to-genre")["join"] = "LOWER(track.GenreId=genre.GenreId)"

    if role is None:
        result = _export(_copy(tmp_path, "chinook", track=genre, layer=_reads()))
        note = "join track.to-genre: LOWER(track is not in the layer; not exported"
    else:
        result = dbt.export(visits(tmp_path, joins=[TO_AT, TO_NOW], visit=visit), "visits")
        note = "join visit.to-version: (visit is not in the layer; not exported"
        assert "join" not in result.files[f"{role}.sql"]
    assert note in result.warnings


@pytest.mark.parametrize("first", [0, 1])
def test_two_joins_that_share_a_text_read_the_field_of_the_sql(first: int, tmp_path: Path) -> None:
    """One names a field whose own name holds quotes. They make one entity, in either order."""

    def track(data: dict[str, Any]) -> None:
        data["fields"].append(_field('"GenreId"'))
        link = _link(data, "to-genre")
        link["join"] = 'track."GenreId" = genre.GenreId ;'
        again = {"key": "again", "join": 'track."GenreId" = genre.GenreId'}
        data["relationships"].append(link | again)

    def layer(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        data["joins"].remove("track.to-genre")
        data["joins"] += ["track.to-genre", "track.again"][:: 1 - 2 * first]

    result = _export(_copy(tmp_path, "chinook", track=track, layer=layer))
    assert _ends(result, "chinook")["track"]["genre"] == ("foreign", '"GenreId"')


@pytest.mark.parametrize(("field", "text"), [("GenreId", '"GenreId"'), ("a-b", '"a-b"')])
def test_a_join_with_an_ending_has_its_quotes_once(field: str, text: str, tmp_path: Path) -> None:
    def track(data: dict[str, Any]) -> None:
        if field != "GenreId":
            data["fields"].append(_field(field))
        _link(data, "to-genre")["join"] = f'track."{field}" = genre."GenreId" ; -- as loaded'

    ends = _ends(_export(_copy(tmp_path, "chinook", track=track, layer=_reads())), "chinook")
    assert ("foreign", text) in ends["track"].values()
    assert '"GenreId"' in {column for _, column in ends["genre"].values()}


def test_dbt_takes_the_quoted_names(tmp_path: Path) -> None:
    fields = ["unit-code", "Quantity/2", 'a"b']
    layer = _reads(*(f"track.{field}" for field in fields))
    result = _export(_copy(tmp_path, "chinook", track=_with(*fields), layer=layer))
    names = ["invoice_line", "invoice", "track", "genre"]
    manifest = dbt_parse(result, names, tmp_path)
    (track,) = [sm for sm in manifest["semantic_models"] if sm["name"] == "track"]
    held = {d["expr"] for d in track["dimensions"]}
    assert {QUOTED[field] for field in fields} <= held
