"""A DDL snapshot holds the type as the file writes it (D-013: the engine's own text), with runs
of whitespace between tokens made one space and the case kept; whitespace inside a string or a
quoted name stays. A run of tokens is the type when sqlglot reads it, as the whole definition of
one column, to the type the statement gave and no constraint. The class is the one sqlglot's
reading has in the dialect; the class of the text decides only when sqlglot's type has none.
Every sqlglot type has a class or is ``other`` on purpose. A column whose text is not found keeps
sqlglot's spelling and is listed."""

from pathlib import Path

import pytest
from sqlglot import exp

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import PARSER_TYPES, GitAdapter, parse_ddl, read_ddl
from factmodel.adapters.types import OTHER, type_class
from factmodel.io.yaml_strict import load
from factmodel.model.loader import load_model

# dialect, declared column type (with constraints after it), expected type, class, repeated,
# and the columns listed as keeping sqlglot's spelling (none, unless the row shows a fallback)
CASES = [
    ("sqlite", "INTEGER NOT NULL", "INTEGER", "integer", False, []),
    ("sqlite", "REAL", "REAL", "float", False, []),
    ("sqlite", "NVARCHAR(40)", "NVARCHAR(40)", "text", False, []),
    ("sqlite", "NUMERIC(10,2) DEFAULT 0", "NUMERIC(10,2)", "decimal", False, []),
    ("sqlite", "TEXT COLLATE NOCASE", "TEXT", "text", False, []),
    ("postgres", "character varying(20) NOT NULL", "character varying(20)", "text", False, []),
    ("postgres", "double precision", "double precision", "float", False, []),
    ("postgres", "timestamp  with time\n zone", "timestamp with time zone", "timestamp", False, []),
    # one token for the tokenizer: the whitespace inside it is made one space too
    ("postgres", "double   precision", "double precision", "float", False, []),
    ("postgres", "character  varying(3)", "character varying(3)", "text", False, []),
    ("postgres", "integer[]", "integer", "integer", True, []),
    ("postgres", "numeric(10, 2)", "numeric(10, 2)", "decimal", False, []),
    ("postgres", "jsonb", "jsonb", "json", False, []),
    ("postgres", "uuid", "uuid", "other", False, []),
    ("duckdb", "HUGEINT", "HUGEINT", "integer", False, []),  # the class of sqlglot's INT128
    ("duckdb", "UBIGINT", "UBIGINT", "integer", False, []),
    ("duckdb", "TIMESTAMP_NS", "TIMESTAMP_NS", "timestamp", False, []),
    ("duckdb", "INTEGER[]", "INTEGER", "integer", True, []),
    ("duckdb", "STRUCT(a INTEGER)", "STRUCT(a INTEGER)", "struct", False, []),
    ("bigquery", "INT64 NOT NULL", "INT64", "integer", False, []),
    ("bigquery", "STRING", "STRING", "text", False, []),
    ("bigquery", "DATETIME", "DATETIME", "timestamp", False, []),
    ("bigquery", "TIMESTAMP", "TIMESTAMP", "timestamp", False, []),
    ("bigquery", "NUMERIC(38, 9)", "NUMERIC(38, 9)", "decimal", False, []),
    ("bigquery", "BIGNUMERIC", "BIGNUMERIC", "decimal", False, []),
    ("bigquery", "ARRAY<STRING>", "STRING", "text", True, []),
    ("bigquery", "STRUCT<a INT64, b STRING>", "STRUCT<a INT64, b STRING>", "struct", False, []),
    ("bigquery", "BOOL OPTIONS(description='x')", "BOOL", "boolean", False, []),
    ("snowflake", "TIMESTAMP_NTZ", "TIMESTAMP_NTZ", "timestamp", False, []),
    ("snowflake", "TIMESTAMP_NTZ(9)", "TIMESTAMP_NTZ(9)", "timestamp", False, []),
    ("snowflake", "TIMESTAMP_LTZ", "TIMESTAMP_LTZ", "timestamp", False, []),
    ("snowflake", "NUMBER(38,0)", "NUMBER(38,0)", "decimal", False, []),
    ("snowflake", "VARIANT", "VARIANT", "json", False, []),
    ("snowflake", "VARCHAR(16777216) COMMENT 'x'", "VARCHAR(16777216)", "text", False, []),
    ("mysql", "INT UNSIGNED AUTO_INCREMENT", "INT UNSIGNED", "integer", False, []),
    ("mysql", "TINYINT(1)", "TINYINT(1)", "integer", False, []),
    ("mysql", "DATETIME(6)", "DATETIME(6)", "timestamp", False, []),
    ("mysql", "VARCHAR(20) CHARACTER SET utf8mb4", "VARCHAR(20)", "text", False, []),
    ("mysql", "ENUM('a', 'b')", "ENUM('a', 'b')", "text", False, []),
    ("mysql", "MEDIUMBLOB", "MEDIUMBLOB", "binary", False, []),
    ("tsql", "NVARCHAR(MAX)", "NVARCHAR(MAX)", "text", False, []),
    ("tsql", "DATETIME2(7)", "DATETIME2(7)", "timestamp", False, []),
    ("tsql", "BIT", "BIT", "boolean", False, []),
    ("tsql", "INT IDENTITY(1,1) NOT NULL", "INT", "integer", False, []),
    ("tsql", "MONEY", "MONEY", "decimal", False, []),
    ("tsql", "UNIQUEIDENTIFIER", "UNIQUEIDENTIFIER", "other", False, []),
    # inline constraints end the type wherever they stand
    ("sqlite", "INTEGER PRIMARY KEY AUTOINCREMENT", "INTEGER", "integer", False, []),
    ("sqlite", "TEXT PRIMARY KEY", "TEXT", "text", False, []),
    ("sqlite", "INTEGER NOT NULL UNIQUE", "INTEGER", "integer", False, []),
    ("sqlite", "INTEGER REFERENCES u(id)", "INTEGER", "integer", False, []),
    ("postgres", "bigint PRIMARY KEY", "bigint", "integer", False, []),
    ("postgres", "varchar(10) UNIQUE NOT NULL", "varchar(10)", "text", False, []),
    ("postgres", "integer REFERENCES u (id)", "integer", "integer", False, []),
    ("mysql", "int unsigned PRIMARY KEY AUTO_INCREMENT", "int unsigned", "integer", False, []),
    ("mysql", "varchar(10) UNIQUE KEY", "varchar(10)", "text", False, []),
    ("mysql", "int(11) unsigned NOT NULL AUTO_INCREMENT", "int(11) unsigned", "integer", False, []),
    (
        "mysql",
        "varchar(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL",
        "varchar(255)",
        "text",
        False,
        [],
    ),
    ("mysql", "bigint unsigned zerofill", "bigint unsigned", "integer", False, []),
    ("snowflake", "STRING WITH MASKING POLICY mp", "STRING", "text", False, []),
    ("snowflake", "STRING MASKING POLICY mp", "STRING", "text", False, []),
    ("snowflake", "STRING WITH TAG (cost = 'x')", "STRING", "text", False, []),
    (
        "snowflake",
        "NUMBER(38,0) AUTOINCREMENT START 1 INCREMENT 1",
        "NUMBER(38,0)",
        "decimal",
        False,
        [],
    ),
    ("snowflake", "VARCHAR(16777216) COLLATE 'en-ci'", "VARCHAR(16777216)", "text", False, []),
    # a comment never reaches the type
    (
        "sqlite",
        "DECIMAL(10, /* scale: secret@example.com */ 2)",
        "DECIMAL(10, 2)",
        "decimal",
        False,
        [],
    ),
    ("sqlite", "INTEGER /* note */ NOT NULL", "INTEGER", "integer", False, []),
    # SSMS writes type names in square brackets: they are dropped
    ("tsql", "[int] IDENTITY(1,1) NOT NULL", "int", "integer", False, []),
    ("tsql", "[nvarchar](50) NULL", "nvarchar(50)", "text", False, []),
    ("tsql", "[decimal](18, 2) NOT NULL", "decimal(18, 2)", "decimal", False, []),
    ("tsql", "[nvarchar](max) NULL", "nvarchar(max)", "text", False, []),
    # double quotes stay: PostgreSQL "char" is its own type, which sqlglot reads as user-defined
    ("postgres", '"char"', '"char"', "other", False, []),
    (
        "bigquery",
        "ARRAY<STRUCT<x INT64, y STRING>>",
        "STRUCT<x INT64, y STRING>",
        "struct",
        True,
        [],
    ),
    ("duckdb", "INT[3]", "INT", "integer", True, []),
    # every form of an array keeps its element as the file writes it
    (
        "trino",
        "ARRAY(TIMESTAMP(3) WITH TIME ZONE)",
        "TIMESTAMP(3) WITH TIME ZONE",
        "timestamp",
        True,
        [],
    ),
    ("clickhouse", "Array(String)", "String", "text", True, []),
    ("clickhouse", "Array(Array(UInt8))", "Array(UInt8)", "array", True, []),
    ("snowflake", "ARRAY(NUMBER)", "NUMBER", "decimal", True, []),
    ("bigquery", "ARRAY < STRING >", "STRING", "text", True, []),
    ("postgres", "text[3]", "text", "text", True, []),
    # PostgreSQL keeps no count of dimensions: a list of lists is a list (D-040)
    ("postgres", "integer[3][4]", "integer", "integer", True, []),
    ("duckdb", "INTEGER[][]", "INTEGER[]", "array", True, []),
    ("postgres", "integer ARRAY[3]", "integer", "integer", True, []),
    ("postgres", "character varying(10) ARRAY[2]", "character varying(10)", "text", True, []),
    # the class is the one the type has in its dialect: T-SQL timestamp is a row version
    ("tsql", "[timestamp] NOT NULL", "timestamp", "binary", False, []),
    ("tsql", "timestamp", "timestamp", "binary", False, []),
    ("tsql", "rowversion", "rowversion", "binary", False, []),
    ("postgres", "timestamp", "timestamp", "timestamp", False, []),
    # a type sqlglot knows only as a name is read from the file like any other
    ("postgres", "mood NOT NULL", "mood", "other", False, []),
    ("postgres", "citext", "citext", "text", False, []),
    ("postgres", "public.mytype", "public.mytype", "other", False, []),
    ("tsql", "[sysname]", "sysname", "other", False, []),
    ("tsql", "[dbo].[MyType]", "dbo.MyType", "other", False, []),
    # a bracketed name may hold a space: the run is read with its brackets
    ("tsql", "[my type] NULL", "my type", "other", False, []),
    ("tsql", "[dbo].[User Type] NOT NULL", "dbo.User Type", "other", False, []),
    ("oracle", '"S"."MY_TYPE"', '"S"."MY_TYPE"', "other", False, []),
    ("oracle", "ROWID", "ROWID", "other", False, []),
    ("oracle", "RAW(16)", "RAW(16)", "binary", False, []),
    # whitespace inside a string stays
    ("mysql", "enum('a  b','c,d')", "enum('a  b','c,d')", "text", False, []),
    ("mysql", "set('x\ty','z')", "set('x\ty','z')", "other", False, []),
    ("clickhouse", "Enum8('a  b' = 1, 'c' = 2)", "Enum8('a  b' = 1, 'c' = 2)", "text", False, []),
]


