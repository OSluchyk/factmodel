# D-049 A join record whose counts contradict each other counts nothing, in every place that reads it

Date: 2026-12-23 · Status: accepted
Platform that forced it: none (a copy of the Chinook example with one count of a `join_match` record changed by hand)

This record was written with the change that applies it and has not yet been confirmed by the maintainer. It adds no class, no gate failure and no schema change, and it can be replaced by a new record before the next release.

## Context

A `join_match` probe returns four counts of rows: `source_rows`, `orphans_left`, `orphans_right` and `target_rows`. Some sets of counts cannot be true of any table: more rows without a partner than rows read, a count that is not a whole number, more rows with a key than the source holds.

Three places read such a record, and they did not agree:

- the join table of a layer (`generated/joins.tsv`) and `fact lookup --layer` show `not measured` for the side whose counts contradict each other;
- `fact probe intake` rejects a result line with such counts;
- `fact status` read only `source_rows` and the bound of the probe, so a record written by hand, or taken in by an older version, still made its join `measured`.

Two commands said two things about one record. The intake check and the join table each held their own copy of the comparisons.

Three ways were open for `fact status`: read the join as one whose probe has no result; add a class of its own; or fail the `evidence` stage of the gate for such a record.

## Decision

1. The counts of a `join_match` measurement contradict each other when one of these holds:
   - one of the four counts is not a whole number that is 0 or more;
   - `orphans_left` is above `source_rows`;
   - `orphans_right` is above `target_rows`;
   - `source_rows` is above the rows of the source entity, where the reader knows that count.
2. One function holds the rule (`probes.build.join_contradiction`), and every place that reads a `join_match` measurement uses it or applies its parts.
3. The rows of the source entity are: for `fact probe intake`, the `row_count` line of that entity that it takes in from the same results file; for the join table and `fact status`, the newest `row_count` record of that entity on the same source and pin as the join record. Without such a count the fourth comparison is not made.
4. `fact status`: a `join_match` record whose counts contradict each other does not stand as a result of its probe. The join is `not run`, and its line ends with `(the counts of its record contradict each other)`. The record is not judged by the bound of the probe, so the join is not `out of range` by it. No class is added.
5. The join table keeps judging each side apart: the source side holds no count when `orphans_left`, `source_rows` or the rows of the source contradict, the target side when `orphans_right` or `target_rows` do. A join that `fact status` reads as `not run` by this record has at least one side that shows `not measured`.
6. A `target_rows` of 0 beside source rows that were read is no contradiction when `orphans_right` is 0 too. The target side was not measured (D-037), and `fact status` reads the join by `source_rows` as before.
7. The gate is not changed. Such a record does not fail the `evidence` stage.

## Consequences

- A model whose newest `join_match` record of a join holds such counts reads `not run` for that join where it read `measured`, or `out of range`. The next action that counts `not run` elements names it: run the probe and take the result in.
- A join record that holds more `source_rows` than the `row_count` record of its pin is read so too. On a table that gains a row between the two statements of a run this happens without any defect in the record; the join table has read such a record that way since the side counts were added.
- The three examples hold no such record, and their `fact status` output is unchanged.
- No schema change, no key and no value.

## Evidence

- `tests/test_status_join_counts_that_contradict.py`: six records that contradict on a copy of the Chinook example, each `not run` with the reason, each with a side of the join table that holds no count; a `target_rows` of 0 that stays `measured`; a join record with no `row_count` record of its pin; the three committed examples.
- `tests/probes/test_retracted_record_and_counts_that_contradict.py`: the same comparisons at intake.
- `tests/core/test_join_counts_that_contradict.py`: the sides of the join table, unchanged.
