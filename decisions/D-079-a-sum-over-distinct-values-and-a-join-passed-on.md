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
3. **Not when it adds one row of the grain.** Item 1 does not hold when the SELECT is grouped by every field of the key of the measure's grain, or of another key of that entity the model does not say repeats. The field is written as a column of the entity, or as a column that a join condition or `WHERE` of the SELECT holds equal to it. The `ON` of an outer join says so only of the side the join may leave empty. A field held equal to one constant, or to one value of the outer query, counts as grouped where no outer query adds up its groups, and so does one in the `PARTITION BY` of the aggregate's own window.
4. **A query that only passes columns on.** A derived table or CTE with no `DISTINCT`, `GROUP BY`, aggregate, window function, set operation or `LIMIT` is read as if its tables, joins and conditions stood in the query that reads it, through any number of such levels. A `WHERE` and a computed column are allowed. When that brings one entity into the query twice, only a derived table or CTE of one table is followed, as before.
5. **A LEFT JOIN of which only the empty side is kept** repeats nothing: `LEFT JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId WHERE l.InvoiceId IS NULL` keeps the invoices with no line, each once. Read when the column is one the `ON` holds equal to another or stands in a key of that side. Without this item the CTE form of such a right reference, which passed, would be an `error`; the flat form was one and no longer is.
6. **What stands.** D-060 item 10 stands for the measure and for the gate code `unanswered_repeat`. Item 1 narrows only its sentence that the trace of a reference reads the same list. The detail of the item, the gate code `repeated_reference` and `fact migrate` are those of D-029.

## Consequences

- An accepted run that counts such a reference as passed fails the gate with `repeated_reference`. The model corrects the reference (makes the rows of the grain distinct before the aggregate), then runs and accepts again.
- A right reference that keeps the many side to one row per key in a way the check does not read is flagged inside a CTE that passes columns on as its flat form is (D-029): with `NOT EXISTS`, a join to a query of the first line of each invoice, or a pair compared with `IN`. A finding on the item answers it.
- Still missed: a derived table or CTE over the join with `DISTINCT`, `GROUP BY`, an aggregate, a window function, a set operation or `LIMIT`; another aggregate over `DISTINCT` values, for example `STRING_AGG(DISTINCT ...)`; a sum over distinct values grouped by the key of the grain and by a column of the many side, whose groups an outer query adds up; a sum over distinct values in a layer that holds a formula with it; a computed column that holds more than 500 columns when written out over its CTEs. The other forms D-029 names are missed as before.
- A sum over distinct values with no join that repeats is not this record's subject, and passes.
- No key, no value and no fingerprint changes. The outcomes of the three examples and their accepted runs are the same.

## Evidence

- Maintainer decision, 2026-12-29: both forms are an `error`.
- `tests/equivalence/test_repeated_reference.py`: each form, the right forms beside it, the harness in each mode and from a results file, and the gate on a run accepted without the check.
- `tests/equivalence/test_fan_out_grid.py`, judged by SQLite: the 209 texts built from the shapes, each behind a CTE that passes its columns on, and the `NOT EXISTS` form. 86 that repeat are flagged, 8 are missed (an `OR` in the join condition), 53 right and 62 safe aggregates are not flagged, and 1 right text is flagged (`NOT EXISTS`). Each has the verdict of its flat text.
