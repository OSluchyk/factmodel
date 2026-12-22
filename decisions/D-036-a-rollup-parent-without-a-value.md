# D-036 A rollup parent without a value was not compared

Date: 2026-12-22 · Status: accepted
Platform that forced it: none (review of the core)

## Context

D-035 says a `rollup` that compared no parent confirms nothing, and its item 2 names `parents_compared` as the count of the parents the check could have failed on.

`parents_compared` counts the parents with nothing suppressed (D-020). It does not ask that the parent holds a value. When the value of a parent is null, or every child of it holds a null, the difference between the two is null, and the parent is not `exact`, not `within_rounding` and not `beyond`. A table with one parent `east` whose value is null and two children 4 and 6 gives `parents_compared: 1, exact: 0, within_rounding: 0, beyond: 0` on SQLite, DuckDB and PostgreSQL. `beyond: 0` is in range, so `fact probe intake` wrote the result as `confirmed` and cited it on the hierarchy relationship. For that parent the check could not have failed.

Three ways were open: read the three counts at intake, change the SQL of the probe so that it does not count such a parent, or count such a parent as `beyond`. D-032 says of a `value_set` probe that a null is never outside the domain, and of a key that a row with a null key is not a row read: a null is a value that is not known, not a violation.

## Decision

1. This record amends item 2 of D-035. The rest of D-035 and of D-032 stands.
2. The parents a `rollup` compared are those that are `exact`, `within_rounding` or `beyond`: the count is the sum of the three, and never more than `parents_compared`. `fact probe intake` and `fact status` read it. When it is 0, items 3 and 4 of D-032 hold as D-035 says: the record is `inferred` on any data with the note of D-032, no fact cites it, no finding is opened, and the rollup is `read no row`.
3. The SQL of a probe does not change, and `parents_compared` keeps its meaning (D-020): the parents with nothing suppressed.
4. A parent counted under `parents_compared` that is in none of the three had no value on one side. It is not a violation and opens no finding. When the result compared other parents, it is taken in by its bound as before, and the record carries a note with the two numbers: `<n> of <m> parents with nothing suppressed had no value on one side and were not compared (D-036).` `fact probe intake` prints a line of its own that names each such probe and the numbers.
5. A record or a result line that holds `parents_compared` and lacks one of the three counts, from a probe written by hand, is read by `parents_compared` alone, as D-035 says. A record without `parents_compared` keeps its status (item 5 of D-035).
6. A result line that holds one of the three counts with a value that is not a number is rejected, as a row count that is not a number is.

## Consequences

- A `rollup` result where no parent had a value on both sides, `confirmed` before, is `inferred` now, and its element moves from `measured` to `read no row`; also a record written before, whose file is not changed.
- A result where some parents had no value still confirms the hierarchy for the parents it compared. The note and the line of intake say how many it says nothing of. A share of such parents above which the result does not confirm is not decided; the floor is one parent compared.
- No schema changes, no probe file changes and no probe fingerprint changes. The schema version stays 2.5.0.
- In each of the six committed `rollup` records of the QCEW example the three counts add up to `parents_compared`, so they keep their status and get no note.
- Not decided: a parent with a value whose children hold a value in some rows and a null in others. The sum adds the values it finds, as a query of a consumer would, so such a parent is compared and can be `exact`. The probe returns no count of such parents.

## Evidence

- `tests/probes/test_read_no_row.py`: the rollup query on five tables with a parent that has no value on one side, on SQLite, DuckDB and PostgreSQL; intake writes a result with no parent compared as `inferred` with the note of D-032, cites it nowhere and opens no finding; a result with some such parents confirms with the note of item 4; `fact status` reads the four counts of a record written by hand; the committed QCEW rollup records keep their status.
- Maintainer decision, 2026-12-22.
