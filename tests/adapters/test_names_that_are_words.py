"""A word of the language may be a name: ``event``, ``exists``, ``only``, ``describe``. What a word
means is decided by where it stands, and a name is read before a word is taken for syntax.

The rows are written as in ``test_held_or_said.py``. Each form that PostgreSQL or MySQL is said to
accept was run on PostgreSQL 16 or MySQL 8."""

from pathlib import Path
from typing import Any

import pytest

import factmodel.adapters.git as git
from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import read_ddl
from tests.adapters.test_held_or_said import Row, _check


def _read(text: str, dialect: str) -> tuple[Any, ...]:
    unread: list[int] = []
    in_part: list[str] = []
    objects, _ = read_ddl(text, dialect, True, unread, None, None, in_part)
    for obj in objects:  # the order of the keys follows their names
        obj.get("constraints", []).sort(key=lambda k: (k["constraint_type"], len(k["fields"])))
    return objects, unread, in_part


# --- one schema, each name in turn a word -------------------------------------------------

SCHEMA = {
    "postgres": """CREATE TABLE <t> (id int NOT NULL, <c> text, n int);
CREATE TABLE u (a int, b int, CONSTRAINT <k> UNIQUE (b));
ALTER TABLE ONLY <t> ADD CONSTRAINT pk PRIMARY KEY (id);
ALTER TABLE IF EXISTS u ADD CONSTRAINT <f> FOREIGN KEY (a) REFERENCES <t> (id) NOT VALID;
CREATE UNIQUE INDEX <i> ON public.<t> USING btree (<c>, n DESC);
COMMENT ON TABLE <t> IS 'the t';
COMMENT ON COLUMN <t>.<c> IS 'the c';
ALTER TABLE u DROP CONSTRAINT IF EXISTS <k>;
DROP INDEX IF EXISTS <i>;
CREATE VIEW v (p) AS SELECT <c> FROM <t>;
""",
    "mysql": """CREATE TABLE <t> (id int NOT NULL, <c> varchar(20), n int, UNIQUE KEY <k> (n));
CREATE TABLE u (a int, b int);
ALTER TABLE <t> ADD CONSTRAINT pk PRIMARY KEY (id);
ALTER TABLE u ADD CONSTRAINT <f> FOREIGN KEY (a) REFERENCES <t> (id);
CREATE UNIQUE INDEX <i> ON <t> (<c>, n DESC);
ALTER TABLE <t> DROP INDEX <k>;
DROP INDEX <i> ON <t>;
CREATE VIEW v (p) AS SELECT <c> FROM <t>;
""",
}
WORDS = {
    "postgres": (
        *("event", "task", "package", "trigger", "procedure", "exists", "if", "describe"),
        *("explain", "view", "type", "index", "key", "add", "temp", "enable", "valid"),
    ),
    "mysql": ("event", "task", "package", "only", "async", "view", "enforced", "enable"),
}


def _renamed(value: Any, plain: str, word: str) -> Any:
    if isinstance(value, dict):
        return {k: _renamed(v, plain, word) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_renamed(v, plain, word) for v in value]
    return word if value == plain else value


@pytest.mark.parametrize("slot", ["<t>", "<c>", "<k>", "<f>", "<i>"])
@pytest.mark.parametrize("dialect", ["postgres", "mysql"])
def test_a_word_as_a_name_reads_as_a_plain_name(dialect: str, slot: str) -> None:
    def text(name: str) -> str:
        out = SCHEMA[dialect]
        for other in ("<t>", "<c>", "<k>", "<f>", "<i>"):
            out = out.replace(other, name if other == slot else f"plain_{other[1]}")
        return out

    plain = _read(text("the_name"), dialect)
    objects, unread, in_part = plain
    assert [len(o.get("constraints", [])) for o in objects[:2]] == [
        2 if dialect == "postgres" else 3,
        2 if dialect == "postgres" else 1,
    ]
    assert (len(unread), in_part) == (2, [])  # the two drops
    for word in WORDS[dialect]:
        got = [*_read(text(word), dialect)]
        assert got == _renamed(plain, "the_name", word), (dialect, slot, word)


# --- where a word stands ------------------------------------------------------------------

