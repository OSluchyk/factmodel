# D-054 A join with no equality between the ends is counted from the source too

Date: 2026-12-24 · Status: accepted
Platform that forced it: none (found while the change of D-051 was checked, on three tables in DuckDB)

## Context

D-051 gives a `fan_out` probe, counted from the source, to a `many_to_one` or `one_to_one` relationship whose join holds an equality between the ends and another comparison between them. Its item 6 leaves out a join that holds no such equality: "each source value would be held against every target row". `fact probe generate` names that join among the facts skipped, and nothing else says so.

Four forms take that path: a value against a table of bands (`visit.amount >= bands.low AND visit.amount < bands.high`), an equality inside `OR`, an equality with both ends on one side (`a.x = b.x + a.y`), and `IS NOT DISTINCT FROM` in place of `=`.

For these forms the state before D-051 stayed. A visit with amount 20 lies in the bands 0 to 25 and 15 to 100; the relationship is written `many_to_one`; `fact probe intake` takes every result in range, `fact status` reads the join of a reviewed layer `measured` on its `join_match` result alone, and the gate passes.

Item 6 is a cost argument, and a table of bands is usually small. Three ways were open: count such a join from the source too; write no probe and give the join a class other than `measured` in `fact status`; leave the skipped line as the only notice.

## Decision

1. A relationship with cardinality `many_to_one` or `one_to_one` whose expression join holds at least one conjunct that compares the two ends gets the `fan_out` probe of D-051, counted from the source, whether or not one of these conjuncts is an equality between the ends. This replaces item 6 of D-051.
2. The probe, its bound and its `rows_read` are those of D-051, items 2 to 4: the distinct sets of the source values that the conjuncts read, joined to the target by every conjunct that does not read the source alone.
3. An expression join of equalities and one-end filters alone keeps the probe of D-017, grouped on the target, as D-051 item 5 says.
4. `fact probe generate` no longer prints `skipped <entity>.<key> fan_out` for such a join.

## Consequences

- A model that holds such a relationship gets one more probe. Until its result is taken in, `fact status` reads the join `not run` where it read `measured`.
- With no equality to join by, the query holds each distinct set of source values against every target row that passes the filters of the target. It is fast against a small table of bands and slow when both tables are large; the owner of the model runs it knowing that, or writes the cardinality the data has.
- The three examples and the hard cases hold no such join: their probes and their `fact status` output are unchanged.
- No schema change, no key and no value.

## Evidence

- Owner decision, 2026-12-24, between the three ways above.
- `tests/probes/test_fan_out_of_a_range_join.py`: a day that lies in three bands gives `max_fan_out` 3; for each of the four forms the probe equals the most target rows one source row meets, counted row by row; `fact status` reads a join by bands `not run` after its `join_match` result alone, `out of range` after a result of 2 and `measured` after a result of 1.
