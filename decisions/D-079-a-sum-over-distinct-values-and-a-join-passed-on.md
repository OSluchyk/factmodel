# D-079 A reference that sums distinct values, or a join passed on by a CTE, repeats rows

Date: 2026-12-29 · Status: accepted
Platform that forced it: Chinook

## Context

D-029 makes a reference an `error` when it aggregates a measure in a query whose joins repeat the rows of the measure's grain. Two forms of the same wrong sum passed. Take two invoices of 50 each with three lines, and `invoice_total`, a `sum` of `invoice.Total` at the grain of invoice. The right answer is 100.

| Reference | Gives | Before |
| --- | --- | --- |
| `SUM(i.Total)` over the join to the lines | 150 | `error` |
| `SUM(DISTINCT i.Total)` over the join | 50 | pass |
| `WITH x AS (SELECT i.Total AS b FROM <the join>) SELECT SUM(b) FROM x` | 150 | pass |

The first passed because D-060 item 10 says that a repeated row does not change an aggregate over `DISTINCT` values. That is true, but equal amounts of two invoices then count once, so the reference is not the sum the measure declares. The second passed because D-029 reads the joins of the query that holds the aggregate, and followed a derived table or CTE only when it read one table. A consumer that makes the same mistake then proves the layer.

The ways were: name both forms as limits; make them an `error`; or report them as not verified and stop nothing.

## Decision

1. **A sum over distinct values.** For the trace of a reference (D-029, item 3), a `SUM`, `AVG` or `TOTAL` over `DISTINCT` values counts as changed by a repeated row, and is held against a measure like the plain aggregate.
2. **Not when the measure says it.** Item 1 does not hold for an aggregate that a formula of the layer holds with `DISTINCT` itself, over the same columns.
3. **Not when it adds one row of the grain.** Item 1 does not hold when the SELECT is grouped by every field of the key of the measure's grain, or of another key of that entity the model does not say repeats. The field is written as a column of the entity, in parentheses or cast to an integer or to text, or as a column that a condition of the query holds equal to it. The `ON` of an outer join says so of the side the join may leave empty, and of the other side too when a condition takes the empty rows out. A field held equal to one value (`=`, an `IN` of one value, a `BETWEEN` of twice the same or the two bounds written apart, also in the `FILTER` or `CASE` of the aggregate) counts as grouped where no outer query adds up the groups, and so does one in the `PARTITION BY` of the aggregate's own window. So does a group that `HAVING COUNT(*) = 1` keeps. An `AVG` over one row of the grain is right without `DISTINCT` too.
4. **A query that only passes columns on.** A derived table or CTE with no `DISTINCT`, `GROUP BY`, aggregate, window function in use, set operation or `LIMIT` is read as if its tables, joins and conditions stood in the query that reads it, through any number of such levels. A `WHERE` and a computed column are allowed. When that brings one entity into the query twice, only a derived table or CTE of one table is followed, as before.
5. **A LEFT JOIN of which only the empty side is kept** repeats nothing: `LEFT JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId WHERE l.InvoiceId IS NULL` keeps the invoices with no line, each once. Read when the column is one the `ON` holds equal to another or stands in a key of that side. Without this item the CTE form of such a right reference, which passed, would be an `error`; the flat form was one and no longer is.
6. **One row of the many side for each key.** D-029 reads two ways of keeping it: a `GROUP BY` of the key, and the key compared with the `MIN` or `MAX` of the key per group. A CTE that passes columns on is now read, so a right reference that keeps one row in another way inside it would be newly stopped. The check therefore also reads: that `MIN` or `MAX` in a pair (`(a, b) IN (SELECT a, MIN(b) ...)`), through a join to the query that computes it, or taken from the CTE itself; the key of the row that a `ROW_NUMBER` numbers 1, or of a subquery with `LIMIT 1`; a key held equal to one value; and any of these behind a flag column (`CASE WHEN <condition> THEN 1 ELSE 0 END`). The flat form of each was an `error` and no longer is. None of this holds where another query or table beside it may repeat the row that was kept: one that is not joined by columns of which it holds each value once (a key of its one table, its `GROUP BY`, its `DISTINCT`) and does not give one row. `NOT EXISTS` stays the form that is right and flagged.
7. **What stands.** D-060 item 10 stands for the measure and for the gate code `unanswered_repeat`. Item 1 narrows only its sentence that the trace of a reference reads the same list. The detail of the item, the gate code `repeated_reference` and `fact migrate` are those of D-029.

## Consequences

- An accepted run that counts such a reference as passed fails the gate with `repeated_reference`. The model corrects the reference (makes the rows of the grain distinct before the aggregate), then runs and accepts again.
- A right reference that keeps the many side to one row per key with `NOT EXISTS`, or a like comparison with every other row, is flagged inside a CTE that passes columns on as its flat form is (D-029). A finding on the item answers it.
- Still missed: a derived table or CTE over the join with `DISTINCT`, `GROUP BY`, an aggregate, a window function, a set operation or `LIMIT`; another aggregate over `DISTINCT` values, for example `STRING_AGG(DISTINCT ...)`; a sum over distinct values grouped by the key of the grain and by a column of the many side, whose groups an outer query adds up; a sum over distinct values of sums made for each row of the grain; a window total over groups made for each row of the many side; a sum over distinct values in a layer that holds a formula with it; a computed column that holds more than 3,000 nodes of the SQL tree when written out over its CTEs, as one named twice at each of many levels does. The other forms D-029 names are missed as before.
- A sum over distinct values with no join that repeats, or where the query keeps one row of the many side, is not this record's subject, and passes.
- No key, no value and no fingerprint changes. The outcomes of the three examples and their accepted runs are the same.

## Evidence

- Maintainer decision, 2026-12-29: both forms are an `error`.
- `tests/equivalence/test_repeated_reference.py`: each form, the right and wrong forms beside it, the harness in each mode and from a results file, and the gate on a run accepted without the check.
- `tests/equivalence/test_fan_out_grid.py`, judged by SQLite: the 209 texts built from the shapes, each behind a CTE that passes its columns on, and the `NOT EXISTS` form. 86 that repeat are flagged, 8 are missed (an `OR` in the join condition), 53 right and 62 safe aggregates are not flagged, and 1 right text is flagged (`NOT EXISTS`). Each has the verdict of its flat text.
- 15,000 random queries over six small SQLite databases, with outer joins, conditions, groups and a CTE: each plain sum the check does not flag is right, and so is each sum over distinct values whose plain form is flagged and which is not flagged itself.
