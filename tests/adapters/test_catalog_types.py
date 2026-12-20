"""A built-in type written with its catalog schema is the type of that name (issue 50).

PostgreSQL ``pg_catalog.int4`` is ``int4`` and ``pg_catalog.money`` is ``money``: the reader gives
them the class of the name without the schema and does not list them under ``types_not_known``.
``type`` stays the text the file writes (D-013). ``pg_catalog.char`` is the one-byte ``"char"``,
not the ``char`` of the grammar. A name that is no type of ``pg_catalog`` stays ``other`` and
is listed. Only PostgreSQL reads the schema so; DuckDB refuses ``pg_catalog.int4``. PostgreSQL
judges when ``FACT_PG_DSN`` is set."""

import subprocess
from pathlib import Path
from typing import Any

import duckdb
import pytest

from factmodel.adapters.git import NOT_KNOWN, POSTGRES_TYPES, GitAdapter, read_ddl
from factmodel.adapters.types import type_class
from tests.adapters.helpers import needs_pg, source
from tests.adapters.test_created_types import PG_CLASSES, _postgres


def _read(text: str, dialect: str = "postgres") -> tuple[list[dict[str, Any]], list[str]]:
    not_known: list[str] = []
    objects, _ = read_ddl(text, dialect, True, not_known=not_known)
    (table,) = [o for o in objects if o["name"] == "t"]
    return table["fields"], not_known


# a type written with pg_catalog, one or more for each class, and the class it has
BY_CLASS = [
    ("pg_catalog.int4", "integer"),
    ("pg_catalog.int8", "integer"),
    ("pg_catalog.money", "decimal"),
    ("pg_catalog.numeric(10,2)", "decimal"),
    ("pg_catalog.float8", "float"),
    ("pg_catalog.bool", "boolean"),
    ("pg_catalog.varchar(10)", "text"),
    ("pg_catalog.bpchar", "text"),
    ("pg_catalog.text", "text"),
    ("pg_catalog.date", "date"),
    ("pg_catalog.timetz", "time"),
    ("pg_catalog.timestamptz(3)", "timestamp"),
    ('pg_catalog."timestamp"', "timestamp"),
    ("pg_catalog.interval", "interval"),
    ("pg_catalog.bytea", "binary"),
    ("pg_catalog.jsonb", "json"),
    ("pg_catalog.point", "geography"),
    ("pg_catalog.uuid", "other"),
    ('"pg_catalog".int4', "integer"),
    ('PG_CATALOG."int4"', "integer"),
    ("pg_catalog . INT4", "integer"),
]


def test_a_built_in_type_with_pg_catalog_has_the_class_of_its_name() -> None:
    columns = ", ".join(f"c{k} {text}" for k, (text, _) in enumerate(BY_CLASS))
    fields, not_known = _read(f"CREATE TABLE t ({columns});")
    assert [(f["type"], f["type_class"]) for f in fields] == BY_CLASS
    assert not_known == []


def test_an_array_and_a_domain_of_a_type_with_pg_catalog() -> None:
    fields, not_known = _read(
        "CREATE DOMAIN dm AS pg_catalog.money;\nCREATE DOMAIN dl AS pg_catalog.int4[];\n"
        "CREATE TABLE t (a pg_catalog.int4[], b dm, c dl, d dm[]);"
    )
    got = [(f["type"], f["type_class"], bool(f.get("repeated"))) for f in fields]
    assert got == [
        ("pg_catalog.int4", "integer", True),
        ("dm", "decimal", False),
        ("dl", "array", False),
        ("dm", "decimal", True),
    ]
    assert not_known == []


def test_every_type_of_pg_catalog_reads_as_its_name() -> None:
    # each type of POSTGRES_TYPES, with and without pg_catalog: the same class, listed alike;
    # char is compared with "char", the type pg_catalog.char names
    names = sorted(POSTGRES_TYPES)
    plain = {n: '"char"' if n == "char" else n for n in names}
    columns = ", ".join(f"q{k} pg_catalog.{n}, u{k} {plain[n]}" for k, n in enumerate(names))
    fields, not_known = _read(f"CREATE TABLE t ({columns});")
    by_name = {f["name"]: f["type_class"] for f in fields}
    for k, name in enumerate(names):
        qualified = (by_name[f"q{k}"], f"t.q{k}" in not_known)
        assert qualified == (by_name[f"u{k}"], f"t.u{k}" in not_known), name
    assert by_name[f"q{names.index('char')}"] == "other"


