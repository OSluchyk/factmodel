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
2. **Where item 1 does not hold.** (a) The SELECT is grouped, or the window of the aggregate is partitioned, by every field of the key of the grain, written as a column of the grain entity or as one the conditions hold equal to it. (b) A condition that is true in every row holds every field of a primary or unique key of a table to one value: `=` a constant, an `IN` of one constant, a `BETWEEN` of twice the same (or `>=` and `<=` of it), or, for the key of the grain, `=` a nested query. (c) A formula of the layer holds the same aggregate over `DISTINCT` itself: the text does not say which of the two measures it answers.
3. **A query that only passes columns on.** That is a derived table or CTE with no `DISTINCT`, `GROUP BY`, `HAVING`, aggregate, window function in use, set operation, `LIMIT`, `OFFSET`, `FETCH` or `QUALIFY`. It is read as part of the query that reads it, through any number of levels. The reference is an `error` when that query written flat is one by D-029 and nothing in it could keep one row of the many side:
   - each source is a table of the model, or a query that itself only passes columns on, and none is read twice;
   - there is no nested query, no window function, no `DISTINCT`, no `LIMIT` and no set operation;
   - no condition, in `WHERE`, `ON`, `HAVING`, a `CASE` or `FILTER`, reads a field of a primary or unique key of an entity other than that of the grain, but for the equalities the model declares for the join of the two tables. Where the text holds two relationships of the same tables, or a ring of them, the second may keep one row and the check adds no `error`;
   - no condition reads a column of a table that a `LEFT`, `RIGHT` or `FULL` join may leave empty, but for the `ON` of that join, and no condition is a constant that can switch a join off.
4. **What a repeat does not change behind such a query.** The flat text of item 3 is not an `error` either where the repeat cannot change the answer, or the check cannot tell that it does:
   - `HAVING` or a `CASE` asks how many rows a group has (`COUNT(*) = 1`, `COUNT(*) = COUNT(DISTINCT id)`), or compares two aggregates. `COUNT(*) > 5` only leaves out small groups and is no excuse;
   - each group holds one row of the many side: it is parted by a whole key of that side, in an expression too, or with a column held equal or to one constant;
   - each group holds one row of the grain, and the aggregate is an average, a median or a deviation, or does not stand alone in its output: `SUM(b) / COUNT(*)` and the ratio of two sums give the value of that row. A cast, a rounding, a constant and a distinct count beside a sum are no excuse;
   - the aggregate stands only in `ORDER BY`: the harness compares rows, not their order;
   - the model does not know the cardinality of the join, and its equalities hold a declared key;
   - the layer has another measure of the same aggregate at a grain the joins do not repeat.
5. **Everything else keeps its result.** A sum without `DISTINCT` written flat has the result of D-029 in every case, the right ones it stops included. Where the check cannot tell what a text reads, for example a column with no table in a query of two, neither rule adds an `error`.
6. **What stands.** D-060 item 10 stands for the measure and for the gate code `unanswered_repeat`. Its sentence that the trace of a reference reads the same list no longer holds for a `SUM`, `AVG` or `TOTAL` over `DISTINCT` values. The detail of the item, the gate code `repeated_reference` and `fact migrate` are those of D-029.

## Consequences

- An accepted run that counts such a reference as passed fails the gate with `repeated_reference`. The model corrects the reference (makes the rows of the grain distinct before the aggregate), then runs and accepts again.
- No right reference is newly stopped by item 3. Right means right for every set of rows that the keys and relationships of the model allow: a sum that is right only because one invoice has one line today is flagged.
- Item 1 judges the text. A reference it flags is an `error` also when no two rows of the grain have equal amounts today.
- Still missed by item 3, wherever one of its conditions does not hold: one line of each invoice and track in a CTE (150 for 100), `l.InvoiceId IS NULL OR l.UnitPrice > 0` over a `LEFT JOIN` in a CTE (230 for 180), a filter in `WHERE` on the outer-joined side, `LIMIT` in the CTE, a sum in a nested query over a CTE, and a query with a nested query in a column that nobody reads. By item 4 also a wrong sum in a query whose `HAVING` or `CASE` asks how many rows a group has.
- Still missed by item 1: groups by the key and one more column that an outer query adds up again (150 for 100), a group by the joined column over an outer join, the key of a parent table held to one value, and the key of the grain `=` a nested query that reads the outer row. Another aggregate over `DISTINCT` values, for example `STRING_AGG(DISTINCT ...)`, is not flagged. A sum over `DISTINCT` values with no join that repeats is not this record's subject.
- No key, no value and no fingerprint changes. The outcomes of the three examples and their accepted runs are the same.

## Evidence

- Maintainer decision, 2026-12-29: the check says exactly what is an error, and names the rest as limits.
- `tests/equivalence/test_repeated_reference.py`: each form that is flagged and each that is not, the harness in each mode and from a results file, and the gate on a run accepted without the check.
- `tests/equivalence/test_fan_out_grid.py`, judged by SQLite: 1,884 texts with a join in a CTE, on invoices that have sixteen lines each. 514 wrong ones are flagged, 272 are missed, and none of the 1098 right ones is flagged. The built grid of D-029 and its numbers are unchanged.
