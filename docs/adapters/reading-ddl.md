# Reading DDL: what a snapshot holds, and what it does not

A source with `adapter: git` points at a repository that holds DDL files. `fact snapshot` reads them and writes one snapshot: the tables and views the files create, as the files write them. It runs no SQL and asks no database, so the snapshot is as good as the files.

```yaml
kind: source
id: shop-ddl
title: Shop schema
source_kind: git
access_mode: agent_read
adapter: git
engine: postgres
location: ../shop-schema
include: [ddl/*.sql]
```

```bash
fact snapshot --root model --source shop-ddl
```

Read the lines the command prints, then sections 2 and 5 of this page: they say where the snapshot and the real tables may differ.

## 1. What a snapshot holds

- **Objects.** `CREATE TABLE` gives a `table` and `CREATE VIEW` a `view`. A materialized view is a `materialized_view`; an external table and a PostgreSQL foreign table are `external`.
- **A place.** The pin of an object is `<source>@<commit>:<path>:<line>`, the line of its own `CREATE` word; a read of the working tree has the file's blob hash in place of the commit. `extensions.files` lists every file read with its blob hash.
- **Columns of a table.** `type` is the text the file writes, case kept (`NVARCHAR(40)` stays so), and `type_class` is its neutral class. A column with no type is `UNKNOWN`. An array holds its element's type and `repeated: true`. A `STRUCT` is one column; its inner fields are not listed.
- **Columns of a view.** The names its query gives, each of type `UNKNOWN` and nullable.
- **Nullability.** A column is `nullable: false` when the file says `NOT NULL` or when it is in the primary key.
- **Keys.** Primary, unique and foreign keys, written in the table, on the column, or added by `ALTER TABLE`, in the same file or another one, in any order. `REFERENCES t` with no column means the primary key of `t`.
- **Names of keys.** A name after `CONSTRAINT` is kept. A key without one is named `<kind>_<table>_<columns>`, such as `primary_key_orders_id`.
- **Descriptions.** `COMMENT ON` a table, a view or a column, MySQL and Snowflake `COMMENT`, the BigQuery `description` option, and the SQL Server property `MS_Description`.

## 2. What it says it did not hold

A snapshot that lost something still ends with exit code 0. What was lost is listed under `extensions`, and `fact snapshot` prints one line for each list. A list that would be empty is not written.

| List | An entry | The line, for two entries | Written by |
| --- | --- | --- | --- |
| `statements_not_read` | `<path>:<line>`, a statement | `2 statements the snapshot does not hold (extensions.statements_not_read)` | `git` |
| `read_in_part` | `<table>` or `<table>.<column>` | `2 tables and columns read in part (extensions.read_in_part)` | `git`, `export`, `sql` |
| `types_from_parser` | `<table>.<column>` | `2 columns keep the parser's type text (extensions.types_from_parser)` | `git` |
| `keys_not_read` | `<table>.<constraint>`, a foreign key | `2 foreign keys the snapshot does not hold (extensions.keys_not_read)` | `export`, and `sql` where it reads the standard views |

What each means, and what to do:

- **`statements_not_read`: a table that gave no object.** `CREATE TABLE ... AS SELECT`, `LIKE o`, `CLONE` and `PARTITION OF` name no columns, and some views do not read. Take such a table from the live engine, or write its columns in a file.
- **`statements_not_read`: a change after the table.** An `ALTER TABLE` that adds, drops, renames or retypes a column, changes `NOT NULL` or renames the table is named, not applied. Open the line and write in a finding how the real table differs.
- **`statements_not_read`: a key that did not reach its table.** The key is for a table no file creates, or is in a form sqlglot does not read (T-SQL `WITH NOCHECK`, Oracle `ENABLE`). Write the relationship by hand, with the file and the line as its evidence.
- **`read_in_part`: a column cut.** The column keeps its name and as much of its type as sqlglot reads: `bit varying(8)` gives `bit`. Open the file at the pin of the table and compare.
- **`read_in_part`: a table that lost an item.** An inline index or another table-level item sqlglot does not read is dropped. A key written in it is lost too.
- **`read_in_part`: a name the model cannot hold.** A column whose name holds a space or a dot is left out, with every key that uses it. Write in a finding which column and which keys are missing.
- **`types_from_parser`: a spelling that is not the file's.** The file's own text was not found, so `type` is sqlglot's spelling. Compare it with the file before you copy a draft.
- **`keys_not_read`: a foreign key with no clear target.** Its target columns are not in the export, or one schema uses its name twice with two targets. Write the relationship by hand, with evidence.

