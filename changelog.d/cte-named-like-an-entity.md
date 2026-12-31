- **`fact equivalence` runs a query that names a CTE like an entity as it is written.** In `WITH employment AS (SELECT * FROM employment WHERE year = 2025) SELECT ... FROM employment` the last name is the CTE. The run put the physical name of the entity there too, so where the engine does not take that physical name for the CTE, the query read the whole table: a reference lost its filter, and an item could pass or fail on another number with no message. Now a name stays as it is written where it means a CTE of exactly that name, and is the entity everywhere else, as in the body of that CTE where it does not recurse. The script of `fact equivalence script` and `fact bench` use the same rule.

  Without the word `RECURSIVE` a name in the body of its own CTE gets the physical name of the entity, as PostgreSQL and DuckDB read it. This holds for SQLite too, which takes such a query as written for a recursive one. Where the table has the same name as the CTE and no schema, SQLite still takes the name for the CTE, as before.

  Some queries are read as before, every name of an entity as its table, because engines can read a name in them in different ways. For example:

  - Every query with two CTEs named like one entity, also where engines agree. In `WITH e AS (SELECT 7 AS x) SELECT x FROM (WITH e AS (SELECT * FROM e) SELECT * FROM e)` they do not: SQLite refuses it, PostgreSQL and DuckDB read the first CTE in the innermost place.
  - `WITH RECURSIVE e AS (SELECT x FROM e UNION ALL SELECT 9) SELECT x FROM e`: the name stands in the first part of the body. DuckDB reads the table there, SQLite and PostgreSQL refuse the query.
  - `WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5 INTERSECT SELECT 3) SELECT x FROM e`: engines read the `UNION` and the `INTERSECT` in different orders.
  - A query that names the entity `e` and has a CTE `E`, or whose entity `e` has the table `jobs` with no schema and which has a CTE `jobs`.

  A query with a CTE named like an entity also runs as before if it writes one name in two cases (`x` and `X`), holds a `NATURAL JOIN`, or if that CTE has a column list or its first `SELECT` has a column with no name, as `x + 1` without `AS`. Engines can read another column by a name there. A statement with an `INSERT`, `UPDATE`, `DELETE`, `MERGE` or `SELECT ... INTO` runs as before too.

  What changes for a model that exists: an item whose consumer SQL or reference has such a CTE can change its outcome, unless its query is one of those that run as before. An accepted run that holds such an item must be run and accepted again.
