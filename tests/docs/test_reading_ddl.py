"""The page ``docs/adapters/reading-ddl.md``: what it says is what the code does.

``STATEMENTS`` pairs words of the page with the tests that hold them, here or in another file.
Every list item and every table row of the page holds such words, every test named exists, and
the messages of sections 2 and 3 are taken from the page and compared with what ``fact
snapshot`` prints."""

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import read_ddl
from factmodel.cli import app
from factmodel.model.types import Snapshot
from factmodel.vocabulary import load
from tests.model.helpers import dump

ROOT = Path(__file__).resolve().parents[2]
PAGE = (ROOT / "docs" / "adapters" / "reading-ddl.md").read_text(encoding="utf-8")

HERE = "docs/test_reading_ddl.py"
KEYS = "adapters/test_ddl_keys.py"
LOST = "adapters/test_ddl_not_lost.py"
WHOLE = "adapters/test_whole_files.py"
ITEMS = "adapters/test_ddl_by_items.py"
COLUMNS = "adapters/test_column_items.py"
BLOCKS = "adapters/test_routine_blocks.py"
COUNT = "adapters/test_block_count.py"
NAMES = "adapters/test_file_names.py"
PG_LINES = "adapters/test_pg_lines.py"
TYPES = "adapters/test_declared_types.py"
SCRIPTS = "adapters/test_tsql_scripts.py"
GIT = "adapters/test_git.py"
NOTICES = "adapters/test_snapshot_notices.py"
UNHELD = "adapters/test_unheld_columns.py"
ROWS = "adapters/test_standard_rows.py"

