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

`fact equivalence` and `fact bench` write the text for SQLite and PostgreSQL so. The text for any other engine is that of sqlglot.

- **SQLite.** `mod(x, y)` where a number of the remainder is a `REAL`, else `%`. `typeof` decides for each row, because the type of a column is not known when the text is written. `mod()` for every number would lose a whole number above 2^53.
- **PostgreSQL.** A side that may be a double becomes a `numeric`, by way of its text, because a cast from a double keeps 15 digits only.

## Consequences

- A number of `%` with a fraction changes on SQLite with the next run, also in a condition, and on PostgreSQL such a query gives a number where it stopped. No accepted run has to be accepted again for the text alone.
- **At a boundary the engines differ.** A float does not hold 0.1 or 1.10 exactly, so a remainder that is 0 in decimals can come out as nearly 0, or as nearly the whole divisor. PostgreSQL computes in decimals always, DuckDB in the type of the numbers, and SQLite in floats always, because it has no decimal:

  | Query | DuckDB | PostgreSQL | SQLite |
  | --- | --- | --- | --- |
  | `1 % 0.1`, both `DOUBLE PRECISION` | 0.09999999999999995 | 0 | 0.09999999999999995 |
  | `1 % 0.1`, decimals | 0 | 0 | 0.09999999999999995 |
  | `1.10 * 100 % 10 = 0`, decimals | true | true | false |

  So a condition that compares such a remainder can keep other rows. On SQLite that includes a condition on decimals that was right before, such as the last line: the fraction it dropped was only the error of the float. Compare whole numbers there, or a rounded number: `ROUND(p * 100) % 10 = 0`.
- **SQLite has only floats beside whole numbers.** A whole number above 2^53 that meets a `REAL`, or is made with one, loses its last digits there: `9007199254740993 % 1.5` is 0.5, and 0 on DuckDB and PostgreSQL.
- **PostgreSQL computes with the shortest text of a double.** That is the decimal a person would write, and not always the value of the float. A double above 2^53 can so be another whole number: 2^60 as a `DOUBLE PRECISION`, `% 1000`, is 0 there and 976 on DuckDB. A remainder of a `REAL` such as `0.7 % 1` is not equal to the `REAL` 0.7 there. An exact half that is cast to a whole number goes away from 0, where DuckDB takes the even one: `CAST(2.5 % 2 AS INTEGER)` of a double is 1 there and 0 on DuckDB.
- **On PostgreSQL some queries still stop.** The result is a `numeric` for whole numbers too, and PostgreSQL refuses one where it takes only an integer: as an argument of `SUBSTRING`, or added to a date. The text does not say whether `c + x % 2` adds to a number or to a date. So a query keeps the `%` of PostgreSQL, for each remainder in it, when one of them stands in a place that is not known to take a decimal. Among these places are:
  - a column of a derived table or CTE, as in `SELECT SUM(r) FROM (SELECT x % 2 AS r FROM t) AS q`, or of a query with `QUALIFY`;
  - an argument of most functions, `FLOOR` and `SQRT` too, and a cast to a text;
  - a sum with a column of which the query does not show that it is a number.

  With whole numbers such a query runs as before; with a `DOUBLE PRECISION` column it stops with an error, as before. For a derived table or a sum of numbers, take the remainder of a decimal: `CAST(x AS DECIMAL(18, 6)) % 2`. For a place that takes only an integer, cast the remainder: `CAST(x % 2 AS INTEGER)`. When the text itself shows a double in the arithmetic of a side of `%`, a division or a cast, PostgreSQL refuses the query as it is, and then each remainder is changed.
- SQLite needs its math functions (`SQLITE_ENABLE_MATH_FUNCTIONS`, SQLite 3.35 or later) for a query with a remainder that may have a fraction. Without them it stops with `no such function: MOD`, for whole numbers too.
- Not decided here: a remainder by 0 (`NULL` on SQLite, an error on PostgreSQL, and on DuckDB an error or, for a double, NaN), the exports, and the SQL of probes.

## Evidence

- `tests/equivalence/test_remainders.py`, on SQLite 3.55.0, PostgreSQL 16 and DuckDB 2.0.0 with sqlglot 30.24.0.
- Maintainer decision, 2026-12-29.
