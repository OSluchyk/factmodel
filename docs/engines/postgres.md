# How PostgreSQL computes

What PostgreSQL returns for SQL that is run on it directly, with the default settings of a new connection. How the other engines answer the same SQL, how a result is written and what a mark means is in [the comparison](README.md).

## Whole-number division

`/` between two whole numbers gives a whole number: the fraction is cut off.

```sql
SELECT 1 / 2
```

Result:

```text
0
```

- Mark: `run`
- In factmodel: `fact equivalence` rewrites this SQL with a cast to a type with a fraction, so it returns another result than the one shown (`tests/equivalence/test_small_numbers.py::test_two_ways_to_write_a_mean_are_the_same_on_postgres`).

## Whole-number division of a negative number

The fraction is cut off towards 0, not down.

```sql
SELECT -7 / 2
```

Result:

```text
-3
```

- Mark: `run`
- In factmodel: `fact equivalence` rewrites this SQL with a cast to a type with a fraction, so it returns another result than the one shown (`tests/equivalence/test_small_numbers.py::test_two_ways_to_write_a_mean_are_the_same_on_postgres`).

## Precision of a decimal division

The result is a `NUMERIC`, here with more digits than its two sides have.

```sql
SELECT CAST(1 AS DECIMAL(18,2)) / CAST(3 AS DECIMAL(18,2))
```

Result:

```text
0.33333333333333333333
```

- Mark: `run`
- In factmodel: `fact equivalence run` rounds this quotient to seven significant digits before it compares it ([D-030](../../decisions/D-030-small-numbers.md)).

## Rounding after a decimal division

The division is exact here, and `ROUND` of a `NUMERIC` takes a half away from 0.

```sql
SELECT ROUND(CAST(14.50 AS DECIMAL(18,2)) / 100, 2)
```

Result:

```text
0.15
```

- Mark: `run`
- In factmodel: `fact export --target dbt` leaves out a metric that rounds a division to a number of digits, unless all that `ROUND` rounds is cast to a decimal type, and names it (`tests/export/test_dbt_divisions.py::test_a_rounded_division_is_not_exported`).

## Rounding a double to two digits

`ROUND` with a number of digits takes a `NUMERIC` only. For a double there is no such function.

```sql
SELECT ROUND(CAST(2.675 AS DOUBLE PRECISION), 2)
```

Result:

```text
error 42883
```

- Mark: `run`
- In factmodel: `fact equivalence` rewrites this SQL with a cast to `DECIMAL` inside `ROUND`, so it returns another result than the one shown.

## Rounding the half of a double

`ROUND` of a double takes a half to the even number.

```sql
SELECT ROUND(CAST(2.5 AS DOUBLE PRECISION)), ROUND(CAST(0.5 AS DOUBLE PRECISION))
```

Result:

```text
2.0, 0.0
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

The cast rounds, and takes a half away from 0. A number written with a point is a `NUMERIC`.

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

The cast rounds, and takes a half to the even number. That is not how it casts a `NUMERIC`.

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

A text that is not written as a whole number is refused.

```sql
SELECT CAST('2.5' AS INTEGER)
```

Result:

```text
error 22P02
```

- Mark: `run`
- In factmodel: not handled.

## Remainder of a number with a fraction

`%` of a `NUMERIC` keeps the fraction. For a double there is no such operator.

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

The query fails.

```sql
SELECT 7 % 0
```

Result:

```text
error 22012
```

- Mark: `run`
- In factmodel: not handled.

## Division by zero

The query fails.

```sql
SELECT 1 / 0
```

Result:

```text
error 22012
```

- Mark: `run`
- In factmodel: not handled.

## NULL in ascending order

`NULL` is the largest value, so it comes last.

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

`NULL` is the largest value, so it comes first.

```sql
SELECT x FROM (SELECT 1 AS x UNION ALL SELECT NULL UNION ALL SELECT 2) t ORDER BY x DESC
```

Result:

```text
NULL
2
1
```

- Mark: `run`
- In factmodel: `fact equivalence` rewrites this SQL so that `NULL` counts as the smallest value (it writes `NULLS LAST`), so it returns another order than the one shown. It compares the rows and not their order.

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

A name without quotes is held in lower case, so the table is `namecase`, and a name in quotes is looked for as it is written.

```sql
CREATE TABLE NameCase (Id INTEGER);
SELECT "Id" FROM "NameCase"
```

Result:

```text
error 42P01
```

- Mark: `run`
- In factmodel: the `git` adapter holds a name without quotes in lower case, as the engine does ([D-048](../../decisions/D-048-postgresql-names-in-lower-case.md), `tests/adapters/test_postgres_folds_names.py::test_ddl_and_catalog_give_the_same_names_and_keys`).

## A declared foreign key

The key is enforced: a value that no parent has is refused.

```sql
CREATE TABLE fk_p (id INTEGER PRIMARY KEY);
CREATE TABLE fk_c (p INTEGER REFERENCES fk_p (id));
INSERT INTO fk_c VALUES (1)
```

Result:

```text
error 23503
```

- Mark: `run`
- In factmodel: a key read from this engine is `enforced: true`, unless its file says otherwise ([access modes](../../spec/VOCABULARY.md#access-modes)).

## Whole-number overflow

A whole number that fits in 4 bytes is an `INTEGER`, and so is the sum of two. The query fails when it does not fit.

```sql
SELECT 2147483647 + 1
```

Result:

```text
error 22003
```

- Mark: `run`
- In factmodel: not handled.

## Order of text

Text is ordered by the collation of the database, unless the column or the query names one. So the order is not the same on every database, and this SQL has no one result.

```sql
SELECT x FROM (SELECT 'a' AS x UNION ALL SELECT 'B') t ORDER BY x
```

- Mark: `documented`, [Collation Support](https://www.postgresql.org/docs/16/collation.html), read for PostgreSQL 16
- In factmodel: `fact equivalence` compares the rows and not their order, so this order alone makes no difference there.
