# D-056 A join with rows known to meet more than one target row repeats its source

Date: 2026-12-24 · Status: accepted
Platform that forced it: DuckDB (a generated warehouse of 22 tables)

## Context

On that warehouse 90 of 545,432 visits find two versions of a person: the versions overlap by some days, and the reason is known. The relationship had two spellings, both poor. As `many_to_one` its `fan_out` probe (D-051) is out of range for ever. As `many_to_many` it is in no range at all, and the model does not say how rare the overlap is. D-025 answers the same need for source rows without a partner, with a number and a reason.

A bound alone would open a gap. D-029 reads the cardinality: across a `many_to_one` the rows of the source are not repeated. With the bound the probe is in range, the finding closes, and a sum of the visits over that join counts 90 of them twice while `fact status` lists nothing and the gate passes.

Three ways were open: the layer reads the bound as it reads `many_to_many`; the bound is for the probe alone; no bound, and such a join is written `many_to_many`.

## Decision

1. **The key.** A relationship may state `expected: {repeated_rows: <n>, reason: <text>}`, alone or beside `orphans_left`: the number of source rows known to meet more than one target row, at least 1. It is the bound of the `fan_out` probe, which then counts from the source. It is read on a `many_to_one` or `one_to_one` relationship; another cardinality promises no single target row. No rule of a layer reads it on a set of targets or on a self-reference, whatever the cardinality: D-029 does not evaluate those joins. `fact lookup` prints the number there too.
2. **What the cardinality means with it.** Each source row meets at most one target row, but for the stated ones. A reader that relies on "at most one" may not rely on it for this relationship.
3. **A layer.** Such a join repeats the rows of its source, as a `many_to_many` does, and those of its target as before. This adds to item 1 of D-029. So a `sum`, `count` or `avg` at the grain of the source, or of an entity that reaches the source through other joins, needs an answer of the layer: a concept with `distinct` on the entity whose rows multiply, marked `required: true`, or a hazard the measure names that applies to the join or to that entity. `fact status`, `fact lookup --layer` and the equivalence report show the pair with no answer until there is one. The size of the number plays no part.
4. **A reference.** One that aggregates such a measure over the join is an `error`, `the reference repeats rows`, and the gate code `repeated_reference` follows (D-029, items 3 and 4). The join is not counted when the query keeps the target to one row for each value the join holds it equal to, or per group, in the two forms D-029 reads. A target kept to one row per value that the join only compares by a range is still counted. A key of the target keeps it to one row only when the model does not say that the key repeats. It says so in two ways: the join with the stated rows holds every field of the key equal to a value of the source or to a constant, so the target rows of one source row share the key; or `keys.expected.duplicate_keys` (D-025) states duplicates of the primary key. A key the join does not hold in full, such as the row number of a version, still counts.
5. **Subject scope.** An admission by `unique_target` is refused on such a relationship (`non_unique_target`): two target rows may belong to two subjects.
6. **The Ossie export** keeps such a join as text in `ai_context`, with the number, as it keeps a `many_to_many`: the target columns are no key.
7. **A pair with no answer does not fail the gate**, for this join as for a `many_to_many`. Whether it should is the open question on answers in `spec/ROADMAP.md`, and what is decided there holds for this join too.
8. **The list of changes between two releases** puts a relationship that starts or stops to state the number under `same ID, other meaning`, as a change of its cardinality. Another number, or a change of `orphans_left`, stays under `other change`.
9. The label rules and the join table of a layer take the cardinality as written. The dbt export reads no cardinality, for any join, and so does not see the key.

## Consequences

- Schemas 2.6.0: one optional key. Nothing changes for a model that does not state it.
- A model that states it sees new pairs in `fact status` for its layers, and references that sum over the join become errors: the usual text of "visits by the state of the person on that day" is one. Such a reference picks one target row, makes the source rows distinct before the aggregate, or gets a finding on its item.
- An answer says that the layer states the repetition, not that a consumer removes it, as before.

## Evidence

- Owner decision, 2026-12-24, between the three ways above.
- The toy model of `tests/test_status_measurement.py` with 90 stated rows: no pair before, one pair with no answer now, as with `many_to_many`.
- Why a key is not taken at its word (item 4): two rows of one area code in the target, a join held on that code and 2 stated rows. `SUM(...) GROUP BY` the code returned 30 for 15, and the reference passed while the key was trusted; written `many_to_many` it was flagged.
- `tests/equivalence/test_rows_that_meet_more_than_one.py`: 15 query texts, each judged by SQLite on rows where two visits lie in two versions. The nine that repeat rows are flagged with the key and one of them without it; the six that are right are flagged in neither case.
  Nine more texts group by, or pick one row by, a key of the target that the join holds in full, holds in part or does not hold.
- `tests/vectors/scope/non-unique-target.yaml`; `tests/probes/test_bound_on_repeated_rows.py`.
