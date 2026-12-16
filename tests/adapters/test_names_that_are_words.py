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
