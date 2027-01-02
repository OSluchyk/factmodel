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

- **Objects.** `CREATE TABLE` gives a `table` and `CREATE VIEW` a `view`. A materialized view is a `materialized_view`; an external table and a PostgreSQL foreign table are `external`. The `sql` adapter gives a materialized view of the live engine as `materialized_view` and a foreign table as `external` too.
- **A place.** The pin of an object is `<source>@<commit>:<path>:<line>`, the line of its own `CREATE` word; a read of the working tree has the file's blob hash in place of the commit. `extensions.files` lists every file read with its blob hash.
- **Columns of a table.** `type` is the text the file writes, case kept (`NVARCHAR(40)` stays so), and `type_class` is its neutral class. A column with no type is `UNKNOWN`. An array holds its element's type and `repeated: true`. A `STRUCT` is one column; its inner fields are not listed.
- **Types the files create.** A column of a type that a file of the source creates has the class of that type, and its `type` stays the name the file writes. An alias or a domain has the class of its base type: T-SQL `CREATE TYPE [Name] FROM nvarchar(50)` gives `text`, DuckDB `CREATE TYPE m AS DECIMAL(10,2)` and PostgreSQL `CREATE DOMAIN d AS numeric(10,2)` give `decimal`. An enum is `text`, the class the `sql` adapter gives the live engine's `ENUM`; a composite, an object type, a collection or a range is `other`. The type counts in any file, before or after the table, and is found by its name without its schema, as an object is. It wins over a type sqlglot knows by that name: DuckDB `CREATE TYPE uint AS ENUM (...)` gives `text`, not `integer`. In PostgreSQL a type of `pg_catalog` wins, as the server decides: a column of type `money` is the built-in `money` (`decimal`) even when the files create a type `money`; `public.money` is the type the files create. A built-in type written with the schema `pg_catalog` is read as the name without it: `pg_catalog.int4` gives `integer` and `pg_catalog.money` gives `decimal`, as `int4` and `money` do, and neither is listed under `types_not_known`; `pg_catalog.char` is the one-byte type `"char"`, as the server reads it. A name that is no type of `pg_catalog` (`pg_catalog.integer`, `pg_catalog.ltree`) stays `other` and is listed. Only PostgreSQL reads a schema on a built-in type this way.
- **Columns of a view.** The names in the list after the view's name, `v (p, q)`, by position; without a list, the names its query gives. Each is of type `UNKNOWN` and nullable.
- **Nullability.** A column is `nullable: false` when the file says `NOT NULL` or when it is in the primary key. In Oracle, neither counts when it is written `DISABLE` or `NOVALIDATE`.
- **Keys.** Primary, unique and foreign keys, written in the table, on the column, or added by `ALTER TABLE`, in the same file or another one, in any order. A unique index on plain columns, over all rows, is a unique key with the name of the index. `REFERENCES t` with no column means the primary key of `t`. Every key names only columns the snapshot holds.
- **`enforced` on a key.** `true` when the engine of the source enforces keys (PostgreSQL, MySQL, SQL Server, Oracle and DuckDB) and the file does not say that a row may have escaped the check. Words that say so: `NOT ENFORCED`, PostgreSQL `NOT VALID`, T-SQL `WITH NOCHECK` and `NOCHECK CONSTRAINT`, Oracle `DISABLE` and `NOVALIDATE`, on the key or in a later `ALTER TABLE` of any file. MySQL `REFERENCES` on a column is `false` too: before 9.0 the server ignores it. Nothing turns a key back on.
- **Names of keys.** A name after `CONSTRAINT` is kept; a MySQL key has the name of its index, `UNIQUE KEY uq (b)`. A key without one is named `<kind>_<table>_<columns>`, such as `primary_key_orders_id`.
- **Descriptions.** From any file, and a later one replaces an earlier one: `COMMENT ON` a table, a view or a column, MySQL and Snowflake `COMMENT`, the BigQuery `description` option, and the SQL Server property `MS_Description`.

