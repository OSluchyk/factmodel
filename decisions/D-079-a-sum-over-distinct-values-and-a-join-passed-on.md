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
2. **Where item 1 does not hold.** (a) The SELECT is grouped, or the window of the aggregate is partitioned, by every field of the key of the grain, written as a column of the grain entity or as one the conditions hold equal to it. (b) A condition that is true in every row holds every field of a primary or unique key of a table to one value: `=` a constant, an `IN` of one constant, a `BETWEEN` of twice the same, or, for the key of the grain, `=` a nested query. A column of an outer query is a constant here, and a column the conditions hold equal to the key stands for it. (c) A formula of the layer holds the same aggregate over `DISTINCT` itself: the text does not say which of the two measures it answers.
3. **A query that only passes columns on.** That is a derived table or CTE with no `DISTINCT`, `GROUP BY`, `HAVING`, aggregate, window function in use, set operation, `LIMIT`, `OFFSET`, `FETCH` or `QUALIFY`. It is read as part of the query that reads it, through any number of levels. The reference is an `error` when that query written flat is one by D-029 and it has a form in which the repeat must show. All of these hold for the whole flat query:
   - each source is a table of the model, or a query that itself only passes columns on, and none is read twice;
   - there is no nested query, no window function, no `DISTINCT` (in an aggregate neither), no `LIMIT` and no set operation;
   - no condition, in `WHERE`, `ON`, `HAVING`, a `CASE` or `FILTER`, and no `GROUP BY` reads a key of an entity other than that of the grain, but for the equalities the model declares for the join of the two tables. A key here is a field of a primary or unique key, a field of the current-row rule, or a column that a condition true in every row holds equal to one (the `ON` of an outer join does so for the rows in which the joined column has a value). Every column counts where the current-row rule does not parse. An ordinal or an alias in `GROUP BY` is the expression it stands for; where the parser does not resolve it, as in `GROUP BY (1)`, the text keeps its result;
   - no condition reads a column of a table that a `LEFT`, `RIGHT` or `FULL` join may leave empty, but for the `ON` of that join;
   - no condition reads an aggregate, `HAVING` holds no function the parser does not know (it may be an aggregate, as `COUNT_BIG` is), and no condition is without a column, but for `TRUE`, a number that is not zero, and a number or text compared with the same one;
   - the aggregate is a `SUM`, a `TOTAL` or, for an `avg` measure, an `AVG`, and it is an output, alone or in arithmetic with constants and with aggregates that a repeat does not change. A cast, `ROUND`, and `COALESCE` or `NULLIF` with a number or text around it are read through; any other function around or beside it is not;
   - for an `AVG`, no condition and no group reads a key or the value it averages: the average of one row of the grain, or of equal values, is right however often a row stands there.
4. **What the model says of the rows.** The flat query of item 3 is no `error` either where the equalities of the relationship hold a whole declared key of the many side, which keeps one row of it whatever the cardinality says; where the text joins two tables by two relationships of the model, or reaches a table by two paths of joins, since the second may keep one row; and where the layer has another measure for which the text is right: the same aggregate at a grain the joins do not repeat, or a sum of columns whose own rows they do not repeat.
5. **Everything else keeps its result.** A sum without `DISTINCT` written flat has the result of D-029 in every case, the right ones it stops included. Where the check cannot tell what a text reads, for example a column with no table in a query of two, neither rule adds an `error`.
6. **What stands.** D-060 item 10 stands for the measure and for the gate code `unanswered_repeat`. Its sentence that the trace of a reference reads the same list no longer holds for a `SUM`, `AVG` or `TOTAL` over `DISTINCT` values. The detail of the item, the gate code `repeated_reference` and `fact migrate` are those of D-029.

## Consequences

- An accepted run that counts such a reference as passed fails the gate with `repeated_reference`. The model corrects the reference (makes the rows of the grain distinct before the aggregate), then runs and accepts again.
- Item 3 is made to stop no right reference that keeps one row for each row of the grain by a key, by a window, by a nested query, by an outer join that meets no row, or by a test of the sum. Right means right for every set of rows that the keys and relationships of the model allow: a sum that is right only because one invoice has one line today is flagged.
- Right, and stopped by item 3 all the same: `SUM(b) * 0` and `SUM(b * 0)`; a sum under `b = 0` or `b BETWEEN 0 AND 0`; a `LEFT JOIN` whose `ON` no row can meet, for example `AND l.InvoiceId IS NULL`; and one row per key that follows only from a chain of `one_to_one` relationships with no declared key. Write such a reference flat or in another form, for example with the rows of the grain made distinct in the CTE, or answer it with a finding on the item.
- Item 1 judges the text. A reference it flags is an `error` also when no two rows of the grain have equal amounts today.
- Still missed by item 3, wherever one of its conditions does not hold: one line of each invoice and track in a CTE (150 for 100), `l.InvoiceId IS NULL OR l.UnitPrice > 0` over a `LEFT JOIN` in a CTE (230 for 180), a filter in `WHERE` on the outer-joined side, `LIMIT` in the CTE, a sum in a nested query over a CTE, a `HAVING` or `CASE` that reads an aggregate (`HAVING SUM(b) > 60`), a ratio with a count (`SUM(b) / COUNT(*)`, `SUM(b) / COUNT(DISTINCT id)`, an approximate count too), a CTE that calls a function named like an aggregate the parser does not know (`json_group_array`), a sum multiplied by a column, a `COUNT`, a group by the key of another entity, and an average in a query with a condition or a group on a key or on its value.
- Still missed by item 1: groups by the key and one more column that an outer query adds up again (150 for 100), a group by the joined column over an outer join, the key of a parent table held to one value, and the key of the grain `=` a nested query that reads the outer row. A join the model declares with a filter in it is not known here, since only equalities are kept (50 for 100). The other way round, a `GROUP BY` with `ROLLUP`, `CUBE` or `GROUPING SETS` is not read as a group by the key, so `GROUPING SETS ((<key>))` is flagged. Another aggregate over `DISTINCT` values, for example `STRING_AGG(DISTINCT ...)`, is not flagged. A sum over `DISTINCT` values with no join that repeats is not this record's subject.
- No key, no value and no fingerprint changes. The outcomes of the three examples and their accepted runs are the same.

## Evidence

- Maintainer decisions, 2026-12-29 and 2026-12-30: the check says exactly what is an error, and names as limits what it misses and which right texts it still stops.
- `tests/equivalence/test_repeated_reference.py`: each form that is flagged and each that is not, the harness in each mode and from a results file, and the gate on a run accepted without the check.
- `tests/equivalence/test_fan_out_grid.py`, judged by SQLite: 2,418 texts with a join in a CTE, on invoices that have sixteen or twenty-four lines each. 464 wrong ones are flagged, 605 are missed, and none of the 1349 right ones is flagged; three right texts that stay stopped are held by name. The built grid of D-029 and its numbers are unchanged.