## 3. What stops a snapshot

The command prints one message, exits with code 1 and writes no snapshot. The place is `<path>:<line>:<column>` or `<path>:<line>`.

| Cause | Message |
| --- | --- |
| A table that gives nothing, even item by item: here, no closing parenthesis | `ddl/shop.sql:4:5: sqlglot cannot read this statement (dialect postgres): Expecting )` |
| A string, a quoted name or a comment that is never closed | `ddl/shop.sql:2:35: sqlglot cannot read this statement (dialect postgres): Missing '` |
| Rows of a `COPY` block with no end line | `ddl/shop.sql:2:1: COPY ... FROM stdin has no line that holds \. alone to end its rows` |
| Two objects of one name in a file | `ddl/shop.sql:2: a second statement creates an object named 't' (hr.t; the first, sales.t, is at line 1); a source reads one schema, so keep one of them` |
| Two objects of one name in two files | `ddl/sales.sql:1: a second statement creates an object named 't' (the first is at ddl/hr.sql:1); a source reads one schema, so narrow include to the files of one` |
| `REFERENCES t` with no column, and no primary key of `t` to take | `ddl/shop.sql:1: b (a_id) references a without a column, and the snapshot holds no primary key of a with as many columns; write the column in the file` |
| A MySQL key on the first characters of a column, `PRIMARY KEY (n(10))` | `ddl/shop.sql:cannot read a name from ColumnPrefix(`, then more lines |
| A file that is not UTF-8 | `ddl/shop.sql: the file is not UTF-8 text (or UTF-16 with a byte order mark); save it as UTF-8` |
| A file name that holds a line end | `'ddl/a\nb.sql': the file name holds a line end or another space character than a space or a tab, or is not UTF-8, so it cannot be in a pin; rename the file` |
| No file matches `include` | `no file in <repository> matches ['ddl/*.sql']` |
| An engine with no default dialect | `engine 'teradata' has no default dialect; set dialect on the source` |
| A revision that does not exist | `git rev-parse --verify nope^{commit} failed: fatal: Needed a single revision` |

## 4. What it passes over without a word

Nothing in the snapshot or in what the command prints names these. All but the last hold nothing a snapshot keeps:

- **Rows.** `INSERT`, and the rows pg_dump writes after `COPY ... FROM stdin;`.
- **Client commands.** psql lines such as `\connect` and `\restrict`, `GO`, SQLCMD `:setvar`, MySQL `DELIMITER`, and `SET`.
- **Routines and their bodies.** Procedures, functions, triggers, events, tasks and packages. A table that only a routine creates is no object; section 5 gives the exceptions.
- **Permissions.** `GRANT`, `DENY` and `REVOKE`.
- **Temporary tables and views.** `TEMP`, `TEMPORARY`, T-SQL `#name`. An Oracle `GLOBAL TEMPORARY` table is held: it is in the catalog.
- **Parts of a table that are no column and no key.** Checks, defaults, indexes (a unique index too), owners, attached partitions and row level security.
- **Other objects.** Schemas, types, sequences and streams.
- **Other descriptions.** A comment on a trigger, a comment set to `NULL`, another extended property, and a description of an object the snapshot does not hold.
- **What removes or renames outside `ALTER TABLE`.** `DROP TABLE`, MySQL `RENAME TABLE` and `sp_rename`: the table stays as its `CREATE TABLE` wrote it.