@pytest.mark.parametrize(("dialect", "declared", "text", "cls", "repeated", "listed"), CASES)
def test_the_type_is_the_declared_text(
    dialect: str, declared: str, text: str, cls: str, repeated: bool, listed: list[str]
) -> None:
    ddl = f"CREATE TABLE t (id INT, c {declared}, d INT)"
    (obj,), fallback = read_ddl(ddl, dialect, enforced=False)
    field = obj["fields"][1]
    assert (field["name"], field["type"], field["type_class"]) == ("c", text, cls)
    assert field.get("repeated", False) is repeated
    assert [f["name"] for f in obj["fields"]] == ["id", "c", "d"]
    assert fallback == listed


@pytest.mark.parametrize("declared", ["integer ARRAY", "integer ARRAY[3]"])
def test_an_array_written_x_array_in_the_last_column(declared: str) -> None:
    """The last column of a table, where sqlglot itself reads ``x ARRAY``; the other places
    are in ``test_array_word.py``."""
    (obj,), fallback = read_ddl(f"CREATE TABLE t (x int, a {declared})", "postgres", False)
    assert (obj["fields"][1]["type"], obj["fields"][1].get("repeated")) == ("integer", True)
    assert fallback == []


def test_a_column_list_the_tokens_split_otherwise_is_listed() -> None:
    """Snowflake IDENTIFIER('...') opens a parenthesis before the column list: the items found
    do not match the parse, so no type text is paired and every typed column is listed."""
    objects, fallback = read_ddl(
        "CREATE TABLE IDENTIFIER('db.s.t') (a INT, b STRING)", "snowflake", False
    )
    assert [(f["name"], f["type"]) for f in objects[0]["fields"]] == [("a", "INT"), ("b", "TEXT")]
    assert fallback == ["db.s.t.a", "db.s.t.b"]