## 2. What it says it did not hold

A snapshot that lost something still ends with exit code 0, as long as it holds one table or view (section 3). What was lost is listed under `extensions`, and `fact snapshot` prints one line for each list. A list that would be empty is not written.

| List | An entry | The line, for two entries | Written by |
| --- | --- | --- | --- |
| `statements_not_read` | `<path>:<line>`, a statement | `2 statements the snapshot does not hold (extensions.statements_not_read)` | `git` |
| `read_in_part` | `<table>` or `<table>.<column>` | `2 tables and columns read in part (extensions.read_in_part)` | `git`, `export`, `sql` |
| `types_from_parser` | `<table>.<column>` | `2 columns keep the parser's type text (extensions.types_from_parser)` | `git` |
| `types_not_known` | `<table>.<column>` | `2 columns of a type no file creates and sqlglot does not know (extensions.types_not_known)` | `git` |
| `schemas_read_as_one` | `<schema>`, of the objects held | `2 schemas read as one (extensions.schemas_read_as_one)` | `git` |
| `keys_not_read` | `<table>.<constraint>`, a foreign key | `2 foreign keys the snapshot does not hold (extensions.keys_not_read)` | `export`, and `sql` where it reads the standard views |
| `declared_keys_not_read` | `<table>.<constraint>`, a primary or unique key | `2 primary or unique keys the snapshot does not hold (extensions.declared_keys_not_read)` | `export`, and `sql` where it reads the standard views |

What each means, and what to do:

- **`statements_not_read`: a table that gave no object.** `CREATE TABLE ... AS SELECT`, `LIKE o`, `CLONE` and `PARTITION OF` name no columns, `SELECT ... INTO` makes a table in T-SQL and PostgreSQL, a T-SQL `EXEC` may create one from a string, and some views do not read. Take such a table from the live engine, or write its columns in a file.
- **`statements_not_read`: a change after the table.** An `ALTER TABLE` that adds, drops, renames or retypes a column, changes `NOT NULL`, renames the table or sets a description is named, not applied. So is a statement that drops or renames an object or a key the snapshot holds: `DROP TABLE`, `DROP VIEW`, `DROP INDEX`, `DROP CONSTRAINT`, MySQL `RENAME TABLE`, `sp_rename`. One that stands before the `CREATE` in the same file, as a dump writes it, is not named. Open the line and write in a finding how the real table differs.
- **`statements_not_read`: a key that did not reach its table.** The key is for a table no file creates, names a column or a table that is not held as written, or is in a form sqlglot does not read. Write the relationship by hand, with the file and the line as its evidence.
- **`statements_not_read`: a key checked again.** `VALIDATE CONSTRAINT`, T-SQL `WITH CHECK CHECK CONSTRAINT` and Oracle `ENABLE CONSTRAINT` on a key that is held as not enforced. The key stays `enforced: false`; if the statement did run, say so in a finding.
- **`statements_not_read`: a description that missed.** The snapshot holds its table or its column in another case only. Write the name as the `CREATE` does.
- **`read_in_part`: a column cut.** The column keeps its name and as much of its type as sqlglot reads: PostgreSQL `oid[]` gives `oid`. Open the file at the pin of the table and compare.
- **`read_in_part`: a table that lost an item.** An inline index or another table-level item sqlglot does not read is dropped. A key written in it is lost too. A table with a column of a type sqlglot does not know (MySQL `POINT`) is listed as well, and the column is held with the type the file writes.
- **`read_in_part`: a key not held as written.** A MySQL key on the first characters of a column, `n(10)`, is held on the column; a key on an expression, on a column the table does not hold, or to a column its target does not hold, is left out.
- **`read_in_part`: columns from elsewhere.** A table with `LIKE a` in its list or with `INHERITS` keeps only the columns it writes itself. A view loses a star and every expression with no name of its own. The `sql` adapter reads them all from the live engine.
- **`read_in_part`: a name the model cannot hold.** A column whose name holds a space or a dot is left out, with every key that uses it. Write in a finding which column and which keys are missing.
- **`read_in_part`: one name twice.** An object holds one field of a name. A view that selects one column twice, `SELECT a, t.a FROM t`, holds it once: the engine makes a name of its own for the second (DuckDB `a_1`, SQLite `a:1`). Give the second an alias in the file.
- **`types_from_parser`: a spelling that is not the file's.** The file's own text was not found, so `type` is sqlglot's spelling. Compare it with the file before you copy a draft.
- **`types_not_known`: a type nothing names.** No file of the source creates the column's type, and sqlglot does not know it: PostgreSQL `ltree`, T-SQL `[dbo].[Phone]` when the file that creates it is not read, or `sysname`. Its class is `other`, which says nothing of its values. Add the file that creates the type to `include`, or write the class in the draft.
- **`schemas_read_as_one`: objects of several schemas.** A name stands without its schema. Use one source for each schema, with its own `include`.
- **`keys_not_read`: a foreign key without its columns or a clear target.** Its target columns are not in the export; SQL Server binds it to a unique index, whose columns the views do not hold; its own columns are not, as in an export without `KEY_COLUMN_USAGE`; or one schema uses its name twice with two targets. An export of Snowflake gives the columns and the target of each key in the file `IMPORTED_KEYS`. There a key of a table is listed when no file gives its columns, when that file names another schema or database for its target than for its table, when the export does not list its target, or when its rows name two targets. Write the relationship by hand, with evidence.
- **`declared_keys_not_read`: a primary or unique key without its columns.** The views list the key, and `KEY_COLUMN_USAGE`, which gives its columns, is not there or has no row that matches it by schema, table and name. Snowflake has no such view: there the file `PRIMARY_KEYS` or `UNIQUE_KEYS` is not there or does not give the key. Export the key columns where the engine has that view or, for Snowflake, those files, or write the key by hand, with evidence.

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
| A file that is not UTF-8, or holds a NUL character, as UTF-16 without its mark does | `ddl/shop.sql: the file is not UTF-8 text (or UTF-16 with a byte order mark); save it as UTF-8` |
| A file name that holds a line end | `'ddl/a\nb.sql': the file name holds a line end or another space character than a space or a tab, or is not UTF-8, so it cannot be in a pin; rename the file` |
| No file matches `include` | `no file in <repository> matches ['ddl/*.sql']` |
| An engine with no default dialect | `engine 'teradata' has no default dialect; set dialect on the source` |
| A dialect sqlglot does not know | `dialect 'nope' is not one sqlglot knows; set dialect on the source to one it does` |
| `location` is a folder inside the repository, at a commit | `location is a folder inside the repository <repository>; set location to <repository> and put the folder in include` |
| A revision that does not exist | `git rev-parse --verify nope^{commit} failed: fatal: Needed a single revision` |
| The files create no table and no view that is held | `source 'shop-ddl': the read holds no object, neither a table nor a view; no snapshot was written and current_pin is kept. Usual causes: a wrong address or schema, or a user without rights` |

When the files create no table and no view and hold statements that were not read, a second line names these statements, at most ten: `1 statement was not read: ddl/shop.sql:1`.

## 4. What it passes over without a word

Nothing in the snapshot or in what the command prints names these. They hold nothing a snapshot keeps:

- **Rows.** `INSERT`, and the rows pg_dump writes after `COPY ... FROM stdin;`.
- **Client commands and settings.** psql lines such as `\connect` and `\restrict`, `GO`, SQLCMD `:setvar`, MySQL `DELIMITER`, and `SET`, `SET FOREIGN_KEY_CHECKS=0` too: it is about loading rows, not about the key.
- **Routines and their bodies.** Procedures, functions, triggers, events, tasks and packages. A table that only a routine creates is no object; section 5 gives the exceptions.
- **SQL inside a string.** Oracle and BigQuery `EXECUTE IMMEDIATE`, PostgreSQL `DO`, and T-SQL `EXEC` of a string, unless that string begins with `CREATE TABLE` or `CREATE VIEW`.
- **Permissions.** `GRANT`, `DENY` and `REVOKE`.
- **Temporary tables and views.** `TEMP`, `TEMPORARY`, T-SQL `#name`, also as the target of `SELECT ... INTO`. An Oracle `GLOBAL TEMPORARY` table is held: it is in the catalog.
- **Indexes that are no key.** An index that is not unique, and a unique index on an expression or with a `WHERE`.
- **Parts of a table that are no column and no key.** Checks, defaults, owners, a move to another schema, attached partitions, row level security, and `DISABLE TRIGGER`.
- **T-SQL `CHECK CONSTRAINT` without `WITH CHECK`.** It validates no row, so a key that was switched off stays not trusted.
- **Other objects.** Schemas, sequences and streams, and types but for the class of their columns (section 1), and `DROP SCHEMA` or `DROP DATABASE`.
- **Other descriptions.** A comment on a trigger, another extended property, and a description of a table no file creates or of a column its table does not hold. A comment set to `NULL` removes the one before it.
- **A drop or a rename of what is not held.** A temporary table, a check, a default, and a key dropped by a name the engine made.

## 5. Limits, and what happens

The files are read as a description of the tables, not run as a history. Only keys and descriptions join a table from another statement.

