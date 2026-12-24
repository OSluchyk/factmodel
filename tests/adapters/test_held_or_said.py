"""What a file says about a table, a view, a column, a key or a description is held, named in a
list, or stops the snapshot (``docs/adapters/reading-ddl.md``).

A row is ``(engine, files, objects, read_in_part, statements_not_read)``, and the lists are
joined by a comma. An object is written ``name(column, column!) [kind name(columns) ->
target(columns) off]``: ``!`` is ``nullable: false``, ``off`` is ``enforced: false``, and a
description follows as ``="text"`` on a column and ``"text"`` on an object. The answers are
written by hand; each was compared with the catalog of PostgreSQL, MySQL or Oracle where one of
them runs the form."""

import subprocess
from pathlib import Path
from typing import Any

import pytest
import sqlglot

import factmodel.adapters.git as git
from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import GitAdapter, read_ddl
from factmodel.model.types import Snapshot, SnapshotObject, Source

Files = str | dict[str, str | bytes]
Row = tuple[str, Files, str, str, str]


def _shown(obj: SnapshotObject) -> str:
    fields = [
        f.name
        + ("" if f.nullable else "!")
        + (f'="{f.description}"' if f.description is not None else "")
        for f in obj.fields
    ]
    out = f"{obj.name}({', '.join(fields)})"
    if obj.description is not None:
        out += f' "{obj.description}"'
    for key in sorted(obj.constraints or [], key=lambda k: (k.constraint_type, k.name or "")):
        ref = key.references
        to = f" -> {ref.object}({', '.join(ref.fields)})" if ref else ""
        off = "" if key.enforced else " off"
        out += f" [{key.constraint_type} {key.name}({', '.join(key.fields)}){to}{off}]"
    return out


def _snapshot(folder: Path, engine: str, files: Files, **over: Any) -> Snapshot:
    if not folder.exists():
        folder.mkdir()
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        for name, text in ({"a.sql": files} if isinstance(files, str) else files).items():
            (folder / name).write_bytes(text if isinstance(text, bytes) else text.encode())
    data = {
        "kind": "source",
        "id": "s",
        "title": "S",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": engine,
        "location": str(folder),
        "revision": "worktree",
        **over,
    }
    return GitAdapter().snapshot(Source.model_validate(data), folder)


def _check(tmp_path: Path, row: Row) -> Snapshot:
    engine, files, objects, in_part, not_read = row
    snap = _snapshot(tmp_path / "repo", engine, files)
    said = snap.extensions or {}
    assert (
        "; ".join(_shown(o) for o in snap.objects),
        ", ".join(said.get("read_in_part") or []),
        ", ".join(said.get("statements_not_read") or []),
    ) == (objects, in_part, not_read)
    return snap


A = "CREATE TABLE a (id int);\n"
PK = "CREATE TABLE a (id int PRIMARY KEY);\n"
PK_HELD = "a(id!) [primary_key primary_key_a_id(id)]"
FK = "CONSTRAINT fk FOREIGN KEY (a_id) REFERENCES a (id)"
FK_HELD = "c(a_id) [foreign_key fk(a_id) -> a(id)]"
FK_OFF = "c(a_id) [foreign_key fk(a_id) -> a(id) off]"


# --- columns taken from another table ----------------------------------------------------

TAKEN: list[Row] = [
    ("postgres", A + "CREATE TABLE b (LIKE a INCLUDING ALL);", "a(id); b()", "b", ""),
    ("postgres", "CREATE TABLE b (x int, LIKE s.a, y int);", "b(x, y)", "b", ""),
    ("mysql", "CREATE TABLE b (LIKE a);", "b()", "b", ""),
    ("postgres", "CREATE TABLE b (x int) INHERITS (s.a, c);", "b(x)", "b", ""),
    ("postgres", "CREATE TABLE b () INHERITS (a);", "b()", "b", ""),
    # no parenthesis: the statement gives no table
    ("mysql", "CREATE TABLE b LIKE a;", "", "", "a.sql:1"),
    # nothing is taken
    ("postgres", "CREATE TABLE b ();", "b()", "", ""),
    ("postgres", 'CREATE TABLE b ("like" int, "inherits" int);', "b(like, inherits)", "", ""),
    ("postgres", "CREATE TABLE b (x text CHECK (x LIKE 'a%'));", "b(x)", "", ""),
]