def test_an_element_is_kept_only_when_it_reads_to_the_element_type() -> None:
    from factmodel.adapters.git import _element

    integer = exp.DataType.build("INT")
    assert _element("ARRAY<INT64>", exp.DataType.build("BIGINT"), "bigquery") == "INT64"
    assert _element("ARRAY<STRING>", integer, "bigquery") is None
    assert _element("Array(String)", integer, "clickhouse") is None
    assert _element("text[]", integer, "postgres") is None
    assert _element("MAP<STRING, INT64>", integer, "bigquery") is None


def test_one_token_that_closes_two_angle_brackets_closes_both() -> None:
    """No sqlglot tokenizer gives ``>>`` after a nested type today; one that does must not
    join the next column to the type."""
    from sqlglot import Token

    from factmodel.adapters.git import _items, _tokens

    tokens = _tokens("CREATE TABLE t (a ARRAY<STRUCT<x INT64>>, b INT64)", "bigquery")
    k = next(k for k, t in enumerate(tokens) if t.text == ">" and tokens[k + 1].text == ">")
    first, second = tokens[k], tokens[k + 1]
    joined = Token(first.token_type, ">>", first.line, second.col, first.start, second.end)
    items = _items([*tokens[:k], joined, *tokens[k + 2 :]])
    assert [[t.text for t in item][:1] for item in items] == [["a"], ["b"]]


