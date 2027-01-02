"""The page ``docs/adapters/reading-ddl.md``: what it says is what the code does.

``STATEMENTS`` pairs words of the page with the tests that hold them, here or in another file.
Every list item and every table row of the page holds such words, a limit of section 5 is bound
whole, what happens included, every test named exists, and the messages of sections 2 and 3 are
taken from the page and compared with what ``fact snapshot`` prints."""

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError, enforces_foreign_keys
from factmodel.adapters.export import build, standard_constraints
from factmodel.adapters.git import read_ddl
from factmodel.cli import app
from factmodel.model.types import Snapshot
from factmodel.vocabulary import load
from tests.adapters.helpers import source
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
LISTED = "adapters/test_export_missing_views.py"
SHOWN = "adapters/test_export_snowflake.py"
UNHELD = "adapters/test_unheld_columns.py"
ROWS = "adapters/test_standard_rows.py"
SAID = "adapters/test_held_or_said.py"
WORDS = "adapters/test_names_that_are_words.py"
MADE = "adapters/test_created_types.py"
CATALOG = "adapters/test_catalog_types.py"
LIVE = "adapters/test_live_materialized_views.py"
CHECKS = "adapters/test_words_named_by_checks_and_keys.py"

# words of the page -> the tests that hold them
STATEMENTS: dict[str, list[str]] = {
    # 1. what a snapshot holds
    "`CREATE TABLE` gives a `table` and `CREATE VIEW` a `view`": [
        f"{ITEMS}::test_the_kind_of_an_object_is_read"
    ],
    "an external table and a PostgreSQL foreign table are `external`": [
        f"{ITEMS}::test_the_kind_of_an_object_is_read"
    ],
    "The `sql` adapter gives a materialized view of the live engine as `materialized_view` "
    "and a foreign table as `external` too": [
        f"{LIVE}::test_a_materialized_view_is_an_object_of_its_own_type",
        f"{LIVE}::test_a_foreign_table_is_external",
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
    "A column of a type that a file of the source creates has the class of that type": [
        f"{MADE}::test_a_column_of_a_type_the_files_create_has_the_class_of_that_type",
        f"{MADE}::test_duckdb_gives_the_columns_the_classes_the_reader_gives",
        f"{MADE}::test_postgresql_gives_the_columns_the_classes_the_reader_gives",
    ],
    "The type counts in any file, before or after the table": [
        f"{MADE}::test_a_snapshot_takes_the_types_of_every_file_and_lists_the_unknown",
        f"{MADE}::test_a_column_of_a_type_the_files_create_has_the_class_of_that_type",
    ],
    "It wins over a type sqlglot knows by that name": [
        f"{MADE}::test_a_type_the_files_create_wins_over_a_name_sqlglot_knows"
    ],
    "In PostgreSQL a type of `pg_catalog` wins, as the server decides": [
        f"{MADE}::test_postgresql_gives_the_columns_the_classes_the_reader_gives",
        f"{MADE}::test_the_built_in_types_of_postgresql_are_the_server_s",
    ],
    "A built-in type written with the schema `pg_catalog` is read as the name without it": [
        f"{CATALOG}::test_a_built_in_type_with_pg_catalog_has_the_class_of_its_name",
        f"{CATALOG}::test_every_type_of_pg_catalog_reads_as_its_name",
        f"{CATALOG}::test_postgresql_judges_the_types_written_with_pg_catalog",
    ],
    "A name that is no type of `pg_catalog`": [
        f"{CATALOG}::test_a_name_that_is_no_type_of_pg_catalog_stays_unknown",
        f"{CATALOG}::test_postgresql_judges_the_types_written_with_pg_catalog",
    ],
    "Only PostgreSQL reads a schema on a built-in type this way": [
        f"{CATALOG}::test_duckdb_refuses_pg_catalog_and_the_reader_lists_it",
    ],
    "A column with no type is `UNKNOWN`": [f"{LOST}::test_a_column_without_a_type_is_a_field"],
    "An array holds its element's type and `repeated: true`": [
        f"{HERE}::test_an_array_and_a_struct_are_one_column_each",
        f"{GIT}::test_composite_and_table_level_constraints",
    ],
    "its inner fields are not listed": [f"{HERE}::test_an_array_and_a_struct_are_one_column_each"],
    "by position; without a list, the names its query gives": [
        f"{HERE}::test_a_view_holds_the_names_its_query_gives",
        f"{SAID}::test_a_view_has_the_names_it_gives_its_columns",
    ],
    "when the file says `NOT NULL` or when it is in the primary key": [
        f"{HERE}::test_a_column_is_not_nullable_by_not_null_or_by_the_primary_key",
        f"{KEYS}::test_a_key_from_another_file_joins_the_table",
    ],
    "neither counts when it is written `DISABLE` or `NOVALIDATE`": [
        f"{SAID}::test_oracle_keys_with_their_state_words"
    ],
    "A unique index on plain columns, over all rows, is a unique key": [
        f"{SAID}::test_a_unique_index_on_plain_columns_is_a_unique_key"
    ],
    "Every key names only columns the snapshot holds": [
        f"{SAID}::test_a_key_on_what_is_not_held_is_left_out_and_said"
    ],
    "(PostgreSQL, MySQL, SQL Server, Oracle and DuckDB) and the file does not say": [
        f"{HERE}::test_enforced_comes_from_the_engine_and_the_file",
        f"{SAID}::test_enforced_follows_the_words_of_the_key",
    ],
    "on the key or in a later `ALTER TABLE` of any file. MySQL `REFERENCES` "
    "on a column is `false` too: before 9.0 the server ignores it. Nothing turns a key back on": [
        f"{SAID}::test_a_later_statement_of_any_file_switches_a_key_off",
        f"{SAID}::test_what_validates_a_key_is_named_only_for_one_held_as_not_enforced",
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
    "a MySQL key has the name of its index, `UNIQUE KEY uq (b)`": [
        f"{SAID}::test_a_mysql_key_has_the_name_of_its_index_and_whole_columns"
    ],
    "From any file, and a later one replaces an earlier one": [
        f"{SAID}::test_a_description_joins_from_any_file_or_is_named"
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
    "An object holds one field of a name. A view that selects one column twice": [
        f"{WORDS}::test_an_object_holds_one_field_of_a_name",
        f"{WORDS}::test_a_table_with_one_column_twice_holds_it_once",
        "adapters/test_views_grid.py::"
        "test_the_columns_of_a_view_are_read_right_or_the_view_is_said",
    ],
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
    "| `types_not_known` | `<table>.<column>` |": [
        f"{HERE}::test_the_notice_lines_are_the_ones_the_page_gives"
    ],
    "No file of the source creates the column's type, and sqlglot does not know it": [
        f"{MADE}::test_a_type_no_file_creates_and_sqlglot_does_not_know_is_listed",
        f"{MADE}::test_a_snapshot_takes_the_types_of_every_file_and_lists_the_unknown",
    ],
    "| `schemas_read_as_one` | `<schema>`, of the objects held |": [
        f"{HERE}::test_the_notice_lines_are_the_ones_the_page_gives"
    ],
    "| `keys_not_read` | `<table>.<constraint>`, a foreign key |": [
        f"{NOTICES}::test_foreign_keys_the_snapshot_does_not_hold_give_one_notice",
        f"{UNHELD}::test_the_sql_adapter_reading_the_standard_views_writes_both_lists",
    ],
    "| `declared_keys_not_read` | `<table>.<constraint>`, a primary or unique key |": [
        f"{LISTED}::test_the_command_prints_one_line_for_the_list",
        f"{UNHELD}::"
        "test_the_sql_adapter_reading_the_standard_views_lists_a_key_without_its_columns",
    ],
    "`KEY_COLUMN_USAGE`, which gives its columns, is not there or has no row that matches it": [
        f"{LISTED}::test_a_primary_or_unique_key_without_its_columns_is_listed"
    ],
    "`CREATE TABLE ... AS SELECT`, `LIKE o`, `CLONE` and `PARTITION OF` name no columns": [
        f"{LOST}::test_a_table_statement_that_gives_no_object_is_named"
    ],
    "`SELECT ... INTO` makes a table in T-SQL and PostgreSQL, a T-SQL `EXEC` may create": [
        f"{SAID}::test_what_creates_a_table_or_a_view_is_held_or_named"
    ],
    "some views do not read": [f"{WHOLE}::test_a_view_that_does_not_read_is_named"],
    "changes `NOT NULL`, renames the table or sets a description is named, not applied": [
        f"{KEYS}::test_a_change_the_snapshot_cannot_hold_is_named",
        f"{SAID}::test_a_change_of_a_column_is_named_however_it_is_written",
    ],
    "a statement that drops or renames an object or a key the snapshot holds": [
        f"{SAID}::test_what_drops_or_renames_a_held_object_is_named",
        f"{SAID}::test_what_drops_a_held_key_is_named",
    ],
    "One that stands before the `CREATE` in the same file, as a dump writes it, is not named": [
        f"{SAID}::test_what_drops_or_renames_a_held_object_is_named",
        f"{SAID}::test_what_drops_a_held_key_is_named",
    ],
    "The key is for a table no file creates": [
        f"{KEYS}::test_a_key_for_a_table_no_file_holds_is_named_in_its_place"
    ],
    "names a column or a table that is not held as written": [
        f"{SAID}::test_a_key_on_what_is_not_held_is_left_out_and_said"
    ],
    "on a key that is held as not enforced. The key stays `enforced: false`": [
        f"{SAID}::test_what_validates_a_key_is_named_only_for_one_held_as_not_enforced",
        f"{SAID}::test_t_sql_with_check_check_constraint_is_named_and_not_applied",
    ],
    "The snapshot holds its table or its column in another case only": [
        f"{SAID}::test_a_description_joins_from_any_file_or_is_named"
    ],
    "PostgreSQL `oid[]` gives `oid`": [
        f"{ITEMS}::test_a_type_pg_dump_writes_is_cut_to_what_sqlglot_reads"
    ],
    "An inline index or another table-level item sqlglot does not read is dropped": [
        f"{ITEMS}::test_a_table_level_item_that_does_not_read_is_dropped_never_cut_to_a_column"
    ],
    "A key written in it is lost too": [
        f"{LOST}::test_a_table_sqlglot_does_not_read_whole_is_read_by_its_items",
        f"{ITEMS}::test_a_memory_optimized_table_loses_its_hash_key_and_is_listed",
    ],
    "A MySQL key on the first characters of a column, `n(10)`, is held on the column": [
        f"{SAID}::test_a_mysql_key_has_the_name_of_its_index_and_whole_columns"
    ],
    "on a column the table does not hold, or to a column its target does not hold": [
        f"{SAID}::test_a_key_on_what_is_not_held_is_left_out_and_said"
    ],
    "A table with `LIKE a` in its list or with `INHERITS` keeps only the columns it writes": [
        f"{SAID}::test_columns_taken_from_another_table_are_named"
    ],
    "A view loses a star and every expression with no name of its own": [
        f"{SAID}::test_a_view_has_the_names_it_gives_its_columns"
    ],
    "A name stands without its schema. Use one source for each schema": [
        f"{SAID}::test_the_schemas_of_the_objects_are_said_when_there_are_two"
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
    "SQL Server binds it to a unique index, whose columns the views do not hold": [
        f"{LISTED}::test_a_foreign_key_with_no_target_name_is_not_held"
    ],
    "its own columns are not, as in an export without `KEY_COLUMN_USAGE`": [
        f"{LISTED}::test_a_primary_or_unique_key_without_its_columns_is_listed"
    ],
    "There a key of a table is listed when no file gives its columns": [
        f"{SHOWN}::test_a_folder_with_some_of_the_files_lists_the_other_keys"
    ],
    "when that file names another schema or database for its target than for its table, when the "
    "export does not list its target, or when its rows name two targets": [
        f"{SHOWN}::test_a_foreign_key_without_a_clear_target_is_listed",
        f"{SHOWN}::test_a_foreign_key_to_a_table_beside_it_is_held",
    ],
    "gives the columns and the target of each key in the file `IMPORTED_KEYS`": [
        f"{SHOWN}::test_one_name_on_two_tables_is_two_keys"
    ],
    "Export the key columns where the engine has that view or, for Snowflake, those files": [
        f"{SHOWN}::test_the_text_ends_with_the_three_commands"
    ],
    "there the file `PRIMARY_KEYS` or `UNIQUE_KEYS` is not there or does not give the key": [
        f"{SHOWN}::test_a_folder_with_some_of_the_files_lists_the_other_keys"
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
            "A file that is not UTF-8, or holds a NUL character, as UTF-16 without its mark does",
            "A file name that holds a line end",
            "No file matches `include`",
            "An engine with no default dialect",
            "A dialect sqlglot does not know",
            "`location` is a folder inside the repository, at a commit",
            "A revision that does not exist",
            "The files create no table and no view that is held",
        )
    },
    "a second line names these statements, at most ten": [
        "adapters/test_snapshot_with_no_object.py::test_a_git_source_whose_files_create_nothing"
    ],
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
    "unless that string begins with `CREATE TABLE` or `CREATE VIEW`": [
        f"{HERE}::test_what_the_page_says_is_passed_over_is_not_named",
        f"{SAID}::test_what_creates_a_table_or_a_view_is_held_or_named",
    ],
    "`GRANT`, `DENY` and `REVOKE`": [f"{WHOLE}::test_a_grant_is_not_searched_for_tables"],
    "`TEMP`, `TEMPORARY`, T-SQL `#name`": [
        f"{WHOLE}::test_a_temporary_table_or_view_is_no_object_and_is_not_named"
    ],
    "An Oracle `GLOBAL TEMPORARY` table is held": [
        f"{WHOLE}::test_an_oracle_global_temporary_table_is_held"
    ],
    "An index that is not unique, and a unique index on an expression or with a `WHERE`": [
        f"{SAID}::test_a_unique_index_on_plain_columns_is_a_unique_key"
    ],
    "Checks, defaults, owners, a move to another schema, attached partitions": [
        f"{KEYS}::test_an_alter_with_nothing_to_hold_is_not_named",
        f"{HERE}::test_what_the_page_says_is_passed_over_is_not_named",
    ],
    "It validates no row, so a key that was switched off stays not trusted": [
        f"{SAID}::test_a_later_statement_of_any_file_switches_a_key_off"
    ],
    "Schemas, sequences and streams, and types but for the class of their columns": [
        f"{LOST}::test_another_statement_is_not_named",
        f"{HERE}::test_what_the_page_says_is_passed_over_is_not_named",
    ],
    "a description of a table no file creates or of a column its table does not hold": [
        f"{WHOLE}::test_a_property_on_another_thing_is_passed_over",
        f"{SAID}::test_a_description_joins_from_any_file_or_is_named",
    ],
    "A comment set to `NULL` removes the one before it": [
        f"{SAID}::test_a_description_joins_from_any_file_or_is_named"
    ],
    "A temporary table, a check, a default, and a key dropped by a name the engine made": [
        f"{SAID}::test_what_drops_or_renames_a_held_object_is_named",
        f"{SAID}::test_what_drops_a_held_key_is_named",
    ],
    # 6. dialect, encodings and file names
    "the `engine` gives the default one (`mssql` gives `tsql`)": [
        f"{HERE}::test_the_dialect_is_the_source_s_or_the_engine_s"
    ],
    "UTF-8, with or without a byte order mark, and UTF-16 with one": [
        f"{SCRIPTS}::test_a_file_reads_the_same_in_every_encoding_it_may_have"
    ],
    "UTF-16 without the mark stops the snapshot": [
        f"{HERE}::test_utf_16_without_a_mark_stops",
        f"{SAID}::test_a_file_that_holds_a_nul_character_is_not_text",
    ],
    "at a commit, a folder inside it stops the snapshot, and with `revision: worktree`": [
        f"{HERE}::test_a_location_inside_the_repository_stops_at_a_commit"
    ],
    "it is matched as written, case included. Without it, every file that ends in `.sql`": [
        f"{HERE}::test_the_files_read_with_no_include",
        f"{SAID}::test_the_ending_counts_in_any_case_only_without_include",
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

# 5. the limits, each row whole: what is in the file, and what happens
TAKEN = f"{SAID}::test_columns_taken_from_another_table_are_named"
CREATES = f"{LOST}::test_a_table_statement_that_gives_no_object_is_named"
LIMITS: dict[tuple[str, str], list[str]] = {
    (
        (
            "Columns from another table or query: `LIKE a`, `INHERITS`, `CREATE TABLE ... AS "
            "SELECT`, `CLONE`, `PARTITION OF`, a star"
        ),
        (
            "They are not copied. The table or view is listed under `read_in_part`, or the "
            "statement under `statements_not_read` when it gives no object."
        ),
    ): [TAKEN, f"{SAID}::test_a_view_has_the_names_it_gives_its_columns", CREATES],
    (
        (
            "A change after the table: a column added, dropped, renamed or retyped, `NOT NULL` "
            "changed, a table or a key dropped or renamed"
        ),
        (
            "The statement is listed under `statements_not_read`; the table stays as its `CREATE "
            "TABLE` wrote it."
        ),
    ): [
        f"{KEYS}::test_a_change_the_snapshot_cannot_hold_is_named",
        f"{SAID}::test_what_drops_or_renames_a_held_object_is_named",
        f"{SAID}::test_what_drops_a_held_key_is_named",
    ],
    (
        ("A name written in two cases: `Orders`, then `ALTER TABLE orders`"),
        (
            "With `engine: postgres` a name written without quotes is read in lower case, as "
            "PostgreSQL holds it, and a quoted name as written: the two are one table, `orders`, "
            'and `"Orders"` is another (D-048). For every other engine names are compared as '
            "written, whatever the engine does. A key, a description or a drop that misses by "
            "case only is not applied; it is listed under `statements_not_read`, or its table "
            "under `read_in_part` for a key written in `CREATE TABLE`."
        ),
    ): [
        f"{HERE}::test_names_are_compared_as_written",
        f"{HERE}::test_postgres_reads_a_name_without_quotes_in_lower_case",
        f"{SAID}::test_a_key_on_what_is_not_held_is_left_out_and_said",
        f"{SAID}::test_a_description_joins_from_any_file_or_is_named",
        f"{SAID}::test_what_drops_or_renames_a_held_object_is_named",
    ],
    (
        ("Objects of several schemas"),
        (
            "They are read together, each name without its schema, and the schemas are listed "
            "under `schemas_read_as_one`. Two objects of one name stop the snapshot."
        ),
    ): [
        f"{HERE}::test_tables_of_two_schemas_are_read_together",
        f"{SAID}::test_the_schemas_of_the_objects_are_said_when_there_are_two",
    ],
    (
        ("A column named with a space or a dot"),
        (
            "It is left out and listed under `read_in_part`. A table of only such columns stays, "
            "with no column; `fact draft` names its draft, and the gate refuses that draft in a "
            "model."
        ),
    ): [
        f"{WHOLE}::test_a_column_named_with_a_space_or_a_dot_is_left_out_with_its_keys",
        f"{HERE}::test_a_table_of_only_unheld_columns_gives_a_draft_the_gate_refuses",
    ],
    (
        (
            "A statement that replaces an earlier one, such as `CREATE OR REPLACE VIEW` twice for"
            " one view"
        ),
        (
            "The snapshot stops: two objects of one name. Point `include` at the final schema, "
            "not at migrations."
        ),
    ): [f"{HERE}::test_a_view_replaced_later_stops_the_snapshot"],
    (
        ("A key dropped by a name the engine made, such as `t_pkey`"),
        (
            "It is not seen: the reader does not know the names an engine gives. The key stays in"
            " the snapshot."
        ),
    ): [f"{SAID}::test_what_drops_a_held_key_is_named"],
    (
        (
            "A MySQL key on the first characters of a column that sqlglot does not read, `PRIMARY"
            " KEY (i, n(10) DESC)`"
        ),
        ("The key is lost and its table is listed under `read_in_part`."),
    ): [f"{SAID}::test_a_mysql_key_has_the_name_of_its_index_and_whole_columns"],
    (
        ("`enforced` in a snapshot of the `sql` or the `export` adapter"),
        (
            "It is the engine's value: these adapters do not read from the catalog whether a key "
            "was switched off. Oracle is the exception for `export`: where the file "
            "`TABLE_CONSTRAINTS` has a column `status` or `validated`, a key is `true` only when "
            "its row says `ENABLED` and `VALIDATED`."
        ),
    ): [
        f"{HERE}::test_the_standard_views_give_the_engine_s_value",
        f"{HERE}::test_an_export_of_oracle_gives_the_state_of_a_key",
    ],
    (
        ("Oracle: a routine that declares something between `IS` or `AS` and `BEGIN`"),
        (
            "It ends at its first semicolon, and the rest is read as statements of the file. "
            "PL/SQL holds no plain `CREATE TABLE`, so a valid routine adds nothing."
        ),
    ): [f"{HERE}::test_an_oracle_routine_with_declarations_ends_at_its_first_semicolon"],
    (
        ("Oracle: a division sign alone on its line, outside parentheses"),
        ("It ends the statement, as in SQL*Plus. A view loses what follows it."),
    ): [f"{HERE}::test_an_oracle_division_sign_alone_on_its_line_ends_the_statement"],
    (
        ("A routine whose last statement has no semicolon before `END`"),
        (
            "Its body is not recognised, so a table after the first semicolon of the body is an "
            "object. If a later statement is `END` alone, all between the routine and that `END` "
            "is not read."
        ),
    ): [
        f"{HERE}::test_a_body_with_no_semicolon_before_its_end",
        f"{COUNT}::test_limit_an_end_alone_after_a_block_never_closed_closes_it",
    ],
    (
        ("A routine that creates a routine of its own"),
        ("Its body is not recognised, so a table the body creates is an object."),
    ): [f"{COUNT}::test_limit_a_body_that_creates_a_routine_of_its_own_reads_as_before"],
    (
        (
            "A name, not quoted, that sqlglot takes for the beginning of a statement: a table, a "
            "view or a column of a query named `drop`, `alter`, `insert`, `values`, `revoke` or "
            "`rollback`, a table named `function`; in PostgreSQL a table or a view named after "
            "its schema with a word PostgreSQL reserves, such as `ss.where` or `ss.select`; in "
            "MySQL a table named `concurrently` (with some versions of sqlglot), or a key named "
            "with the word of an option, such as `comment` or `path`"
        ),
        (
            "The snapshot stops with the place of the name, the statement is listed under "
            "`statements_not_read`, or its table under `read_in_part`. Quote the name in the "
            "file."
        ),
    ): [f"{WORDS}::test_a_name_that_begins_a_statement_stops_or_is_named_and_reads_when_quoted"],
    (
        (
            "A column, not quoted, whose name sqlglot takes for a value or for syntax: in SQLite "
            "`true`, `false`, `current_user`, `current_date` or `like`, in PostgreSQL `exclude`"
        ),
        (
            "It is left out, and its table is listed under `read_in_part`. A view with no list of "
            "names, whose query has an item that sqlglot does not read, is listed there too. "
            "Quote the name in the file."
        ),
    ): [f"{WORDS}::test_a_column_sqlglot_takes_for_a_value_is_said_and_reads_when_quoted"],
    (
        (
            "DuckDB: a view whose query holds a column named with a word sqlglot reads as a value "
            "or a type (`current_date`, `localtime`, `map` and six more)"
        ),
        (
            "With `map` the statement is listed under `statements_not_read`. With another of the "
            "words the view is held without that column and listed under `read_in_part`. In a "
            "query the word is also the value: `SELECT current_date` is the day. In the list of "
            "names of a view such a word is a name, and the view holds the column. A table "
            "written with its columns holds such a column and a key on it, from the table or "
            "from `ALTER TABLE`. Quote the name, or write it after its table: `p.current_date`."
        ),
    ): [
        f"{CHECKS}::test_duckdb_a_list_of_names_of_a_view_holds_such_a_word_as_a_name",
        f"{CHECKS}::test_duckdb_a_view_that_names_such_a_column_is_listed_and_reads_when_quoted",
        f"{CHECKS}::test_duckdb_a_key_from_alter_table_names_every_such_column",
    ],
    (
        (
            "A type no file creates with a name that sqlglot knows: T-SQL `[Name]`, Oracle "
            "`money`, or DuckDB `uint` when the file of its `CREATE TYPE` is not read"
        ),
        (
            "A column of it has the class sqlglot gives the name (`Name` is a `text`, `money` a "
            "`decimal`, `uint` an `integer`), and nothing is listed. Add the file that creates "
            "the type to `include`."
        ),
    ): [
        f"{MADE}::test_a_type_the_files_create_wins_over_a_name_sqlglot_knows",
        f"{MADE}::test_a_snapshot_takes_the_types_of_every_file_and_lists_the_unknown",
    ],
    (
        "A type the files create with the name of a type of the engine, in T-SQL or Oracle",
        (
            "The type the files create wins, as in DuckDB, where the engine refuses such a name "
            "in one schema. No engine judged T-SQL or Oracle. In PostgreSQL the built-in type "
            "wins unless the column writes the schema."
        ),
    ): [
        f"{MADE}::test_a_column_of_a_type_the_files_create_has_the_class_of_that_type",
        f"{MADE}::test_postgresql_gives_the_columns_the_classes_the_reader_gives",
    ],
    (
        (
            "PostgreSQL and DuckDB: a line of an index or a key of another engine that sqlglot "
            "reads as a column, such as `KEY k (c(10))`, `INDEX ix (id)` or `SHARD KEY (id)`"
        ),
        (
            "It is held as a column named by its first word, and its table is listed under "
            "`read_in_part`: the text does not tell it from a column of a type of an extension. "
            "When the name of the index is a type that takes no word in parentheses and the list "
            "names columns, `INDEX date (id)`, it is no column and the table is listed. Read the "
            "file with the dialect of its engine."
        ),
    ): [
        f"{CHECKS}::test_an_item_that_may_be_an_index_is_held_and_its_table_is_listed",
        f"{CHECKS}::test_the_index_of_another_engine_is_no_column",
    ],
}


def _limit_rows() -> list[tuple[str, str]]:
    rows = PAGE.split("## 5. ")[1].split("## 6. ")[0].splitlines()
    cells = [row[2:-2].split(" | ") for row in rows if row.startswith("| ")][2:]
    return [(cell, happens) for cell, happens in cells]


def test_every_limit_of_the_page_is_bound_whole() -> None:
    assert _limit_rows() == list(LIMITS)


def test_every_item_and_row_of_the_page_names_a_test_that_exists() -> None:
    limits = {f"| {cell} | {happens} |": tests for (cell, happens), tests in LIMITS.items()}
    for words, tests in {**STATEMENTS, **limits}.items():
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
    assert len(lines) == 10 + 7 + 16 + 14 + 12 + 19 + 4
    for line in lines:
        assert line in limits or any(words in line for words in STATEMENTS), f"no test for: {line}"


def test_the_page_is_in_the_navigation_and_linked_from_the_adapter_line() -> None:
    nav = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert "      - Reading DDL: docs/adapters/reading-ddl.md\n" in nav.split("- Guides:")[1]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    (line,) = [row for row in readme.splitlines() if row.startswith("- **Read `CREATE TABLE`")]
    assert "(https://osluchyk.github.io/factmodel/docs/adapters/reading-ddl/)" in line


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
    objects, lines, in_part = _read(
        "CREATE TABLE a (id int NOT NULL);\n"
        "CREATE VIEW v AS SELECT id, id + 1 AS next FROM a;\n"
        "CREATE VIEW star AS SELECT * FROM a;\n"
        "CREATE VIEW named (p, q) AS SELECT id, id AS again FROM a;\n"
    )
    assert [(f["name"], f["type"], f["nullable"]) for f in objects["v"]["fields"]] == [
        ("id", "UNKNOWN", True),
        ("next", "UNKNOWN", True),
    ]
    assert _columns(objects["star"]) == []
    assert _columns(objects["named"]) == ["p", "q"]
    assert (lines, in_part) == ([], ["star"])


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
    "types_not_known": (
        "postgres",
        "CREATE TABLE a (id int, path ltree, tags hstore2);\n",
        ["a.path", "a.tags"],
    ),
    "schemas_read_as_one": (
        "postgres",
        "CREATE TABLE sales.a (id int);\nCREATE TABLE hr.b (id int);\n",
        ["hr", "sales"],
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


def test_the_notice_lines_of_the_keys_not_read_are_the_ones_other_tests_hold() -> None:
    held = (ROOT / "tests" / NOTICES).read_text(encoding="utf-8")
    assert f'"{_line_of_the_page("keys_not_read")}"' in held
    held = (ROOT / "tests" / LISTED).read_text(encoding="utf-8")
    # the line is longer than a line of code: two strings there
    line = _line_of_the_page("declared_keys_not_read").replace(" (ext", ' "\n            "(ext')
    assert f'"{line}"' in held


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
    ({"ddl/shop.sql": "CREATE TABLE a (id int); -- caf\xe9\n".encode("latin-1")}, {}),
    ({"ddl/a\nb.sql": A}, {}),
    ({"other/shop.sql": A}, {}),
    ({"ddl/shop.sql": A}, {"engine": "teradata"}),
    ({"ddl/shop.sql": A}, {"dialect": "nope"}),
    ({"ddl/shop.sql": A}, {"location": "../shop-schema/ddl"}),
    ({"ddl/shop.sql": A}, {"revision": "nope"}),
    ({"ddl/shop.sql": "CREATE SEQUENCE s;\n"}, {}),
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
        ("postgres", "CREATE INDEX ix ON a (id);"),
        ("postgres", "CREATE UNIQUE INDEX ix ON a (id) WHERE id > 1;"),
        ("postgres", "DROP SCHEMA s CASCADE;\nDROP DATABASE d;"),
        ("postgres", "ALTER TABLE a SET SCHEMA s;\nALTER TABLE a DISABLE TRIGGER ALL;"),
        ("postgres", "DO $$ BEGIN EXECUTE 'DROP TABLE a'; END $$;"),
        ("tsql", "GO\nALTER SCHEMA s TRANSFER dbo.a;\nGO\nEXEC('DROP TABLE a');\nGO"),
        ("oracle", "BEGIN\n  EXECUTE IMMEDIATE 'CREATE TABLE c (id NUMBER)';\nEND;\n/"),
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


# --- 5. limits ---------------------------------------------------------------------------


def test_tables_of_two_schemas_are_read_together(tmp_path: Path) -> None:
    root = _model(
        tmp_path, {"ddl/a.sql": "CREATE TABLE s1.t (id int);\nCREATE TABLE s2.u (id int);\n"}
    )
    result = _snapshot(root)
    assert result.output.splitlines()[1:] == [
        "2 schemas read as one (extensions.schemas_read_as_one)"
    ]
    snap = _written(root)
    assert [o.name for o in snap.objects] == ["t", "u"]
    assert (snap.extensions or {})["schemas_read_as_one"] == ["s1", "s2"]


def test_a_view_replaced_later_stops_the_snapshot() -> None:
    view = "CREATE OR REPLACE VIEW v AS SELECT 1 AS a;\n"
    with pytest.raises(AdapterError, match="a second statement creates an object named 'v'"):
        _read(view + view)


@pytest.mark.parametrize(
    ("engine", "created"),
    [("duckdb", "Orders"), ("sqlite", "Orders"), ("postgres", '"Orders"')],
)
def test_names_are_compared_as_written(tmp_path: Path, engine: str, created: str) -> None:
    """An engine other than PostgreSQL, and a quoted name of PostgreSQL."""
    text = (
        f"CREATE TABLE {created} (id int);\nCOMMENT ON TABLE orders IS 'x';\n"
        "ALTER TABLE orders ADD PRIMARY KEY (id);\n"
    )
    root = _model(tmp_path, {"ddl/shop.sql": text}, engine=engine)
    assert _snapshot(root).exit_code == 0
    snap = _written(root)
    (orders,) = snap.objects
    assert (orders.name, orders.description, orders.constraints) == ("Orders", None, None)
    assert (snap.extensions or {})["statements_not_read"] == ["ddl/shop.sql:2", "ddl/shop.sql:3"]


def test_postgres_reads_a_name_without_quotes_in_lower_case(tmp_path: Path) -> None:
    text = (
        "CREATE TABLE Orders (Id int);\nCOMMENT ON TABLE orders IS 'x';\n"
        "ALTER TABLE ORDERS ADD PRIMARY KEY (ID);\n"
    )
    root = _model(tmp_path, {"ddl/shop.sql": text})
    assert _snapshot(root).exit_code == 0
    snap = _written(root)
    (orders,) = snap.objects
    assert (orders.name, orders.description) == ("orders", "x")
    assert [f.name for f in orders.fields] == ["id"]
    assert [(k.constraint_type, k.fields) for k in orders.constraints or []] == [
        ("primary_key", ["id"])
    ]
    assert "statements_not_read" not in (snap.extensions or {})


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
def test_enforced_comes_from_the_engine_and_the_file(
    tmp_path: Path, engine: str, enforced: bool
) -> None:
    assert set(load()["engine_enforces_foreign_keys"]) == {
        "postgres",
        "mysql",
        "mssql",
        "oracle",
        "duckdb",
    }
    # the words NOT ENFORCED turn it off, and never on
    for words, want in (("", enforced), (" NOT ENFORCED", False)):
        text = f"CREATE TABLE a (id INT, PRIMARY KEY (id){words});\n"
        root = _model(tmp_path / (words.strip() or "plain"), {"ddl/shop.sql": text}, engine=engine)
        assert _snapshot(root).exit_code == 0
        (key,) = _written(root).objects[0].constraints or []
        assert key.enforced is want


def test_the_standard_views_give_the_engine_s_value() -> None:
    # the standard has a column ENFORCED; a key it says is switched off reads as any other
    key = {
        "constraint_schema": "s",
        "table_schema": "s",
        "table_name": "a",
        "constraint_name": "pk",
    }
    rows: dict[str, list[dict[str, Any]]] = {
        "TABLE_CONSTRAINTS": [{**key, "constraint_type": "PRIMARY KEY", "enforced": "NO"}],
        "KEY_COLUMN_USAGE": [{**key, "column_name": "id", "ordinal_position": 1}],
    }
    for engine, value in (("postgres", True), ("bigquery", False)):
        (held,) = standard_constraints("a", rows, enforces_foreign_keys(engine))
        assert held["enforced"] is value


def test_an_export_of_oracle_gives_the_state_of_a_key() -> None:
    table = {"table_schema": "S", "table_name": "A"}
    key = {**table, "constraint_name": "PK"}
    states: list[tuple[dict[str, str], bool]] = [
        ({}, True),
        ({"status": "ENABLED", "validated": "VALIDATED"}, True),
        ({"status": "ENABLED", "validated": "NOT VALIDATED"}, False),
        ({"status": "DISABLED", "validated": "VALIDATED"}, False),
        ({"status": "ENABLED"}, False),
        ({"validated": "VALIDATED"}, False),
    ]
    for state, value in states:
        rows: dict[str, list[dict[str, Any]]] = {
            "TABLES": [{**table, "table_type": "BASE TABLE"}],
            "COLUMNS": [{**table, "column_name": "ID", "data_type": "NUMBER"}],
            "TABLE_CONSTRAINTS": [{**key, "constraint_type": "PRIMARY KEY", **state}],
            "KEY_COLUMN_USAGE": [{**key, "column_name": "ID", "ordinal_position": 1}],
        }
        snap = build(rows, source=source(engine="oracle", location="S"), taken_on="2027-01-02")
        (held,) = snap.objects[0].constraints or []
        assert held.enforced is value, state


def test_a_table_of_only_unheld_columns_gives_a_draft_the_gate_refuses(tmp_path: Path) -> None:
    text = 'CREATE TABLE tags ("Tag Name" int, "a.b" int);\n'
    root = _model(tmp_path, {"ddl/shop.sql": text})
    assert _snapshot(root).exit_code == 0
    (tags,) = _written(root).objects
    assert (tags.name, tags.fields) == ("tags", [])
    runner = CliRunner()
    drafted = runner.invoke(app, ["draft", "--root", str(root), "--source", "shop-ddl"])
    assert drafted.output.splitlines()[1] == (
        "1 draft holds no field (extensions.read_in_part): drafts/shop-ddl/entities/tags.yaml"
    )
    draft = (root / "drafts" / "shop-ddl" / "entities" / "tags.yaml").read_text(encoding="utf-8")
    (root / "physical" / "entities" / "tags.yaml").write_text(draft, encoding="utf-8")
    checked = runner.invoke(app, ["check", "--root", str(root)])
    assert checked.exit_code == 1
    assert "FAIL  schema" in checked.output and "tags.yaml" in checked.output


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


def test_utf_16_without_a_mark_stops(tmp_path: Path) -> None:
    root = _model(tmp_path, {"ddl/shop.sql": A.encode("utf-16-le")})
    result = _snapshot(root)
    assert (result.exit_code, len(result.output.splitlines())) == (1, 1)
    assert result.stderr.startswith("ddl/shop.sql: the file is not UTF-8 text")


def test_a_location_inside_the_repository_stops_at_a_commit(tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {"db/ddl/shop.sql": A}
    root = _model(tmp_path / "at", files, location="../shop-schema/db")
    result = _snapshot(root)
    assert result.exit_code == 1
    assert result.stderr.startswith("location is a folder inside the repository ")
    assert len(result.stderr.splitlines()) == 1
    over = {"location": "../shop-schema/db", "revision": "worktree"}
    root = _model(tmp_path / "disk", files, **over)
    assert _snapshot(root).exit_code == 0
    assert [o.name for o in _written(root).objects] == ["a"]


def test_the_files_read_with_no_include(tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {
        "a.sql": A,
        "deep/er/b.sql": "CREATE TABLE b (id int);\n",
        "c.SQL": "CREATE TABLE c (id int);\n",
        "d.ddl": "CREATE TABLE d (id int);\n",
    }
    root = _model(tmp_path / "none", files, include=None)
    assert _snapshot(root).exit_code == 0
    assert sorted(o.name for o in _written(root).objects) == ["a", "b", "c"]
    root = _model(tmp_path / "written", files, include=["*.sql"])
    assert _snapshot(root).exit_code == 0
    assert "c" not in [o.name for o in _written(root).objects]
