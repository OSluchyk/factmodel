- **`fact equivalence` runs a query that names a CTE like an entity as it is written.** In `WITH employment AS (SELECT * FROM employment WHERE year = 2025) SELECT ... FROM employment` the last name is the CTE. The run put the physical name of the entity there too, so where the engine does not take that physical name for the CTE, the query read the whole table: a reference lost its filter, and an item could pass or fail on another number with no message. Now a name stays as it is written where it means a CTE of exactly that name, and is the entity everywhere else, as in the body of that CTE where it does not recurse. The script of `fact equivalence script` and `fact bench` use the same rule.

  Some queries are read as before, every name of an entity as its table. In most of them SQLite, PostgreSQL and DuckDB do not agree on what the name means. They are the queries in which, in the body of a CTE named like an entity,

  - the name does not mean that CTE itself, and another CTE of that name is visible further out;
  - or, under `RECURSIVE`, the body is a `UNION` and the name stands before the last `UNION` of the body, such as in its first part;
  - or, under `RECURSIVE`, the body ends with an `INTERSECT` after a `UNION`, with no brackets between them;

  and the queries with a name that differs only by case from an entity id they read, or with a CTE named like the physical name of such an entity.

  What changes for a model that exists: an item whose consumer SQL or reference has such a CTE can change its outcome. An accepted run that holds such an item must be run and accepted again.
