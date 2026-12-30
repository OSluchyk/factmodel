# D-080 A remainder keeps its fraction

Date: 2026-12-30 · Status: accepted
Platform that forced it: SQLite and PostgreSQL

## Context

No rule said what `x % y` means in a layer when a number has a fraction, and the three engines gave three answers. For `3 / 2 % 5` DuckDB gives 1.5. SQLite gave 1.0: its `%` makes whole numbers of both sides first. PostgreSQL gave an error: it has no `%` for a `DOUBLE PRECISION`, and the harness itself writes one to keep the fraction of the division. On SQLite the same happened to a column, a literal, a divisor (`a % 0.5` was a remainder by 0, so `NULL`) and a condition, which then kept other rows. When the consumer and the reference both wrote `%`, both were wrong alike and the item passed.

A layer already keeps the fraction of `a / b` on every engine. The other ways were to repair only a division under `%`, so that the meaning depends on how a number was made, or to keep `%` for whole numbers and only say so, which leaves the wrong number on SQLite.

## Decision

1. In a layer `x % y`, also written `MOD(x, y)`, is the remainder that keeps the fraction, with the sign of `x`, as DuckDB gives it: `-7.5 % 2` is -1.5 and `7.5 % -2` is 1.5.
2. Whole numbers stay exact: `9007199254740993 % 2` is 1.
3. For floating-point numbers DuckDB is the model. At a boundary an engine may give another remainder; the known cases are below.

`fact equivalence` writes the text for SQLite and PostgreSQL so. The text for any other engine is that of sqlglot.

- **SQLite.** `mod(x, y)` where a side is a `REAL`, else `%`. `typeof` decides for each row, because the type of a column is not known when the text is written. `mod()` for every number would lose a whole number above 2^53.
- **PostgreSQL.** Both sides become a `numeric`, by way of their text, because a cast from a double keeps 15 digits only.

## Consequences

- A number of `%` with a fraction changes on SQLite with the next run, and on PostgreSQL such a query gives a number where it stopped. No accepted run has to be accepted again for the text alone.
- **At a boundary PostgreSQL differs.** For `1 % 0.1` in `DOUBLE PRECISION`, SQLite and DuckDB give 0.09999999999999995, because the float 0.1 is a little more than a tenth. PostgreSQL gives 0: it computes with the decimal 0.1. So a condition such as `x % 0.1 = 0` can keep a row there that the others leave out.
- **A whole number above 2^53 beside a number with a fraction** is taken as a float on SQLite: `9007199254740993 % 1.5` is 0.5 there, and 0 on DuckDB and PostgreSQL. Beside a `DOUBLE PRECISION`, DuckDB takes it as a float too, and PostgreSQL does not.
- **On PostgreSQL some queries still stop.** The result is a `numeric` for whole numbers too, and PostgreSQL refuses one where it takes only an integer: as an argument of `SUBSTRING`, or added to a date. The text does not say whether `c + x % 2` adds to a number or to a date. A query with a remainder in a place that is not known to take a decimal keeps the `%` of PostgreSQL, for each remainder in it. With whole numbers it runs as before; with a `DOUBLE PRECISION` column it stops with an error, as before. `CAST(x AS DECIMAL(18, 6)) % 2` in the layer avoids it.
- SQLite needs its math functions (`SQLITE_ENABLE_MATH_FUNCTIONS`, SQLite 3.35 or later) for a query with a remainder that may have a fraction. Without them it stops with `no such function: MOD`, for whole numbers too.
- Not decided here: a remainder by 0 (`NULL` on SQLite, an error on DuckDB and PostgreSQL), the exports, and the SQL of probes.

## Evidence

- `tests/equivalence/test_remainders.py`, on SQLite 3.55.0, PostgreSQL 16 and DuckDB 2.0.0 with sqlglot 30.24.0.
- Maintainer decision, 2026-12-29.
