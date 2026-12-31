- **`fact equivalence` runs a query that names a CTE like an entity as it is written.** In `WITH employment AS (SELECT * FROM employment WHERE year = 2025) SELECT ... FROM employment` the last name is the CTE. The run put the physical name of the entity there too, so where the engine does not take that physical name for the CTE, the query read the whole table: a reference lost its filter, and an item could pass or fail on another number with no message. Now a name stays as it is written where it means a CTE of exactly that name, and is the entity everywhere else, as in the body of that CTE where it does not recurse. The script of `fact equivalence script` and `fact bench` use the same rule.

  SQLite lets a CTE recurse without the word `RECURSIVE`, PostgreSQL and DuckDB do not. The run reads the entity there on every engine.

  Some queries are read as before, every name of an entity as its table, because engines do not agree on a name in them or can take it for another one. For example:

  - `WITH e AS (...) SELECT ... FROM (WITH e AS (SELECT * FROM e) SELECT * FROM e)`: the innermost `e` can be the entity or the first CTE.
  - `WITH RECURSIVE e AS (SELECT * FROM e UNION ALL ...)`: the name stands in the first part of the body.
  - `WITH RECURSIVE e AS (... UNION ALL SELECT ... FROM e INTERSECT ...)`: engines read the `UNION` and the `INTERSECT` in different orders.
  - A query that names the entity `e` and has a CTE `E`, or whose entity `e` has the table `jobs` with no schema and which has a CTE `jobs`.

  What changes for a model that exists: an item whose consumer SQL or reference has such a CTE can change its outcome. An accepted run that holds such an item must be run and accepted again.