# words of the page -> the tests that hold them
STATEMENTS: dict[str, list[str]] = {
    # 1. what a snapshot holds
    "`CREATE TABLE` gives a `table` and `CREATE VIEW` a `view`": [
        f"{ITEMS}::test_the_kind_of_an_object_is_read"
    ],
    "an external table and a PostgreSQL foreign table are `external`": [
        f"{ITEMS}::test_the_kind_of_an_object_is_read"
    ],
    "the line of its own `CREATE` word": [
        f"{KEYS}::test_a_pin_carries_the_line_of_the_create_word",
        f"{GIT}::test_snapshot_at_a_commit",
    ],
    "a read of the working tree has the file's blob hash in place of the commit": [
        f"{GIT}::test_worktree_read_pins_the_blob"
    ],
    "`extensions.files` lists every file read with its blob hash": [
        f"{GIT}::test_snapshot_at_a_commit"
    ],
    "`type` is the text the file writes, case kept": [
        f"{TYPES}::test_the_type_is_the_declared_text"
    ],
    "A column with no type is `UNKNOWN`": [f"{LOST}::test_a_column_without_a_type_is_a_field"],
    "An array holds its element's type and `repeated: true`": [
        f"{HERE}::test_an_array_and_a_struct_are_one_column_each",
        f"{GIT}::test_composite_and_table_level_constraints",
    ],
    "its inner fields are not listed": [f"{HERE}::test_an_array_and_a_struct_are_one_column_each"],
    "The names its query gives, each of type `UNKNOWN` and nullable": [
        f"{HERE}::test_a_view_holds_the_names_its_query_gives"
    ],
    "when the file says `NOT NULL` or when it is in the primary key": [
        f"{HERE}::test_a_column_is_not_nullable_by_not_null_or_by_the_primary_key",
        f"{KEYS}::test_a_key_from_another_file_joins_the_table",
    ],
    "written in the table, on the column, or added by `ALTER TABLE`": [
        f"{GIT}::test_composite_and_table_level_constraints",
        f"{COLUMNS}::test_a_key_written_on_its_column_keeps_the_name_the_file_gives_it",
        f"{KEYS}::test_keys_added_after_the_table_join_its_constraints",
    ],
    "in the same file or another one, in any order": [
        f"{KEYS}::test_a_key_from_another_file_joins_the_table",
        f"{KEYS}::test_a_key_before_its_table_and_a_key_held_already",
    ],
    "`REFERENCES t` with no column means the primary key of `t`": [
        f"{KEYS}::test_references_without_a_column_is_the_primary_key"
    ],
    "A name after `CONSTRAINT` is kept": [
        f"{COLUMNS}::test_a_key_written_on_its_column_keeps_the_name_the_file_gives_it",
        f"{KEYS}::test_keys_added_after_the_table_join_its_constraints",
    ],
    "named `<kind>_<table>_<columns>`, such as `primary_key_orders_id`": [
        f"{KEYS}::test_a_key_added_with_no_name_is_named_for_its_type_table_and_columns",
        f"{COLUMNS}::test_a_key_written_on_its_column_with_no_name_keeps_the_made_name",
    ],
    "`COMMENT ON` a table, a view or a column": [
        f"{HERE}::test_comment_on_a_table_a_view_and_a_column",
    ],
    "MySQL and Snowflake `COMMENT`, the BigQuery `description` option": [
        f"{GIT}::test_ddl_comments_become_descriptions"
    ],
    "the SQL Server property `MS_Description`": [
        f"{WHOLE}::test_a_description_property_sets_the_description"
    ],
    # 2. what it says it did not hold
    "still ends with exit code 0": [f"{HERE}::test_the_notice_lines_are_the_ones_the_page_gives"],
    "A list that would be empty is not written": [
        f"{LOST}::test_the_snapshot_names_fallbacks_and_unread_statements_of_every_file",
        f"{HERE}::test_the_notice_lines_are_the_ones_the_page_gives",
    ],
    "| `statements_not_read` | `<path>:<line>`, a statement |": [
        f"{HERE}::test_the_notice_lines_are_the_ones_the_page_gives"
    ],
    "| `read_in_part` | `<table>` or `<table>.<column>` |": [
        f"{HERE}::test_the_notice_lines_are_the_ones_the_page_gives",
        f"{UNHELD}::test_the_export_adapter_leaves_the_column_out_with_its_keys_and_lists_them",
        f"{UNHELD}::test_the_sql_adapter_reading_by_inspection_leaves_the_column_out",
    ],
    "| `types_from_parser` | `<table>.<column>` |": [
        f"{HERE}::test_the_notice_lines_are_the_ones_the_page_gives"
    ],
    "| `keys_not_read` | `<table>.<constraint>`, a foreign key |": [
        f"{NOTICES}::test_foreign_keys_the_snapshot_does_not_hold_give_one_notice",
        f"{UNHELD}::test_the_sql_adapter_reading_the_standard_views_writes_both_lists",
    ],
    "`CREATE TABLE ... AS SELECT`, `LIKE o`, `CLONE` and `PARTITION OF` name no columns": [
        f"{LOST}::test_a_table_statement_that_gives_no_object_is_named"
    ],
    "some views do not read": [f"{WHOLE}::test_a_view_that_does_not_read_is_named"],
    "changes `NOT NULL` or renames the table is named, not applied": [
        f"{KEYS}::test_a_change_the_snapshot_cannot_hold_is_named"
    ],
    "The key is for a table no file creates": [
        f"{KEYS}::test_a_key_for_a_table_no_file_holds_is_named_in_its_place"
    ],
    "(T-SQL `WITH NOCHECK`, Oracle `ENABLE`)": [
        f"{KEYS}::test_a_key_or_a_column_sqlglot_reads_as_a_command_is_named",
        f"{WHOLE}::test_an_alter_table_is_read_up_to_the_next_statement_and_never_cut_at_its_own_end",
    ],
    "`bit varying(8)` gives `bit`": [
        f"{ITEMS}::test_a_type_pg_dump_writes_is_cut_to_what_sqlglot_reads"
    ],
    "An inline index or another table-level item sqlglot does not read is dropped": [
        f"{ITEMS}::test_a_table_level_item_that_does_not_read_is_dropped_never_cut_to_a_column"
    ],
    "A key written in it is lost too": [
        f"{LOST}::test_a_table_sqlglot_does_not_read_whole_is_read_by_its_items",
        f"{ITEMS}::test_a_memory_optimized_table_loses_its_hash_key_and_is_listed",
    ],
    "is left out, with every key that uses it": [
        f"{WHOLE}::test_a_column_named_with_a_space_or_a_dot_is_left_out_with_its_keys",
        f"{UNHELD}::test_the_git_adapter_leaves_out_a_key_that_references_such_a_column",
    ],
    "The file's own text was not found, so `type` is sqlglot's spelling": [
        f"{TYPES}::test_a_column_whose_type_text_is_not_found_is_named"
    ],
    "Its target columns are not in the export": [
        f"{ROWS}::test_a_foreign_key_the_snapshot_does_not_hold_is_listed"
    ],
    "one schema uses its name twice with two targets": [
        f"{ROWS}::test_a_foreign_key_name_with_two_targets_in_one_schema_is_held_by_neither_table"
    ],
    # 3. what stops a snapshot: the table is read from the page by the first test
    "exits with code 1 and writes no snapshot": [
        f"{HERE}::test_each_message_that_stops_a_snapshot_is_the_one_the_page_gives"
    ],
    **{
        f"| {cause} |": [
            f"{HERE}::test_each_message_that_stops_a_snapshot_is_the_one_the_page_gives"
        ]
        for cause in (
            "A table that gives nothing, even item by item: here, no closing parenthesis",
            "A string, a quoted name or a comment that is never closed",
            "Rows of a `COPY` block with no end line",
            "Two objects of one name in a file",
            "Two objects of one name in two files",
            "`REFERENCES t` with no column, and no primary key of `t` to take",
            "A MySQL key on the first characters of a column, `PRIMARY KEY (n(10))`",
            "A file that is not UTF-8",
            "A file name that holds a line end",
            "No file matches `include`",
            "An engine with no default dialect",
            "A revision that does not exist",
        )
    },
    "A string, a quoted name or a comment that is never closed": [
        f"{HERE}::test_each_message_that_stops_a_snapshot_is_the_one_the_page_gives",
        f"{HERE}::test_a_quoted_name_or_a_comment_that_is_never_closed_stops",
    ],
    # 4. what it passes over
    "`INSERT`, and the rows pg_dump writes after `COPY ... FROM stdin;`": [
        f"{WHOLE}::test_rows_as_insert_are_not_given_to_sqlglot",
        f"{ITEMS}::test_copy_rows_are_passed_over_and_every_place_stays",
    ],
    "psql lines such as `\\connect` and `\\restrict`, `GO`, SQLCMD `:setvar`": [
        f"{PG_LINES}::test_pieces_in_any_order_keep_every_place",
        f"{PG_LINES}::test_a_real_line_after_a_closed_quote_is_passed_over",
        f"{SCRIPTS}::test_a_script_as_ssms_writes_it",
        f"{WHOLE}::test_a_part_that_is_no_table_does_not_stop",
    ],
    "MySQL `DELIMITER`, and `SET`": [
        f"{WHOLE}::test_a_delimiter_block_ends_at_its_mark_and_its_semicolons_end_nothing",
        f"{HERE}::test_what_the_page_says_is_passed_over_is_not_named",
    ],
    "Procedures, functions, triggers, events, tasks and packages": [
        f"{COUNT}::test_begin_and_end_as_values_in_every_place_of_a_body",
        f"{HERE}::test_what_the_page_says_is_passed_over_is_not_named",
    ],
    "A table that only a routine creates is no object": [
        f"{COUNT}::test_begin_and_end_as_values_in_every_place_of_a_body",
        f"{WHOLE}::test_a_tsql_routine_body_is_one_statement_and_is_not_searched",
    ],
    "`GRANT`, `DENY` and `REVOKE`": [f"{WHOLE}::test_a_grant_is_not_searched_for_tables"],
    "`TEMP`, `TEMPORARY`, T-SQL `#name`": [
        f"{WHOLE}::test_a_temporary_table_or_view_is_no_object_and_is_not_named"
    ],
    "An Oracle `GLOBAL TEMPORARY` table is held": [
        f"{WHOLE}::test_an_oracle_global_temporary_table_is_held"
    ],
    "Checks, defaults, indexes (a unique index too), owners, attached partitions": [
        f"{KEYS}::test_an_alter_with_nothing_to_hold_is_not_named",
        f"{HERE}::test_what_the_page_says_is_passed_over_is_not_named",
    ],
    "Schemas, types, sequences and streams": [
        f"{LOST}::test_another_statement_is_not_named",
        f"{HERE}::test_what_the_page_says_is_passed_over_is_not_named",
    ],
    "A comment on a trigger, a comment set to `NULL`": [
        f"{WHOLE}::test_a_comment_that_does_not_read_is_named_unless_it_ends_is_null"
    ],
    "another extended property, and a description of an object the snapshot does not hold": [
        f"{WHOLE}::test_a_property_on_another_thing_is_passed_over",
        f"{HERE}::test_what_the_page_says_is_passed_over_is_not_named",
    ],
    "`DROP TABLE`, MySQL `RENAME TABLE` and `sp_rename`: the table stays": [
        f"{HERE}::test_a_table_dropped_or_renamed_outside_alter_table_stays"
    ],
    # 5. limits
    "tables of different names are read together and nothing says so": [
        f"{HERE}::test_tables_of_two_schemas_are_read_together"
    ],
    "such as `CREATE OR REPLACE VIEW` twice for one view": [
        f"{HERE}::test_a_view_replaced_later_stops_the_snapshot"
    ],
    "Names are compared as written": [f"{HERE}::test_names_are_compared_as_written"],
    "The description is not set and nothing says so. A key joins its table from any file": [
        f"{HERE}::test_a_description_in_another_file_is_lost",
        f"{KEYS}::test_a_key_from_another_file_joins_the_table",
    ],
    "`true` for PostgreSQL, MySQL, SQL Server, Oracle and DuckDB, `false` for any other": [
        f"{HERE}::test_enforced_comes_from_the_engine"
    ],
    "`NOT ENFORCED` in the file is not read": [f"{HERE}::test_enforced_comes_from_the_engine"],
    "| A column named with a space or a dot | It is left out": [
        f"{WHOLE}::test_a_column_named_with_a_space_or_a_dot_is_left_out_with_its_keys"
    ],
    "A table of only such columns stays, with no column; `fact draft` names its draft": [
        f"{HERE}::test_a_table_of_only_unheld_columns_gives_a_draft_the_gate_refuses"
    ],
    "The columns taken from the other table are not held and nothing says so": [
        f"{HERE}::test_columns_taken_from_another_table_are_not_held"
    ],
    "The view has one column named `*`": [f"{HERE}::test_a_view_holds_the_names_its_query_gives"],
    "it is named `unique_<table>_b`": [f"{HERE}::test_a_mysql_unique_key_loses_its_name"],
    "T-SQL: `CREATE TABLE ... AS SELECT`, or a view, inside an `IF` block": [
        f"{HERE}::test_a_t_sql_if_block"
    ],
    "The first statement of the block is not seen": [
        f"{HERE}::test_a_bigquery_script_block_hides_its_first_statement"
    ],
    "It ends at its first semicolon, and the rest is read as statements of the file": [
        f"{HERE}::test_an_oracle_routine_with_declarations_ends_at_its_first_semicolon"
    ],
    "It ends the statement, as in SQL*Plus. A view loses what follows it": [
        f"{HERE}::test_an_oracle_division_sign_alone_on_its_line_ends_the_statement"
    ],
    "so a table after the first semicolon of the body is an object": [
        f"{HERE}::test_a_body_with_no_semicolon_before_its_end"
    ],
    "all between the routine and that `END` is not read": [
        f"{HERE}::test_a_body_with_no_semicolon_before_its_end",
        f"{COUNT}::test_limit_an_end_alone_after_a_block_never_closed_closes_it",
    ],
    "so a table the body creates is an object": [
        f"{COUNT}::test_limit_a_body_that_creates_a_routine_of_its_own_reads_as_before"
    ],
    # 6. dialect, encodings and file names
    "the `engine` gives the default one (`mssql` gives `tsql`)": [
        f"{HERE}::test_the_dialect_is_the_source_s_or_the_engine_s"
    ],
    "UTF-8, with or without a byte order mark, and UTF-16 with one": [
        f"{SCRIPTS}::test_a_file_reads_the_same_in_every_encoding_it_may_have"
    ],
    "UTF-16 without the mark is not recognised": [
        f"{HERE}::test_utf_16_without_a_mark_gives_no_table"
    ],
    "at a commit, a folder inside it stops the snapshot": [
        f"{HERE}::test_a_location_inside_the_repository_stops"
    ],
    "every file that ends in `.sql` is read, and one that ends in `.SQL` is not": [
        f"{HERE}::test_the_files_read_with_no_include"
    ],
    "reads the files on disk, also those not committed": [
        f"{GIT}::test_worktree_read_pins_the_blob",
        f"{NAMES}::test_every_name_gives_its_tables_and_a_pin",
    ],
    "A pin writes a percent sign, a space and a tab as `%25`, `%20` and `%09`": [
        f"{NAMES}::test_every_name_gives_its_tables_and_a_pin",
        f"{NAMES}::test_a_tab_in_a_name_is_written_09_and_reads_back",
    ],
}


