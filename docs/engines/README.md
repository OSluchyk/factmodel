# How the engines differ

## How to read this page

One SQL text can give another number, another order or an error on another engine. The table below compares the three engines the tests run ([D-011](../../decisions/D-011-engine-blind-core.md)); each result links the page of its engine, with the SQL and what factmodel does about it.

- **Whose SQL.** Every result is that of the SQL as it stands on the page, run directly on the engine. A command of factmodel that rewrites SQL before it runs it can return another result: `fact equivalence` is one. The page of the engine says where it does.
- **Versions.** Measured on 2026-12-30 on PostgreSQL 16 (the image of `compose.yaml`), DuckDB 2.0.0 (the version in `uv.lock` that day) and SQLite 3.55.0 (the `sqlite3` module of Python 3.13).
- **Settings.** The results are those of a new connection with default settings, and a setting can change one. On SQLite, `PRAGMA foreign_keys=ON` makes row 19 an error and `PRAGMA case_sensitive_like=ON` makes row 16 return 0. On DuckDB, `SET integer_division=true` makes row 1 return 0.
- **How a result is written.** One line for each row, which is a `<br>` in the table below, and a comma and a space between two columns.
    - `NULL`, and `no rows` when the statement returns none. A statement that changes rows returns none unless it has a RETURNING part. The DuckDB driver returns the number of changed rows, which is not shown.
    - A whole number has no point. A decimal has every digit the engine returns, and no exponent. A double is the shortest text that reads back to it: `0.5`, `3.0`, `inf`.
    - A boolean is `true` or `false`, and `1` or `0` on SQLite, which has no boolean.
    - A text stands in single quotes, and a quote inside it is doubled.
    - A query that fails is `error` and the SQLSTATE on PostgreSQL, or `error` and the class of the Python driver on SQLite and DuckDB.
    - A value of another type (a date, a `REAL` of 4 bytes, a list) has no form here, and neither has a text that holds a line break, `|` or `<br>`. No example returns one.
- **Marks.** Each statement of an engine page has one. `run`: a test runs the SQL and compares the result. `documented`: not run, and it links the documentation of the engine and names the version. `not verified`: nobody has checked it. A statement that is not `run` shows its mark here in place of a result.

This command runs every example marked `run`, with the PostgreSQL of `compose.yaml`:

```bash
FACT_PG_DSN=postgresql://postgres@localhost:55432/postgres uv run pytest -q tests/docs/test_engines.py
```

## The differences

