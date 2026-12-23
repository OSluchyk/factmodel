"""Items of a column list that are no column, the Oracle slash line, and the name a file gives
a key written on its column."""

from typing import Any

import pytest

from factmodel.adapters.git import read_ddl


def _read(
    ddl: str, dialect: str
) -> tuple[list[tuple[str, list[str], list[str]]], list[int], list[str]]:
    not_read: list[int] = []
    in_part: list[str] = []
    objects, _ = read_ddl(ddl, dialect, True, not_read, [], {}, in_part)
    shown = [
        (
            o["name"],
            [f["name"] for f in o["fields"]],
            [k["name"] for k in o.get("constraints") or []],
        )
        for o in objects
    ]
    return shown, not_read, sorted(set(in_part))


# --- an item that is no column ------------------------------------------------------------

INLINE_INDEX = [
    # read whole: sqlglot takes the item for a column named INDEX
    ("INDEX ix (id)", []),
    ("index ix NONCLUSTERED (id, x)", []),
    ("INDEX ix (id DESC) WITH (DATA_COMPRESSION = PAGE)", []),
    # read by its items: the item is dropped, and the table listed as for any table-level item
    ("INDEX ix (id) INCLUDE (x)", ["t"]),
    ("INDEX ix CLUSTERED COLUMNSTORE", ["t"]),
]


@pytest.mark.parametrize(("item", "listed"), INLINE_INDEX)
def test_t_sql_an_inline_index_is_no_column(item: str, listed: list[str]) -> None:
    ddl = f"CREATE TABLE t (id INT NOT NULL, x INT, {item})\nGO\n"
    assert _read(ddl, "tsql") == ([("t", ["id", "x"], [])], [], listed)


def test_t_sql_an_inline_unique_index_is_a_key_and_no_column() -> None:
    ddl = "CREATE TABLE t (id INT NOT NULL, x INT, INDEX ix UNIQUE (id) ON [PRIMARY])\nGO\n"
    objects, _ = read_ddl(ddl, "tsql", True)
    (table,) = objects
    assert [f["name"] for f in table["fields"]] == ["id", "x"]
    assert [(k["constraint_type"], k["name"], k["fields"]) for k in table["constraints"]] == [
        ("unique", "ix", ["id"])
    ]


def test_t_sql_a_column_written_index_in_brackets_is_a_column() -> None:
    ddl = "CREATE TABLE t (id INT, [INDEX] INT, [index] INT NOT NULL, INDEX ix (id))\nGO\n"
    assert _read(ddl, "tsql") == ([("t", ["id", "INDEX", "index"], [])], [], [])


SUPPLEMENTAL = [
    "SUPPLEMENTAL LOG DATA (ALL) COLUMNS",
    "supplemental log data (primary key, unique) columns",
    "SUPPLEMENTAL LOG GROUP g (id) ALWAYS",
    "SUPPLEMENTAL LOG GROUP g (id)",
]


@pytest.mark.parametrize("item", SUPPLEMENTAL)
def test_oracle_supplemental_logging_is_no_column(item: str) -> None:
    # sqlglot does not read the item whole: it is cut, so the table is listed, never a column
    ddl = f"CREATE TABLE t (id NUMBER NOT NULL, {item});\n"
    assert _read(ddl, "oracle") == ([("t", ["id"], [])], [], ["t"])


def test_oracle_a_column_named_supplemental_or_log_is_a_column() -> None:
    ddl = 'CREATE TABLE t (id NUMBER, supplemental VARCHAR2(10), log NUMBER, "SUPPLEMENTAL" LOG);\n'
    assert _read(ddl, "oracle") == (
        [("t", ["id", "supplemental", "log", "SUPPLEMENTAL"], [])],
        [],
        [],
    )


@pytest.mark.parametrize(("dialect", "quote"), [("postgres", '"'), ("mysql", "`"), ("sqlite", '"')])
def test_a_column_named_index_is_a_column_outside_t_sql(dialect: str, quote: str) -> None:
    ddl = f"CREATE TABLE t (id int, {quote}index{quote} int, {quote}INDEX{quote} int);\n"
    if dialect == "sqlite":  # one name to SQLite, which refuses the text
        assert _read(ddl, dialect) == ([("t", ["id", "index"], [])], [], ["t"])
        return
    assert _read(ddl, dialect)[0] == [("t", ["id", "index", "INDEX"], [])]
    if dialect == "postgres":
        # not reserved in PostgreSQL: an unquoted column named index
        plain = "CREATE TABLE t (id int, index int, key text);\n"
        assert _read(plain, dialect)[0] == [("t", ["id", "index", "key"], [])]


# --- Oracle: a line that holds a slash alone ends a statement ------------------------------