def test_every_item_and_row_of_the_page_names_a_test_that_exists() -> None:
    for words, tests in STATEMENTS.items():
        assert PAGE.count(words) >= 1, f"not on the page: {words}"
        for test in tests:
            path, name = test.split("::")
            text = (ROOT / "tests" / path).read_text(encoding="utf-8")
            assert re.search(rf"^def {name}\(", text, re.MULTILINE), test
    body = PAGE.split("## 1. ")[1]
    lines = [
        line
        for line in body.splitlines()
        if line.startswith("- ")
        or (line.startswith("| ") and not line.startswith(("| ---", "| List", "| Cause", "| In ")))
    ]
    assert len(lines) == 8 + 4 + 8 + 12 + 9 + 15 + 4
    for line in lines:
        assert any(words in line for words in STATEMENTS), f"no test for: {line}"


def test_the_page_is_in_the_navigation_and_linked_from_the_adapter_line() -> None:
    nav = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert "      - Reading DDL: docs/adapters/reading-ddl.md\n" in nav.split("- Guides:")[1]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    (line,) = [row for row in readme.splitlines() if row.startswith("- **Adapters.**")]
    assert "(docs/adapters/reading-ddl.md)" in line


# --- helpers -----------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _model(tmp_path: Path, files: dict[str, str | bytes], **over: Any) -> Path:
    """A model whose source is the one the page gives, and the repository it points at."""
    repo = tmp_path / "shop-schema"
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(text if isinstance(text, bytes) else text.encode())
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "schema")
    root = tmp_path / "model"
    assert CliRunner().invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = yaml.safe_load(PAGE.split("```yaml\n")[1].split("```")[0]) | over
    doc = {key: value for key, value in doc.items() if value is not None}
    (root / "sources" / "shop-ddl.yaml").write_text(dump(doc), encoding="utf-8")
    return root