STANDS: list[Row] = [
    # the kind of an object stands before its name
    (
        "oracle",
        "CREATE TABLE event (id int, code int);\nCREATE UNIQUE INDEX package ON event (code);",
        "event(id, code) [unique package(code)]",
        "",
        "",
    ),
    (
        "mssql",
        "CREATE TABLE task (id int, code int);\nGO\nCREATE UNIQUE INDEX ux ON task (code);\nGO",
        "task(id, code) [unique ux(code)]",
        "",
        "",
    ),
    ("postgres", "CREATE SCHEMA package CREATE TABLE t (a int);", "t(a)", "", ""),
    ("postgres", "CREATE TABLE a (b int);\nCREATE INDEX view ON a (b);", "a(b)", "", ""),
    (
        "mysql",
        "CREATE TABLE a (b int);\nCREATE UNIQUE INDEX view USING BTREE ON a (b);",
        "a(b) [unique view(b)]",
        "",
        "",
    ),
    # and after the words of a definer a routine is one still
    (
        "mysql",
        "CREATE TABLE a (b int);\nCREATE DEFINER=`index`@`%` PROCEDURE p () "
        "BEGIN SELECT 1; CREATE TABLE x (y int); END;",
        "a(b)",
        "",
        "",
    ),
    # a table named as a kind is read by its items too
    ("postgres", "CREATE TABLE type (a int, b int SPARSE);", "type(a, b)", "type, type.b", ""),
    # a phrase counts whole, and before a name
    (
        "postgres",
        "CREATE TABLE if (a int);\nALTER TABLE IF EXISTS if ADD CONSTRAINT exists UNIQUE (a);\n"
        "ALTER TABLE if DROP CONSTRAINT IF EXISTS exists;",
        "if(a) [unique exists(a)]",
        "",
        "a.sql:3",
    ),
    # PostgreSQL: ONLY is never a name, with parentheses or not
    (
        "postgres",
        "CREATE TABLE a (b int);\nALTER TABLE ONLY (a) ADD CONSTRAINT k UNIQUE (b);\n"
        "ALTER TABLE IF EXISTS ONLY a DROP CONSTRAINT k;",
        "a(b) [unique k(b)]",
        "",
        "a.sql:3",
    ),
    # MySQL: ONLY and CONCURRENTLY are names
    (
        "mysql",
        "CREATE TABLE only (a int, b int);\nALTER TABLE only ADD CONSTRAINT k UNIQUE (b);\n"
        "CREATE UNIQUE INDEX concurrently ON only (a);\nDROP TABLE only;",
        "only(a, b) [unique concurrently(a)] [unique k(b)]",
        "",
        "a.sql:4",
    ),
    (
        "mysql",
        "CREATE TABLE tables (a int);\nRENAME TABLE tables TO b;",
        "tables(a)",
        "",
        "a.sql:2",
    ),
    ("oracle", "CREATE TABLE object (a int);\nRENAME object TO b;", "object(a)", "", "a.sql:2"),
    # CONCURRENTLY with no name: the engine makes one; ASYNC before ON is a name
    (
        "postgres",
        "CREATE TABLE a (b int, c int);\nCREATE UNIQUE INDEX CONCURRENTLY ON a (b);\n"
        "CREATE UNIQUE INDEX async ON a (c);",
        "a(b, c) [unique async(c)] [unique unique_a_b(b)]",
        "",
        "",
    ),
    # PostgreSQL: INDEX and KEY are names of columns
    (
        "postgres",
        "CREATE TABLE a (key int, index int);\nALTER TABLE a DROP key CASCADE;\n"
        "ALTER TABLE a RENAME index TO i;\nALTER TABLE a ADD key int;\n"
        "ALTER TABLE a ADD index int;",
        "a(key, index)",
        "",
        "a.sql:2, a.sql:3, a.sql:4, a.sql:5",
    ),
    # a name after REFERENCES, then the words of the key
    (
        "postgres",
        "CREATE TABLE add (id int PRIMARY KEY);\nCREATE TABLE c (a int REFERENCES add NOT VALID);\n"
        "ALTER TABLE c ADD CONSTRAINT f FOREIGN KEY (a) REFERENCES add (id) NOT VALID;",
        "add(id!) [primary_key primary_key_add_id(id)]; "
        "c(a) [foreign_key f(a) -> add(id) off] [foreign_key foreign_key_c_a(a) -> add(id) off]",
        "",
        "",
    ),
    (
        "postgres",
        "CREATE TABLE describe (id int PRIMARY KEY);\nCREATE TABLE c (a int, CONSTRAINT f FOREIGN "
        "KEY (a) REFERENCES describe (id));\nCOMMENT ON TABLE describe IS 'it''s';",
        "c(a) [foreign_key f(a) -> describe(id)]; "
        'describe(id!) "it\'s" [primary_key primary_key_describe_id(id)]',
        "",
        "",
    ),
    # the name of a MySQL key, whatever word it is
    (
        "mysql",
        "CREATE TABLE a (n int, m int, o int, UNIQUE deferrable (n), UNIQUE KEY initially (m));\n"
        "ALTER TABLE a ADD UNIQUE KEY deferrable2 (n, m), "
        "ADD UNIQUE INDEX disable USING BTREE (o);",
        "a(n, m, o) [unique deferrable(n)] [unique deferrable2(n, m)] [unique disable(o)] "
        "[unique initially(m)]",
        "",
        "",
    ),
    (
        "mysql",
        "CREATE TABLE uu (d1 int, d2 int);\nALTER TABLE uu ADD UNIQUE KEY deferrable (d1, d2);",
        "uu(d1, d2) [unique deferrable(d1, d2)]",
        "",
        "",
    ),
    # a table named temp, and a column named as a word that begins a statement
    (
        "postgres",
        "CREATE TABLE a (b int);\nSELECT b INTO temp FROM a;\nSELECT b AS update INTO x FROM a;\n"
        "SELECT b INTO TEMP y FROM a;",
        "a(b)",
        "",
        "a.sql:2, a.sql:3",
    ),
    ("mssql", "CREATE TABLE a (b int);\nSELECT b INTO temp FROM a;", "a(b)", "", "a.sql:2"),
    (
        "mssql",
        "CREATE TABLE a (b int);\nGO\nSELECT 1 AS b INTO temp\nINSERT INTO a VALUES (1)\nGO",
        "a(b)",
        "",
        "a.sql:3",
    ),
]