## 5. Limits, and what happens

The files are read as a description of the tables, not run as a history.

| In the file | What happens |
| --- | --- |
| Objects of several schemas | A name stands without its schema. Two tables of one name stop the snapshot; tables of different names are read together and nothing says so. Use one source for each schema, with its own `include`. |
| A statement that replaces an earlier one, such as `CREATE OR REPLACE VIEW` twice for one view | The snapshot stops: two objects of one name. Point `include` at the final schema, not at migrations. |
| A name written in two cases: `Orders`, then `ALTER TABLE orders` | Names are compared as written. The key is listed under `statements_not_read`; a description is lost without a word. |
| `COMMENT ON`, or `sp_addextendedproperty`, in another file than the `CREATE` of its table or view | The description is not set and nothing says so. A key joins its table from any file; a description does not. Keep it in the file that creates the table. |
| `enforced` on a key | It comes from the engine of the source, not from the file: `true` for PostgreSQL, MySQL, SQL Server, Oracle and DuckDB, `false` for any other. `NOT ENFORCED` in the file is not read. |
| A column named with a space or a dot | It is left out and listed under `read_in_part`. A table of only such columns stays, with no column; `fact draft` names its draft, and the gate refuses that draft in a model. |
| `CREATE TABLE b (LIKE a)` with parentheses, and PostgreSQL `INHERITS` | The columns taken from the other table are not held and nothing says so. With `LIKE` alone the table has no column. |
| A view that selects `*`, or one with its own list of names, `v (p, q)` | The view has one column named `*`; the list of names is not used, the query's names are. |
| MySQL `UNIQUE KEY uq (b)` | The key is held and its name is not: it is named `unique_<table>_b`. |
| T-SQL: `CREATE TABLE ... AS SELECT`, or a view, inside an `IF` block | It is passed over without a word. A table with a column list there is read. |
| BigQuery: a script block `BEGIN ... END` that is no routine | The first statement of the block is not seen; the others are read as statements of the file. |
| Oracle: a routine that declares something between `IS` or `AS` and `BEGIN` | It ends at its first semicolon, and the rest is read as statements of the file. PL/SQL holds no plain `CREATE TABLE`, so a valid routine adds nothing. |
| Oracle: a division sign alone on its line, outside parentheses | It ends the statement, as in SQL*Plus. A view loses what follows it. |
| A routine whose last statement has no semicolon before `END` | Its body is not recognised, so a table after the first semicolon of the body is an object. If a later statement is `END` alone, all between the routine and that `END` is not read. |
| A routine that creates a routine of its own | Its body is not recognised, so a table the body creates is an object. |

## 6. Dialect, encodings and file names

- **Dialect.** `dialect` on the source names a [sqlglot](https://github.com/tobymao/sqlglot) dialect. Without it, the `engine` gives the default one (`mssql` gives `tsql`): see `engine_dialect` in the [vocabulary](../../spec/VOCABULARY.md). One source is read in one dialect.
- **Encodings.** UTF-8, with or without a byte order mark, and UTF-16 with one, which SSMS saves as "Unicode". UTF-16 without the mark is not recognised: its tables are not found, and the snapshot holds none of them.
- **Which files.** `location` is the root of the repository: at a commit, a folder inside it stops the snapshot. `include` takes globs of paths from there; without it, every file that ends in `.sql` is read, and one that ends in `.SQL` is not. `revision` is a commit, a branch or a tag, `HEAD` when not given. `revision: worktree` reads the files on disk, also those not committed.
- **File names.** A name may hold any letter, a space or a quote. A pin writes a percent sign, a space and a tab as `%25`, `%20` and `%09`.

Next: the [model-onboard skill](../../agent/skills/model-onboard/SKILL.md) says what to do with a snapshot, and [adapter packaging](packaging.md) how to read a source of another kind.
