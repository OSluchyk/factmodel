# D-030 Two small numbers are not both 0

Date: 2026-12-19 · Status: accepted
Platform that forced it: none

## Context

`same_rows` compared every number that is not whole to six decimal places. So any two numbers below 5e-7 were the same, and so was such a number and 0: two different ratios of a small share passed as one answer, and a ratio passed as 0. A NaN was never the same as another NaN, while DuckDB, SQLite and PostgreSQL say it is.

## Decision

1. A whole number is compared exactly.
2. Another number of size 1 or more is compared to six decimal places, as before.
3. A number below 1 is compared to 7 significant digits (`SMALL_DIGITS`).
4. A number below 1e-12 (`ZERO`) is 0: what float arithmetic leaves of 0.
5. NaN is the same as NaN, as `EXCEPT` has it on the three engines.
6. `1.0` and `true` stay the same, and a number and a text stay different.

## Consequences

- A number of size 1 or more keeps the form 0.5.3 gave it, so no accepted run changes; a property test holds it. The three examples run equal to their accepted runs.
- Two small numbers that differ in the seventh significant digit are different now; a consumer whose answer passed only because both were near 0 fails.
- An infinity is the same as an infinity of the same sign, as before.

## Evidence

- DuckDB 2.0.0: `SELECT 'NaN'::DOUBLE EXCEPT SELECT 'NaN'::DOUBLE` gives no row, and `'NaN' = 'NaN'` is true. PostgreSQL 16: the same for `float8` and `numeric`. SQLite 3.50: a NaN is stored as NULL, and `EXCEPT` on it gives no row.
- The table of pairs in `tests/equivalence/test_small_numbers.py`.
- Maintainer decision, 2026-12-19.
