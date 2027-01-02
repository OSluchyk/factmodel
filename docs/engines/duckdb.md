# How DuckDB computes

What DuckDB returns for SQL that is run on it directly, with the default settings of a new connection. How the other engines answer the same SQL, how a result is written and what a mark means is in [the comparison](README.md).

## Whole-number division

`/` keeps the fraction: of two whole numbers it gives a double.

```sql
SELECT 1 / 2
```

Result:

```text
0.5
```

- Mark: `run`
- In factmodel: `fact equivalence` leaves this result as it is, and brings an engine that cuts the fraction off to it.

## Whole-number division of a negative number

`/` keeps the fraction of a negative number too.

```sql
SELECT -7 / 2
```

Result:

```text
-3.5
```

- Mark: `run`
- In factmodel: `fact equivalence` leaves this result as it is, and brings an engine that cuts the fraction off to it.

## Precision of a decimal division

The result is a double, not a decimal.

```sql
SELECT CAST(1 AS DECIMAL(18,2)) / CAST(3 AS DECIMAL(18,2))
```

Result:

```text
0.3333333333333333
```

- Mark: `run`
- In factmodel: `fact equivalence run` rounds this quotient to seven significant digits before it compares it ([D-030](../../decisions/D-030-small-numbers.md)).

## Rounding after a decimal division

The division of a decimal gives a double, the one nearest to 0.145, which is a little below it, and `ROUND` goes down.

```sql
SELECT ROUND(CAST(14.50 AS DECIMAL(18,2)) / 100, 2)
```

Result:

```text
0.14
```

- Mark: `run`
- In factmodel: `fact export --target dbt` leaves out a metric that rounds a division to a number of digits, unless all that `ROUND` rounds is cast to a decimal type, and names it (`tests/export/test_dbt_divisions.py::test_a_rounded_division_is_not_exported`).

## Rounding a double to two digits

`ROUND` takes a double and a number of digits. The double nearest to 2.675 is a little below it, and the result still goes up.

```sql
SELECT ROUND(CAST(2.675 AS DOUBLE PRECISION), 2)
```

Result:

```text
2.68
```

- Mark: `run`
- In factmodel: not handled.

## Rounding the half of a double

`ROUND` of a double takes a half away from 0.

```sql
SELECT ROUND(CAST(2.5 AS DOUBLE PRECISION)), ROUND(CAST(0.5 AS DOUBLE PRECISION))
```

Result:

```text
3.0, 1.0
```

- Mark: `run`
- In factmodel: not handled.

## REAL against DOUBLE

`REAL` has 4 bytes and `DOUBLE PRECISION` has 8, so a fraction such as 0.1 is not the same number in both.

```sql
SELECT CAST(0.1 AS REAL) = CAST(0.1 AS DOUBLE PRECISION)
```

Result:

```text
false
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes `true` or `false` as the same as the number 1 or 0 ([D-030](../../decisions/D-030-small-numbers.md)).

## Cast of a decimal to a whole number

The cast rounds, and takes a half away from 0. A number written with a point is a `DECIMAL`.

```sql
SELECT CAST(2.5 AS INTEGER), CAST(-2.5 AS INTEGER), CAST(2.7 AS INTEGER)
```

Result:

```text
3, -3, 3
```

- Mark: `run`
- In factmodel: not handled.

## Cast of a double to a whole number

The cast rounds, and takes a half to the even number. That is not how it casts a `DECIMAL`.

```sql
SELECT CAST(CAST(2.5 AS DOUBLE PRECISION) AS INTEGER), CAST(CAST(3.5 AS DOUBLE PRECISION) AS INTEGER)
```

Result:

```text
2, 4
```

- Mark: `run`
- In factmodel: not handled.

## Cast of text to a whole number

The cast reads the number in the text and rounds it.

```sql
SELECT CAST('2.5' AS INTEGER)
```

Result:

```text
3
```

- Mark: `run`
- In factmodel: not handled.

## Remainder of a number with a fraction

`%` keeps the fraction.

```sql
SELECT 7.5 % 2
```

Result:

```text
1.5
```

- Mark: `run`
- In factmodel: not handled.

## Remainder by zero

For two whole numbers the query fails.

```sql
SELECT 7 % 0
```

Result:

```text
error InvalidInputException
```

- Mark: `run`
- In factmodel: not handled.

## Division by zero

The division is one of doubles, and a number above 0 divided by 0 is infinity. The query does not fail.

```sql
SELECT 1 / 0
```

Result:

```text
inf
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes an infinity as the same as an infinity of the same sign ([D-030](../../decisions/D-030-small-numbers.md)).

