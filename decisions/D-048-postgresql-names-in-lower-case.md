# D-048 The DDL reader writes an unquoted PostgreSQL name in lower case

Date: 2026-12-23 · Status: accepted
Platform that forced it: PostgreSQL (declared DDL compared with the catalog)

## Context

The `git` adapter read every name as the file writes it, for every engine, and compared names as written: a key, a description or a drop that missed its object by the case of a letter was not applied and was listed. The page on reading DDL said so: "Names are compared as written, whatever the engine does."

PostgreSQL holds a name written without quotes in lower case. `CREATE TABLE Stats.Areas (Area_Code TEXT ...)` creates the table `areas` with the column `area_code`, and the `sql` adapter reads those names from the catalog. So `fact sync --source <ddl> --against <warehouse>` on one and the same schema listed `Areas` as only in A and `areas` as only in B. A foreign key written `REFERENCES stats.areas` beside `CREATE TABLE Stats.Areas` was not held at all, because its target missed by case, where the engine holds the key.

## Decision

1. For a source with the engine `postgres`, the `git` adapter writes a name that the file writes without quotes in lower case: the name of a table, a view, a column, a key and a schema, wherever a statement names it. A name in double quotes stays as written.
2. Only the letters A to Z are folded. PostgreSQL folds no other letter in a database encoded as UTF-8 (measured on PostgreSQL 16: `ÀÉÎ_Table` is held as `ÀÉÎ_table`).
3. Names are compared after this step. `Orders` and `ALTER TABLE orders` are one table; `"Orders"` and `orders` are two.
4. The type text of a field stays as the file writes it. Only names are folded.
5. The rule is for the dialect `postgres` itself. Every other dialect is read as written, as before: one derived from PostgreSQL, one whose engine keeps the letters and compares without them (DuckDB, SQLite, MySQL, SQL Server, BigQuery), and one whose engine folds to upper case (Oracle, Snowflake). For those the sentence "names are compared as written, whatever the engine does" stands.
6. The rule is one function, `factmodel.adapters.git.words.held`, so an engine is added in one place, by a later record.

## Consequences

- A snapshot of a `git` source with the engine `postgres` taken before this change holds `Areas` where the next one holds `areas`. The first `fact sync` after the change reports each such object as dropped and as new, and each such field of an object that kept its name as dropped and as new, once.
- An entity of such a source must name the object and the fields as the engine holds them: `physical_name: areas`, not `Areas`. Until it does, `fact sync` reports its object as a `lost_fact`.
- A key, a description or a drop that missed by case only is now applied, and is no longer listed under `statements_not_read` or `read_in_part`. A snapshot may hold keys and descriptions it did not hold before.
- A file that creates `"Orders"` and then alters `orders` misses, as it does in the engine.
- A database in a single-byte encoding folds other letters by its locale; the reader does not. A name longer than 63 bytes is cut by the engine and not by the reader.
- An engine that folds to upper case is not folded: SQLAlchemy, which the `sql` adapter reads through, gives the names of such engines in lower case, so the two reads of one schema would still differ. That needs its own decision.
- No schema change, no new key and no new value.

## Evidence

- `tests/adapters/test_postgres_folds_names.py`: seven schemas in mixed letters read from DDL and from the catalog of PostgreSQL give the same objects, fields and keys; 25 statement forms read to the same snapshot in capital, lower and mixed letters; every other dialect is read as written.
- `tests/sync/test_letters_of_a_declared_name.py`: a schema declared in capital letters against its catalog shows no difference.
- `tests/docs/test_reading_ddl.py`: the row of the page for both readings.
- Maintainer decision, 2026-12-23.
