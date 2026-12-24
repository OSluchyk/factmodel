# D-051 The rows a join by a range meets are counted from the source

Date: 2026-12-24 · Status: accepted
Platform that forced it: DuckDB (a model of a generated warehouse whose tables hold versions of a row by a range of dates)

## Context

A table that keeps versions of a row is joined by a key and a range: `visit.person_id = person_version.person_id AND visit.visit_date >= person_version.valid_from AND (person_version.valid_to IS NULL OR visit.visit_date < person_version.valid_to)`. Such a relationship is written `many_to_one`: a visit finds the one version that held on its day.

D-017 says that `fan_out` groups the target by the target side of each equality between the ends, and that "a join that compares the ends in any other way gets no `fan_out`". So the relationship got a `join_match` probe and nothing else. `fact probe generate` printed `0 facts skipped`. `fact status` judges a join by the probes it has, so the join read `measured` once its `join_match` result was taken in.

On a model of 22 tables two such joins were declared `many_to_one`. 90 source rows of one found two target rows, and 8 of the other, because ranges of one key overlapped. No command said so, and the gate passed.

Grouping the target by its side of the equalities cannot answer the question for such a join: every key with a history has more than one row there, and the range is what picks one. The count has to be made per source row.

Two ways were open: count the rows from the source, or write no probe and say in `fact probe generate` and `fact status` that the cardinality was not tested. The second finds no repeated row.

## Decision

1. A relationship with cardinality `many_to_one` or `one_to_one` whose expression join holds at least one equality between the ends and at least one conjunct that compares the ends in another way gets a `fan_out` probe. This replaces the last sentence of item 5 of D-017 for such a join.
2. The probe counts from the source. It takes the distinct sets of values of the source fields that the conjuncts it joins by read, from the source rows in which every conjunct that reads the source alone holds. A field that holds no value is a value of its set, and no source row is left out for it: the join text may give such a row a partner (`visit.until IS NULL OR visit.until > version.valid_from`), and where it does not, the set meets no row and is not counted. It joins each set to the target by the rest of the expression: every conjunct that reads both ends, and every conjunct that reads the target alone. `max_fan_out` is the most target rows that one set meets, and 0 when no set meets a row.
3. `rows_read` of this probe is the number of sets that met at least one target row: the ones that could have met two. This differs from D-032, where `rows_read` of a `fan_out` is the target rows with a key. When it is 0 the result confirms nothing, by the rule of D-032 as it is.
4. The bound is the same: `max_fan_out` at most 1.
5. An expression join of equalities and one-end filters alone keeps the probe of D-017, grouped on the target, with `rows_read` as D-032 defines it.
6. A join that holds no equality between the ends gets no `fan_out` probe, as before: each source value would be held against every target row. When its cardinality is `many_to_one` or `one_to_one`, `fact probe generate` now names it among the facts skipped, as `<entity>.<key> fan_out`, with the reason.
7. For a self-reference the convention of D-017 holds: the left operand of each comparison is the source row.

## Consequences

- A model that holds such a relationship gets one more probe from `fact probe generate`. Until the probe is run and its result taken in, `fact status` reads the join `not run` where it read `measured`, because it judges the model by the probes `fact probe generate` writes now.
- When the result is above 1, `fact probe intake` reports it out of range and opens a finding, as for any `fan_out`. The answer is a range that does not overlap in the data, a current-row rule in the join, or the cardinality `many_to_many`.
- The query joins by a range. Its cost grows with the number of distinct source values times the target rows that share their key; on a large table it is slower than the grouped count of D-017.
- A join with no equality between the ends is still read `measured` by `fact status` on its `join_match` result alone. The skipped line of `fact probe generate` is the only place that says its cardinality is not tested.
- The three examples and the hard cases hold no such join: their probes and their `fact status` output are unchanged.
- No schema change, no key and no value. `rows_read` of a `fan_out` has two meanings, by the form of the join.

## Evidence

- Owner decision, 2026-12-24, between the two ways above.
- `tests/probes/test_fan_out_of_a_range_join.py`: a visit that lies in two versions gives `max_fan_out` 2 on SQLite, DuckDB and PostgreSQL; ranges that do not overlap give 1; several source rows with the same values do not raise the count; one-end filters; no set that meets a row gives `rows_read` 0; a source field without a value that the join text gives a partner, by `IS NULL` and by `COALESCE`, is counted; a self-reference, also one with `NOT`, where only the left operand is read on the source row; a join with no equality is named as skipped; other cardinalities get no probe and no line.
- The same three tables through `fact probe generate`, `fact probe run` and `fact probe intake` on DuckDB: before, 7 probes, `0 facts skipped`, `7 in range`; after, 8 probes, `7 in range, 1 out of range` and one open finding.
- Both tag `v0.8.0` and the release before this record write no `fan_out` probe for the join: the behaviour is as old as D-017.