## NULL in ascending order

`NULL` comes last.

```sql
SELECT x FROM (SELECT 1 AS x UNION ALL SELECT NULL UNION ALL SELECT 2) t ORDER BY x
```

Result:

```text
1
2
NULL
```

- Mark: `run`
- In factmodel: `fact equivalence` rewrites this SQL so that `NULL` counts as the smallest value (it writes `NULLS FIRST`), so it returns another order than the one shown. It compares the rows and not their order.

## NULL in descending order

`NULL` comes last in this direction too.

```sql
SELECT x FROM (SELECT 1 AS x UNION ALL SELECT NULL UNION ALL SELECT 2) t ORDER BY x DESC
```

Result:

```text
2
1
NULL
```

- Mark: `run`
- In factmodel: `fact equivalence` leaves this result as it is, and brings an engine that puts `NULL` first here to it.

## NULL compared with NULL

The comparison is `NULL`, not true. `IS NULL` is the test for it.

```sql
SELECT NULL = NULL
```

Result:

```text
NULL
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes a reference that returns only `NULL` as one that read no row, and an item in the mode `same_rows` or `same_count` then passes only if it expects that ([D-043](../../decisions/D-043-a-reference-that-read-no-row.md)).

## Text compared with a number

The text in quotes takes the type of the other side, so two numbers are compared.

```sql
SELECT 1 = '1'
```

Result:

```text
true
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes `true` or `false` as the same as the number 1 or 0 ([D-030](../../decisions/D-030-small-numbers.md)).

## LIKE and case

`LIKE` tells capital letters from small ones. `ILIKE` does not.

```sql
SELECT 'Abc' LIKE 'abc'
```

Result:

```text
false
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes `true` or `false` as the same as the number 1 or 0 ([D-030](../../decisions/D-030-small-numbers.md)).

## Text compared by case

`=` tells capital letters from small ones.

```sql
SELECT 'a' = 'A'
```

Result:

```text
false
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes `true` or `false` as the same as the number 1 or 0 ([D-030](../../decisions/D-030-small-numbers.md)).

## Case of names

A name keeps the letters it was written with, and is found whatever the case of its letters A to Z, also in quotes. The table is empty.

```sql
CREATE TABLE NameCase (Id INTEGER);
SELECT "Id" FROM "NameCase"
```

Result:

```text
no rows
```

- Mark: `run`
- In factmodel: the `git` adapter keeps a name as the file writes it ([D-048](../../decisions/D-048-postgresql-names-in-lower-case.md), `tests/adapters/test_duckdb_names.py::test_the_case_the_file_writes_is_kept`).

## A declared foreign key

The key is enforced: a value that no parent has is refused.

```sql
CREATE TABLE fk_p (id INTEGER PRIMARY KEY);
CREATE TABLE fk_c (p INTEGER REFERENCES fk_p (id));
INSERT INTO fk_c VALUES (1)
```

Result:

```text
error ConstraintException
```

- Mark: `run`
- In factmodel: a key read from this engine is `enforced: true`, unless its file says otherwise ([access modes](../../spec/VOCABULARY.md#access-modes), `tests/adapters/test_duckdb.py::test_duckdb_enforces_foreign_keys`).

## Whole-number overflow

A whole number that fits in 4 bytes is an `INTEGER`, and so is the sum of two here. The query fails when it does not fit.

```sql
SELECT 2147483647 + 1
```

Result:

```text
error OutOfRangeException
```

- Mark: `run`
- In factmodel: not handled.

## Order of text

Text is ordered by its bytes, so a capital letter A to Z comes before every small letter a to z.

```sql
SELECT x FROM (SELECT 'a' AS x UNION ALL SELECT 'B') t ORDER BY x
```

Result:

```text
'B'
'a'
```

- Mark: `run`
- In factmodel: `fact equivalence` compares the rows and not their order, so this order alone makes no difference there.
