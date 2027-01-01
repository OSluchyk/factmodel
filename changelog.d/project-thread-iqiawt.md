- **On PostgreSQL a `REGEXP_LIKE` with a joined pattern, and one joined to a quoted text, is read as the layer has it.** In a layer each argument of `REGEXP_LIKE(x, p)` is one operand, and so is the call. The text `fact equivalence` runs on PostgreSQL has `x ~ p` in its place, and PostgreSQL gives `~` and `||` one rank and reads from the left. So `REGEXP_LIKE('abc', 'b' || 'c$')` was the text `truec$` in place of true, and the query failed where a condition is expected. `'x' || REGEXP_LIKE(s, a)` matched the joined text and was true in place of `xtrue`. Now the text for PostgreSQL has parentheses in these forms, also for `x RLIKE p`, where `x`, `a` and `b` are columns or quoted texts:

  - a pattern `a || b`, one of three such parts, or `CONCAT(a, b)`, where a part may also be `LOWER(a)`;
  - a pattern `REGEXP_LIKE(x, a) || 'text'` or `'text' || REGEXP_I_LIKE(x, a) || 'text'`;
  - `'text' || REGEXP_LIKE(x, a)`, also with a quoted text after it, as an item of a select list or as the first argument of a `REGEXP_LIKE`.

  The call itself is an item of a select list, or stands right in `WHERE`, `FILTER (WHERE ...)`, `NOT`, `AND` or `CASE WHEN`, or before `= TRUE`. An item that `GROUP BY`, `ORDER BY` or `DISTINCT ON` writes again keeps its text. So does every other form, because parentheses can take away a value where an operand is an array or a number.

  What changes for a model that exists: on PostgreSQL a layer or reference expression of these forms has another value or type than before, or runs where it failed, so an item that holds one can change its outcome.
