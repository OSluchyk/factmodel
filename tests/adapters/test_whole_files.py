"""A file a tool writes is read to its end: what stops, what is named, what is passed over.
Each case has the form pg_dump, mysqldump or a SQL Server sample script writes, in a few lines
written for the test."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import IN_PART, GitAdapter, read_ddl
from factmodel.model.types import Snapshot
from tests.adapters.helpers import source


def _read(ddl: str, dialect: str) -> tuple[dict[str, Any], list[int], list[str]]:
    lines: list[int] = []
    in_part: list[str] = []
    objects, _ = read_ddl(ddl, dialect, True, lines, in_part=in_part)
    return {o["name"]: o for o in objects}, lines, in_part


def _keys(obj: dict[str, Any]) -> list[tuple[str, list[str]]]:
    return [(k["constraint_type"], k["fields"]) for k in obj.get("constraints") or []]


# --- what stops (decision 1) -------------------------------------------------------------


def test_a_table_that_gives_nothing_stops_with_its_place() -> None:
    ddl = "CREATE TABLE a (x INT);\nINSERT INTO a VALUES (1);\nCREATE TABLE b (\n  y INT,\n"
    with pytest.raises(AdapterError, match=r"^4:8: sqlglot cannot read this statement"):
        read_ddl(ddl, "postgres", True)


@pytest.mark.parametrize(
    ("dialect", "part"),
    [
        # pubs: an error raised in a batch
        ("tsql", "raiserror('Now at the create table section ....',0,1)"),
        # AdventureWorks: SQLCMD variables
        ("tsql", ':setvar DatabaseName "AdventureWorks"'),
        ("tsql", "PRINT CONVERT(varchar(1000), @@VERSION)"),
        ("postgres", "SELECT pg_catalog.set_config('search_path', '', false)"),
        ("postgres", "CREATE TRIGGER tr AFTER INSERT ON a FOR EACH ROW EXECUTE FUNCTION f(((("),
        ("mysql", "LOCK TABLES `a` WRITE"),
    ],
)
def test_a_part_that_is_no_table_does_not_stop(dialect: str, part: str) -> None:
    sep = "\nGO\n" if dialect == "tsql" else ";\n"
    objects, lines, _ = _read(f"CREATE TABLE a (x INT){sep}{part}{sep}", dialect)
    assert (list(objects), lines) == (["a"], [])


# --- what is named (decision 2) ----------------------------------------------------------


def test_a_view_that_does_not_read_is_named() -> None:
    objects, lines, _ = _read("CREATE TABLE a (x INT);\nCREATE VIEW v AS SELEC ((;\n", "postgres")
    assert (list(objects), lines) == (["a"], [2])


@pytest.mark.parametrize(
    "alter",
    [
        "ALTER TABLE a ADD COLUMN y int GARBAGE ((",
        "ALTER TABLE ONLY public.a DROP COLUMN x ((",
        "ALTER TABLE a ALTER COLUMN x TYPE bigint ((",
        "ALTER TABLE a RENAME TO ((",
        "ALTER TABLE a ADD CONSTRAINT k PRIMARY KEY (x) ((",
    ],
)
def test_an_alter_table_sqlglot_cannot_parse_is_named_when_it_changes_the_table(
    alter: str,
) -> None:
    _, lines, _ = _read(f"CREATE TABLE a (x INT);\n{alter};\n", "postgres")
    assert lines == [2]


@pytest.mark.parametrize(
    "alter",
    [
        "ALTER TABLE a OWNER TO ((",
        "ALTER TABLE ONLY a ALTER COLUMN x SET DEFAULT ((",
        "ALTER TABLE a ADD CONSTRAINT c CHECK ((",
    ],
)
def test_an_alter_table_sqlglot_cannot_parse_that_keeps_the_table_is_passed_over(
    alter: str,
) -> None:
    _, lines, _ = _read(f"CREATE TABLE a (x INT);\n{alter};\n", "postgres")
    assert lines == []


def test_a_comment_that_does_not_read_is_named_unless_it_ends_is_null() -> None:
    ddl = (
        "CREATE TABLE a (x INT);\nCOMMENT ON TABLE a IS 'x' oops;\nCOMMENT ON COLUMN a.x IS NULL;\n"
        "COMMENT ON TRIGGER tr ON a IS 'q';\n"
    )
    _, lines, _ = _read(ddl, "postgres")
    assert lines == [2]


# --- what is passed over and not parsed (decision 3, B4) ---------------------------------


def _rows(n: int) -> str:
    row = "INSERT INTO a VALUES (1, 'CREATE TABLE x (y int);', 'it''s');\n"
    return "CREATE TABLE a (x INT, s TEXT, t TEXT);\n" + row * n


def _work(text: str, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int]:
    """The characters the reader gives the tokenizer and the parser for ``text``: a measure of
    its work that does not move with the load of the machine."""
    import factmodel.adapters.git as git

    tokenized, parsed = [0], [0]
    tokens, parse = git._tokens, git.sqlglot.parse

    def counted_tokens(sql: str, *args: Any, **kwargs: Any) -> Any:
        tokenized[0] += len(sql)
        return tokens(sql, *args, **kwargs)

    def counted_parse(sql: str, *args: Any, **kwargs: Any) -> Any:
        parsed[0] += len(sql)
        return parse(sql, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(git, "_tokens", counted_tokens)
        patch.setattr(git.sqlglot, "parse", counted_parse)
        read_ddl(text, "postgres", True)
    return tokenized[0], parsed[0]


def test_rows_as_insert_are_not_parsed_and_the_work_grows_with_the_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # four times the rows: the text is tokenized about four times as long, and what is parsed
    # stays the table alone; parsing each row in a growing remainder of the file gave sixteen
    small, large = _work(_rows(1000), monkeypatch), _work(_rows(4000), monkeypatch)
    assert small[0] > 0 and large[0] < small[0] * 5
    assert large[1] == small[1]


def test_rows_as_insert_are_not_given_to_sqlglot(monkeypatch: pytest.MonkeyPatch) -> None:
    import factmodel.adapters.git as git

    calls: list[str] = []
    for name in ("parse", "parse_one"):
        real = getattr(git.sqlglot, name)

        def counted(sql: str, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            calls.append(sql)
            return _real(sql, *args, **kwargs)

        monkeypatch.setattr(git.sqlglot, name, counted)
    read_ddl(_rows(50), "postgres", True)
    assert any(sql.lstrip().upper().startswith("CREATE TABLE A") for sql in calls)
    assert not any("INSERT" in sql.upper() for sql in calls)


# --- each table statement of a part is read (decision 4, A1) ------------------------------


def test_a_table_and_its_key_in_one_batch_with_no_separator() -> None:
    # Northwind writes a table and its keys in one batch
    ddl = (
        'CREATE TABLE "Shippers" (\n  "ShipperID" "int" IDENTITY (1, 1) NOT NULL\n)\n'
        'ALTER TABLE "Shippers" ADD CONSTRAINT "PK_Shippers" PRIMARY KEY CLUSTERED ("ShipperID")\n'
        'ALTER TABLE "Shippers" ADD "Phone" nvarchar (24) NULL\nGO\n'
    )
    objects, lines, _ = _read(ddl, "tsql")
    assert _keys(objects["Shippers"]) == [("primary_key", ["ShipperID"])]
    assert lines == [5]


def test_an_alter_table_is_read_up_to_the_next_statement_and_never_cut_at_its_own_end() -> None:
    ddl = (
        "CREATE TABLE a (x INT PRIMARY KEY)\nCREATE TABLE b (y INT)\nIF 1 = 1\nBEGIN\n"
        "ALTER TABLE b ADD CONSTRAINT fk FOREIGN KEY (y) REFERENCES a (x)\nEND\n"
        "PRINT 'done'\nGO\n"
    )
    objects, lines, _ = _read(ddl, "tsql")
    assert _keys(objects["b"]) == [("foreign_key", ["y"])]
    assert lines == []
    # Oracle: the state word after a key, which sqlglot does not read, does not hide the key
    ddl = "CREATE TABLE a (x INT);\nALTER TABLE a ADD CONSTRAINT pk PRIMARY KEY (x) ENABLE;\n"
    objects, lines, _ = _read(ddl, "oracle")
    assert _keys(objects["a"]) == [("primary_key", ["x"])]
    assert lines == []


# --- not searched: grants and routine bodies (decision 5, A2, B3) -------------------------


@pytest.mark.parametrize(
    ("dialect", "grant"),
    [
        ("tsql", "GRANT CREATE TABLE TO some_role"),
        ("tsql", "DENY CREATE TABLE TO some_role"),
        ("postgres", "REVOKE CREATE ON SCHEMA public FROM PUBLIC"),
    ],
)
def test_a_grant_is_not_searched_for_tables(dialect: str, grant: str) -> None:
    sep = "\nGO\n" if dialect == "tsql" else ";\n"
    objects, lines, in_part = _read(f"CREATE TABLE a (x INT){sep}{grant}{sep}", dialect)
    assert (list(objects), lines, in_part) == (["a"], [], [])


@pytest.mark.parametrize(
    "head",
    [
        "CREATE PROCEDURE",
        "CREATE PROC",
        "ALTER PROCEDURE",
        "CREATE OR ALTER PROCEDURE",
        "CREATE FUNCTION",
        "CREATE TRIGGER",
    ],
)
def test_a_tsql_routine_body_is_one_statement_and_is_not_searched(head: str) -> None:
    ddl = (
        f"{head} dbo.p AS\nBEGIN\n  CREATE TABLE dbo.made (id INT);\n"
        "  ALTER TABLE dbo.made ADD note INT;\n  SELECT 1;\nEND\nGO\n"
        "CREATE TABLE dbo.real_one (id INT)\nGO\n"
    )
    objects, lines, in_part = _read(ddl, "tsql")
    assert (list(objects), lines, in_part) == (["real_one"], [], [])


def test_a_delimiter_block_ends_at_its_mark_and_its_semicolons_end_nothing() -> None:
    # Sakila: a procedure that creates a temporary table, inside DELIMITER //
    ddl = (
        "CREATE TABLE film (film_id INT, title VARCHAR(255));\n"
        "DELIMITER //\n"
        "CREATE PROCEDURE rewards()\nBEGIN\n"
        "  CREATE TEMPORARY TABLE tmpCustomer (customer_id SMALLINT UNSIGNED NOT NULL);\n"
        "  SELECT 'a //\nb;';\n"
        "  CREATE TABLE made_inside (id INT);\n"
        "END //\n"
        "DELIMITER ;\n"
        "CREATE TABLE after_block (delimiter INT,\n  b INT);\n"
    )
    objects, lines, in_part = _read(ddl, "mysql")
    assert (list(objects), lines, in_part) == (["film", "after_block"], [], [])
    assert [f["name"] for f in objects["after_block"]["fields"]] == ["delimiter", "b"]


def test_a_delimiter_word_inside_a_string_or_a_column_list_is_no_command() -> None:
    ddl = (
        "CREATE TABLE a (\n  delimiter INT,\n  x INT);\n"
        "INSERT INTO a VALUES ('\nDELIMITER //\n');\n"
        "CREATE TABLE b (y INT);\n"
    )
    objects, lines, _ = _read(ddl, "mysql")
    assert (sorted(objects), lines) == (["a", "b"], [])
    assert [f["name"] for f in objects["a"]["fields"]] == ["delimiter", "x"]
    # read as the file writes it: no column falls back to sqlglot's spelling
    assert read_ddl(ddl, "mysql", True)[1] == []


def test_a_delimiter_mark_inside_a_string_ends_nothing() -> None:
    ddl = "DELIMITER //\nCREATE TABLE t (id INT COMMENT 'a //\nb') //\nDELIMITER ;\n"
    objects, lines, _ = _read(ddl, "mysql")
    assert [f.get("description") for f in objects["t"]["fields"]] == ["a //\nb"]
    assert lines == []


# --- temporary tables (decision 7, C1) ----------------------------------------------------


@pytest.mark.parametrize(
    ("dialect", "statement"),
    [
        ("postgres", "CREATE TEMP TABLE t (id INT)"),
        ("postgres", "CREATE TEMPORARY TABLE t (id INT)"),
        ("postgres", "CREATE TEMP TABLE t AS SELECT 1 AS id"),
        ("postgres", "CREATE TEMPORARY VIEW t AS SELECT 1 AS id"),
        ("mysql", "CREATE TEMPORARY TABLE t (id INT)"),
        ("oracle", "CREATE PRIVATE TEMPORARY TABLE ora$ptt_t (id INT)"),
        ("tsql", "CREATE TABLE #t (id INT)"),
        ("tsql", "CREATE TABLE ##t (id INT)"),
    ],
)
def test_a_temporary_table_or_view_is_no_object_and_is_not_named(
    dialect: str, statement: str
) -> None:
    objects, lines, in_part = _read(f"CREATE TABLE a (x INT);\n{statement};\n", dialect)
    assert (list(objects), lines, in_part) == (["a"], [], [])


def test_an_oracle_global_temporary_table_is_held() -> None:
    ddl = "CREATE GLOBAL TEMPORARY TABLE g (id INT) ON COMMIT PRESERVE ROWS;\n"
    objects, _, _ = _read(ddl, "oracle")
    assert [(n, o["object_type"]) for n, o in objects.items()] == [("g", "table")]


# --- the type ends before CONSTRAINT (decision 8, C2) -------------------------------------


@pytest.mark.parametrize("dialect", ["tsql", "postgres", "oracle"])
def test_the_declared_type_ends_before_constraint(dialect: str) -> None:
    ddl = (
        "CREATE TABLE a (id INT CONSTRAINT pk_a PRIMARY KEY,\n"
        "  n VARCHAR(10) CONSTRAINT nn NOT NULL);\n"
    )
    objects, _, _ = _read(ddl, dialect)
    fields = objects["a"]["fields"]
    assert [(f["name"], f["type"]) for f in fields] == [("id", "INT"), ("n", "VARCHAR(10)")]


# --- MySQL views (decision 9, C3) ---------------------------------------------------------


@pytest.mark.parametrize(
    "head",
    [
        "CREATE ALGORITHM=UNDEFINED DEFINER=`root`@`localhost` SQL SECURITY DEFINER VIEW",
        "CREATE OR REPLACE ALGORITHM = MERGE VIEW",
        "CREATE DEFINER=CURRENT_USER VIEW",
    ],
)
def test_a_mysql_view_is_read_without_its_options(head: str) -> None:
    ddl = f"CREATE TABLE a (x INT);\n{head} v AS SELECT x FROM a;\n"
    objects, lines, _ = _read(ddl, "mysql")
    assert ([(n, o["object_type"]) for n, o in objects.items()], lines) == (
        [("a", "table"), ("v", "view")],
        [],
    )


def _mysqldump_view() -> str:
    return (
        "DROP TABLE IF EXISTS `v`;\n"
        "/*!50001 DROP VIEW IF EXISTS `v`*/;\n"
        "SET @saved_cs_client     = @@character_set_client;\n"
        "/*!50503 SET character_set_client = utf8mb4 */;\n"
        "/*!50001 CREATE VIEW `v` AS SELECT \n 1 AS `id`,\n 1 AS `name`*/;\n"
        "SET character_set_client = @saved_cs_client;\n"
        "CREATE TABLE `a` (`id` int NOT NULL, `name` varchar(10));\n"
        "/*!50001 DROP VIEW IF EXISTS `v`*/;\n"
        "/*!50001 CREATE ALGORITHM=UNDEFINED */\n"
        "/*!50013 DEFINER=`root`@`localhost` SQL SECURITY DEFINER */\n"
        "/*!50001 VIEW `v` AS select `a`.`id` AS `id`,`a`.`name` AS `name` from `a` */;\n"
    )


def test_the_view_mysqldump_writes_first_is_read_and_its_final_query_stays_a_comment() -> None:
    objects, lines, _ = _read(_mysqldump_view(), "mysql")
    assert [(n, o["object_type"]) for n, o in objects.items()] == [("v", "view"), ("a", "table")]
    assert [f["name"] for f in objects["v"]["fields"]] == ["id", "name"]
    assert lines == []


def test_a_view_comment_inside_a_string_is_not_read() -> None:
    ddl = (
        "CREATE TABLE a (s TEXT);\n"
        "INSERT INTO a VALUES ('x\n/*!50001 CREATE VIEW f AS SELECT 1 AS x*/');\n"
    )
    objects, _, _ = _read(ddl, "mysql")
    assert list(objects) == ["a"]
    # a description that holds such a comment keeps it as written
    text = "x\n/*!50001 CREATE VIEW f AS SELECT 1 AS x*/"
    objects, _, _ = _read(f"CREATE TABLE a (s TEXT) COMMENT='{text}';\n", "mysql")
    assert (list(objects), objects["a"].get("description")) == (["a"], text)


# --- descriptions (decision 10, C4) -------------------------------------------------------


def test_comment_on_foreign_table_sets_its_description() -> None:
    ddl = (
        "CREATE FOREIGN TABLE f (id integer) SERVER s;\n"
        "COMMENT ON FOREIGN TABLE f IS 'rows kept elsewhere';\n"
    )
    objects, lines, _ = _read(ddl, "postgres")
    assert (objects["f"].get("description"), lines) == ("rows kept elsewhere", [])


def _tsql_table() -> str:
    return (
        "CREATE TABLE [Person].[Address] ([AddressID] [int] NOT NULL, [City] [nvarchar](30))\nGO\n"
    )


@pytest.mark.parametrize(
    "call",
    [
        # by place, a level name as a bracketed identifier (AdventureWorks)
        "EXECUTE [sys].[sp_addextendedproperty] N'MS_Description', N'{d}', N'SCHEMA', [Person], "
        "N'TABLE', [Address]{col}",
        # by name, as SSMS writes it
        "EXEC sys.sp_addextendedproperty @name=N'MS_Description', @value=N'{d}', "
        "@level0type=N'SCHEMA',@level0name=N'Person', @level1type=N'TABLE',"
        "@level1name=N'Address'{col_named}",
        "EXEC sp_addextendedproperty 'MS_Description', '{d}', 'SCHEMA', 'Person', 'TABLE', "
        "'Address'{col}",
    ],
)
def test_a_description_property_sets_the_description(call: str) -> None:
    table = call.format(d="Street addresses", col="", col_named="")
    column = call.format(
        d="City name",
        col=", N'COLUMN', [City]",
        col_named=", @level2type=N'COLUMN',@level2name=N'City'",
    )
    objects, lines, _ = _read(f"{_tsql_table()}{table}\nGO\n{column}\nGO\n", "tsql")
    address = objects["Address"]
    assert address.get("description") == "Street addresses"
    assert {f["name"]: f.get("description") for f in address["fields"]} == {
        "AddressID": None,
        "City": "City name",
    }
    assert lines == []


@pytest.mark.parametrize(
    "call",
    [
        "EXEC sys.sp_addextendedproperty N'MS_Description', N'x', N'SCHEMA', [Person], "
        "N'TABLE', [Address], N'INDEX', [IX_City]",
        "EXEC sys.sp_addextendedproperty N'MS_Description', N'x', N'SCHEMA', [Person], "
        "N'TABLE', [Address], N'CONSTRAINT', [PK_Address]",
        "EXEC sys.sp_addextendedproperty N'MS_Description', N'x', N'SCHEMA', [Person], "
        "N'TABLE', [Address], N'TRIGGER', [tr]",
        "EXEC sys.sp_addextendedproperty N'Caption', N'x', N'SCHEMA', [Person], "
        "N'TABLE', [Address]",
        "EXEC sys.sp_addextendedproperty N'MS_Description', N'x', N'SCHEMA', [Person], "
        "N'TABLE', [Other]",
    ],
)
def test_a_property_on_another_thing_is_passed_over(call: str) -> None:
    objects, lines, _ = _read(f"{_tsql_table()}{call}\nGO\n", "tsql")
    address = objects["Address"]
    assert address.get("description") is None
    assert all(f.get("description") is None for f in address["fields"])
    assert lines == []


# --- columns the model cannot hold (decision 11, C5) --------------------------------------


def test_a_column_named_with_a_space_or_a_dot_is_left_out_with_its_keys() -> None:
    ddl = (
        'CREATE TABLE p ("Order ID" int PRIMARY KEY, id int UNIQUE);\n'
        'CREATE TABLE c (id int, "p.ref" int, "Order ID" int,\n'
        '  CONSTRAINT fk1 FOREIGN KEY ("Order ID") REFERENCES p ("Order ID"),\n'
        "  CONSTRAINT fk2 FOREIGN KEY (id) REFERENCES p (id));\n"
    )
    objects, _, in_part = _read(ddl, "postgres")
    assert [f["name"] for f in objects["p"]["fields"]] == ["id"]
    assert [f["name"] for f in objects["c"]["fields"]] == ["id"]
    assert _keys(objects["p"]) == [("unique", ["id"])]
    assert _keys(objects["c"]) == [("foreign_key", ["id"])]
    assert sorted(set(in_part)) == ["c", "c.Order ID", "c.p.ref", "p", "p.Order ID"]


def _snapshot(tmp_path: Path, files: dict[str, str], engine: str) -> Snapshot:
    repo = tmp_path / "ddl"
    repo.mkdir()
    for name, text in files.items():
        (repo / name).write_text(text)
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "ddl"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            cwd=repo,
            check=True,
        )
    src = source(id="ddl", adapter="git", engine=engine, location=str(repo), include=["*.sql"])
    return GitAdapter().snapshot(src, tmp_path)


def test_a_key_from_another_file_on_such_a_column_is_left_out_in_the_snapshot(
    tmp_path: Path,
) -> None:
    snap = _snapshot(
        tmp_path,
        {
            "a.sql": 'CREATE TABLE p (id int PRIMARY KEY, "x y" int);\n',
            "b.sql": 'ALTER TABLE p ADD CONSTRAINT u UNIQUE ("x y");\n'
            "ALTER TABLE p ADD CONSTRAINT v UNIQUE (id);\n",
        },
        "postgres",
    )
    (p,) = snap.objects
    assert [(k.constraint_type, k.fields) for k in p.constraints or []] == [
        ("primary_key", ["id"]),
        ("unique", ["id"]),
    ]
    assert (snap.extensions or {})[IN_PART] == ["p", "p.x y"]


# --- readings that were right and that no test held --------------------------------------


def test_a_foreign_table_read_by_its_items_is_external() -> None:
    ddl = (
        "CREATE FOREIGN TABLE public.f (\n    id integer,\n    b interval day to second(3)\n)\n"
        "SERVER s\nOPTIONS (table_name 'x');\n"
    )
    objects, _, in_part = _read(ddl, "postgres")
    assert objects["f"]["object_type"] == "external"
    assert [(f["name"], f["type"]) for f in objects["f"]["fields"]] == [
        ("id", "integer"),
        ("b", "interval day to second"),
    ]
    assert in_part == ["f.b"]


def test_a_dropped_item_is_listed_when_it_is_the_only_loss_of_a_part_read_as_a_command() -> None:
    # two tables with no separator: sqlglot reads the part as a command, and reads it whole
    ddl = (
        "CREATE TABLE a (x int)\n"
        "CREATE TABLE b (id INT NOT NULL, INDEX ix HASH (id) WITH (BUCKET_COUNT = 8));\n"
    )
    objects, lines, in_part = _read(ddl, "postgres")
    assert [f["name"] for f in objects["b"]["fields"]] == ["id"]
    assert (lines, in_part) == ([], ["b"])


def test_a_table_that_gives_nothing_in_a_part_read_as_a_command_is_named() -> None:
    ddl = "CREATE TABLE a (x int)\nCREATE TABLE b (id INT NOT NULL, INDEX ix (id) INVISIBLE ((;\n"
    objects, lines, _ = _read(ddl, "postgres")
    assert (list(objects), lines) == (["a"], [2])


def test_read_in_part_is_sorted_and_holds_each_entry_once(tmp_path: Path) -> None:
    # z is listed by its part, which sqlglot cannot parse, and again for a column the model
    # cannot hold
    snap = _snapshot(
        tmp_path,
        {
            "a.sql": (
                "CREATE TABLE z (id INT, y INT SPARSE NULL, [a b] INT,\n"
                "  CONSTRAINT pk PRIMARY KEY CLUSTERED (id) WITH (PAD_INDEX = OFF) ON [PRIMARY]"
                ") ON [PRIMARY]\nGO\n"
                "CREATE TABLE m (id INT, y INT SPARSE NULL)\nGO\n"
            ),
            "b.sql": "CREATE TABLE a (id INT, [c.d] INT)\nGO\n",
        },
        "mssql",
    )
    listed = (snap.extensions or {})[IN_PART]
    assert listed == ["a", "a.c.d", "m", "m.y", "z", "z.a b", "z.y"]
