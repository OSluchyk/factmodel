# D-057 A key, a join and an anchor name a field with one value per row

Date: 2026-12-24 · Status: accepted
Platform that forced it: BigQuery (an array of records)

## Context

A field that is an array carries `repeated: true`, and a field of a record inside that array is named by its path (`items.sku`). The gate looked up whether such a field exists and nothing more. So a model could name one as a key, as an end of a join, as the anchor field, as `first_period` or as `discriminator`, and `gate: pass` followed.

`fact probe generate` then read the path as if the array were one record:

```sql
SELECT `t`.`items`.`sku` FROM `analytics`.`web_events` AS `t` ... GROUP BY `t`.`items`.`sku`
```

DuckDB refuses it (`Cannot extract field 'sku' from expression "items" because it is not a struct`), and so does BigQuery by its documentation. No wrong count was recorded, but the model stated a key or a join that no probe can measure, and nothing said so before the run. An array compared with one value (`web_events.tags = users.id`) is refused by DuckDB and PostgreSQL the same way.

The statement itself has no plain meaning either: a row holds many values of such a field, or none, so "one row per key" and "the target row of this row" do not say which value is meant.

One form does run. An expression join (D-017) may ask with a function whether the array holds a value: `ARRAY_CONTAINS(web_events.tags, users.id)`. Its `join_match` and `fan_out` probes count right on DuckDB and PostgreSQL.

Three ways were open: refuse the field in the gate; pass it with a warning; write probes that unnest the array.

## Decision

1. These places name a field that holds one value per row: `keys.primary`, each key of `keys.unique`, `keys.version_of`, both ends of a relationship's `join` (each join of a target set), `anchor_reference.field`, and `first_period` and `discriminator` of a relationship.
2. A field with `repeated: true`, and a field whose path goes through one, does not hold one value per row. In these places it is a `repeated_field` finding of the `references` stage, a new code. The message names the field and the array, and the fix says what to write: an entity of its own for the elements, on a view or table with one row per element.
3. One exception: in an expression join a field with `repeated: true` may be an argument of a function (`ARRAY_CONTAINS(web_events.tags, users.id)`, `ARRAY_LENGTH(web_events.tags) > 0`). The function reads the array as an array. The same field read in the same join without a function is a finding; `CASE` is no function.
4. This narrows D-050, item 1 (a key names a field by its name or its path) and item 4 (a top-level field is named as before), and D-017 (an expression join may read any field of the two ends). The rest of both stands: a path through a record that is not an array is a field like any other.

## Consequences

- A model that names such a field in one of these places passed the gate and now fails it. A top-level array as a key fails too, though PostgreSQL and DuckDB can group by one. Where the platform has no table or view with a row per element, the model cannot state a key or an equality join on the elements.
- `fact probe generate` does not read the findings of the gate. Run on a model that fails, it still writes the probes of such a field, and the engine refuses them; `fact check` now says so before the run.
- The gate knows an array by `repeated: true` alone. A path whose parent the entity does not list, or lists without `repeated`, passes as before.
- The gate does not know what a function takes. A function that reads one value, called on an array, passes and its probe fails on the engine. So does an operator that the parser reads as a function: `RLIKE`, `->`, `->>`, `#>`, `?`, `COLLATE` and `::`.
- Reading one element by its position (`web_events.tags[0]`), a test for null (`web_events.tags IS NOT NULL`) and `= ANY(web_events.tags)` are no function call and are findings. `ARRAY_CONTAINS` says the last one.
- Not changed: the fields a layer names (concepts, measures, grain) and a field with `values`.
- No example and no hard case names such a field. No schema change and no key.

## Evidence

- Owner decisions, 2026-12-24: refuse it in the gate, in all these places; leave the join that reads the array with a function.
- `tests/model/test_an_array_is_not_one_value.py`: each place with a path through an array, a path through an array inside a record, and the array itself; a path through a plain record passes in each; the two ends of a join, a target set, and expression joins with and without a function.
- `tests/probes/test_a_join_that_reads_an_array.py`: the probes of an `ARRAY_CONTAINS` join run on DuckDB and PostgreSQL and give the counts known by construction.