| # | Difference | SQLite | PostgreSQL | DuckDB |
| --- | --- | --- | --- | --- |
| 1 | Whole-number division, `1 / 2` | [0](sqlite.md#whole-number-division) | [0](postgres.md#whole-number-division) | [0.5](duckdb.md#whole-number-division) |
| 2 | The same of a negative number, `-7 / 2` | [-3](sqlite.md#whole-number-division-of-a-negative-number) | [-3](postgres.md#whole-number-division-of-a-negative-number) | [-3.5](duckdb.md#whole-number-division-of-a-negative-number) |
| 3 | Precision of a decimal division | [0](sqlite.md#precision-of-a-decimal-division) | [0.33333333333333333333](postgres.md#precision-of-a-decimal-division) | [0.3333333333333333](duckdb.md#precision-of-a-decimal-division) |
| 4 | `ROUND` after a decimal division | [0.14](sqlite.md#rounding-after-a-decimal-division) | [0.15](postgres.md#rounding-after-a-decimal-division) | [0.14](duckdb.md#rounding-after-a-decimal-division) |
| 5 | `ROUND` of a double to two digits | [2.67](sqlite.md#rounding-a-double-to-two-digits) | [error 42883](postgres.md#rounding-a-double-to-two-digits) | [2.68](duckdb.md#rounding-a-double-to-two-digits) |
| 6 | `ROUND` of a half, as a double | [3.0, 1.0](sqlite.md#rounding-the-half-of-a-double) | [2.0, 0.0](postgres.md#rounding-the-half-of-a-double) | [3.0, 1.0](duckdb.md#rounding-the-half-of-a-double) |
| 7 | `REAL` against `DOUBLE PRECISION` | [1](sqlite.md#real-against-double) | [false](postgres.md#real-against-double) | [false](duckdb.md#real-against-double) |
| 8 | Cast of a decimal to a whole number: 2.5, -2.5, 2.7 | [2, -2, 2](sqlite.md#cast-of-a-decimal-to-a-whole-number) | [3, -3, 3](postgres.md#cast-of-a-decimal-to-a-whole-number) | [3, -3, 3](duckdb.md#cast-of-a-decimal-to-a-whole-number) |
| 9 | Cast of a double to a whole number: 2.5, 3.5 | [2, 3](sqlite.md#cast-of-a-double-to-a-whole-number) | [2, 4](postgres.md#cast-of-a-double-to-a-whole-number) | [2, 4](duckdb.md#cast-of-a-double-to-a-whole-number) |
| 10 | Cast of text to a whole number, `CAST('2.5' AS INTEGER)` | [2](sqlite.md#cast-of-text-to-a-whole-number) | [error 22P02](postgres.md#cast-of-text-to-a-whole-number) | [3](duckdb.md#cast-of-text-to-a-whole-number) |
| 11 | Remainder with a fraction, `7.5 % 2` | [1.0](sqlite.md#remainder-of-a-number-with-a-fraction) | [1.5](postgres.md#remainder-of-a-number-with-a-fraction) | [1.5](duckdb.md#remainder-of-a-number-with-a-fraction) |
| 12a | Remainder by zero, `7 % 0` | [NULL](sqlite.md#remainder-by-zero) | [error 22012](postgres.md#remainder-by-zero) | [error InvalidInputException](duckdb.md#remainder-by-zero) |
| 12b | Division by zero, `1 / 0` | [NULL](sqlite.md#division-by-zero) | [error 22012](postgres.md#division-by-zero) | [inf](duckdb.md#division-by-zero) |
| 13a | `NULL` in `ORDER BY`, ascending | [NULL<br>1<br>2](sqlite.md#null-in-ascending-order) | [1<br>2<br>NULL](postgres.md#null-in-ascending-order) | [1<br>2<br>NULL](duckdb.md#null-in-ascending-order) |
| 13b | `NULL` in `ORDER BY`, descending | [2<br>1<br>NULL](sqlite.md#null-in-descending-order) | [NULL<br>2<br>1](postgres.md#null-in-descending-order) | [2<br>1<br>NULL](duckdb.md#null-in-descending-order) |
| 14 | `NULL = NULL`: the same on the three | [NULL](sqlite.md#null-compared-with-null) | [NULL](postgres.md#null-compared-with-null) | [NULL](duckdb.md#null-compared-with-null) |
| 15 | Text and a number, `1 = '1'` | [0](sqlite.md#text-compared-with-a-number) | [true](postgres.md#text-compared-with-a-number) | [true](duckdb.md#text-compared-with-a-number) |
| 16 | `LIKE` and case, `'Abc' LIKE 'abc'` | [1](sqlite.md#like-and-case) | [false](postgres.md#like-and-case) | [false](duckdb.md#like-and-case) |
| 17 | Text compared by case, `'a' = 'A'`: the same on the three | [0](sqlite.md#text-compared-by-case) | [false](postgres.md#text-compared-by-case) | [false](duckdb.md#text-compared-by-case) |
| 18 | Case of names: a table made as `NameCase`, read as `"NameCase"` | [no rows](sqlite.md#case-of-names) | [error 42P01](postgres.md#case-of-names) | [no rows](duckdb.md#case-of-names) |
| 19 | A row that breaks a declared foreign key | [no rows](sqlite.md#a-declared-foreign-key) | [error 23503](postgres.md#a-declared-foreign-key) | [error ConstraintException](duckdb.md#a-declared-foreign-key) |
| 20 | Whole-number overflow, `2147483647 + 1` | [2147483648](sqlite.md#whole-number-overflow) | [error 22003](postgres.md#whole-number-overflow) | [error OutOfRangeException](duckdb.md#whole-number-overflow) |
| 21 | Order of text: `'a'` and `'B'` | ['B'<br>'a'](sqlite.md#order-of-text) | [documented](postgres.md#order-of-text) | ['B'<br>'a'](duckdb.md#order-of-text) |

## The engines

The engines with a default dialect ([access modes](../../spec/VOCABULARY.md#access-modes)). An engine marked `not verified` has no result here, because this repository does not run it.

- `sqlite`: [How SQLite computes](sqlite.md)
- `postgres`: [How PostgreSQL computes](postgres.md)
- `duckdb`: [How DuckDB computes](duckdb.md)
- `bigquery`: `not verified`. How to set it up is in [BigQuery adopters](../adopters/bigquery.md).
- `mysql`: `not verified`
- `mssql`: `not verified`
- `snowflake`: `not verified`
- `databricks`: `not verified`
- `trino`: `not verified`
- `redshift`: `not verified`
- `oracle`: `not verified`
