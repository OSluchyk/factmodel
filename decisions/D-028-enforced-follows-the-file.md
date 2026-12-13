# D-028 `enforced` follows the file

Date: 2026-12-13 · Status: accepted
Platform that forced it: PostgreSQL, SQL Server, Oracle

## Context

A constraint in a snapshot carries `enforced`, and a draft made from an enforced foreign key carries `confirmed` evidence: the engine is taken as the witness that every row has its parent. The value came from the engine alone (the vocabulary block `engine_enforces_foreign_keys`), so a key that the DDL itself declares unchecked was `enforced: true` on PostgreSQL, MySQL, SQL Server, Oracle and DuckDB. Such keys are common in real files: `pg_dump` writes `NOT VALID` for a key that was never validated, SSMS writes `WITH NOCHECK`, Microsoft's Northwind script loads its tables between `NOCHECK CONSTRAINT ALL` and `CHECK CONSTRAINT ALL`, Oracle's `DBMS_METADATA` writes `DISABLE` and `ENABLE NOVALIDATE`, and PostgreSQL 18 has `NOT ENFORCED`. The evidence said `confirmed` for a join no engine had checked.

## Decision

1. For the `git` adapter a key is `enforced: true` only when the engine enforces keys, as the vocabulary lists them, and the files give no reason to think that a row escaped the check.
2. **The key's own words switch it off:** `NOT ENFORCED`; PostgreSQL `NOT VALID`; T-SQL `WITH NOCHECK` before `ADD`, and `NOT FOR REPLICATION` on a foreign key; Oracle `DISABLE` or `NOVALIDATE`. A word belongs to the constraint it follows, so one on a check constraint says nothing of a key. T-SQL `WITH NOCHECK` reaches foreign keys only: SQL Server checks a primary or a unique key whatever it says. MySQL `REFERENCES` written on a column counts as off: before 9.0 the server reads it and makes no key, and the file does not say which server it is for.
3. **A later `ALTER TABLE` of the same table, in any file, switches it off:** T-SQL `NOCHECK CONSTRAINT <name>` and `NOCHECK CONSTRAINT ALL`, for foreign keys; Oracle `DISABLE CONSTRAINT` and `MODIFY CONSTRAINT ... DISABLE` or `NOVALIDATE`, also by `PRIMARY KEY` or `UNIQUE (...)`, and with `CASCADE` the foreign keys that reference the key; PostgreSQL `ALTER CONSTRAINT ... NOT ENFORCED`.
4. **Nothing switches a key back on.** A statement that validates a key the snapshot holds as not enforced is listed under `extensions.statements_not_read` and is not applied. So off wins wherever it stands, and the order of the files, which says nothing, does not matter. T-SQL `CHECK CONSTRAINT` without `WITH CHECK` validates no row (the key stays not trusted), so it is not listed.
5. **Words that say a key is checked change nothing:** `ENABLE`, `VALIDATE`, `ENFORCED`, `WITH CHECK`, `DEFERRABLE`, `RELY`, and Oracle `USING INDEX ...`.
6. In Oracle a primary key or a `NOT NULL` that is disabled or not validated leaves its column `nullable: true`, as the catalog does.
7. Settings of a session are about loading rows, not about a key: MySQL `SET FOREIGN_KEY_CHECKS=0`, PostgreSQL `DISABLE TRIGGER` and `session_replication_role` switch nothing off.
8. The `sql` and `export` adapters give the engine's value, as before: they do not read from the catalog whether a key was switched off.

## Consequences

- A draft from a key the files declare unchecked carries `inferred` evidence, and a probe can confirm it.
- For an engine that enforces no key nothing changes: every key was `enforced: false`.
- `fact sync` compares the kind, the columns and the target of a key, not `enforced`, so it reports nothing when the value turns. A relationship drafted before from such a key carries `confirmed` evidence the files no longer support; the person who keeps the model has to look for it.
- The same table may give `enforced: true` through the `sql` adapter and `false` through the `git` adapter. The second says more.
- The schemas do not change: `enforced` keeps its type, and its text in the vocabulary says what it means.

## Evidence

- PostgreSQL 18: a key added `NOT VALID` has `convalidated` false; one written or altered `NOT ENFORCED` has `conenforced` and `convalidated` false; a deferrable key is validated. PostgreSQL 16: the same for `NOT VALID`.
- Oracle 23: `ENABLE` gives `ENABLED VALIDATED`, `DISABLE` gives `DISABLED NOT VALIDATED`, `ENABLE NOVALIDATE` gives `ENABLED NOT VALIDATED`; `DISABLE CONSTRAINT <primary key> CASCADE` disables the foreign key that references it; a primary key or a `NOT NULL` so written leaves the column nullable.
- MySQL 8.4: a table whose column is written `a_id int REFERENCES a (id)` has no foreign key in `information_schema.table_constraints`, and `SHOW CREATE TABLE` does not print one. That 9.0 makes the key is from its documentation.
- SQL Server: the statements of rules 2 to 4 follow its documentation (`is_not_trusted`); no engine was run.
- Real files: in a `pg_dump` of a small shop one key of three is `NOT VALID`; in Microsoft's Northwind script eight foreign keys of thirteen stand on tables loaded under `NOCHECK CONSTRAINT ALL`.
- Maintainer decision, 2026-12-13.
