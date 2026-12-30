# D-077 A measure names a nested field of its grain by its path

Date: 2026-12-28 · Status: accepted
Platform that forced it: BigQuery (a key inside a STRUCT)

## Context

D-050 lets a key name a nested field by its path. The grain of a measure holds the key fields a result row is at (D-019), and it still took a name without a dot. So a measure over an entity whose key is `[ctx.user_id, ctx.since]` had no way to state its grain:

| `grain.fields` | `fact check` before |
| --- | --- |
| `[user_id, since]` | fails: the nested field of that name is written by its path, `ctx.user_id` |
| `[ctx.user_id, ctx.since]` | fails: `'ctx.user_id' does not match '^[^\s.]+$'` |
| `[area_title]`, which is no key | passes |

For an entity read with `rows: all_versions` the grain must name a version (D-063, item 4). Where each declared key held a nested field the gate did not ask, and printed a `not checked` line. Where only some did, the finding left the nested ones out.

Two ways were open: the grain takes a path, as the keys do; or the specification says that a grain names top-level fields only, and such a grain stays unstated and unchecked.

## Decision

1. `grain.fields` and `rollups[].field` of a measure name a field of the entity of the grain by its address: its `name`, or its `path` when it is nested. A path that is no field, and the bare name of a nested field, are `missing_field` findings of the stage `references`, as in a key (D-050, item 2). The field of a rollup stands in the grain under the same address (`bad_rollup` otherwise).
2. For an entity read with `rows: all_versions` the grain holds every field of one declared key, nested or not. `version_grain` names each declared key by its paths, and no `not checked` line stands for a nested one.
3. The `rollup` probe reads a path of the grain one segment at a time, in the hierarchy, in the other fields of the grain and in the keys of the parent, never as one quoted name that holds a dot. When the field of the rollup or another field of the grain is a path, the probe is written only for a dialect that reads nested paths (`dialect_nested_paths`), and carries `unsupported_on_dialect`. For any other dialect `fact probe generate` lists a hierarchy that would get a probe there as skipped, with the reason `nested field on this dialect` (a probe written by hand under the ID of the rollup is kept). A hierarchy that is found to be one that one grain field cannot stand for gets no probe on any dialect, whether its fields are nested or not: a probe that joins a row to itself measures nothing of the hierarchy (D-020).
4. A top-level field is named as before, also one that is no key in the grain of an entity that is not read with `all_versions`.

**What this replaces.** In D-063, the last two sentences of item 4: that a grain takes no path, so that a key which holds a nested field cannot be written there, and that the gate does not ask where each declared key does. In D-050, of the consequence "Not changed", the part about the grain fields of a measure and the field of a rollup. The rest of both records stands.

## Consequences

- The rule is relaxed in the layer schema 2.7.0, which no release holds, so no version moves. Every model file that validates against 2.6.0 or 2.5.0 validates.
- A layer written against the unreleased `rows: all_versions` that passed with the `not checked` line, because its grain is no key and each key is nested, now fails with `version_grain`. No released version has the check, so no model on a release is stopped.
- Not changed: `columns` of a `values_table` take a name without a dot. For rows written in the layer they are labels and have no path.
- Not changed: the gate does not refuse an array in a grain (D-057). A path through an array passes, as a top-level array does, though a key may not name it.
- Not changed: the predicate that marks a suppressed row is written into the probe as before. The probe does not read a path in it right.
- Not changed: an expression join cannot name a nested field, and the equivalence trace does not see a GROUP BY on a nested key as one row per key (D-050).
- The SQL for BigQuery is rendered and read, and was not run on BigQuery.

## Evidence

- `tests/gate/test_grain_on_a_nested_field.py`: a grain of the nested key and one of no key, a nested key beside a flat one, a path that is no field, the bare name of a nested field, `fact lookup --layer` and the Ossie export.
- `tests/probes/test_rollup_on_a_nested_field.py`: the probe for BigQuery holds no identifier with a dot; for DuckDB, SQLite and PostgreSQL the hierarchy is listed as skipped and the gate passes; a hierarchy that holds the parent code in a second nested field gets no probe.
- Owner decision, 2026-12-28: the grain takes the path, before the next release.
