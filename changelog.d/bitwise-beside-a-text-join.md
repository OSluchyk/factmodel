- **`fact equivalence` keeps the grouping of a text join beside a bitwise operation on PostgreSQL and DuckDB.** In a layer or reference expression `||` and `&`, `|`, `<<`, `>>`, `^` have one rank and are read from the left, and an argument of `CONCAT` is one operand (D-019). `CONCAT(a, b & c)` was written for PostgreSQL as `a || b & c`, which it reads as `(a || b) & c`, so it refused the query in most cases. `a || b & c` was given to DuckDB with no parentheses, and DuckDB binds `&`, `|`, `<<` and `>>` tighter than `||`, so it computed `a || (b & c)`. Now an expression that holds one of these forms is written with the parentheses of its tree. `fact bench` runs its queries through the same step.

  What changes for a model that exists:

  - On PostgreSQL `CONCAT` of two or more arguments with a bitwise operation as an argument, such as `CONCAT(a, b & c)`, has the operation as one operand, so `CONCAT('abc', 2 & 3)` is `abc2`, as on DuckDB.
  - On DuckDB a bitwise operator after a text join, as in `a || b & c` or `CONCAT(a, b) & c`, applies to the joined text. For a text and a number DuckDB refuses that, unless the join holds a NULL written in the expression. If the operation on the number is meant, write `a || (b & c)`.
  - The rest of such an expression, to the outermost text join or arithmetic around it, is read as its tree too, on both engines. DuckDB read `a * CONCAT(b, c & d)` as `(a * b) || (c & d)`. Now it multiplies by the joined text, which both engines refuse for a number and a text.
  - An expression that also joins a comparison or a logical operation, as in `CONCAT(a, b & c, d = e)`, is written as before, and so is a `CONCAT` that starts with its only bitwise operation and has nothing before it.
  - The next result of an item with such an expression can differ from the accepted one. `accepted.json` changes only when you accept the new result.

  The text for SQLite does not change.