@pytest.mark.parametrize("row", TAKEN)
def test_columns_taken_from_another_table_are_named(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# --- the columns of a view ---------------------------------------------------------------

VIEWS: list[Row] = [
    ("postgres", "CREATE VIEW v (p, q) AS SELECT a, b FROM t;", "v(p, q)", "", ""),
    ("postgres", "CREATE VIEW v (p) AS SELECT a, b FROM t;", "v(p, b)", "", ""),
    ("postgres", "CREATE VIEW v (n) AS SELECT count(*) FROM t;", "v(n)", "", ""),
    ("mssql", "CREATE VIEW [dbo].[v] ([p], [q r]) AS SELECT a, b FROM t;", "v(p)", "v, v.q r", ""),
    (
        "snowflake",
        "CREATE VIEW v (p COMMENT 'the p', q) COMMENT = 'the v' AS SELECT a, b FROM t;",
        'v(p="the p", q) "the v"',
        "",
        "",
    ),
    (
        "bigquery",
        "CREATE VIEW d.v (p, q OPTIONS(description='the q')) AS SELECT a, b FROM t;",
        'v(p, q="the q")',
        "",
        "",
    ),
    # a star names no column, with a list too: the columns after the list's are not known
    ("postgres", "CREATE VIEW v AS SELECT * FROM t;", "v()", "v", ""),
    ("postgres", "CREATE VIEW v AS SELECT t.*, a AS z FROM t;", "v(z)", "v", ""),
    ("postgres", "CREATE VIEW v (p) AS SELECT * FROM t;", "v(p)", "v", ""),
    # an expression with no name of its own: the name an engine makes is not guessed
    ("postgres", "CREATE VIEW v AS SELECT count(*), b FROM t;", "v(b)", "v", ""),
    ("postgres", "CREATE VIEW v AS SELECT b, 1 FROM t UNION SELECT c, 2 FROM u;", "v(b)", "v", ""),
    ("postgres", "CREATE VIEW v AS SELECT n::text, b FROM t;", "v(n, b)", "", ""),
    # words of Oracle between CREATE and VIEW
    (
        "oracle",
        'CREATE OR REPLACE FORCE EDITIONABLE VIEW "S"."V" ("P") AS SELECT a FROM t;',
        "V(P)",
        "",
        "",
    ),
]


@pytest.mark.parametrize("row", VIEWS)
def test_a_view_has_the_names_it_gives_its_columns(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# --- MySQL keys --------------------------------------------------------------------------

MYSQL_KEYS: list[Row] = [
    ("mysql", "CREATE TABLE t (b int, UNIQUE KEY uq (b));", "t(b) [unique uq(b)]", "", ""),
    ("mysql", "CREATE TABLE t (b int, UNIQUE `u q` (b));", "t(b) [unique u q(b)]", "", ""),
    ("mysql", "CREATE TABLE t (b int, UNIQUE KEY (b));", "t(b) [unique unique_t_b(b)]", "", ""),
    (
        "mysql",
        "CREATE TABLE t (b int, CONSTRAINT c UNIQUE INDEX uq (b));",
        "t(b) [unique uq(b)]",
        "",
        "",
    ),
    ("mysql", "CREATE TABLE t (b int, CONSTRAINT c UNIQUE (b));", "t(b) [unique c(b)]", "", ""),
    (
        "mysql",
        "CREATE TABLE t (b int);\nALTER TABLE t ADD UNIQUE INDEX uq (b);",
        "t(b) [unique uq(b)]",
        "",
        "",
    ),
    # a key on the first characters of a column is true of the column; its length is lost
    (
        "mysql",
        "CREATE TABLE t (n varchar(50), PRIMARY KEY (n(10)));",
        "t(n!) [primary_key primary_key_t_n(n)]",
        "t",
        "",
    ),
    (
        "mysql",
        "CREATE TABLE t (n varchar(50), i int, UNIQUE KEY uq (i, n(10)));",
        "t(n, i) [unique uq(i, n)]",
        "t",
        "",
    ),
    (
        "mysql",
        {
            "a.sql": "CREATE TABLE t (n varchar(50));",
            "b.sql": "ALTER TABLE t ADD PRIMARY KEY (n(10));",
        },
        "t(n!) [primary_key primary_key_t_n(n)]",
        "t",
        "",
    ),
    # a key on an expression names no column
    ("mysql", "CREATE TABLE t (n text, UNIQUE KEY uq ((lower(n))));", "t(n)", "t", ""),
    (
        "mysql",
        "CREATE TABLE t (n text);\nALTER TABLE t ADD UNIQUE KEY uq ((lower(n)));",
        "t(n)",
        "t",
        "",
    ),
    # a prefix key sqlglot does not read: the key is lost and the table named
    ("mysql", "CREATE TABLE t (n text, i int, PRIMARY KEY (i, n(10) DESC));", "t(n, i)", "t", ""),
    # an index that is not unique is no key
    ("mysql", "CREATE TABLE t (n text, KEY k (n(10)), INDEX j (n(5)));", "t(n)", "", ""),
]


@pytest.mark.parametrize("row", MYSQL_KEYS)
def test_a_mysql_key_has_the_name_of_its_index_and_whole_columns(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# --- descriptions ------------------------------------------------------------------------

PROPERTY = (
    "EXEC sys.sp_addextendedproperty @name=N'MS_Description', @value=N'x', "
    "@level0type=N'SCHEMA', @level0name=N'dbo', @level1type=N'TABLE', @level1name=N'{}'"
)
TWO = {"a.sql": A, "b.sql": "COMMENT ON TABLE a IS 'x';\nCOMMENT ON COLUMN a.id IS 'y';"}
DESCRIPTIONS: list[Row] = [
    ("postgres", TWO, 'a(id="y") "x"', "", ""),
    ("postgres", {"a.sql": "COMMENT ON TABLE s.a IS 'x';", "b.sql": A}, 'a(id) "x"', "", ""),
    ("mssql", {"a.sql": A, "b.sql": PROPERTY.format("a")}, 'a(id) "x"', "", ""),
    # the later one, in the order of the file names; an empty one removes
    (
        "postgres",
        {
            "a.sql": A + "COMMENT ON TABLE a IS 'one';",
            "b.sql": "COMMENT ON TABLE a IS 'two';",
        },
        'a(id) "two"',
        "",
        "",
    ),
    (
        "postgres",
        {"a.sql": A + "COMMENT ON TABLE a IS 'one';", "b.sql": "COMMENT ON TABLE a IS NULL;"},
        "a(id)",
        "",
        "",
    ),
    # by case only: the snapshot holds the name, written otherwise
    (
        "postgres",
        "CREATE TABLE \"Orders\" (id int);\nCOMMENT ON TABLE orders IS 'x';",
        "Orders(id)",
        "",
        "a.sql:2",
    ),
    (
        "postgres",
        {"a.sql": 'CREATE TABLE o ("Id" int);', "b.sql": "\nCOMMENT ON COLUMN o.id IS 'x';"},
        "o(Id)",
        "",
        "b.sql:2",
    ),
    ("mssql", "CREATE TABLE A (id int)\nGO\n" + PROPERTY.format("a"), "A(id)", "", "a.sql:3"),
    # what no file creates
    ("postgres", A + "COMMENT ON TABLE other IS 'x';", "a(id)", "", ""),
    ("postgres", A + "COMMENT ON COLUMN a.other IS 'x';", "a(id)", "", ""),
]


@pytest.mark.parametrize("row", DESCRIPTIONS)
def test_a_description_joins_from_any_file_or_is_named(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# --- what drops or renames a held object -------------------------------------------------

DROPS: list[Row] = [
    ("postgres", A + "DROP TABLE a;", "a(id)", "", "a.sql:2"),
    ("postgres", A + "DROP TABLE IF EXISTS other, s.a CASCADE;", "a(id)", "", "a.sql:2"),
    ("postgres", {"a.sql": A, "b.sql": "DROP TABLE a;"}, "a(id)", "", "b.sql:1"),
    ("postgres", "CREATE VIEW v AS SELECT a FROM t;\nDROP VIEW v;", "v(a)", "", "a.sql:2"),
    (
        "postgres",
        "CREATE MATERIALIZED VIEW v AS SELECT a FROM t;\nDROP MATERIALIZED VIEW v;",
        "v(a)",
        "",
        "a.sql:2",
    ),
    (
        "postgres",
        'CREATE TABLE "Orders" (id int);\nDROP TABLE orders;',
        "Orders(id)",
        "",
        "a.sql:2",
    ),
    ("mysql", A + "RENAME TABLE a TO b;", "a(id)", "", "a.sql:2"),
    ("mssql", A + "EXEC sp_rename 'dbo.a', 'b';", "a(id)", "", "a.sql:2"),
    ("mssql", A + "EXEC sp_rename N'dbo.a.id', N'n', N'COLUMN';", "a(id)", "", "a.sql:2"),
    ("snowflake", A + "ALTER TABLE a SWAP WITH b;", "a(id)", "", "a.sql:2"),
    (
        "postgres",
        "CREATE VIEW v AS SELECT a FROM t;\nALTER VIEW v RENAME TO w;",
        "v(a)",
        "",
        "a.sql:2",
    ),
    # as a dump writes it, before the CREATE in the same file
    ("mysql", "DROP TABLE IF EXISTS `a`;\n" + A, "a(id)", "", ""),
    ("mssql", "IF OBJECT_ID('a') IS NOT NULL\nDROP TABLE [a]\nGO\n" + A, "a(id)", "", ""),
    # what the snapshot does not hold
    ("postgres", A + "DROP TABLE other;", "a(id)", "", ""),
    ("mssql", "CREATE TABLE #a (id int);\n" + A + "DROP TABLE #a;", "a(id)", "", ""),
    ("mysql", A + "DROP INDEX a ON a;", "a(id)", "", ""),
    ("postgres", A + "DROP SCHEMA a;\nDROP FUNCTION a;", "a(id)", "", ""),
]


@pytest.mark.parametrize("row", DROPS)
def test_what_drops_or_renames_a_held_object_is_named(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


CLEAN = (
    "ALTER TABLE IF EXISTS ONLY public.c DROP CONSTRAINT IF EXISTS fk;\n"
    "DROP TABLE IF EXISTS public.c;\n" + PK + "CREATE TABLE public.c (a_id int);\n"
    "ALTER TABLE ONLY public.c ADD " + FK + ";"
)
C = PK + "CREATE TABLE c (a_id int, " + FK + ");\n"
MY = (
    "CREATE TABLE a (id int, PRIMARY KEY (id));\n"
    "CREATE TABLE c (a_id int, n int, UNIQUE KEY uq (n), KEY k (n), " + FK + ");\n"
)
MY_HELD = f"{PK_HELD}; c(a_id, n) [foreign_key fk(a_id) -> a(id)] [unique uq(n)]"
DROPPED_KEYS: list[Row] = [
    ("postgres", C + "ALTER TABLE c DROP CONSTRAINT fk;", f"{PK_HELD}; {FK_HELD}", "", "a.sql:3"),
    ("mssql", C + "ALTER TABLE c DROP CONSTRAINT fk;", f"{PK_HELD}; {FK_HELD}", "", "a.sql:3"),
    (
        "postgres",
        {"a.sql": C, "b.sql": "ALTER TABLE c DROP CONSTRAINT IF EXISTS fk;"},
        f"{PK_HELD}; {FK_HELD}",
        "",
        "b.sql:1",
    ),
    ("mysql", MY + "ALTER TABLE c DROP FOREIGN KEY fk;", MY_HELD, "", "a.sql:3"),
    ("mysql", MY + "ALTER TABLE c DROP KEY uq;", MY_HELD, "", "a.sql:3"),
    ("mysql", MY + "ALTER TABLE a DROP PRIMARY KEY;", MY_HELD, "", "a.sql:3"),
    ("mysql", MY + "DROP INDEX uq ON c;", MY_HELD, "", "a.sql:3"),
    # an index that is no key, a check, a name the engine made, and a primary key not held
    ("mysql", MY + "ALTER TABLE c DROP INDEX k;\nDROP INDEX k ON c;", MY_HELD, "", ""),
    ("mysql", MY + "ALTER TABLE c DROP PRIMARY KEY;", MY_HELD, "", ""),
    ("postgres", PK + "ALTER TABLE a DROP CONSTRAINT a_pkey;", PK_HELD, "", ""),
    (
        "postgres",
        "CREATE TABLE a (id int, CONSTRAINT ck CHECK (id > 0));\nALTER TABLE a DROP CONSTRAINT ck;",
        "a(id)",
        "",
        "",
    ),
    # as pg_dump --clean writes it, before the tables
    ("postgres", CLEAN, f"{PK_HELD}; {FK_HELD}", "", ""),
]


@pytest.mark.parametrize("row", DROPPED_KEYS)
def test_what_drops_a_held_key_is_named(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


CHANGES = [
    ("postgres", "ALTER TABLE a DROP id;"),
    ("oracle", "ALTER TABLE a DROP (id);"),
    ("oracle", "ALTER TABLE a SET UNUSED (id);"),
    ("oracle", "ALTER TABLE a MODIFY (id NOT NULL);"),
    ("mysql", "ALTER TABLE a ADD n int;"),
    ("postgres", "ALTER TABLE a RENAME TO b;"),
]


@pytest.mark.parametrize(("engine", "statement"), CHANGES)
def test_a_change_of_a_column_is_named_however_it_is_written(
    tmp_path: Path, engine: str, statement: str
) -> None:
    _check(tmp_path, (engine, A + statement, "a(id)", "", "a.sql:2"))


# --- enforced follows the file (D-028) ---------------------------------------------------

T = PK + "CREATE TABLE c (a_id int);\n"
ADD = f"ALTER TABLE c ADD {FK}"
ENFORCED: list[Row] = [
    # words that say the key is checked, or say nothing of it
    ("postgres", T + ADD + " DEFERRABLE INITIALLY DEFERRED;", f"{PK_HELD}; {FK_HELD}", "", ""),
    ("oracle", T + ADD + " RELY ENABLE VALIDATE;", f"{PK_HELD}; {FK_HELD}", "", ""),
    (
        "mssql",
        T + f"ALTER TABLE c WITH CHECK ADD {FK}\nGO\n",
        f"{PK_HELD}; {FK_HELD}",
        "",
        "",
    ),
    # in the key's own words
    ("postgres", T + ADD + " NOT VALID;", f"{PK_HELD}; {FK_OFF}", "", ""),
    ("postgres", T + ADD + " NOT ENFORCED;", f"{PK_HELD}; {FK_OFF}", "", ""),
    (
        "postgres",
        PK + f"CREATE TABLE c (a_id int, {FK} NOT ENFORCED);",
        f"{PK_HELD}; {FK_OFF}",
        "",
        "",
    ),
    ("oracle", T + ADD + " DISABLE;", f"{PK_HELD}; {FK_OFF}", "", ""),
    ("oracle", T + ADD + " ENABLE NOVALIDATE;", f"{PK_HELD}; {FK_OFF}", "", ""),
    ("oracle", PK + f"CREATE TABLE c (a_id int, {FK} DISABLE);", f"{PK_HELD}; {FK_OFF}", "", ""),
    ("mssql", T + f"ALTER TABLE c WITH NOCHECK ADD {FK}\nGO\n", f"{PK_HELD}; {FK_OFF}", "", ""),
    # a word of a check says nothing of the key beside it
    (
        "postgres",
        PK + f"CREATE TABLE c (a_id int, CONSTRAINT ck CHECK (a_id > 0) NOT ENFORCED, {FK});",
        f"{PK_HELD}; {FK_HELD}",
        "",
        "",
    ),
    # SQL Server checks a primary key whatever WITH NOCHECK says
    (
        "mssql",
        "CREATE TABLE a (id int NOT NULL)\nGO\n"
        "ALTER TABLE a WITH NOCHECK ADD CONSTRAINT pk PRIMARY KEY (id)\nGO\n",
        "a(id!) [primary_key pk(id)]",
        "",
        "",
    ),
    # MySQL before 9.0 ignores REFERENCES on a column; as a constraint of the table it counts
    (
        "mysql",
        PK + "CREATE TABLE c (a_id int REFERENCES a (id));",
        f"{PK_HELD}; c(a_id) [foreign_key foreign_key_c_a_id(a_id) -> a(id) off]",
        "",
        "",
    ),
    ("mysql", C, f"{PK_HELD}; {FK_HELD}", "", ""),
    (
        "postgres",
        PK + "CREATE TABLE c (a_id int REFERENCES a (id));",
        f"{PK_HELD}; c(a_id) [foreign_key foreign_key_c_a_id(a_id) -> a(id)]",
        "",
        "",
    ),
    # an engine that enforces no key
    ("sqlite", C, "a(id!) [primary_key primary_key_a_id(id) off]; " + FK_OFF, "", ""),
]


@pytest.mark.parametrize("row", ENFORCED)
def test_enforced_follows_the_words_of_the_key(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


NC = (
    "CREATE TABLE a (id int PRIMARY KEY)\nGO\n"
    f"CREATE TABLE c (id int PRIMARY KEY, a_id int, {FK})\nGO\n"
)
NC_PK = "[primary_key primary_key_c_id(id)]"
SWITCHED: list[Row] = [
    ("mssql", C + "ALTER TABLE c NOCHECK CONSTRAINT fk;", f"{PK_HELD}; {FK_OFF}", "", ""),
    # only foreign keys can be switched off, and CHECK without WITH CHECK validates no row
    (
        "mssql",
        NC + "ALTER TABLE c NOCHECK CONSTRAINT ALL\nGO\nALTER TABLE c CHECK CONSTRAINT ALL\nGO\n",
        f"{PK_HELD}; c(id!, a_id) [foreign_key fk(a_id) -> a(id) off] {NC_PK}",
        "",
        "",
    ),
    # off wins wherever it stands: a file before the one that writes the key
    (
        "mssql",
        {"a.sql": "ALTER TABLE c NOCHECK CONSTRAINT fk;", "b.sql": C},
        f"{PK_HELD}; {FK_OFF}",
        "",
        "",
    ),
    ("oracle", C + "ALTER TABLE c DISABLE CONSTRAINT fk;", f"{PK_HELD}; {FK_OFF}", "", ""),
    (
        "oracle",
        C + "ALTER TABLE c MODIFY CONSTRAINT fk ENABLE NOVALIDATE;",
        f"{PK_HELD}; {FK_OFF}",
        "",
        "",
    ),
    # CASCADE: the foreign keys that reference the key too, and the column becomes nullable
    (
        "oracle",
        C + "ALTER TABLE a DISABLE PRIMARY KEY CASCADE;",
        f"a(id) [primary_key primary_key_a_id(id) off]; {FK_OFF}",
        "",
        "",
    ),
    (
        "postgres",
        C + "ALTER TABLE c ALTER CONSTRAINT fk NOT ENFORCED;",
        f"{PK_HELD}; {FK_OFF}",
        "",
        "",
    ),
    # about loading rows, not about a key
    (
        "mysql",
        "SET FOREIGN_KEY_CHECKS=0;\n" + C + "SET FOREIGN_KEY_CHECKS=1;",
        f"{PK_HELD}; {FK_HELD}",
        "",
        "",
    ),
    (
        "postgres",
        "SET session_replication_role = replica;\n" + C + "ALTER TABLE c DISABLE TRIGGER ALL;",
        f"{PK_HELD}; {FK_HELD}",
        "",
        "",
    ),
]


@pytest.mark.parametrize("row", SWITCHED)
def test_a_later_statement_of_any_file_switches_a_key_off(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


VALIDATED = [
    ("postgres", " NOT VALID", "VALIDATE CONSTRAINT fk"),
    ("postgres", " NOT ENFORCED", "ALTER CONSTRAINT fk ENFORCED"),
    ("oracle", " DISABLE", "ENABLE CONSTRAINT fk"),
    ("oracle", " DISABLE", "MODIFY CONSTRAINT fk ENABLE"),
]


@pytest.mark.parametrize(("engine", "off", "again"), VALIDATED)
def test_what_validates_a_key_is_named_only_for_one_held_as_not_enforced(
    tmp_path: Path, engine: str, off: str, again: str
) -> None:
    then = f";\nALTER TABLE c {again};"
    _check(tmp_path, (engine, T + ADD + off + then, f"{PK_HELD}; {FK_OFF}", "", "a.sql:4"))
    snap = _snapshot(tmp_path / "checked", engine, T + ADD + then)
    assert [_shown(o) for o in snap.objects] == [PK_HELD, FK_HELD]
    assert "statements_not_read" not in (snap.extensions or {})


def test_t_sql_with_check_check_constraint_is_named_and_not_applied(tmp_path: Path) -> None:
    text = T + f"ALTER TABLE c WITH NOCHECK ADD {FK}\nGO\n"
    again = "ALTER TABLE c WITH CHECK CHECK CONSTRAINT {}\nGO\n"
    for number, name in enumerate(("fk", "ALL")):
        snap = _snapshot(tmp_path / str(number), "mssql", text + again.format(name))
        assert [_shown(o) for o in snap.objects] == [PK_HELD, FK_OFF]
        assert (snap.extensions or {})["statements_not_read"] == ["a.sql:5"]


ORACLE: list[Row] = [
    (
        "oracle",
        'CREATE TABLE "S"."T" ("ID" NUMBER NOT NULL ENABLE, "N" VARCHAR2(9),\n'
        '  CONSTRAINT "T_PK" PRIMARY KEY ("ID") USING INDEX PCTFREE 10 INITRANS 2\n'
        '  TABLESPACE "USERS"  ENABLE\n) SEGMENT CREATION DEFERRED TABLESPACE "USERS";\n'
        'ALTER TABLE "S"."T" ADD CONSTRAINT "T_UK" UNIQUE ("N") USING INDEX  ENABLE;',
        "T(ID!, N) [primary_key T_PK(ID)] [unique T_UK(N)]",
        "",
        "",
    ),
    # a primary key or a NOT NULL that is not checked leaves its column nullable
    (
        "oracle",
        "CREATE TABLE t (a NUMBER NOT NULL DISABLE, b NUMBER NOT NULL ENABLE NOVALIDATE, "
        "c NUMBER NOT NULL, CONSTRAINT pk PRIMARY KEY (a) DISABLE);",
        "t(a, b, c!) [primary_key pk(a) off]",
        "",
        "",
    ),
    ("oracle", A + "ALTER TABLE a MODIFY PRIMARY KEY ENABLE NOVALIDATE;", "a(id)", "", ""),
]


@pytest.mark.parametrize("row", ORACLE)
def test_oracle_keys_with_their_state_words(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# --- a unique index is a unique key ------------------------------------------------------

N = "CREATE TABLE a (id int, n text, m text);\n"
UNIQUE: list[Row] = [
    (
        "postgres",
        N + 'CREATE UNIQUE INDEX ux ON s.a USING btree (n COLLATE "C" text_pattern_ops, id DESC '
        "NULLS LAST) INCLUDE (m) WITH (fillfactor=90) TABLESPACE fast;",
        "a(id, n, m) [unique ux(n, id)]",
        "",
        "",
    ),
    (
        "postgres",
        N + "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS ux ON ONLY a (n);",
        "a(id, n, m) [unique ux(n)]",
        "",
        "",
    ),
    (
        "postgres",
        {"a.sql": "CREATE UNIQUE INDEX ux ON a (n);", "b.sql": N},
        "a(id, n, m) [unique ux(n)]",
        "",
        "",
    ),
    (
        "mssql",
        "CREATE TABLE [dbo].[a]([id] [int] NOT NULL, [n] [int], [m] [int])\nGO\n"
        "CREATE UNIQUE NONCLUSTERED INDEX [AK] ON [dbo].[a]\n(\n\t[n] ASC\n)\nINCLUDE([m]) "
        "WITH (PAD_INDEX = OFF) ON [PRIMARY]\nGO\n",
        "a(id!, n, m) [unique AK(n)]",
        "",
        "",
    ),
    (
        "mssql",
        "CREATE TABLE a (id int, n int, INDEX ux UNIQUE (n), INDEX ix (id))\nGO\n",
        "a(id, n) [unique ux(n)]",
        "",
        "",
    ),
    (
        "mysql",
        "CREATE TABLE a (n varchar(50));\nCREATE UNIQUE INDEX ux ON a (n(10));",
        "a(n) [unique ux(n)]",
        "a",
        "",
    ),
    ("postgres", "CREATE UNIQUE INDEX ux ON elsewhere (n);", "", "", "a.sql:1"),
    # no key over all rows
    ("postgres", N + "CREATE UNIQUE INDEX ux ON a (n) WHERE m IS NULL;", "a(id, n, m)", "", ""),
    ("postgres", N + "CREATE UNIQUE INDEX ux ON a (lower(n));", "a(id, n, m)", "", ""),
    ("postgres", N + "CREATE INDEX ix ON a (n);", "a(id, n, m)", "", ""),
]


@pytest.mark.parametrize("row", UNIQUE)
def test_a_unique_index_on_plain_columns_is_a_unique_key(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


def test_a_key_the_table_holds_is_not_added_again_by_an_index_of_its_name(tmp_path: Path) -> None:
    text = "CREATE TABLE a (id int, CONSTRAINT ux UNIQUE (id));\nCREATE UNIQUE INDEX ux ON a (id);"
    _check(tmp_path, ("postgres", text, "a(id) [unique ux(id)]", "", ""))


# --- a key names columns that are held ---------------------------------------------------

HOMELESS: list[Row] = [
    ("postgres", 'CREATE TABLE o ("Id" int, PRIMARY KEY (id));', "o(Id)", "o", ""),
    (
        "postgres",
        'CREATE TABLE o ("Id" int);\nALTER TABLE o ADD UNIQUE (id);',
        "o(Id)",
        "",
        "a.sql:2",
    ),
    (
        "postgres",
        'CREATE TABLE o ("Id" int);\nCREATE UNIQUE INDEX u ON o (id);',
        "o(Id)",
        "",
        "a.sql:2",
    ),
    (
        "postgres",
        "CREATE TABLE b (x int) INHERITS (a);\nALTER TABLE b ADD PRIMARY KEY (id);",
        "b(x)",
        "b",
        "a.sql:2",
    ),
    ("postgres", "CREATE TABLE b (LIKE a, PRIMARY KEY (id));", "b()", "b", ""),
    (
        "postgres",
        "CREATE TABLE b (x int);\nALTER TABLE b ADD id int;\nALTER TABLE b ADD PRIMARY KEY (id);",
        "b(x)",
        "",
        "a.sql:2, a.sql:3",
    ),
    # the other side of a foreign key
    (
        "postgres",
        'CREATE TABLE "Orders" (id int PRIMARY KEY);\n'
        "CREATE TABLE l (o int REFERENCES orders (id));",
        "Orders(id!) [primary_key primary_key_Orders_id(id)]; l(o)",
        "l",
        "",
    ),
    (
        "postgres",
        PK
        + "CREATE TABLE c (a_id int);\nALTER TABLE c ADD FOREIGN KEY (a_id) REFERENCES a (nope);",
        f"{PK_HELD}; c(a_id)",
        "",
        "a.sql:3",
    ),
    (
        "postgres",
        {"a.sql": 'CREATE TABLE c (a_id int REFERENCES a ("Id"));', "b.sql": PK},
        f"{PK_HELD}; c(a_id)",
        "c",
        "",
    ),
    # a target no file creates stays as written
    (
        "postgres",
        "CREATE TABLE c (a_id int REFERENCES elsewhere (id));",
        "c(a_id) [foreign_key foreign_key_c_a_id(a_id) -> elsewhere(id)]",
        "",
        "",
    ),
]


@pytest.mark.parametrize("row", HOMELESS)
def test_a_key_on_what_is_not_held_is_left_out_and_said(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# --- objects of several schemas ----------------------------------------------------------

SCHEMAS: list[tuple[str, Files, list[str] | None]] = [
    ("postgres", "CREATE TABLE s2.a (id int);\nCREATE VIEW s1.b AS SELECT 1 AS x;", ["s1", "s2"]),
    (
        "postgres",
        {"a.sql": "CREATE TABLE s.a (i int);", "b.sql": "CREATE TABLE t.b (i int);"},
        ["s", "t"],
    ),
    (
        "mssql",
        "CREATE TABLE db.dbo.a (id int)\nGO\nCREATE TABLE [db].[audit].[b] (id int)\nGO\n",
        ["db.audit", "db.dbo"],
    ),
    ("postgres", "CREATE TABLE s.a (id int);\nCREATE TABLE s.b (id int);", None),
    ("postgres", "CREATE TABLE a (id int);\nCREATE TABLE s.b (id int);", None),
    # the schema of what is not held does not count
    ("postgres", "CREATE TABLE s.a (id int);\nCREATE TABLE t.b AS SELECT 1 AS x;", None),
]


@pytest.mark.parametrize(("engine", "files", "said"), SCHEMAS)
def test_the_schemas_of_the_objects_are_said_when_there_are_two(
    tmp_path: Path, engine: str, files: Files, said: list[str] | None
) -> None:
    snap = _snapshot(tmp_path / "repo", engine, files)
    assert (snap.extensions or {}).get("schemas_read_as_one") == said


# --- what creates a table or a view is held, or named ------------------------------------

BLOCK = (
    "DECLARE n INT64 DEFAULT 0;\nBEGIN\n  CREATE OR REPLACE TABLE d.a (id INT64);\n"
    "  IF n = 0 THEN\n    CREATE TABLE d.b (id INT64);\n  ELSE\n"
    "    CREATE TABLE d.c AS SELECT 1 AS x;\n  END IF;\n"
    "EXCEPTION WHEN ERROR THEN\n  CREATE TABLE d.e (id INT64);\nEND;\n"
    "CREATE TABLE d.f (id INT64);"
)
CREATED: list[Row] = [
    ("bigquery", BLOCK, "a(id); b(id); e(id); f(id)", "", "a.sql:7"),
    (
        "bigquery",
        "BEGIN TRANSACTION;\nCREATE TABLE d.a (id INT64);\nCOMMIT TRANSACTION;",
        "a(id)",
        "",
        "",
    ),
    (
        "bigquery",
        "CREATE PROCEDURE d.p()\nBEGIN\n  CREATE TABLE d.x (id INT64);\nEND;\n"
        "CREATE TABLE d.c (id INT64);",
        "c(id)",
        "",
        "",
    ),
    ("postgres", A + "SELECT * INTO b FROM a;", "a(id)", "", "a.sql:2"),
    ("postgres", A + "WITH q AS (SELECT 1 AS x)\nSELECT x INTO b FROM q;", "a(id)", "", "a.sql:2"),
    ("postgres", A + "SELECT id INTO TEMP TABLE c FROM a;", "a(id)", "", ""),
    (
        "mssql",
        A + "SELECT * INTO dbo.b FROM a\nGO\nSELECT * INTO #c FROM a\nGO\n",
        "a(id)",
        "",
        "a.sql:2",
    ),
    # no table: a variable, a dialect where INTO makes none, and rows put in a table
    ("mysql", A + "SELECT id INTO @x FROM a LIMIT 1;", "a(id)", "", ""),
    ("oracle", A + "SELECT id INTO b FROM a;", "a(id)", "", ""),
    ("mssql", A + "INSERT INTO a SELECT 1\nGO\n", "a(id)", "", ""),
    # a string that creates
    (
        "mssql",
        A + "GO\nEXEC('CREATE TABLE b (id int)')\nGO\n"
        "EXECUTE sp_executesql N'CREATE OR ALTER VIEW [dbo].[v] AS SELECT 1 AS x'\nGO\n",
        "a(id)",
        "",
        "a.sql:3, a.sql:5",
    ),
    ("mssql", A + "GO\nEXEC('GRANT SELECT ON a TO u')\nGO\n", "a(id)", "", ""),
    # in a T-SQL IF block, at the line of the statement's own first word
    (
        "mssql",
        "IF OBJECT_ID('b') IS NULL\nBEGIN\n  SELECT 1 AS x INTO b;\n  ALTER TABLE a ADD n int;\n"
        "  CREATE TABLE a (id int);\nEND\nGO\n",
        "a(id)",
        "",
        "a.sql:3, a.sql:4",
    ),
    (
        "mssql",
        "IF 1 = 1\nBEGIN\n  CREATE TABLE b AS SELECT 1 AS x\nEND\nGO\n"
        "IF 1 = 1\nBEGIN\n  CREATE VIEW b AS SELECT 1 AS x\nEND\nGO\n",
        "",
        "",
        "a.sql:3, a.sql:8",
    ),
    # a schema written with its tables: the table is held once, the view named
    (
        "postgres",
        "CREATE SCHEMA s CREATE TABLE a (id int) CREATE VIEW v AS SELECT id FROM a;",
        "a(id)",
        "",
        "a.sql:1",
    ),
]


@pytest.mark.parametrize("row", CREATED)
def test_what_creates_a_table_or_a_view_is_held_or_named(tmp_path: Path, row: Row) -> None:
    _check(tmp_path, row)


# --- files -------------------------------------------------------------------------------


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_a_file_that_holds_a_nul_character_is_not_text(tmp_path: Path, encoding: str) -> None:
    message = (
        "a.sql: the file is not UTF-8 text (or UTF-16 with a byte order mark); save it as UTF-8"
    )
    with pytest.raises(AdapterError) as raised:
        _snapshot(tmp_path / "bare", "postgres", {"a.sql": A.encode(encoding)})
    assert str(raised.value) == message
    with pytest.raises(AdapterError) as raised:
        _snapshot(tmp_path / "one", "postgres", {"a.sql": A + "-- a \x00\n"})
    assert str(raised.value) == message
    marked = _snapshot(tmp_path / "marked", "postgres", {"a.sql": A.encode("utf-16")})
    assert [_shown(o) for o in marked.objects] == ["a(id)"]


def test_the_ending_counts_in_any_case_only_without_include(tmp_path: Path) -> None:
    files: Files = {
        "a.sql": A,
        "B.SQL": "CREATE TABLE b (id int);",
        "c.Sql": "CREATE TABLE c (id int);",
        "d.sql.txt": "CREATE TABLE d (id int);",
    }
    snap = _snapshot(tmp_path / "repo", "postgres", files)
    assert sorted(o.name for o in snap.objects) == ["a", "b", "c"]
    snap = _snapshot(tmp_path / "repo", "postgres", files, include=["*.sql"])
    assert [o.name for o in snap.objects] == ["a"]


def test_a_name_that_cannot_be_read_is_one_line_with_its_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # no form known gives it; a future sqlglot may read one as an expression
    name = git._name

    def broken(node: Any) -> str:
        held = name(node)
        return name(sqlglot.parse_one("lower(n)\n  || 'x'")) if held == "broken" else held

    monkeypatch.setattr(git, "_name", broken)
    with pytest.raises(AdapterError) as raised:
        read_ddl(A + "\nCREATE TABLE broken (x int);", "postgres", True)
    assert str(raised.value) == "3: cannot read a name from LOWER(n) || 'x'"


# --- one text gives what a file gives ----------------------------------------------------


def test_read_ddl_joins_one_text_as_the_adapter_joins_files() -> None:
    lines: list[int] = []
    in_part: list[str] = []
    text = (
        'CREATE TABLE "Orders" ("Id" int, PRIMARY KEY (ID));\nDROP TABLE orders;\n'
        "COMMENT ON TABLE ORDERS IS 'x';\nCREATE VIEW v AS SELECT * FROM \"Orders\";"
    )
    objects, _ = read_ddl(text, "postgres", True, lines, None, None, in_part)
    assert [(o["name"], [f["name"] for f in o["fields"]]) for o in objects] == [
        ("Orders", ["Id"]),
        ("v", []),
    ]
    assert (lines, sorted(in_part)) == ([2, 3], ["Orders", "v"])


def test_drops_rows_and_queries_are_read_from_the_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    for name in ("parse", "parse_one"):
        real = getattr(git.sqlglot, name)

        def counted(sql: str, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            calls.append(sql)
            return _real(sql, *args, **kwargs)

        monkeypatch.setattr(git.sqlglot, name, counted)
    many = "DROP TABLE x;\nINSERT INTO a VALUES (1);\nSELECT id FROM a;\n" * 20
    objects, _ = read_ddl(A + many, "postgres", True)
    assert [o["name"] for o in objects] == ["a"]
    assert not any(word in sql for sql in calls for word in ("DROP", "INSERT", "SELECT"))