def test_oracle_a_slash_line_ends_a_statement() -> None:
    ddl = (
        "CREATE TABLE b (id NUMBER)\n/\n"
        "ALTER TABLE b ADD CONSTRAINT b_pk PRIMARY KEY (id)\n  /  \n"
        "COMMENT ON TABLE b IS 'Bees'\n/\n"
    )
    shown, not_read, in_part = _read(ddl, "oracle")
    assert (shown, not_read, in_part) == ([("b", ["id"], ["b_pk"])], [], [])


def test_oracle_a_table_after_a_pl_sql_block_is_read_whole() -> None:
    ddl = (
        "CREATE TABLE a (id NUMBER);\n"
        "CREATE OR REPLACE PROCEDURE p IS\n  v NUMBER;\nBEGIN\n  INSERT INTO a VALUES (1);\n"
        "  IF v > 0 THEN NULL; END IF;\nEND;\n/\n"
        "CREATE OR REPLACE PACKAGE BODY pk AS\n  PROCEDURE x IS BEGIN NULL; END;\nEND pk;\n/\n"
        "CREATE TABLE b (id NUMBER)\n/\n"
    )
    assert _read(ddl, "oracle") == ([("a", ["id"], []), ("b", ["id"], [])], [], [])


def test_oracle_a_slash_inside_parentheses_ends_nothing() -> None:
    divides = "CREATE TABLE a (id NUMBER, half NUMBER GENERATED ALWAYS AS (id\n/\n2))\n/\n"
    assert _read(divides, "oracle") == ([("a", ["id", "half"], [])], [], [])


@pytest.mark.parametrize(
    ("line", "listed"), [("/", []), ("  /\t", []), ("/ x", ["b"]), ("x /", ["b"])]
)
def test_oracle_a_slash_with_more_on_its_line_ends_nothing(line: str, listed: list[str]) -> None:
    # not ended, the PL/SQL block and the table are one part, so the table is read in part
    ddl = (
        "CREATE OR REPLACE PROCEDURE p IS\n  v NUMBER;\nBEGIN\n  NULL;\nEND;\n"
        f"{line}\nCREATE TABLE b (id NUMBER)\n/\n"
    )
    assert _read(ddl, "oracle") == ([("b", ["id"], [])], [], listed)


@pytest.mark.parametrize(
    "query", ["SELECT id\n/ 2 AS half FROM a", "SELECT id /\n2 AS half FROM a"]
)
def test_oracle_a_slash_that_divides_at_the_edge_of_a_line_ends_nothing(query: str) -> None:
    # outside parentheses: a slash that begins or ends a line with more on it divides
    ddl = f"CREATE TABLE a (id NUMBER)\n/\nCREATE VIEW v AS {query}\n/\n"
    assert _read(ddl, "oracle") == ([("a", ["id"], []), ("v", ["half"], [])], [], [])


@pytest.mark.parametrize("dialect", ["postgres", "snowflake", "mysql"])
def test_a_slash_line_in_another_dialect_ends_nothing(dialect: str) -> None:
    ddl = "CREATE TABLE b (id INT)\n/\nALTER TABLE b ADD CONSTRAINT b_pk PRIMARY KEY (id)\n/\n"
    shown, not_read, _ = _read(ddl, dialect)
    assert shown == [("b", ["id"], [])]
    assert not_read == [3]


# --- the name a file gives a key written on its column -----------------------------------

NAMED = [
    (
        "tsql",
        "CREATE TABLE p (id INT CONSTRAINT pk_p PRIMARY KEY)\nGO\n"
        "CREATE TABLE a (id INT NOT NULL CONSTRAINT pk_a PRIMARY KEY CLUSTERED, "
        "code CHAR(2) CONSTRAINT uq_code UNIQUE, p_id INT CONSTRAINT fk_p REFERENCES p (id), "
        "x INT CONSTRAINT df_x DEFAULT (1) NOT NULL)\nGO\n",
    ),
    (
        "postgres",
        "CREATE TABLE p (id integer CONSTRAINT pk_p PRIMARY KEY);\n"
        "CREATE TABLE a (id integer CONSTRAINT pk_a PRIMARY KEY, code text CONSTRAINT uq_code "
        "UNIQUE, p_id integer CONSTRAINT fk_p REFERENCES p (id), x integer CONSTRAINT nn NOT "
        "NULL CONSTRAINT ck CHECK (x > 0));\n",
    ),
    (
        "oracle",
        "CREATE TABLE p (id NUMBER CONSTRAINT pk_p PRIMARY KEY);\n"
        "CREATE TABLE a (id NUMBER CONSTRAINT pk_a PRIMARY KEY, code CHAR(2) CONSTRAINT uq_code "
        "UNIQUE, p_id NUMBER CONSTRAINT fk_p REFERENCES p (id), x NUMBER);\n",
    ),
    (
        "sqlite",
        "CREATE TABLE p (id INTEGER CONSTRAINT pk_p PRIMARY KEY AUTOINCREMENT);\n"
        "CREATE TABLE a (id INTEGER CONSTRAINT pk_a PRIMARY KEY, code TEXT CONSTRAINT uq_code "
        "UNIQUE, p_id INTEGER CONSTRAINT fk_p REFERENCES p (id), x INTEGER);\n",
    ),
]


