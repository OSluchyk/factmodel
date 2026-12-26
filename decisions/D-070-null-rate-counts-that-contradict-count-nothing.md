# D-070 A null_rate record whose counts contradict each other counts nothing

Date: 2026-12-26 · Status: accepted
Platform that forced it: none (result lines and records of a copy of the Chinook example, changed by hand)

## Context

A `null_rate` probe returns two counts: `row_count`, every row of the table, and `non_null`, the rows where the field has a value. `fact probe intake` computes the share of missing values from them. Some pairs of counts cannot be true of any table: more rows with a value than rows, or a count that is not a whole number.

Nothing asked for that. On the table `genre` with 8 rows:

| The result | `null_rate` | Record | `fact status` | Gate |
| --- | --- | --- | --- | --- |
| 9 rows with a value of 8 | -0.125 | `confirmed` | `measured` | pass |
| 7.5 rows with a value of 8 | 0.0625 | `confirmed` | `measured` | pass |

D-049 answers the same question for the four counts of a `join_match` record, and for that kind only.

A probe that `fact probe generate` writes returns no such counts. They come from a damaged results file, a probe written by hand, or a record written by hand.

Three ways were open: read a `null_rate` as D-049 reads a join; refuse the result at intake only; or leave it.

## Decision

1. The counts of a `null_rate` measurement contradict each other when one of these holds:
   - `row_count` or `non_null` is not a whole number that is 0 or more;
   - `non_null` is above `row_count`.
2. One function holds the rule (`probes.build.null_rate_contradiction`), and both places that judge such a measurement use it.
3. `fact probe intake` rejects the result line with the counts that contradict, as it does for a join. It writes no file, so an earlier record stays, and it reads the next lines.
4. `fact status`: a record whose counts contradict each other does not stand as a result of its probe. The field is `not run`, and its line ends with `(the counts of its record contradict each other)`. The record is not judged by the bound of the probe and is not `read no row`. No class is added.
5. A `row_count` of 0 beside a `non_null` of 0 is no contradiction: the probe read no row (D-032). A measurement that holds one of the two counts is judged by that one alone.
6. `row_count` is not compared with the `row_count` record of the entity. A `null_rate` probe counts the rows in one query with its values, so its two counts are of one moment. The other record is of another moment, and a table that gained a row between the two is no defect.
7. The gate is not changed. Such a record does not fail the `evidence` stage.

## Consequences

- A model whose newest `null_rate` record of a field holds such counts reads `not run` for that field where it read `measured`, `inferred only`, `out of range` or `read no row`. On synthetic data, which confirms nothing unless the model says so, that is `inferred only`. The next action that counts `not run` elements names it: run the probe and take the result in.
- A line with 0 rows and 3 rows with a value was recorded as a probe that read no row. It is rejected now.
- The 67 `null_rate` records of the three examples hold no such counts, and their `fact status` output is unchanged.
- The counts of the other kinds of probe are not compared with each other: `duplicate_keys` above `rows_read` is still judged by its bound.
- No schema change, no key and no value.

## Evidence

- `tests/probes/test_null_rate_counts_that_contradict.py`: four lines that contradict, each rejected with the counts, the record of the day unchanged and the next line taken in; the same beside a bound; whole counts taken in as before, also above 2^53.
- `tests/test_status_null_rate_that_contradicts.py`: five records that contradict on a copy of the Chinook example, each `not run` with the reason; a field with missing values that stays `measured`; the committed examples.