@pytest.mark.parametrize("dialect", ["bigquery", "duckdb"])
def test_a_trailing_comma_makes_no_column(dialect: str) -> None:
    kinds = {"bigquery": ("INT64", "DATETIME"), "duckdb": ("INTEGER", "VARCHAR")}[dialect]
    ddl = f"CREATE TABLE ds.t (a {kinds[0]}, b {kinds[1]},)"
    objects, fallback = read_ddl(ddl, dialect, enforced=False)
    assert [(f["name"], f["type"]) for f in objects[0]["fields"]] == list(
        zip("ab", kinds, strict=True)
    )
    assert fallback == []


def test_several_tables_and_qualified_names_keep_their_own_types() -> None:
    ddl = (
        'CREATE TABLE IF NOT EXISTS "s"."a" ("x" NVARCHAR(10), y INTEGER);\n'
        "CREATE TABLE b (x REAL NOT NULL);\n"
        "CREATE VIEW v AS SELECT x FROM b;\n"
    )
    objects = {o["name"]: o for o in parse_ddl(ddl, "sqlite", enforced=False)}
    assert [(f["name"], f["type"]) for f in objects["a"]["fields"]] == [
        ("x", "NVARCHAR(10)"),
        ("y", "INTEGER"),
    ]
    assert [(f["name"], f["type"]) for f in objects["b"]["fields"]] == [("x", "REAL")]
    assert objects["v"]["fields"][0]["type"] == "UNKNOWN"


