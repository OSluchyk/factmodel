- **On SQLite some comparisons with `IN`, `BETWEEN`, `LIKE`, `GLOB` or `ILIKE` as an operand were read in another order than the layer has.** In a layer `a = b IN (0, 1)` compares `a` with the result of `b IN (0, 1)`, and `a LIKE p >= c` compares the result of `a LIKE p` with `c`. SQLite reads them as `(a = b) IN (0, 1)` and `a LIKE (p >= c)`, and the text `fact equivalence` runs there had no parentheses. So such an expression could have another value, with no error: with `a = 2` and `b = 5` the first one gave 1 in place of 0. Now the text for SQLite has the parentheses in the forms below. `fact demo` and `fact bench` write their queries the same way.

  The operands are columns, numbers, texts, `TRUE`, `FALSE` and `NULL`, and `IN` can also have a query:

  - On the right of `=`, `<>`, `<`, `<=`, `>` or `>=`, or on both sides: `IN`, `BETWEEN`, `LIKE`, `NOT LIKE`, `LIKE` with `ESCAPE`, `GLOB` or `ILIKE`.
  - Only on the left, of `<`, `<=`, `>` or `>=`: the same without `IN`.

  The text changes in these places, in each query inside another one too:

  - The comparison is a whole select item or a whole `WHERE` condition.
  - Such an item or condition is the comparison in `NOT`, or the comparison and one more comparison of two plain operands, joined with `AND`.
  - It is a `CASE` with the comparison as its one `WHEN` and a plain operand as each of its two results, or a `SUM` of such a `CASE`.
  - It is a `COALESCE` of the comparison and one plain operand after it.

  Other forms, and clauses such as `GROUP BY`, `HAVING`, `ORDER BY`, `FILTER` and `JOIN ... ON`, keep their text. When one of these in the same `SELECT`, or the `ORDER BY` of its `UNION`, has the same comparison, with the same column names, the comparison keeps its text in the whole `SELECT`, so that SQLite reads both in one way.

  What changes for a model that exists: on SQLite a layer or reference expression of these forms can have another value than before, so an accepted run that held such an item on SQLite can change its outcome. An item that passed can also fail when one comparison, or its opposite, stands in two places and the text changes in only one of them: in one of the two queries of the item, in one query inside another, in one side of a `UNION` or `EXCEPT`, or with another spelling or other columns of the same values.