@pytest.mark.parametrize("row", STANDS)
def test_a_word_is_read_by_where_it_stands(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


def test_a_comment_whose_text_is_no_single_string_is_named() -> None:
    table = "CREATE FOREIGN TABLE f (a int) SERVER s;\n"
    for text in ("COMMENT ON FOREIGN TABLE f IS E'x';", "COMMENT ON COLUMN f.a IS 'x'\n 'y';"):
        assert _read(table + text, "postgres")[1:] == ([2], []), text
    objects, unread, _ = _read(table + "COMMENT ON FOREIGN TABLE f IS 'x';", "postgres")
    assert (objects[0]["description"], unread) == ("x", [])


# --- a limit: a word that begins a statement ----------------------------------------------


def test_a_name_that_begins_a_statement_stops_or_is_named_and_reads_when_quoted() -> None:
    with pytest.raises(AdapterError) as raised:
        read_ddl("CREATE TABLE a (b int);\nCREATE TABLE drop (b int);", "postgres", True)
    assert str(raised.value) == (
        "2:14: sqlglot cannot read this statement (dialect postgres): "
        "Expected table name but got drop"
    )
    assert _read("CREATE TABLE function (a int);", "postgres") == ([], [1], [])
    assert _read("CREATE VIEW values AS SELECT 1 AS a;", "postgres") == ([], [1], [])
    # PostgreSQL takes any word after the dot of a schema, also one it reserves
    for text in ("CREATE TABLE ss.where (a int);", "CREATE TABLE ss.select (a int);"):
        with pytest.raises(AdapterError, match=r"^1:17: sqlglot cannot read this statement"):
            read_ddl(text, "postgres", True)
    reserved = "CREATE TABLE a (b int);\nCREATE VIEW v AS SELECT b FROM ss.where;\n"
    reserved += "ALTER TABLE a ADD CONSTRAINT k FOREIGN KEY (b) REFERENCES ss.where (b);"
    assert _read(reserved, "postgres")[1:] == ([2, 3], [])
    assert _read('CREATE TABLE ss."where" (a int);', "postgres")[1:] == ([], [])
    # a view whose query names such a column is named, and its name stops nothing
    view = "CREATE TABLE a (drop int);\nCREATE VIEW v AS SELECT drop FROM a;"
    assert _read(view, "postgres")[1:] == ([2], [])
    for word in ("comment", "path"):
        objects, unread, in_part = _read(f"CREATE TABLE a (b int, UNIQUE KEY {word} (b));", "mysql")
        assert (objects[0].get("constraints"), unread, in_part) == (None, [], ["a"])
        later = f"CREATE TABLE a (b int);\nALTER TABLE a ADD UNIQUE KEY {word} (b);"
        objects, unread, in_part = _read(later, "mysql")
        assert (objects[0].get("constraints"), unread, in_part) == (None, [2], [])
    try:  # sqlglot 30.40 reads this one
        objects = read_ddl("CREATE TABLE concurrently (a int);", "mysql", True)[0]
        assert [o["name"] for o in objects] == ["concurrently"]
    except AdapterError as error:
        assert str(error).endswith("Expected table name but got (")
    for name in ("drop", "alter", "insert", "values", "revoke", "rollback", "function"):
        text = f'CREATE TABLE "{name}" (a int);\nCREATE VIEW v AS SELECT a FROM "{name}";'
        objects, unread, in_part = _read(text, "postgres")
        assert ([o["name"] for o in objects], unread, in_part) == ([name, "v"], [], [])
    for name in ("concurrently", "rollback", "comment"):
        text = f"CREATE TABLE `{name}` (b int);\nALTER TABLE `{name}` ADD UNIQUE KEY `{name}` (b);"
        objects, unread, in_part = _read(text, "mysql")
        assert ([o["constraints"][0]["name"] for o in objects], unread, in_part) == ([name], [], [])


# --- a word where a column, a name or a list stands ----------------------------------------

WIDER: list[Row] = [
    # ``any`` and ``lateral`` are names in SQLite, and ``any`` in MySQL
    (
        "sqlite",
        "CREATE TABLE yy (e1 integer, any integer PRIMARY KEY, e3 integer, UNIQUE (any, e1));",
        "yy(e1, any!, e3) [primary_key primary_key_yy_any(any) off] "
        "[unique unique_yy_any_e1(any, e1) off]",
        "",
        "",
    ),
    ("sqlite", "CREATE TABLE yy (e1, any);", "yy(e1, any)", "", ""),
    (
        "mysql",
        "CREATE TABLE yy (e1 int, any int, UNIQUE KEY k (any));",
        "yy(e1, any) [unique k(any)]",
        "",
        "",
    ),
    # and where the table is read by its items
    ("mysql", "CREATE TABLE yy (e1 int, any POINT, e3 int);", "yy(e1, any, e3)", "yy", ""),
    (
        "mysql",
        "CREATE TABLE yy (any int, e2 int COLUMN_FORMAT FIXED);",
        "yy(any, e2)",
        "yy, yy.e2",
        "",
    ),
    (
        "sqlite",
        "CREATE TABLE tt (c1 int, lateral int, any int);\n"
        "CREATE VIEW v1 AS SELECT c1 AS w1, lateral FROM tt;\n"
        "CREATE VIEW v2 AS SELECT lateral, any, any AS b FROM tt;",
        "tt(c1, lateral, any); v1(w1, lateral); v2(lateral, any, b)",
        "",
        "",
    ),
    # the operator ANY and the word LATERAL stay what they are
    (
        "postgres",
        "CREATE VIEW v AS SELECT a = ANY (ARRAY[1, 2]) AS f, b FROM t, LATERAL (SELECT 1) x;",
        "v(f, b)",
        "",
        "",
    ),
    (
        "snowflake",
        "CREATE VIEW v AS SELECT a, b FROM t PIVOT (SUM(x) FOR q IN (ANY));",
        "v(a, b)",
        "",
        "",
    ),
    # a list of names after the view's name gives them all
    (
        "sqlite",
        "CREATE TABLE a (b int, any int);\nCREATE VIEW v (p, q) AS SELECT b, any x FROM a;",
        "a(b, any); v(p, q)",
        "",
        "",
    ),
    # outside T-SQL only FROM ends the list of a SELECT
    *(
        (
            "postgres",
            f"CREATE TABLE tt (c1 int, {word} text);\nSELECT {word} INTO nn FROM tt;\n"
            f"SELECT {word} FROM tt;",
            f"tt(c1, {word})",
            "",
            "a.sql:2",
        )
        for word in ("update", "set", "delete", "merge", "exec", "execute")
    ),
    # DuckDB has the grammar of PostgreSQL: INDEX is a column
    (
        "duckdb",
        "CREATE TABLE a (id int);\nALTER TABLE a ADD index integer;",
        "a(id)",
        "",
        "a.sql:2",
    ),
    (
        "duckdb",
        "CREATE TABLE a (id int, index int);\nALTER TABLE a RENAME index TO b;\n"
        "CREATE TABLE c (id int, index int);\nALTER TABLE c DROP index CASCADE;",
        "a(id, index); c(id, index)",
        "",
        "a.sql:2, a.sql:4",
    ),
    (
        "duckdb",
        "CREATE TABLE a (id integer, index integer);\nALTER TABLE a DROP index RESTRICT;",
        "a(id, index)",
        "",
        "a.sql:2",
    ),
    (
        "sqlite",
        "CREATE TABLE tt (c1 integer, any integer, b integer);\n"
        "CREATE VIEW vv AS SELECT DISTINCT any FROM tt;",
        "tt(c1, any, b); vv(any)",
        "",
        "",
    ),
    # Oracle does not reserve fetch; sqlglot loses it, in a query in parentheses too. A list of
    # names after the view's name gives the columns whatever the query has
    ("oracle", "CREATE VIEW v AS (SELECT fetch, a FROM t);", "v(a)", "v", ""),
    ("oracle", "CREATE VIEW v (p, q) AS SELECT fetch, a FROM t;", "v(p, q)", "", ""),
    (
        "sqlite",
        "CREATE VIEW v (p) AS SELECT fetch FROM t;\nCREATE VIEW w (p, q) AS SELECT * FROM t;",
        "v(p); w(p, q)",
        "",
        "",
    ),
    (
        "sqlite",
        "CREATE TABLE a (id int, key int);\nALTER TABLE a RENAME key TO b;",
        "a(id, key)",
        "",
        "a.sql:2",
    ),
    (
        "duckdb",
        "CREATE TABLE a (id int, partition int);\nALTER TABLE a DROP partition;",
        "a(id, partition)",
        "",
        "a.sql:2",
    ),
    # a table named add after its schema begins no action
    (
        "postgres",
        "CREATE TABLE s.add (id int PRIMARY KEY);\nCREATE TABLE a (id int, b int);\n"
        "ALTER TABLE a ADD CONSTRAINT k FOREIGN KEY (b) REFERENCES s.add (id);",
        "a(id, b) [foreign_key k(b) -> add(id)]; add(id!) [primary_key primary_key_add_id(id)]",
        "",
        "",
    ),
    # MySQL has no CONCURRENTLY
    (
        "mysql",
        "CREATE TABLE `concurrently` (id int);\nDROP TABLE concurrently;",
        "concurrently(id)",
        "",
        "a.sql:2",
    ),
    (
        "mysql",
        "CREATE VIEW `concurrently` AS SELECT 1 AS a;\nDROP VIEW concurrently;",
        "concurrently(a)",
        "",
        "a.sql:2",
    ),
]


@pytest.mark.parametrize("row", WIDER)
def test_a_word_where_a_column_a_name_or_a_list_stands(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


def test_a_column_sqlglot_takes_for_a_value_is_said_and_reads_when_quoted() -> None:
    words = {"sqlite": ("true", "false", "current_user", "current_date", "like")}
    for dialect, names in {**words, "postgres": ("exclude",)}.items():
        for name in names:
            for written, held, said in ((name, ["b"], ["a"]), (f'"{name}"', ["b", name], [])):
                text = f"CREATE TABLE a (b int, {written} int);"
                objects, unread, in_part = _read(text, dialect)
                got = [f["name"] for f in objects[0]["fields"]]
                assert (got, unread, in_part) == (held, [], said), (dialect, written)
    # an item of a view's query that sqlglot does not read
    for item, held, said in (
        ("b, any x", ["b"], ["v"]),
        ('b, "any" x', ["b", "x"], []),
        ("fetch, b", ["b"], ["v"]),
        ('"fetch", b', ["fetch", "b"], []),
    ):
        objects, unread, in_part = _read(f"CREATE VIEW v AS SELECT {item} FROM a;", "sqlite")
        got = [f["name"] for f in objects[0]["fields"]]
        assert (got, unread, in_part) == (held, [], said), item
    # and a name of a view's own list
    for names, held, said in (
        ("a, current_date", ["a"], ["v"]),
        ("true, a", ["a"], ["v"]),
        ('a, "current_date"', ["a", "current_date"], []),
    ):
        objects, unread, in_part = _read(
            f"CREATE VIEW v ({names}) AS SELECT b, c FROM t;", "sqlite"
        )
        got = [f["name"] for f in objects[0]["fields"]]
        assert (got, unread, in_part) == (held, [], said), names


def test_a_type_of_the_files_named_as_a_type_sqlglot_knows_is_read_as_that_type() -> None:
    for name, read in (
        ("mood", ("mood", "other")),
        ("uint", ("uint", "integer")),
        ("number", ("number", "decimal")),
        ("autoincrement", ("UNKNOWN", "other")),
    ):
        text = f"CREATE TYPE {name} AS ENUM ('a', 'b');\nCREATE TABLE t (a {name});"
        objects, _, in_part = _read(text, "duckdb")
        assert [(f["type"], f["type_class"]) for f in objects[0]["fields"]] == [read], name
        assert in_part == []
    for dialect, text, read in (
        (
            "postgres",
            "CREATE TYPE number AS ENUM ('a');\nCREATE TABLE t (a number);",
            [("number", "decimal")],
        ),
        (
            "postgres",
            "CREATE TYPE uint AS ENUM ('a');\nCREATE TABLE t (a uint);",
            [("uint", "integer")],
        ),
        (
            "oracle",
            "CREATE TYPE money AS OBJECT (n NUMBER);\n/\nCREATE TABLE t (a money);",
            [("money", "decimal")],
        ),
        (
            "tsql",
            "CREATE TYPE [dbo].[Name] FROM nvarchar(50)\nGO\n"
            "CREATE TABLE t ([c] [Name], [a] [dbo].[Name])\nGO\n",
            [("Name", "text"), ("dbo.Name", "other")],
        ),
    ):
        objects, unread, in_part = _read(text, dialect)
        assert [(f["type"], f["type_class"]) for f in objects[0]["fields"]] == read, dialect
        assert (unread, in_part) == ([], []), dialect


def test_any_after_the_name_of_a_column_is_its_type() -> None:
    text = "CREATE TABLE t (a INTEGER, any ANY NOT NULL, b ANY, c ANY) STRICT;"
    objects, fallback = read_ddl(text, "sqlite", False)[:2]
    got = [(f["name"], f["type"], f["nullable"]) for f in objects[0]["fields"]]
    assert got[1:] == [("any", "ANY", False), ("b", "ANY", True), ("c", "ANY", True)]
    assert fallback == []


def test_the_items_of_a_view_s_query_are_counted_as_the_engine_counts_them() -> None:
    for dialect, query in (
        ("postgres", "SELECT a IS DISTINCT FROM b AS p, q FROM t"),
        ("postgres", "SELECT DISTINCT ON (a, b) p, coalesce(q, r) AS q FROM t WHERE a IN (1, 2)"),
        ("postgres", "SELECT a < t.from AS p, t.limit > 1 AS q FROM t"),
        ("postgres", "(SELECT p, q FROM t) UNION ALL (SELECT a, b FROM t)"),
        ("postgres", "SELECT 1 AS p, 2 AS q EXCEPT SELECT 1, 2"),
        ("postgres", "WITH w (a, b, c) AS (SELECT 1, 2, 3) SELECT a AS p, b AS q FROM w"),
        ("bigquery", "SELECT ARRAY<STRUCT<a INT64, b INT64>>[] AS p, q, FROM t"),
        ("duckdb", "SELECT {'a': 1, 'b': 2} AS p, [1, 2] AS q FROM t"),
        ("duckdb", "FROM t SELECT p, q"),
        ("sqlite", "SELECT a AS p, window AS q FROM t WINDOW w AS (PARTITION BY a, b)"),
        ("oracle", "SELECT /*+ INDEX(a ix), FULL(b) */ p, q FROM t"),
        ("tsql", "SELECT TOP 10 p, q = b FROM t ORDER BY a, b"),
        # with no FROM the clause after the list holds no comma outside parentheses
        ("duckdb", "SELECT 1 AS p, 2 AS q WHERE 1 IN (1, 2)"),
        ("duckdb", "SELECT 1 AS p, count(*) AS q HAVING count(*) IN (1, 2)"),
        ("duckdb", "SELECT 1 AS p, 2 AS q QUALIFY row_number() OVER (ORDER BY 1, 2) = 1"),
        ("sqlite", "SELECT 1 AS p, 2 AS q WHERE 1 IN (1, 2)"),
    ):
        objects, unread, in_part = _read(f"CREATE VIEW v AS {query};", dialect)
        names = [f["name"] for f in objects[0]["fields"]]
        assert (names, unread, in_part) == (["p", "q"], [], []), (dialect, query)
    for item in ("window", "window AS p, a", "a window, b"):  # a name, not the clause
        assert _read(f"CREATE VIEW v AS SELECT {item} FROM t;", "sqlite")[1:] == ([], []), item


@pytest.mark.parametrize(
    ("dialect", "query", "held", "said"),
    [
        # DuckDB 2.0.0 makes a, a_1 and SQLite 3.53.1 a, a:1 of them
        ("duckdb", "v AS SELECT a, t.a FROM t", ["a"], ["v"]),
        ("sqlite", "v AS SELECT a, t.a FROM t", ["a"], ["v"]),
        ("duckdb", "v AS SELECT a, b AS A, b FROM t", ["a", "b"], ["v"]),
        ("sqlite", 'v AS SELECT a, b AS "A", b FROM t', ["a", "b"], ["v"]),
        ("sqlite", "v (p, q) AS SELECT a, t.a FROM t", ["p", "q"], []),
        ("duckdb", "v (p) AS SELECT b, a, t.a FROM t", ["p", "a"], ["v"]),
        # PostgreSQL 16 refuses the first, and takes the second for two names
        ("postgres", "v AS SELECT a, t.a FROM t", ["a"], ["v"]),
        ("postgres", 'v AS SELECT a, b AS "A" FROM t', ["a", "A"], []),
        # both engines fold the ASCII letters only: É and é are two names, x and X one
        ("duckdb", 'v AS SELECT a AS "É", b AS "é" FROM t', ["É", "é"], []),
        ("sqlite", 'v AS SELECT a AS "É", b AS "é" FROM t', ["É", "é"], []),
        ("duckdb", "v AS SELECT a AS x, b AS X FROM t", ["x"], ["v"]),
        ("sqlite", "v AS SELECT a AS x, b AS X FROM t", ["x"], ["v"]),
    ],
)
def test_an_object_holds_one_field_of_a_name(
    dialect: str, query: str, held: list[str], said: list[str]
) -> None:
    objects, unread, in_part = _read(f"CREATE VIEW {query};", dialect)
    assert ([f["name"] for f in objects[0]["fields"]], unread, in_part) == (held, [], said)
    # a table made by such a query gives no object: it is named, as every such table is
    if "(" not in query:
        assert _read(f"CREATE TABLE {query};", dialect) == ([], [1], [])


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite"])
def test_a_table_holds_two_names_that_differ_beyond_ascii(dialect: str) -> None:
    objects, unread, in_part = _read('CREATE TABLE x ("É" int, "é" int, a int, "A" int);', dialect)
    assert [f["name"] for f in objects[0]["fields"]] == ["É", "é", "a"]
    assert (unread, in_part) == ([], ["x"])
    objects, unread, in_part = _read('CREATE TABLE x ("É" int, "é" int);', dialect)
    assert ([f["name"] for f in objects[0]["fields"]], unread, in_part) == (["É", "é"], [], [])


def test_a_table_with_one_column_twice_holds_it_once() -> None:
    objects, unread, in_part = _read("CREATE TABLE t (a int, b int, a text);", "sqlite")
    assert [(f["name"], f["type"]) for f in objects[0]["fields"]] == [("a", "int"), ("b", "int")]
    assert (unread, in_part) == ([], ["t"])


# --- whatever sqlglot raises --------------------------------------------------------------

UU = "CREATE TABLE uu (a int);\n"


def test_any_error_of_sqlglot_goes_the_way_of_a_parse_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # sqlglot 30.24 raises a TypeError on this one
    rename = "ALTER TABLE uu RENAME CONSTRAINT default TO r1;"
    assert [o["name"] for o in _read(UU + rename, "postgres")[0]] == ["uu"]

    parse = git.sqlglot.parse

    def failing(text: str, **options: Any) -> Any:
        if "broken" in text:
            raise KeyError("no\nsuch word")
        return parse(text, **options)

    monkeypatch.setattr(git.sqlglot, "parse", failing)
    view = UU + "CREATE VIEW broken AS SELECT a FROM uu;"
    assert _read(view, "postgres")[1:] == ([2], [])  # named, as a view that does not parse
    with pytest.raises(AdapterError) as raised:
        _read(UU + "CREATE TABLE broken (a int);", "postgres")
    assert str(raised.value) == (
        "2:1: sqlglot cannot read this statement (dialect postgres): "
        "sqlglot failed (KeyError: 'no\\nsuch word')"
    )


def test_any_error_of_sqlglot_on_one_type_costs_the_text_of_the_type_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing(text: str, **options: Any) -> Any:
        raise KeyError(text)

    monkeypatch.setattr(git.sqlglot, "parse_one", failing)
    objects, unread, in_part = _read("CREATE TABLE a (b varchar(20), c int);", "postgres")
    assert ([f["name"] for f in objects[0]["fields"]], unread, in_part) == (["b", "c"], [], [])


def test_any_error_of_the_tokenizer_stops_with_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(self: Any, text: str) -> Any:
        raise RuntimeError("out of\nwords")

    tokenizer = git.Dialect.get_or_raise("postgres").tokenizer_class
    monkeypatch.setattr(tokenizer, "tokenize", failing)
    with pytest.raises(AdapterError) as raised:
        _read(UU, "postgres")
    assert str(raised.value) == (
        "1:1: sqlglot cannot read this statement (dialect postgres): "
        "sqlglot failed (RuntimeError: out of words)"
    )


# --- the column list of an action ---------------------------------------------------------

ACTIONS: list[Row] = [
    (
        "postgres",
        "CREATE TABLE a (x int, y int, PRIMARY KEY (x, y));\n"
        "CREATE TABLE c (x int, y int, CONSTRAINT f FOREIGN KEY (x, y) REFERENCES a (x, y) "
        "ON DELETE SET NULL (y) NOT VALID);",
        "a(x!, y!) [primary_key primary_key_a_x_y(x, y)]; "
        "c(x, y) [foreign_key f(x, y) -> a(x, y) off]",
        "",
        "",
    ),
    (
        "postgres",
        "CREATE TABLE a (x int PRIMARY KEY);\nCREATE TABLE c (x int REFERENCES a ON DELETE SET "
        "DEFAULT (x), y int);\nALTER TABLE ONLY c ADD CONSTRAINT f FOREIGN KEY (y) REFERENCES "
        "a(x) ON UPDATE CASCADE ON DELETE SET NULL (y) DEFERRABLE;",
        "a(x!) [primary_key primary_key_a_x(x)]; "
        "c(x, y) [foreign_key f(y) -> a(x)] [foreign_key foreign_key_c_x(x) -> a(x)]",
        "",
        "",
    ),
]


@pytest.mark.parametrize("row", ACTIONS)
def test_a_column_list_after_set_null_is_of_the_action(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# --- rows no test held --------------------------------------------------------------------

TWO = "CREATE TABLE p (id int, n int, CONSTRAINT pk PRIMARY KEY (id), CONSTRAINT uq UNIQUE (n));\n"
TWO_HELD = "p({}, n) [primary_key pk(id){}] [unique uq(n)]"
CASE = "CREATE TABLE a (id int PRIMARY KEY);\n"
CASE_HELD = "a(id!) [primary_key primary_key_a_id(id)]; c(a_id) [foreign_key fk(a_id) -> a(id){}]"

MISSED: list[Row] = [
    # DISABLE ... CASCADE reaches the foreign keys to that key, not those to another
    (
        "oracle",
        TWO + "CREATE TABLE c (a int, b int, CONSTRAINT f1 FOREIGN KEY (a) REFERENCES p (id), "
        "CONSTRAINT f2 FOREIGN KEY (b) REFERENCES p (n));\n"
        "ALTER TABLE p DISABLE CONSTRAINT pk CASCADE;",
        "c(a, b) [foreign_key f1(a) -> p(id) off] [foreign_key f2(b) -> p(n)]; "
        + TWO_HELD.format("id", " off"),
        "",
        "",
    ),
    # a statement that misses its key by case only is named
    (
        "postgres",
        CASE + "CREATE TABLE c (a_id int);\nALTER TABLE c ADD CONSTRAINT fk FOREIGN KEY (a_id) "
        "REFERENCES a (id) NOT VALID;\nALTER TABLE c VALIDATE CONSTRAINT FK;",
        CASE_HELD.format(" off"),
        "",
        "a.sql:4",
    ),
    (
        "mssql",
        CASE + "CREATE TABLE c (a_id int, CONSTRAINT fk FOREIGN KEY (a_id) REFERENCES a (id));\n"
        "ALTER TABLE c NOCHECK CONSTRAINT FK;",
        CASE_HELD.format(""),
        "",
        "a.sql:3",
    ),
    (
        "oracle",
        CASE + "CREATE TABLE c (a_id int, CONSTRAINT fk FOREIGN KEY (a_id) REFERENCES a (id));\n"
        "ALTER TABLE c DISABLE CONSTRAINT FK;",
        CASE_HELD.format(""),
        "",
        "a.sql:3",
    ),
    # a part of an index with an order is a column still
    (
        "postgres",
        "CREATE TABLE a (n int, id int);\nCREATE UNIQUE INDEX u1 ON a (n DESC);\n"
        "CREATE UNIQUE INDEX u2 ON a USING btree (n, id DESC NULLS LAST);",
        "a(n, id) [unique u1(n)] [unique u2(n, id)]",
        "",
        "",
    ),
    # T-SQL, one batch: the WHERE of the next statement is not the index's
    (
        "mssql",
        "CREATE TABLE a (n int);\nGO\nCREATE UNIQUE INDEX ux ON a (n)\n"
        "SELECT * FROM a WHERE n = 1\nGO\n",
        "a(n) [unique ux(n)]",
        "",
        "",
    ),
    # what makes no table of the catalog is not named
    (
        "mssql",
        "CREATE TABLE a (n int);\nGO\nEXEC('CREATE TABLE #t (id int)')\nGO\n",
        "a(n)",
        "",
        "",
    ),
    (
        "postgres",
        "CREATE TABLE a (n int);\nSELECT n INTO GLOBAL TEMPORARY g FROM a;\n"
        "SELECT n INTO LOCAL TEMP l FROM a;",
        "a(n)",
        "",
        "",
    ),
    (
        "mssql",
        "CREATE TABLE a (n int);\nGO\nSELECT 1\nINSERT INTO a VALUES (1)\nGO\n",
        "a(n)",
        "",
        "",
    ),
]


@pytest.mark.parametrize("row", MISSED)
def test_what_no_row_held_at_the_review(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# As DBMS_METADATA writes a schema: every key with the words of its index, then the index of that
# key under the same name, storage words on each, and the state of the key last.
STORAGE = '\n  PCTFREE 10 INITRANS 2 MAXTRANS 255\n  TABLESPACE "DATA"'
ORACLE_DUMP = f"""
  CREATE TABLE "LIB"."BOOK"
   (\t"BOOK_ID" NUMBER(10,0) NOT NULL ENABLE,
\t"ISBN" VARCHAR2(13 CHAR) NOT NULL ENABLE,
\t"TITLE" VARCHAR2(200),
\t CONSTRAINT "BOOK_PK" PRIMARY KEY ("BOOK_ID")
  USING INDEX{STORAGE}  ENABLE,
\t CONSTRAINT "BOOK_ISBN_UK" UNIQUE ("ISBN")
  USING INDEX{STORAGE}  ENABLE
   ) SEGMENT CREATION DEFERRED{STORAGE} ;

  CREATE TABLE "LIB"."LOAN"
   (\t"LOAN_ID" NUMBER(12,0) GENERATED ALWAYS AS IDENTITY MINVALUE 1 START WITH 1  NOT NULL ENABLE,
\t"BOOK_ID" NUMBER(10,0) NOT NULL ENABLE,
\t"OLD_BOOK_ID" NUMBER(10,0),
\t"SLIP" VARCHAR2(30),
\t"LINE" NUMBER(5,0),
\t CONSTRAINT "LOAN_LINE_CK" CHECK (line > 0) ENABLE,
\t CONSTRAINT "LOAN_PK" PRIMARY KEY ("LOAN_ID")
  USING INDEX{STORAGE}  ENABLE,
\t CONSTRAINT "LOAN_SLIP_UK" UNIQUE ("SLIP", "BOOK_ID")
  USING INDEX{STORAGE}  ENABLE NOVALIDATE,
\t CONSTRAINT "LOAN_BOOK_FK" FOREIGN KEY ("BOOK_ID")
\t  REFERENCES "LIB"."BOOK" ("BOOK_ID") ON DELETE CASCADE ENABLE,
\t CONSTRAINT "LOAN_OLD_FK" FOREIGN KEY ("OLD_BOOK_ID")
\t  REFERENCES "LIB"."BOOK" ("BOOK_ID") DISABLE
   ) SEGMENT CREATION DEFERRED{STORAGE} ;

  CREATE UNIQUE INDEX "LIB"."BOOK_PK" ON "LIB"."BOOK" ("BOOK_ID"){STORAGE} ;
  CREATE UNIQUE INDEX "LIB"."BOOK_ISBN_UK" ON "LIB"."BOOK" ("ISBN"){STORAGE} ;
  CREATE UNIQUE INDEX "LIB"."BOOK_TITLE_UX" ON "LIB"."BOOK" (UPPER("TITLE")){STORAGE} ;
  CREATE UNIQUE INDEX "LIB"."LOAN_PK" ON "LIB"."LOAN" ("LOAN_ID"){STORAGE} ;
  CREATE UNIQUE INDEX "LIB"."LOAN_SLIP_UK" ON "LIB"."LOAN" ("SLIP", "BOOK_ID"){STORAGE} ;
  CREATE UNIQUE INDEX "LIB"."LOAN_LINE_UX" ON "LIB"."LOAN" ("SLIP", "LINE"){STORAGE} ;
  CREATE INDEX "LIB"."LOAN_BOOK_IX" ON "LIB"."LOAN" ("BOOK_ID"){STORAGE} ;

  CREATE OR REPLACE FORCE EDITIONABLE VIEW "LIB"."ON_LOAN" ("BOOK_ID", "TIMES") AS
  select book_id, count(*) from lib.loan group by book_id;

   COMMENT ON COLUMN "LIB"."BOOK"."ISBN" IS 'The number on the cover';
   COMMENT ON TABLE "LIB"."ON_LOAN"  IS 'How often each book went out';
"""


def test_a_schema_as_dbms_metadata_writes_it(tmp_path: Path) -> None:
    objects = (
        'BOOK(BOOK_ID!, ISBN!="The number on the cover", TITLE) '
        "[primary_key BOOK_PK(BOOK_ID)] [unique BOOK_ISBN_UK(ISBN)]; "
        "LOAN(LOAN_ID!, BOOK_ID!, OLD_BOOK_ID, SLIP, LINE) "
        "[foreign_key LOAN_BOOK_FK(BOOK_ID) -> BOOK(BOOK_ID)] "
        "[foreign_key LOAN_OLD_FK(OLD_BOOK_ID) -> BOOK(BOOK_ID) off] "
        "[primary_key LOAN_PK(LOAN_ID)] [unique LOAN_LINE_UX(SLIP, LINE)] "
        "[unique LOAN_SLIP_UK(SLIP, BOOK_ID) off]; "
        'ON_LOAN(BOOK_ID, TIMES) "How often each book went out"'
    )
    # sqlglot does not read all the words of the identity column, and that is said
    _check(tmp_path, ("oracle", ORACLE_DUMP, objects, "LOAN, LOAN.LOAN_ID", ""))


def test_the_index_of_a_key_gives_no_second_key(tmp_path: Path) -> None:
    ddl = (
        'CREATE TABLE "BOOK" ("ID" int, CONSTRAINT "BOOK_PK" PRIMARY KEY ("ID"));\n'
        'CREATE UNIQUE INDEX "BOOK_PK" ON "BOOK" ("ID");'
    )
    _check(tmp_path, ("oracle", ddl, "BOOK(ID!) [primary_key BOOK_PK(ID)]", "", ""))


# --- the work of statements that hold nothing ---------------------------------------------


class _Counted(str):
    """A text that counts the characters ``count`` goes over when it begins at the top."""

    passed = 0

    def count(self, sub: str, start: Any = 0, end: Any = None, /) -> int:
        if not start:
            _Counted.passed += len(self) if end is None else end
        return super().count(sub, start, end)


def _lines(kind: str, number: int) -> str:
    made = {
        "drop": "DROP TABLE IF EXISTS t{};\n",
        "comment": "COMMENT ON COLUMN a.b IS 'text {}';\n",
        "insert": "INSERT INTO a (b) VALUES ({});\n",
    }[kind]
    return "CREATE TABLE a (b int);\n" + "".join(made.format(n) for n in range(number))


@pytest.mark.parametrize("kind", ["drop", "comment", "insert"])
def test_a_statement_that_gives_no_object_is_gone_over_once(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked, parsed = [0], [0]
    pieces, parse = git._pieces, git.sqlglot.parse

    def counted_pieces(tokens: Any) -> Any:
        looked[0] += 1
        return pieces(tokens)

    def counted_parse(sql: str, *args: Any, **kwargs: Any) -> Any:
        parsed[0] += 1
        return parse(sql, *args, **kwargs)

    monkeypatch.setattr(git, "_pieces", counted_pieces)
    monkeypatch.setattr(git.sqlglot, "parse", counted_parse)
    _Counted.passed = 0
    read_ddl(_Counted(_lines(kind, 300)), "postgres", True)
    assert looked[0] == 301  # its tables are looked for once
    assert parsed[0] == 1  # the table alone goes to sqlglot
    assert _Counted.passed == 0  # its line is not counted from the top of the file