def _snapshot(root: Path) -> Any:
    """The command as the page gives it, on a fixed date."""
    command = PAGE.split("```bash\nfact ")[1].split("\n")[0].replace("--root model", "").split()
    result = CliRunner().invoke(app, [*command, "--root", str(root), "--date", "2026-01-01"])
    assert result.exception is None or isinstance(result.exception, SystemExit)
    return result


def _written(root: Path) -> Snapshot:
    path = root / "sources" / "snapshots" / "shop-ddl@2026-01-01.yaml"
    return Snapshot.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _read(text: str, dialect: str = "postgres") -> tuple[dict[str, Any], list[int], list[str]]:
    lines: list[int] = []
    in_part: list[str] = []
    objects, _ = read_ddl(text, dialect, True, lines, None, None, in_part)
    return {o["name"]: o for o in objects}, lines, in_part


def _columns(obj: dict[str, Any]) -> list[str]:
    return [f["name"] for f in obj["fields"]]


# --- 1. what a snapshot holds ------------------------------------------------------------


def test_an_array_and_a_struct_are_one_column_each() -> None:
    text = "CREATE TABLE t (s STRUCT<x INT64, y STRING>, a ARRAY<INT64>);"
    struct, array = _read(text, "bigquery")[0]["t"]["fields"]
    assert (struct["name"], struct["type"], struct["type_class"]) == (
        "s",
        "STRUCT<x INT64, y STRING>",
        "struct",
    )
    assert (array["name"], array["type"], array["repeated"]) == ("a", "INT64", True)


