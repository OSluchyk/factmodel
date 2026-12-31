- **`fact equivalence` runs a query that names a CTE like an entity as it is written.** In `WITH employment AS (SELECT * FROM employment WHERE year = 2025) SELECT ... FROM employment` the last name is the CTE. The run put the physical name of the entity there too, so where the engine does not take that physical name for the CTE, the query read the whole table: a reference lost its filter, and an item could pass or fail on another number with no message. Now a name stays as it is written where it means a CTE of exactly that name, and is the entity everywhere else, as in the body of that CTE where it does not recurse. The script of `fact equivalence script` and `fact bench` use the same rule.

  Without the word `RECURSIVE` a name in the body of its own CTE gets the physical name of the entity, as PostgreSQL and DuckDB read it. This holds for SQLite too, which takes such a query as written for a recursive one.

  On PostgreSQL such a query can also give a column a name in one case and read it in another, as in `WITH e AS (SELECT x AS X FROM e) SELECT x FROM e`. The run puts every name in quotes, so PostgreSQL would look for `"x"` where the CTE has `"X"`, and could take a column of a query around for it. The run now writes the name in the case that the CTE or the subquery gives it. It does so only where the query itself tells what the name reads. A name that can be a column of a table is written as before, because the query does not tell the case of that column.

  Some queries are read as before, every name of an entity as its table, because engines do not agree on a name in them or can take it for another one. For example:

  - `WITH e AS (SELECT 7 AS x) SELECT x FROM (WITH e AS (SELECT * FROM e) SELECT * FROM e)`: SQLite refuses it, PostgreSQL and DuckDB read the first CTE in the innermost place.
  - `WITH RECURSIVE e AS (SELECT x FROM e UNION ALL SELECT 9) SELECT x FROM e`: the name stands in the first part of the body. DuckDB reads the table there, SQLite and PostgreSQL refuse the query.
  - `WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5 INTERSECT SELECT 3) SELECT x FROM e`: engines read the `UNION` and the `INTERSECT` in different orders.
  - A query that names the entity `e` and has a CTE `E`, or whose entity `e` has the table `jobs` with no schema and which has a CTE `jobs`.

  What changes for a model that exists: an item whose consumer SQL or reference has such a CTE can change its outcome. An accepted run that holds such an item must be run and accepted again.
