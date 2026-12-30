# How SQLite computes

What SQLite returns for SQL that is run on it directly, with the default settings of a new connection. How the other engines answer the same SQL, how a result is written and what a mark means is in [the comparison](README.md).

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
- In factmodel: `fact equivalence` rewrites this SQL with a cast to a type with a fraction, so it returns another result than the one shown (`tests/equivalence/test_division_by_a_cast.py::test_the_rest_keeps_its_value`).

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
- In factmodel: `fact equivalence` rewrites this SQL with a cast to a type with a fraction, so it returns another result than the one shown (`tests/equivalence/test_division_by_a_cast.py::test_the_rest_keeps_its_value`).

## Precision of a decimal division

There is no decimal type. A cast to `DECIMAL` keeps a whole number whole, so this is a division of whole numbers.

```sql
SELECT CAST(1 AS DECIMAL(18,2)) / CAST(3 AS DECIMAL(18,2))
```

Result:

```text
0
```

- Mark: `run`
- In factmodel: `fact equivalence` rewrites this SQL with a cast to a type with a fraction, so it returns another result than the one shown (`tests/equivalence/test_division_by_a_cast.py::test_the_rest_keeps_its_value`).

## Rounding after a decimal division

The division gives the double nearest to 0.145, which is a little below it, and `ROUND` goes down.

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

The double nearest to 2.675 is a little below it, and `ROUND` goes down.

```sql
SELECT ROUND(CAST(2.675 AS DOUBLE PRECISION), 2)
```

Result:

```text
2.67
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

`REAL` and `DOUBLE PRECISION` are one type of 8 bytes, so the two are equal.

```sql
SELECT CAST(0.1 AS REAL) = CAST(0.1 AS DOUBLE PRECISION)
```

Result:

```text
1
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes the number 1 or 0 as the same as `true` or `false` ([D-030](../../decisions/D-030-small-numbers.md)).

## Cast of a decimal to a whole number

The cast cuts the fraction off.

```sql
SELECT CAST(2.5 AS INTEGER), CAST(-2.5 AS INTEGER), CAST(2.7 AS INTEGER)
```

Result:

```text
2, -2, 2
```

- Mark: `run`
- In factmodel: not handled.

## Cast of a double to a whole number

The cast cuts the fraction off.

```sql
SELECT CAST(CAST(2.5 AS DOUBLE PRECISION) AS INTEGER), CAST(CAST(3.5 AS DOUBLE PRECISION) AS INTEGER)
```

Result:

```text
2, 3
```

- Mark: `run`
- In factmodel: not handled.

## Cast of text to a whole number

The cast reads the whole number at the start of the text and leaves the rest.

```sql
SELECT CAST('2.5' AS INTEGER)
```

Result:

```text
2
```

- Mark: `run`
- In factmodel: not handled.

## Remainder of a number with a fraction

`%` makes both sides whole numbers first, so this is the remainder of 7.

```sql
SELECT 7.5 % 2
```

Result:

```text
1.0
```

- Mark: `run`
- In factmodel: not handled.

## Remainder by zero

The remainder by 0 is `NULL`. The query does not fail.

```sql
SELECT 7 % 0
```

Result:

```text
NULL
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes a reference that returns only `NULL` as one that read no row, and an item in the mode `same_rows` or `same_count` then passes only if it expects that ([D-043](../../decisions/D-043-a-reference-that-read-no-row.md)).

## Division by zero

The division by 0 is `NULL`. The query does not fail.

```sql
SELECT 1 / 0
```

Result:

```text
NULL
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes a reference that returns only `NULL` as one that read no row, and an item in the mode `same_rows` or `same_count` then passes only if it expects that ([D-043](../../decisions/D-043-a-reference-that-read-no-row.md)).

## NULL in ascending order

`NULL` is the smallest value, so it comes first.

```sql
SELECT x FROM (SELECT 1 AS x UNION ALL SELECT NULL UNION ALL SELECT 2) t ORDER BY x
```

Result:

```text
NULL
1
2
```

- Mark: `run`
- In factmodel: `fact equivalence` leaves this result as it is, and brings an engine that puts `NULL` last here to it.

## NULL in descending order

`NULL` is the smallest value, so it comes last.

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

Here neither side is a column or a cast, so neither is converted, and a number is not equal to a text. Against a column of whole numbers the text is converted first.

```sql
SELECT 1 = '1'
```

Result:

```text
0
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes the number 1 or 0 as the same as `true` or `false` ([D-030](../../decisions/D-030-small-numbers.md)).

## LIKE and case

`LIKE` does not tell the letters A to Z from a to z.

```sql
SELECT 'Abc' LIKE 'abc'
```

Result:

```text
1
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes the number 1 or 0 as the same as `true` or `false` ([D-030](../../decisions/D-030-small-numbers.md)).

## Text compared by case

`=` tells capital letters from small ones.

```sql
SELECT 'a' = 'A'
```

Result:

```text
0
```

- Mark: `run`
- In factmodel: `fact equivalence run` takes the number 1 or 0 as the same as `true` or `false` ([D-030](../../decisions/D-030-small-numbers.md)).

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
- In factmodel: the `git` adapter keeps a name as the file writes it ([D-048](../../decisions/D-048-postgresql-names-in-lower-case.md), `tests/adapters/test_postgres_folds_names.py::test_every_other_dialect_is_read_as_written`).

## A declared foreign key

The key is declared and not enforced: a value that no parent has is accepted. An `INSERT` returns no rows.

```sql
CREATE TABLE fk_p (id INTEGER PRIMARY KEY);
CREATE TABLE fk_c (p INTEGER REFERENCES fk_p (id));
INSERT INTO fk_c VALUES (1)
```

Result:

```text
no rows
```

- Mark: `run`
- In factmodel: a key read from this engine is `enforced: false` ([access modes](../../spec/VOCABULARY.md#access-modes)).

## Whole-number overflow

A whole number has up to 8 bytes, whatever its size when written, so the sum fits.

```sql
SELECT 2147483647 + 1
```

Result:

```text
2147483648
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
