- **In the queries that `fact equivalence` runs, `x NOT IN (...)` or `x NOT BETWEEN a AND b` to the left of a comparison is read as the layer has it, in the expressions below.** In a layer `x NOT IN (0, 1) < y` compares the result of `x NOT IN (0, 1)` with `y`. The query had the `NOT` in front and no parentheses, `NOT x IN (0, 1) < y`, and SQLite, DuckDB and PostgreSQL read that as `NOT (x IN (0, 1) < y)`. So the expression could have another value, with no error: with `x = 5` and `y` false it was true in place of false. Now the query has the parentheses.

  These expressions are corrected. Each `x`, `y`, `a` and `b` is a column, a number without a sign, a quoted text, a truth value or `NULL`, and a list has one of them or more:

  - `x NOT IN (...)` with a list, before each of `=`, `<>`, `<`, `<=`, `>` and `>=`; `x NOT IN (SELECT ...) < y`; `x NOT BETWEEN a AND b` before `<` and `>=`; `x NOT GLOB a < y`, `x NOT SIMILAR TO a < y` and `x NOT RLIKE a < y`
  - with `part` for `x NOT IN (...)` with a list: `part < part`, `NOT part < y`, `part < y OR a = b`, `CASE WHEN part < y THEN a ELSE b END`, the `SUM` of such a `CASE`, `COALESCE(part < y, a)`, also written `IFNULL` or `NVL`, and `a = (part < y)`
  - two comparisons: `a = part < y`, `a <= part = y`, `part >= a < y` and `a <> x NOT BETWEEN a AND b >= y`. DuckDB and PostgreSQL refused `part >= a < y` and now run it.

  Such an expression counts when it is a whole item of a select list or a whole `WHERE` condition, also in a CTE or a subquery. Every other expression keeps its text, and can still have a wrong value: for example one more operator or function around it or in it, a `DATE '...'` in it, another comparison with `NOT BETWEEN`, and a condition in `HAVING`, `FILTER` or a join.

  A query is corrected at each such place or at none. It stays as it was when a comparison elsewhere in it, one that is not in the list or not at such a place, has an `IN`, `BETWEEN`, `GLOB`, `SIMILAR TO` or `RLIKE` part on a column of the same name, with or without `NOT`. An example is `SELECT x NOT IN (0, 1) < y AS v ... GROUP BY x NOT IN (0, 1) < y`, and the same holds for `HAVING`, `ORDER BY`, a window, `DISTINCT ON`, another item and a query around it. The two places have to agree: an engine refuses an item that differs from its `GROUP BY`. To have the right value there, write `(x NOT IN (0, 1)) < y` at each place.

  What an engine refuses for its types or functions it still refuses, such as `GLOB` on PostgreSQL, `SIMILAR TO` on SQLite, and `RLIKE` on SQLite without a `REGEXP` function.

  What changes for a model that exists: a layer or reference expression of this list now has the value of its neutral reading on the three engines, and an accepted run that held such an item can change its outcome. That includes a pass that becomes a fail, where the layer and the reference agreed on the wrong value and only one of them is corrected. `fact demo` and `fact bench` write their queries the same way.