def test_every_sqlglot_type_has_a_class_or_is_other_on_purpose() -> None:
    members = {m.value for m in exp.DataType.Type}
    unmapped = sorted(m for m in members if type_class(m) == "other" and m not in OTHER)
    assert unmapped == []
    # none of the types in OTHER has a class; OTHER may name types of a newer sqlglot
    assert [t for t in OTHER if type_class(t) != "other"] == []


ROOT = Path(__file__).resolve().parents[2]


def _types(ddl: str, dialect: str) -> dict[str, list[tuple[str, str, str]]]:
    objects, fallback = read_ddl(ddl, dialect, enforced=False)
    assert fallback == []
    return {
        o["name"]: [(f["name"], f["type"], f["type_class"]) for f in o["fields"]] for o in objects
    }


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE TABLE `proj.ds.member` (id INT64, born DATETIME, seen TIMESTAMP)",
        "CREATE TABLE `proj`.`ds`.`member` (id INT64, born DATETIME, seen TIMESTAMP)",
        "CREATE OR REPLACE TABLE ds.member (id INT64, born DATETIME, seen TIMESTAMP)",
    ],
)
def test_a_bigquery_path_in_any_quoting_keeps_the_declared_types(ddl: str) -> None:
    assert _types(ddl, "bigquery") == {
        "member": [
            ("id", "INT64", "integer"),
            ("born", "DATETIME", "timestamp"),
            ("seen", "TIMESTAMP", "timestamp"),
        ]
    }


@pytest.mark.parametrize(
    ("ddl", "dialect", "line"),
    [
        (
            "CREATE TABLE raw.member (id STRING, born STRING);\n"
            "CREATE TABLE core.member (id INT64, born DATETIME);",
            "bigquery",
            "2: a second statement creates an object named 'member' (core.member; the first, "
            "raw.member, is at line 1)",
        ),
        (
            "CREATE TABLE a.t (x INTEGER); CREATE TABLE b.t (x TEXT, y REAL);",
            "sqlite",
            "1: a second statement creates an object named 't' (b.t; the first, a.t, is at line 1)",
        ),
        (
            "CREATE TABLE IDENTIFIER('t') (a INT, b STRING); CREATE TABLE t (x INT);",
            "snowflake",
            "1: a second statement creates an object named 't' (t; the first, IDENTIFIER('t'), "
            "is at line 1)",
        ),
    ],
    ids=["bigquery", "sqlite", "snowflake"],
)
def test_two_tables_of_one_name_never_share_types(ddl: str, dialect: str, line: str) -> None:
    """The adapter names a table without its schema, so two statements of one name would be
    one object: they stop with one line that gives both."""
    with pytest.raises(AdapterError) as raised:
        read_ddl(ddl, dialect, False)
    assert str(raised.value) == f"{line}; a source reads one schema, so keep one of them"


def test_keyword_names_and_table_constraints_pair_by_position() -> None:
    ddl = (
        'CREATE TABLE t (key TEXT, "comment" TEXT, date DATE, "default" INTEGER, '
        "type TEXT NOT NULL, PRIMARY KEY (key), CHECK (date < '2030-01-01'));"
    )
    assert [t for _, t, _ in _types(ddl, "sqlite")["t"]] == [
        "TEXT",
        "TEXT",
        "DATE",
        "INTEGER",
        "TEXT",
    ]


