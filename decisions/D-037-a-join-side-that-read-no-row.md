# D-037 A join side of which the probe read no row is not measured

Date: 2026-12-22 · Status: accepted
Platform that forced it: the Chinook example (SQLite, tables without rows)

## Context

D-032 says a probe that read no row confirms nothing. D-034 follows it in the check of a reference that may drop rows: a `join_match` result that read no row of a side is no count. Its Consequences say of the layer's join table: "A layer's `generated/joins.tsv` is as before: it still shows 0 for a join whose probe read no row, where this check reads no count."

So one record had two readings. The probes of the Chinook example, run on a database made from its DDL with no rows, give a `join_match` record of `track.to-genre` with every count 0. The check of D-034 read it as not measured. The join table and `fact lookup --layer` showed `0 0`: no row of either side is dropped by an inner join. A release carries the table, so a consumer read a safe join from a read of empty tables.

Two ways were open: show `not measured` for such a side, or keep showing the last result that read a row.

## Decision

1. This record replaces that line of the Consequences of D-034. The rest of D-034 stands.
2. In a layer's `generated/joins.tsv`, a side of a join of which the newest `join_match` record read no row is `not measured`, the value a join without a record already has. The source side read no row when the `row_count` record of the source on the same source and pin is 0. The target side read no row when `target_rows` is 0, or when the record holds no `target_rows` and counts no target row without a source: whether it read a row is then not known.
3. `measured_on` names the pin of that record as before. An older result that read rows is not shown in its place: the newest record decides (section 10 of `spec/VOCABULARY.md`).
4. `fact lookup --layer` prints what the table holds, from the evidence or from the shipped table.
5. The check of D-034 reads the count of the table. It has one rule with the table, not one of its own.

## Consequences

- A join table that showed `0` for a side of which the probe read no row shows `not measured` after `fact project`. Until then the `derived-not-authored` stage fails with `derived_file` for that layer.
- No committed join table of the three examples changes: each of their records read rows of both sides.
- The outcomes of the check of D-034 are the same as before.
- A consumer that reads the table sees `not measured` where it saw `0`. A count of 0 now says that the probe read rows of that side and each found a partner.
- No schema change and no key. The schema version stays 2.5.0. The columns of the table are the same, and the fingerprint of an equivalence run does not cover the counts (D-027).

## Evidence

- `tests/core/test_join_unmatched.py`: a Chinook copy whose records read no row gives `not measured` on both sides in the table, in `fact lookup` and in a release without `evidence/`; a record that read no row of one side leaves the count of the other; a record without `target_rows` shows a count above 0 and no count of 0; the committed tables of the three examples agree with their evidence.
- `tests/equivalence/test_dropped_reference.py`: the check gives the same items as before.
- Maintainer decision, 2026-12-22: show `not measured`.
