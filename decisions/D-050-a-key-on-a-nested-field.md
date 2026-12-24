# D-050 A key may name a nested field, by its path

Date: 2026-12-24 · Status: accepted
Platform that forced it: BigQuery (a key inside a STRUCT)

## Context

An entity names a nested field with `name` (its last segment) and `path` (the full dotted path), and every reader knows the field by its path: a join (`web_events.context.user_id = users.id`), `anchor_reference.field`, a field a layer names. Five places of an entity took a name without a dot only: `keys.primary`, each key of `keys.unique`, `keys.version_of`, and `first_period` and `discriminator` of a relationship.

So a key on a nested field could not be written. With `fields: [{name: user_id, path: context.user_id}]`:

| `keys.primary` | before |
| --- | --- |
| `- context.user_id` | refused by the schema: `'context.user_id' does not match '^[^\s.]+$'` |
| `- user_id` | passed the gate, and the `key_duplicates` probe read `t.user_id`, a column the table does not have |

In `keys.version_of` and `discriminator` the bare name was refused as well (`missing_field`), so those two had no spelling at all.

A key inside a nested value is unusual. Where a table has one, the model must be able to say so.

## Decision

1. `keys.primary`, each key of `keys.unique`, `keys.version_of`, and `first_period` and `discriminator` of a relationship name a field of the entity by its address: its `name`, or its `path` when it is nested. This is how `anchor_reference.field` and a join already name a field.
2. A nested field is named by its path in these places and by nothing else. Its bare `name` is not looked up: two nested fields of one entity may have the same last segment, and the probes need the path to read the column. A bare name that is the name of a nested field is a `missing_field` finding, and its message gives the path to write.
3. The probes read the path. `key_duplicates` and `current_row_ties` of a key that holds a path, and the probes of a self-reference whose `first_period` is a path, are written only for a dialect that reads nested paths (`dialect_nested_paths`); for any other dialect `fact probe generate` lists the fact as skipped, with the reason `nested field on this dialect`, as it does for a nested anchor field and a join on a nested field. A probe that is written carries `unsupported_on_dialect`.
4. Nothing else about a key changes: a top-level field is named as before.

## Consequences

- The schema of an entity takes a dotted path in the five places. A rule is relaxed and no model that fits the schema stops fitting it, so the schema version stays 2.5.0, which no release holds yet.
- A model that wrote the bare name of a nested field in `keys.primary`, in a key of `keys.unique` or in `first_period` passed the gate and now fails the `references` stage. The finding names the file, the line and the path to write. Its key probe read a column that is not there, so no result of it can have been right.
- An entity whose source is not read in a dialect with nested paths gets no key probe for a key on a nested field. Its key is then stated and not measured, and `fact probe generate` says so.
- `fact lookup` and the exports print the path where they printed the name.
- Not changed: an expression join cannot name a nested field (`<entity>.<field>` only), so a self-reference written as an expression cannot join on one; the equivalence trace knows a key in the SQL of a consumer by column name, so it does not see a GROUP BY on a nested key as one row per key; in a layer the grain fields of a measure and the field of a rollup take a name without a dot.
- The SQL for BigQuery is rendered and read, and was not run on BigQuery.

## Evidence

- `tests/model/test_fields_a_key_names.py`: the path passes in each of the five places, the bare name of a nested field is `missing_field` with the path in the message, a name that is no field fails.
- `tests/probes/test_key_on_a_nested_field.py`: the probes of a nested key for BigQuery read the path; for a dialect without nested paths the facts are listed as skipped.
- Maintainer decision, 2026-12-24: a key on a nested field is to be allowed.