def test_a_view_holds_the_names_its_query_gives() -> None:
    objects, lines, _ = _read(
        "CREATE TABLE a (id int NOT NULL);\n"
        "CREATE VIEW v AS SELECT id, id + 1 AS next FROM a;\n"
        "CREATE VIEW star AS SELECT * FROM a;\n"
        "CREATE VIEW named (p, q) AS SELECT id, id AS again FROM a;\n"
    )
    assert [(f["name"], f["type"], f["nullable"]) for f in objects["v"]["fields"]] == [
        ("id", "UNKNOWN", True),
        ("next", "UNKNOWN", True),
    ]
    assert _columns(objects["star"]) == ["*"]
    assert _columns(objects["named"]) == ["id", "again"]
    assert lines == []


def test_a_column_is_not_nullable_by_not_null_or_by_the_primary_key() -> None:
    objects, _, _ = _read("CREATE TABLE t (a int, b int NOT NULL, c int, PRIMARY KEY (a));")
    assert [f["nullable"] for f in objects["t"]["fields"]] == [False, False, True]


def test_comment_on_a_table_a_view_and_a_column() -> None:
    objects, _, _ = _read(
        "CREATE TABLE t (a int);\nCREATE VIEW v AS SELECT a FROM t;\n"
        "COMMENT ON TABLE t IS 'the table';\nCOMMENT ON VIEW v IS 'the view';\n"
        "COMMENT ON COLUMN t.a IS 'the column';\n"
    )
    assert (objects["t"]["description"], objects["v"]["description"]) == ("the table", "the view")
    assert objects["t"]["fields"][0]["description"] == "the column"


# --- 2. what it says it did not hold -----------------------------------------------------

LOSSES: dict[str, tuple[str, str, list[str]]] = {
    "statements_not_read": (
        "postgres",
        "CREATE TABLE a (id int);\nALTER TABLE a ADD COLUMN b int;\nCREATE TABLE c AS SELECT 1;\n",
        ["ddl/shop.sql:2", "ddl/shop.sql:3"],
    ),
    "read_in_part": (
        "postgres",
        'CREATE TABLE a (id int, "Note Id" int);\n',
        ["a", "a.Note Id"],
    ),
    "types_from_parser": (
        "snowflake",
        "CREATE TABLE IDENTIFIER('t') (a INT, b STRING);\n",
        ["t.a", "t.b"],
    ),
}


def _line_of_the_page(key: str) -> str:
    (row,) = [line for line in PAGE.splitlines() if line.startswith(f"| `{key}` |")]
    return row.split(" | ")[2].strip("`")


@pytest.mark.parametrize("key", LOSSES)
def test_the_notice_lines_are_the_ones_the_page_gives(tmp_path: Path, key: str) -> None:
    engine, text, entries = LOSSES[key]
    root = _model(tmp_path, {"ddl/shop.sql": text}, engine=engine)
    result = _snapshot(root)
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[1:] == [_line_of_the_page(key)]
    extensions = _written(root).extensions or {}
    assert extensions[key] == entries
    assert set(extensions) == {"files", "revision", key}


def test_the_notice_line_of_the_keys_not_read_is_the_one_another_test_holds() -> None:
    held = (ROOT / "tests" / NOTICES).read_text(encoding="utf-8")
    assert f'"{_line_of_the_page("keys_not_read")}"' in held


# --- 3. what stops a snapshot ------------------------------------------------------------

A = "CREATE TABLE a (id int);\n"
# in the order of the page's table: the files, and what the source says otherwise
STOPS: list[tuple[dict[str, str | bytes], dict[str, Any]]] = [
    ({"ddl/shop.sql": A + "CREATE TABLE b (\n  y int,\n  z int;\n"}, {}),
    ({"ddl/shop.sql": A + "CREATE TABLE b (note text DEFAULT 'open);\n"}, {}),
    ({"ddl/shop.sql": A + "COPY a (id) FROM stdin;\n1\n2\n"}, {}),
    ({"ddl/shop.sql": "CREATE TABLE sales.t (id int);\nCREATE TABLE hr.t (id int);\n"}, {}),
    (
        {
            "ddl/hr.sql": "CREATE TABLE hr.t (id int);\n",
            "ddl/sales.sql": "CREATE TABLE sales.t (id int);\n",
        },
        {},
    ),
    ({"ddl/shop.sql": "CREATE TABLE b (a_id int REFERENCES a);\n"}, {}),
    (
        {"ddl/shop.sql": "CREATE TABLE a (n varchar(50), PRIMARY KEY (n(10)));\n"},
        {"engine": "mysql"},
    ),
    ({"ddl/shop.sql": "CREATE TABLE a (id int); -- caf\xe9\n".encode("latin-1")}, {}),
    ({"ddl/a\nb.sql": A}, {}),
    ({"other/shop.sql": A}, {}),
    ({"ddl/shop.sql": A}, {"engine": "teradata"}),
    ({"ddl/shop.sql": A}, {"revision": "nope"}),
]