def test_a_column_whose_type_text_is_not_found_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """No silent fallback: the column keeps sqlglot's spelling and is listed."""
    from factmodel.adapters import git

    monkeypatch.setattr(git, "_declared", lambda *args: None)
    objects, fallback = read_ddl("CREATE TABLE t (a INTEGER, b TEXT)", "sqlite", False)
    assert fallback == ["t.a", "t.b"]
    assert [f["type"] for f in objects[0]["fields"]] == ["INT", "TEXT"]


@pytest.mark.parametrize(
    ("ddl", "fields"),
    [
        ("CREATE TABLE dbo.t (id INT NOT NULL, name NVARCHAR(50), PRIMARY KEY (id))", ["id"]),
        (
            "CREATE TABLE [dbo].[t] ([id] [int] NOT NULL, [b] [int] NOT NULL, "
            "CONSTRAINT [PK_t] PRIMARY KEY CLUSTERED ([id] ASC, [b] DESC))",
            ["id", "b"],
        ),
        (
            "CREATE TABLE dbo.t (id INT NOT NULL, CONSTRAINT pk PRIMARY KEY NONCLUSTERED (id))",
            ["id"],
        ),
    ],
)
def test_a_tsql_primary_key_is_read(ddl: str, fields: list[str]) -> None:
    (obj,) = parse_ddl(ddl, "tsql", enforced=True)
    keys = [c for c in obj["constraints"] if c["constraint_type"] == "primary_key"]
    assert [k["fields"] for k in keys] == [fields]
    assert all(f["nullable"] is False for f in obj["fields"] if f["name"] in fields)


@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("CONSTRAINT uq UNIQUE NONCLUSTERED (name ASC, k DESC)", "uq"),
        ("CONSTRAINT [uq] UNIQUE CLUSTERED ([name], [k])", "uq"),
        ("UNIQUE NONCLUSTERED (name, k)", "unique_t_name_k"),
        ("UNIQUE CLUSTERED (name ASC, k)", "unique_t_name_k"),
    ],
)
def test_a_tsql_unique_key_is_read(key: str, name: str) -> None:
    ddl = f"CREATE TABLE dbo.t (id INT NOT NULL PRIMARY KEY, name NVARCHAR(50), k INT, {key})"
    (obj,) = parse_ddl(ddl, "tsql", enforced=True)
    keys = [
        (c["name"], c["fields"]) for c in obj["constraints"] if c["constraint_type"] == "unique"
    ]
    assert keys == [(name, ["name", "k"])]


EXAMPLES = [
    ("chinook", "chinook-ddl", "chinook-sqlite", "2026-10-23"),
    ("qcew", "qcew-ddl", "qcew-sqlite", "2026-10-27"),
]


@pytest.mark.parametrize(("example", "ddl", "catalog", "day"), EXAMPLES)
def test_no_column_of_an_example_ddl_falls_back(
    example: str, ddl: str, catalog: str, day: str
) -> None:
    root = ROOT / "examples" / example
    snap = GitAdapter().snapshot(load_model(root).sources[ddl], root)
    assert PARSER_TYPES not in (snap.extensions or {})
    committed = load(root / "sources" / "snapshots" / f"{ddl}@{day}.yaml").data
    assert PARSER_TYPES not in committed.get("extensions", {})


@pytest.mark.parametrize(("example", "ddl", "catalog", "day"), EXAMPLES)
def test_the_ddl_and_the_catalog_agree_on_every_type(
    example: str, ddl: str, catalog: str, day: str
) -> None:
    folder = ROOT / "examples" / example / "sources" / "snapshots"

    def types(source: str) -> dict[tuple[str, str], str]:
        data = load(folder / f"{source}@{day}.yaml").data
        return {
            (o["name"], f["name"]): "".join(f["type"].split())
            for o in data["objects"]
            for f in o["fields"]
        }

    from_ddl, from_catalog = types(ddl), types(catalog)
    assert from_ddl.keys() == from_catalog.keys()
    assert from_ddl == from_catalog