@pytest.mark.parametrize(("dialect", "ddl"), NAMED)
def test_a_key_written_on_its_column_keeps_the_name_the_file_gives_it(
    dialect: str, ddl: str
) -> None:
    objects, _ = read_ddl(ddl, dialect, True)
    keys: dict[str, Any] = {o["name"]: o.get("constraints") for o in objects}
    assert [(k["constraint_type"], k["name"], k["fields"]) for k in keys["a"]] == [
        ("foreign_key", "fk_p", ["p_id"]),
        ("primary_key", "pk_a", ["id"]),
        ("unique", "uq_code", ["code"]),
    ]
    assert [k["name"] for k in keys["p"]] == ["pk_p"]
    assert keys["a"][0]["references"] == {"object": "p", "fields": ["id"]}


@pytest.mark.parametrize("dialect", ["tsql", "postgres", "mysql", "snowflake"])
def test_a_key_written_on_its_column_with_no_name_keeps_the_made_name(dialect: str) -> None:
    ddl = "CREATE TABLE a (id INT PRIMARY KEY, code CHAR(2) UNIQUE, p_id INT REFERENCES p (id))"
    ddl += "\nGO\n" if dialect == "tsql" else ";\n"
    (table,), _ = read_ddl(ddl, dialect, True)
    assert [k["name"] for k in table["constraints"]] == [
        "foreign_key_a_p_id",
        "primary_key_a_id",
        "unique_a_code",
    ]


def test_a_named_key_on_a_column_of_a_table_read_by_its_items() -> None:
    # T-SQL: ROWGUIDCOL makes the table read item by item; the key on the other column keeps
    # the name the file gives it
    ddl = "CREATE TABLE a (id INT ROWGUIDCOL, code CHAR(2) CONSTRAINT uq_code UNIQUE)\nGO\n"
    assert _read(ddl, "tsql") == ([("a", ["id", "code"], ["uq_code"])], [], ["a", "a.id"])


# --- a type sqlglot does not know ---------------------------------------------------------

# sqlglot refuses the whole statement, so the table is listed, with nothing lost too
UNKNOWN_TYPES = [
    ("g point NOT NULL", ("g", "point", "geography", False), ["t"]),
    ("`g h` int, `g` Polygon NULL", ("g", "Polygon", "geography", True), ["t", "t.g h"]),
    ("g MULTIPOINT COMMENT 'where'", ("g", "MULTIPOINT", "other", True), ["t"]),
    # words after the type that do not read either are cut, and the column is listed
    ("g POINT NOT NULL SRID 4326", ("g", "POINT", "geography", False), ["t", "t.g"]),
    ("g POINT SRID 4326 NOT NULL", ("g", "POINT", "geography", False), ["t", "t.g"]),
    # NOT NULL inside a check is not the column's
    ("g POINT SRID 4326 CHECK (g IS NOT NULL)", ("g", "POINT", "geography", True), ["t", "t.g"]),
]


@pytest.mark.parametrize(("item", "field", "listed"), UNKNOWN_TYPES)
def test_a_column_whose_type_the_parser_does_not_know_is_held(
    item: str, field: tuple[str, str, str, bool], listed: list[str]
) -> None:
    in_part: list[str] = []
    ddl = f"CREATE TABLE t (id INT PRIMARY KEY, {item}, n INT, SPATIAL INDEX sp (g));"
    objects, parser_types = read_ddl(ddl, "mysql", True, None, None, None, in_part)
    (table,) = objects
    held = {
        f["name"]: (f["name"], f["type"], f["type_class"], f["nullable"]) for f in table["fields"]
    }
    assert list(held) == ["id", "g", "n"]
    assert held["g"] == field
    assert [k["fields"] for k in table["constraints"]] == [["id"]]
    assert (sorted(set(in_part)), parser_types) == (listed, [])


def test_a_table_level_item_is_not_taken_for_a_column_of_an_unknown_type() -> None:
    for item in ("EXCLUDE USING gist (x WITH &&)", "PERIOD FOR p (a, b)", "FOO (x)"):
        in_part: list[str] = []
        ddl = f"CREATE TABLE t (id int, g interval day to second(3), {item});"
        (table,) = read_ddl(ddl, "postgres", True, None, None, None, in_part)[0]
        assert [f["name"] for f in table["fields"]] == ["id", "g"], item
        assert "t" in in_part


def test_oracle_a_scope_clause_is_no_column() -> None:
    in_part: list[str] = []
    ddl = "CREATE TABLE t (id int, SCOPE FOR (a) IS b);"
    (table,) = read_ddl(ddl, "oracle", True, None, None, None, in_part)[0]
    assert [f["name"] for f in table["fields"]] == ["id"]
    assert "t" in in_part