def test_a_name_that_is_no_type_of_pg_catalog_stays_unknown() -> None:
    fields, not_known = _read(
        'CREATE TABLE t (a pg_catalog.integer, b pg_catalog."INT4", c "PG_CATALOG".int4, '
        "d pg_catalog.ltree, e public.int4, f pg_catalog.int4);"
    )
    assert [f["type_class"] for f in fields] == ["other"] * 5 + ["integer"]
    assert not_known == ["t.a", "t.b", "t.c", "t.d", "t.e"]


def test_duckdb_refuses_pg_catalog_and_the_reader_lists_it() -> None:
    with pytest.raises(duckdb.CatalogException):
        duckdb.connect().execute("CREATE TABLE t (a pg_catalog.int4)")
    for dialect in ("duckdb", "tsql"):
        fields, not_known = _read("CREATE TABLE t (a pg_catalog.int4);", dialect)
        assert (fields[0]["type_class"], not_known) == ("other", ["t.a"]), dialect


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def test_a_snapshot_does_not_list_a_type_with_pg_catalog(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.sql").write_text(
        "CREATE TABLE t (a pg_catalog.int4, b pg_catalog.money, c ltree);\n", encoding="utf-8"
    )
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "schema")
    src = source(id="s", source_kind="git", adapter="git", engine="postgres", location=str(repo))
    snap = GitAdapter().snapshot(src, tmp_path)
    fields = {f.name: (f.type, f.type_class) for o in snap.objects for f in o.fields}
    assert fields == {
        "a": ("pg_catalog.int4", "integer"),
        "b": ("pg_catalog.money", "decimal"),
        "c": ("ltree", "other"),
    }
    assert (snap.extensions or {})[NOT_KNOWN] == ["t.c"]


# --- judged by PostgreSQL -----------------------------------------------------------------

PG_DDL = """
CREATE DOMAIN dm AS pg_catalog.money;
CREATE TABLE t (a pg_catalog.int4, b pg_catalog.money, c pg_catalog.numeric(10,2),
  d pg_catalog.float8, e pg_catalog.bool, f pg_catalog.varchar(10), g pg_catalog.date,
  h pg_catalog.timetz, i pg_catalog.timestamptz(3), j pg_catalog.interval, k pg_catalog.bytea,
  l pg_catalog.jsonb, m pg_catalog.point, n "pg_catalog"."timestamp", o PG_CATALOG.INT8,
  p pg_catalog.int4[], q dm, s pg_catalog.uuid, u pg_catalog.text);
"""

# texts the server takes or refuses as a type; to_regtype gives NULL for one it refuses
TEXTS = [
    "pg_catalog.int4",
    "pg_catalog.money",
    "pg_catalog.varchar(10)",
    'pg_catalog."timestamp"',
    "PG_CATALOG.int4",
    "pg_catalog.integer",
    'pg_catalog."INT4"',
    '"PG_CATALOG".int4',
    "pg_catalog.ltree",
    "public.int4",
]


@needs_pg
def test_postgresql_judges_the_types_written_with_pg_catalog() -> None:
    (rows, *found) = _postgres(
        PG_DDL,
        PG_CLASSES,
        *(f"SELECT format_type(to_regtype('{text}')::oid, NULL)" for text in TEXTS),
    )
    fields, not_known = _read(PG_DDL)
    assert [(f["name"], f["type_class"]) for f in fields] == [
        (n, "text" if kind == "e" else type_class(text)) for n, kind, text in rows
    ]
    assert not_known == []
    columns = ", ".join(f"c{k} {text}" for k, text in enumerate(TEXTS))
    fields, not_known = _read(f"CREATE TABLE t ({columns});")
    for k, (field, server) in enumerate(zip(fields, found, strict=True)):
        name = server[0][0] if server else None
        if name is None:
            assert f"t.c{k}" in not_known, TEXTS[k]
        else:
            assert (field["type_class"], f"t.c{k}" in not_known) == (type_class(name), False)
