- **The bench accepts ordinary comments in a single read-only answer on SQLite and DuckDB.** A comment after the last `;` or inside `GROUP BY` could stop the parser, and the driver could take `:name` in a comment for a parameter. The bench now checks and runs the same query with those comments replaced by spaces.

  For an existing model, scoring kept answers again can change an `error` to a `pass` or `fail`, so the counts of a bench run can change.