def _stop_rows() -> list[str]:
    table = PAGE.split("## 3. ")[1].split("## 4. ")[0]
    rows = [line for line in table.splitlines() if line.startswith("| ")]
    return rows[2:]


@pytest.mark.parametrize("number", range(len(STOPS)))
def test_each_message_that_stops_a_snapshot_is_the_one_the_page_gives(
    tmp_path: Path, number: int
) -> None:
    assert len(_stop_rows()) == len(STOPS)
    said = _stop_rows()[number].removesuffix(" |").split(" | ", 1)[1]
    message = said[1:].rsplit("`", 1)[0]
    root = _model(tmp_path, *STOPS[number][:1], **STOPS[number][1])
    result = _snapshot(root)
    assert result.exit_code == 1
    assert result.stdout == ""
    printed = result.stderr.rstrip("\n").replace(
        str((root / ".." / "shop-schema").resolve()), "<repository>"
    )
    if said.endswith("then more lines"):
        assert printed.splitlines()[0] == message and len(printed.splitlines()) > 1
    else:
        assert printed == message
    assert list((root / "sources" / "snapshots").glob("shop-ddl@*")) == []
    assert "current_pin" not in (root / "sources" / "shop-ddl.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("dialect", "text"),
    [
        ("postgres", 'CREATE TABLE b ("note text);\n'),
        ("mysql", "CREATE TABLE b (`note text);\n"),
        ("tsql", "CREATE TABLE b ([note text);\n"),
        ("postgres", "CREATE TABLE b (note text); /* open\n"),
        ("bigquery", "CREATE TABLE b (note STRING); /* open\n"),
    ],
)
def test_a_quoted_name_or_a_comment_that_is_never_closed_stops(dialect: str, text: str) -> None:
    with pytest.raises(AdapterError, match=r"^2:\d+: sqlglot cannot read this statement"):
        _read(A + text, dialect)


# --- 4. what it passes over --------------------------------------------------------------


@pytest.mark.parametrize(
    ("dialect", "statement"),
    [
        ("mysql", "SET foreign_key_checks = 0;"),
        ("postgres", "SET statement_timeout = 0;"),
        (
            "oracle",
            "CREATE OR REPLACE PACKAGE p AS\n  PROCEDURE q(x NUMBER);\nEND p;\n/\n"
            "CREATE OR REPLACE PACKAGE BODY p AS\n  PROCEDURE q(x NUMBER) IS\n  BEGIN\n"
            "    NULL;\n  END q;\nEND p;\n/",
        ),
        ("postgres", "CREATE SEQUENCE s;"),
        ("postgres", "CREATE UNIQUE INDEX ix ON a (id);"),
        ("postgres", "COMMENT ON COLUMN gone.id IS 'x';\nCOMMENT ON TABLE gone IS 'x';"),
    ],
)
def test_what_the_page_says_is_passed_over_is_not_named(dialect: str, statement: str) -> None:
    text = (
        f"CREATE TABLE a (id int DEFAULT 5 CHECK (id > 1));\n{statement}\nCREATE TABLE b (x int);"
    )
    objects, lines, in_part = _read(text, dialect)
    assert (list(objects), lines, in_part) == (["a", "b"], [], [])
    assert objects["a"]["fields"] == [
        {"name": "id", "type": "int", "type_class": "integer", "nullable": True}
    ]
    assert "constraints" not in objects["a"] and "description" not in objects["a"]


@pytest.mark.parametrize(
    ("dialect", "statement"),
    [
        ("postgres", "DROP TABLE a;"),
        ("mysql", "RENAME TABLE a TO b;"),
        ("tsql", "EXEC sp_rename 'a', 'b';"),
    ],
)
def test_a_table_dropped_or_renamed_outside_alter_table_stays(dialect: str, statement: str) -> None:
    objects, lines, in_part = _read(A + statement, dialect)
    assert (list(objects), lines, in_part) == (["a"], [], [])


# --- 5. limits ---------------------------------------------------------------------------


def test_tables_of_two_schemas_are_read_together() -> None:
    objects, lines, in_part = _read("CREATE TABLE s1.t (id int);\nCREATE TABLE s2.u (id int);")
    assert (list(objects), lines, in_part) == (["t", "u"], [], [])


