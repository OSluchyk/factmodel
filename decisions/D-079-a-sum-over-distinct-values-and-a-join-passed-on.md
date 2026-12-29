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

The first passed because D-060 item 10 says that a repeated row does not change an aggregate over `DISTINCT` values. That is true, but equal amounts of two invoices then count once. The second passed because D-029 follows a derived table or CTE only when it reads one table. A consumer that makes the same mistake then proves the layer.

A CTE cannot simply have the verdict of the same query written flat. D-029 flags several right references written flat, for example one that keeps the first line of each invoice by `NOT EXISTS` or by a pair, and their CTE forms pass. Reading each right form does not work either: there is no end to the ways of writing one, and each way missed stops a right reference or lets a wrong one through. So the rule says exactly what is an error, and every other text keeps its result.

## Decision

1. **A sum over distinct values.** A `SUM`, `AVG` or `TOTAL` over `DISTINCT` values in a reference is held against a measure whose own aggregate has no `DISTINCT`. It is an `error` when the same query is one after two changes: the `DISTINCT` is taken out, and every condition is taken away but the equalities between columns of two tables, in `ON`, `USING` or `WHERE`. A text that keeps one line of each invoice is no excuse: equal amounts of two invoices still count once.
2. **Where item 1 does not hold.** (a) The SELECT is grouped, or the window of the aggregate is partitioned, by every field of the key of the grain, written as a column of the grain entity or as one the conditions hold equal to it. (b) A condition that is true in every row holds every field of a primary or unique key of a table to one value: `=` a constant, an `IN` of one constant, a `BETWEEN` of twice the same (or `>=` and `<=` of it), or, for the key of the grain, `=` a nested query. A column of an outer query is a constant here, and a column the conditions hold equal to the key stands for it. (c) A formula of the layer holds the same aggregate over `DISTINCT` itself: the text does not say which of the two measures it answers.
3. **A query that only passes columns on.** That is a derived table or CTE with no `DISTINCT`, `GROUP BY`, `HAVING`, aggregate, window function in use, set operation, `LIMIT`, `OFFSET`, `FETCH` or `QUALIFY`. It is read as part of the query that reads it, through any number of levels. The reference is an `error` when that query written flat is one by D-029 and it has a form in which the repeat must show. All of these hold for the whole flat query:
   - each source is a table of the model, or a query that itself only passes columns on, and none is read twice;
   - there is no nested query, no window function, no `DISTINCT`, no `LIMIT` and no set operation;
   - no condition, in `WHERE`, `ON`, `HAVING`, a `CASE` or `FILTER`, and no `GROUP BY` reads a field of a primary or unique key of an entity other than that of the grain, a field of its current-row rule, or a column the conditions hold equal to one, but for the equalities the model declares for the join of the two tables;
   - no condition reads a column of a table that a `LEFT`, `RIGHT` or `FULL` join may leave empty, but for the `ON` of that join, where only the equalities read a joined column;
   - no condition reads an aggregate, and none is a constant that can switch a join off;
   - the aggregate is a sum or an average (a count may be meant to count the rows of the many side) and an output, alone or in arithmetic, casts and rounding, with constants, with columns and with aggregates that a repeat does not change and that read no key of another entity. So a test of the sum, or `SUM(b) / COUNT(*)`, is not read;
   - where the aggregate is no sum, no condition and no group reads a key or the value it averages: the average of one row of the grain, or of equal values, is right however often a row stands there.
4. **What the model says of the rows.** The flat query of item 3 is no `error` either where a declared key keeps one row of the many side, whatever the cardinality says; where the text joins two tables by two relationships of the model, or tables in a ring, since the second may keep one row; and where the layer has another measure for which the text is right: the same aggregate at a grain the joins do not repeat, or a sum of columns whose own rows they do not repeat.
5. **Everything else keeps its result.** A sum without `DISTINCT` written flat has the result of D-029 in every case, the right ones it stops included. Where the check cannot tell what a text reads, for example a column with no table in a query of two, neither rule adds an `error`.
6. **What stands.** D-060 item 10 stands for the measure and for the gate code `unanswered_repeat`. Its sentence that the trace of a reference reads the same list no longer holds for a `SUM`, `AVG` or `TOTAL` over `DISTINCT` values. The detail of the item, the gate code `repeated_reference` and `fact migrate` are those of D-029.

## Consequences

- An accepted run that counts such a reference as passed fails the gate with `repeated_reference`. The model corrects the reference (makes the rows of the grain distinct before the aggregate), then runs and accepts again.
- No right reference is newly stopped by item 3. Right means right for every set of rows that the keys and relationships of the model allow: a sum that is right only because one invoice has one line today is flagged.
- Item 1 judges the text. A reference it flags is an `error` also when no two rows of the grain have equal amounts today.
- Still missed by item 3, wherever one of its conditions does not hold: one line of each invoice and track in a CTE (150 for 100), `l.InvoiceId IS NULL OR l.UnitPrice > 0` over a `LEFT JOIN` in a CTE (230 for 180), a filter in `WHERE` on the outer-joined side, `LIMIT` in the CTE, a sum in a nested query over a CTE, a nested query in a column that nobody reads, a `HAVING` or `CASE` that reads an aggregate, a group by the key of another entity, a sum divided by a count of rows, a count, and an average in a query with a condition on a key or on its value. The check reads one row of a table from a key and from no `one_to_one` of two other tables.
- Still missed by item 1: groups by the key and one more column that an outer query adds up again (150 for 100), a group by the joined column over an outer join, the key of a parent table held to one value, and the key of the grain `=` a nested query that reads the outer row. A join the model declares with a filter in it is not known here, since only equalities are kept (50 for 100). Another aggregate over `DISTINCT` values, for example `STRING_AGG(DISTINCT ...)`, is not flagged. A sum over `DISTINCT` values with no join that repeats is not this record's subject.
- No key, no value and no fingerprint changes. The outcomes of the three examples and their accepted runs are the same.

## Evidence

- Maintainer decision, 2026-12-29: the check says exactly what is an error, and names the rest as limits.
- `tests/equivalence/test_repeated_reference.py`: each form that is flagged and each that is not, the harness in each mode and from a results file, and the gate on a run accepted without the check.
- `tests/equivalence/test_fan_out_grid.py`, judged by SQLite: 1,884 texts with a join in a CTE, on invoices that have sixteen lines each. 453 wrong ones are flagged, 333 are missed, and none of the 1098 right ones is flagged. The built grid of D-029 and its numbers are unchanged.
