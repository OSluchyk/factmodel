# D-091 An export of Oracle says which key is checked

Date: 2027-01-02 · Status: accepted
Platform that forced it: Oracle

## Context

`fact export-sql` printed queries on `INFORMATION_SCHEMA` for a source of engine `oracle`. Oracle has no such views, so none of them ran (`ORA-00942`) and there was no export of Oracle. Its data dictionary holds the same facts, and one more: for each key whether it is switched off (`STATUS`) and whether every row was checked (`VALIDATED`).

Point 8 of D-028 says that the `export` adapter gives the engine's value and does not read whether a key was switched off. The reason is that the standard views do not say it. For the dictionary of Oracle that reason does not hold. By that point a key that is `DISABLE` or `ENABLE NOVALIDATE` would be `enforced: true`, and a draft from such a foreign key would carry `confirmed` evidence for rows that have no parent. The `git` adapter holds the same key `enforced: false` (D-028, points 2 and 3).

## Decision

1. **For an export that holds the state of a key, the `export` adapter reads it.** This changes point 8 of D-028 for such an export. Only an export of Oracle holds the state: its file `TABLE_CONSTRAINTS` has the columns `status` and `validated`, with the values of the dictionary as they stand.
2. **A key is `enforced: true` only when its row says both `ENABLED` and `VALIDATED`**, in any letter case and without the blanks around the value. Any other value, an empty one or none gives `false`.
3. A file with one of the two columns holds a state that is not known: every key is `false`. A file has a column when its header names it or, in JSON, when a row has the key.
4. An export with neither column, every other engine and the `sql` adapter stay as they are: they give the engine's value. A column `enforced` in a file still has no meaning.
5. **The queries of Oracle read its data dictionary** (the `ALL_` views), where point 4 of D-011 names the standard views. Their results have the names and the columns of the five standard views, so tables, columns and keys are read as for any engine. A source without a location gets the schema of the session.

## Consequences

- A draft from a foreign key that Oracle does not check carries `inferred` evidence, and a probe can confirm it.
- The same key can be `true` from the `sql` adapter and `false` from the `export` adapter. The second says more.
- A folder exported again can turn a key to `false`. `fact sync` does not report that: it compares the kind, the columns and the target of a key (D-028 says the same of the `git` adapter). A relationship drafted before keeps its `confirmed` evidence until a person looks at it.
- In such an export a key of a view is always `false`: Oracle lets a view have a key and never checks it.
- The schemas do not change: `enforced` keeps its type.

## Evidence

- Oracle AI Database 26ai Free 23.26.4: the five queries on `INFORMATION_SCHEMA` fail with `ORA-00942`; the queries on the dictionary run, and their files are read with the tables, views, columns and keys of the schema.
- The same engine: a unique or a primary key written `DISABLE` is `DISABLED`, `NOT VALIDATED`; a foreign key written `ENABLE NOVALIDATE` is `ENABLED`, `NOT VALIDATED`, also with rows that have no parent; a key of a view is `DISABLED`, `NOT VALIDATED`. The columns of a foreign key stand in the order of the key it references.
- Oracle before 23 was not run.
- Maintainer decision, 2026-12-30.