def test_a_view_replaced_later_stops_the_snapshot() -> None:
    view = "CREATE OR REPLACE VIEW v AS SELECT 1 AS a;\n"
    with pytest.raises(AdapterError, match="a second statement creates an object named 'v'"):
        _read(view + view)


def test_names_are_compared_as_written(tmp_path: Path) -> None:
    text = (
        "CREATE TABLE Orders (id int);\nCOMMENT ON TABLE orders IS 'x';\n"
        "ALTER TABLE orders ADD PRIMARY KEY (id);\n"
    )
    root = _model(tmp_path, {"ddl/shop.sql": text})
    assert _snapshot(root).exit_code == 0
    snap = _written(root)
    (orders,) = snap.objects
    assert (orders.name, orders.description, orders.constraints) == ("Orders", None, None)
    assert (snap.extensions or {})["statements_not_read"] == ["ddl/shop.sql:3"]


@pytest.mark.parametrize(
    ("engine", "said"),
    [
        ("postgres", "COMMENT ON TABLE a IS 'x';\nCOMMENT ON COLUMN a.id IS 'y';\n"),
        (
            "mssql",
            "EXEC sys.sp_addextendedproperty @name=N'MS_Description', @value=N'x', "
            "@level0type=N'SCHEMA', @level0name=N'dbo', @level1type=N'TABLE', @level1name=N'a';\n",
        ),
    ],
)
def test_a_description_in_another_file_is_lost(tmp_path: Path, engine: str, said: str) -> None:
    apart = _model(tmp_path / "apart", {"ddl/a.sql": A, "ddl/b.sql": said}, engine=engine)
    assert _snapshot(apart).exit_code == 0
    snap = _written(apart)
    (table,) = snap.objects
    assert (table.description, table.fields[0].description) == (None, None)
    assert set(snap.extensions or {}) == {"files", "revision"}
    # the same words in the table's own file set it
    together = _model(tmp_path / "together", {"ddl/a.sql": A + said}, engine=engine)
    assert _snapshot(together).exit_code == 0
    assert _written(together).objects[0].description == "x"


@pytest.mark.parametrize(
    ("engine", "enforced"),
    [
        ("postgres", True),
        ("mysql", True),
        ("mssql", True),
        ("oracle", True),
        ("duckdb", True),
        ("sqlite", False),
        ("bigquery", False),
        ("snowflake", False),
    ],
)
def test_enforced_comes_from_the_engine(tmp_path: Path, engine: str, enforced: bool) -> None:
    assert set(load()["engine_enforces_foreign_keys"]) == {
        "postgres",
        "mysql",
        "mssql",
        "oracle",
        "duckdb",
    }
    # the words NOT ENFORCED, where the dialect has them, change nothing
    words = " NOT ENFORCED" if engine in ("mysql", "bigquery", "snowflake") else ""
    text = f"CREATE TABLE a (id INT, PRIMARY KEY (id){words});\n"
    root = _model(tmp_path, {"ddl/shop.sql": text}, engine=engine)
    assert _snapshot(root).exit_code == 0
    (key,) = _written(root).objects[0].constraints or []
    assert key.enforced is enforced


def test_a_table_of_only_unheld_columns_gives_a_draft_the_gate_refuses(tmp_path: Path) -> None:
    text = 'CREATE TABLE tags ("Tag Name" int, "a.b" int);\n'
    root = _model(tmp_path, {"ddl/shop.sql": text})
    assert _snapshot(root).exit_code == 0
    (tags,) = _written(root).objects
    assert (tags.name, tags.fields) == ("tags", [])
    runner = CliRunner()
    drafted = runner.invoke(app, ["draft", "--root", str(root), "--source", "shop-ddl"])
    assert drafted.output.splitlines()[1] == (
        "1 draft holds no field, every column left out (extensions.read_in_part): "
        "drafts/shop-ddl/entities/tags.yaml"
    )
    draft = (root / "drafts" / "shop-ddl" / "entities" / "tags.yaml").read_text(encoding="utf-8")
    (root / "physical" / "entities" / "tags.yaml").write_text(draft, encoding="utf-8")
    checked = runner.invoke(app, ["check", "--root", str(root)])
    assert checked.exit_code == 1
    assert "FAIL  schema" in checked.output and "tags.yaml" in checked.output


def test_columns_taken_from_another_table_are_not_held() -> None:
    objects, lines, in_part = _read(
        A + "CREATE TABLE b (LIKE a INCLUDING ALL);\nCREATE TABLE c (x int, LIKE a);\n"
        "CREATE TABLE d (x int) INHERITS (a);\n"
    )
    assert {n: _columns(o) for n, o in objects.items()} == {
        "a": ["id"],
        "b": [],
        "c": ["x"],
        "d": ["x"],
    }
    assert (lines, in_part) == ([], [])


def test_a_mysql_unique_key_loses_its_name() -> None:
    objects, _, _ = _read("CREATE TABLE a (b INT, UNIQUE KEY uq (b));", "mysql")
    assert [(k["name"], k["fields"]) for k in objects["a"]["constraints"]] == [
        ("unique_a_b", ["b"])
    ]