| In the file | What happens |
| --- | --- |
| Columns from another table or query: `LIKE a`, `INHERITS`, `CREATE TABLE ... AS SELECT`, `CLONE`, `PARTITION OF`, a star | They are not copied. The table or view is listed under `read_in_part`, or the statement under `statements_not_read` when it gives no object. |
| A change after the table: a column added, dropped, renamed or retyped, `NOT NULL` changed, a table or a key dropped or renamed | The statement is listed under `statements_not_read`; the table stays as its `CREATE TABLE` wrote it. |
| A name written in two cases: `Orders`, then `ALTER TABLE orders` | With `engine: postgres` a name written without quotes is read in lower case, as PostgreSQL holds it, and a quoted name as written: the two are one table, `orders`, and `"Orders"` is another (D-048). For every other engine names are compared as written, whatever the engine does. A key, a description or a drop that misses by case only is not applied; it is listed under `statements_not_read`, or its table under `read_in_part` for a key written in `CREATE TABLE`. |
| Objects of several schemas | They are read together, each name without its schema, and the schemas are listed under `schemas_read_as_one`. Two objects of one name stop the snapshot. |
| A column named with a space or a dot | It is left out and listed under `read_in_part`. A table of only such columns stays, with no column; `fact draft` names its draft, and the gate refuses that draft in a model. |
| A statement that replaces an earlier one, such as `CREATE OR REPLACE VIEW` twice for one view | The snapshot stops: two objects of one name. Point `include` at the final schema, not at migrations. |
| A key dropped by a name the engine made, such as `t_pkey` | It is not seen: the reader does not know the names an engine gives. The key stays in the snapshot. |
| A MySQL key on the first characters of a column that sqlglot does not read, `PRIMARY KEY (i, n(10) DESC)` | The key is lost and its table is listed under `read_in_part`. |
| `enforced` in a snapshot of the `sql` or the `export` adapter | It is the engine's value: these adapters do not read from the catalog whether a key was switched off. Oracle is the exception for `export`: where the file `TABLE_CONSTRAINTS` has a column `status` or `validated`, a key is `true` only when its row says `ENABLED` and `VALIDATED`. |
| Oracle: a routine that declares something between `IS` or `AS` and `BEGIN` | It ends at its first semicolon, and the rest is read as statements of the file. PL/SQL holds no plain `CREATE TABLE`, so a valid routine adds nothing. |
| Oracle: a division sign alone on its line, outside parentheses | It ends the statement, as in SQL*Plus. A view loses what follows it. |
| A routine whose last statement has no semicolon before `END` | Its body is not recognised, so a table after the first semicolon of the body is an object. If a later statement is `END` alone, all between the routine and that `END` is not read. |
| A routine that creates a routine of its own | Its body is not recognised, so a table the body creates is an object. |
| A name, not quoted, that sqlglot takes for the beginning of a statement: a table, a view or a column of a query named `drop`, `alter`, `insert`, `values`, `revoke` or `rollback`, a table named `function`; in PostgreSQL a table or a view named after its schema with a word PostgreSQL reserves, such as `ss.where` or `ss.select`; in MySQL a table named `concurrently` (with some versions of sqlglot), or a key named with the word of an option, such as `comment` or `path` | The snapshot stops with the place of the name, the statement is listed under `statements_not_read`, or its table under `read_in_part`. Quote the name in the file. |
| A column, not quoted, whose name sqlglot takes for a value or for syntax: in SQLite `true`, `false`, `current_user`, `current_date` or `like`, in PostgreSQL `exclude` | It is left out, and its table is listed under `read_in_part`. A view with no list of names, whose query has an item that sqlglot does not read, is listed there too. Quote the name in the file. |
| DuckDB: a view whose query holds a column named with a word sqlglot reads as a value or a type (`current_date`, `localtime`, `map` and six more) | With `map` the statement is listed under `statements_not_read`. With another of the words the view is held without that column and listed under `read_in_part`. In a query the word is also the value: `SELECT current_date` is the day. In the list of names of a view such a word is a name, and the view holds the column. A table written with its columns holds such a column and a key on it, from the table or from `ALTER TABLE`. Quote the name, or write it after its table: `p.current_date`. |
| A type no file creates with a name that sqlglot knows: T-SQL `[Name]`, Oracle `money`, or DuckDB `uint` when the file of its `CREATE TYPE` is not read | A column of it has the class sqlglot gives the name (`Name` is a `text`, `money` a `decimal`, `uint` an `integer`), and nothing is listed. Add the file that creates the type to `include`. |
| A type the files create with the name of a type of the engine, in T-SQL or Oracle | The type the files create wins, as in DuckDB, where the engine refuses such a name in one schema. No engine judged T-SQL or Oracle. In PostgreSQL the built-in type wins unless the column writes the schema. |
| PostgreSQL and DuckDB: a line of an index or a key of another engine that sqlglot reads as a column, such as `KEY k (c(10))`, `INDEX ix (id)` or `SHARD KEY (id)` | It is held as a column named by its first word, and its table is listed under `read_in_part`: the text does not tell it from a column of a type of an extension. When the name of the index is a type that takes no word in parentheses and the list names columns, `INDEX date (id)`, it is no column and the table is listed. Read the file with the dialect of its engine. |

## 6. Dialect, encodings and file names

- **Dialect.** `dialect` on the source names a [sqlglot](https://github.com/tobymao/sqlglot) dialect. Without it, the `engine` gives the default one (`mssql` gives `tsql`): see `engine_dialect` in the [vocabulary](../../spec/VOCABULARY.md). One source is read in one dialect.
- **Encodings.** UTF-8, with or without a byte order mark, and UTF-16 with one, which SSMS saves as "Unicode". UTF-16 without the mark stops the snapshot.
- **Which files.** `location` is the root of the repository: at a commit, a folder inside it stops the snapshot, and with `revision: worktree` such a folder is read. `include` takes globs of paths from there; it is matched as written, case included. Without it, every file that ends in `.sql` is read, in any case (`.SQL` too). `revision` is a commit, a branch or a tag, `HEAD` when not given. `revision: worktree` reads the files on disk, also those not committed.
- **File names.** A name may hold any letter, a space or a quote. A pin writes a percent sign, a space and a tab as `%25`, `%20` and `%09`.

Next: the [model-onboard skill](../../agent/skills/model-onboard/SKILL.md) says what to do with a snapshot, and [adapter packaging](packaging.md) how to read a source of another kind.