def test_a_t_sql_if_block() -> None:
    def block(inner: str) -> str:
        return f"IF 1 = 1\nBEGIN\n{inner}\nEND\nGO\nCREATE TABLE c (id INT)\nGO\n"

    for inner in ("CREATE TABLE b AS SELECT 1 AS x", "CREATE VIEW b AS SELECT 1 AS x"):
        objects, lines, in_part = _read(block(inner), "tsql")
        assert (list(objects), lines, in_part) == (["c"], [], []), inner
    assert list(_read(block("CREATE TABLE b (id INT)"), "tsql")[0]) == ["b", "c"]


def test_a_bigquery_script_block_hides_its_first_statement() -> None:
    text = (
        "BEGIN\nCREATE TABLE ds.a (id INT64);\nCREATE TABLE ds.b (id INT64);\nEND;\n"
        "CREATE TABLE ds.c (id INT64);\n"
    )
    objects, lines, _ = _read(text, "bigquery")
    assert (list(objects), lines) == (["b", "c"], [])


def test_an_oracle_routine_with_declarations_ends_at_its_first_semicolon() -> None:
    def routine(inner: str, declared: str = "  v NUMBER;\n") -> str:
        return (
            f"CREATE OR REPLACE PROCEDURE p IS\n{declared}BEGIN\n  v := 1;\n  {inner}\nEND;\n/\n"
            "CREATE TABLE b (id NUMBER);\n"
        )

    # PL/SQL runs DDL from a string, so a valid routine adds nothing
    dynamic = routine("EXECUTE IMMEDIATE 'CREATE TABLE made (id NUMBER)';")
    assert _read(dynamic, "oracle")[1:] == ([], [])
    assert list(_read(dynamic, "oracle")[0]) == ["b"]
    # what stands in it plainly is read as the file's own; with no declaration it is not
    plain = "CREATE TABLE made (id NUMBER);"
    assert list(_read(routine(plain), "oracle")[0]) == ["made", "b"]
    assert list(_read(routine(plain, declared=""), "oracle")[0]) == ["b"]


def test_an_oracle_division_sign_alone_on_its_line_ends_the_statement() -> None:
    def view(query: str) -> list[str]:
        text = f"CREATE VIEW v AS SELECT {query} AS half FROM a;\nCREATE TABLE b (id NUMBER);"
        objects, lines, _ = _read(text, "oracle")
        assert (list(objects), lines) == (["v", "b"], [])
        return _columns(objects["v"])

    assert view("id\n/\n2") == ["id"]
    assert view("(id\n/\n2)") == ["half"]


def test_a_body_with_no_semicolon_before_its_end() -> None:
    text = (
        "CREATE TABLE a (id INT);\nCREATE PROCEDURE p()\nBEGIN\n  SELECT 1;\n"
        "  CREATE TABLE made (id INT);\n  SELECT 2\nEND;\nCREATE TABLE b (id INT);\n"
    )
    assert list(_read(text, "mysql")[0]) == ["a", "made", "b"]
    alone = text + "END;\nCREATE TABLE c (id INT);\n"
    assert list(_read(alone, "mysql")[0]) == ["a", "c"]


# --- 6. dialect, encodings and file names ------------------------------------------------


def test_the_dialect_is_the_source_s_or_the_engine_s(tmp_path: Path) -> None:
    table = "CREATE TABLE [dbo].[{}] ([id] [int] NOT NULL)\nGO\n"
    text = table.format("a") + table.format("b")
    for name, over in {
        "engine": {"engine": "mssql"},
        "dialect": {"engine": "teradata", "dialect": "tsql"},
    }.items():
        root = _model(tmp_path / name, {"ddl/shop.sql": text}, **over)
        assert _snapshot(root).exit_code == 0
        assert [o.name for o in _written(root).objects] == ["a", "b"]


def test_utf_16_without_a_mark_gives_no_table(tmp_path: Path) -> None:
    root = _model(tmp_path, {"ddl/shop.sql": A.encode("utf-16-le")})
    result = _snapshot(root)
    assert (result.exit_code, len(result.output.splitlines())) == (0, 1)
    assert _written(root).objects == []


def test_a_location_inside_the_repository_stops(tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {"db/ddl/shop.sql": A}
    root = _model(tmp_path, files, location="../shop-schema/db")
    result = _snapshot(root)
    assert result.exit_code == 1
    assert result.stderr.startswith("git show ")


def test_the_files_read_with_no_include(tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {
        "a.sql": A,
        "deep/er/b.sql": "CREATE TABLE b (id int);\n",
        "c.SQL": "CREATE TABLE c (id int);\n",
        "d.ddl": "CREATE TABLE d (id int);\n",
    }
    root = _model(tmp_path, files, include=None)
    assert _snapshot(root).exit_code == 0
    assert [o.name for o in _written(root).objects] == ["a", "b"]
