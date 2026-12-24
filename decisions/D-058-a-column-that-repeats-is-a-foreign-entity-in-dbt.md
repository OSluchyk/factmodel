# D-058 A column known to repeat is a foreign entity in the dbt export

Date: 2026-12-24 · Status: accepted
Platform that forced it: QCEW

## Context

The dbt export wrote the target of every join as a `primary` entity on the key of its table, and read neither the cardinality nor which field the join compares. MetricFlow trusts the type: it joins to a `primary` or `unique` entity and does not look whether the column holds a value twice.

Two results were wrong and carried no note:

- **A column that repeats (#203).** The titles of QCEW areas list some codes twice, and the model says so: both joins to them are `many_to_many`, finding F-0001. With a dimension on the title, MetricFlow 0.214.0 returned double the employment of such an area. Without that dimension nothing is wrong yet, and the consumer adds it later in dbt.
- **A join to another field than the key (#204).** With the key of `genre` on its name, a join on `GenreId` was written as `track.GenreId` equal to `genre.Name`.

Item 6 of D-029 says that the dbt export needs no note, because MetricFlow does not take a join that would repeat a measure's rows. That holds only when the export gives the entity the type `foreign`.

Three ways were open for a column that repeats: write it as `foreign`; leave the join out; keep `primary` and add a note or a `unique` data test. Leaving it out loses the grouping by the code itself, which is right without a join. A data test fails in `dbt test` and does not stop a query.

## Decision

1. **A join is a pair of entities of one name.** The end whose rows meet at most one row of the other is `foreign`. The other end has a type by what the model says of the field the join compares there:
   - `primary`, on the key of the entity, under the name of the entity;
   - `unique`, on another field that is alone a key in `keys.unique`, under the name `<entity>_<field>`;
   - `foreign`, on a field the model says repeats, and on a field that no key declares.
   A name belongs to one field of the layer: a join, a field or a measure that has it already makes the next one longer (`_key`). MetricFlow joins by the name alone.
2. **A field repeats** when the model says so in one of these ways. Then it is `foreign` for every join of the layer that compares it.
   - a join of the layer to it is `many_to_many`, or states `expected.repeated_rows` (D-056);
   - the `fan_out` probe of a join to it is out of range, by the record that speaks for the probe as it is now (D-033, D-039);
   - it is the key and `keys.expected.duplicate_keys` (D-025) states duplicates;
   - it is the key of the thing in a table that holds several rows for one: `version_of`, or the first key of `keys.unique` where that is absent. The table does so by `keys.versions` (`per_change`, `per_snapshot`), or by a `current_row_rule` where `versions` is not stated. Such a key holds a value once only under the rule, and the export does not carry the rule. With `versions: none`, or when the key is also the primary key, which `key_duplicates` tests on the whole table, it is trusted.
   A to-one cardinality alone does not make a field `unique`: no key of the entity states it, and the probe that tests it may not have run.
3. **Only that field is `foreign`.** A true key of the same table stays `primary`, and joins to the key work as before.
4. **An `unknown` cardinality promises nothing.** The join is `foreign` at both ends under the name `<entity>_<field>_unknown`, and it takes nothing from other joins to the field.
5. **The export says that it is on purpose.** `EXPORT_NOTES.md` names the entity and the field, why it is `foreign` (the relationship with the findings about it that are not resolved, the stated number, the measured one, or that no key declares the field), what MetricFlow refuses, and what to do for a grouping by another field of the table: model a table with one row per value and join to it, or, where no key declares the field, add it to `keys.unique` once that is measured. Where only the current-row rule or the first unique key says that the field repeats, the note also names the key to state when it does not. The entity in the YAML carries the reason in its `description`, because MetricFlow's own message does not name it.
6. **A semantic model with no `primary` entity gets `primary_entity`**, the name of the entity; MetricFlow needs it to name the dimensions.
7. A `one_to_many` join is read from its target. A join of an entity to itself, a join to an entity outside the layer, and a second join of one entity to the same key by another field are left out, each with a note.

This replaces, in item 6 of D-029, the statement that the dbt export needs no note, and in item 9 of D-056, the statement that the dbt export reads no cardinality. The rest of both records stands.

## Consequences

- A metric grouped by the repeating field itself gives the same numbers as before. A query that reads another field of the repeating table through a measure is refused, where it returned repeated rows.
- A model whose joins all compare the primary key of the target, none of them repeating, exports the same file as before. The Chinook example does.
- Where a join compares another field than the key, the name of its entity in dbt changes from `<entity>` to `<entity>_<field>`. A saved query that used the old name read a wrong join. Until `keys.unique` holds the field, a grouping by another field of that table is refused.
- The export believes a declared key. A field of `keys.primary` or `keys.unique` that repeats in the data is `primary` or `unique` until the `fan_out` probe of the join is run and its result taken in. `key_duplicates` tests the primary key only, and the export does not read it.

## Evidence

- Owner decision, 2026-12-24, between the three ways above.
- MetricFlow 0.214.0 on the seeded QCEW rows in DuckDB, each exported simple metric by the area code, by the area title and, for the quarterly table, by the industry code, each compared with a direct query:
  - with both joins `many_to_many`, or with a stated number of repeated rows: every number right by the codes, every query by the title refused;
  - with a row number as the key of the titles and one table joined by it: right by the title through that key, refused through the repeating code;
  - with the key of the industry titles on their name and the join on their code, a key in `keys.unique`: every number right by the code and by the name, through the `unique` entity.
- MetricFlow 0.214.0 on small tables for the Chinook layer, with two rows of one `GenreId`: where no key declared the field and the entity was `unique` by the cardinality alone, 10 tracks bought came out as 15 by the name of the genre. As `foreign`, the number is right by the code and the query by the name is refused.
- MetricFlow is no dependency of the project, so the tests do not run it.
- `tests/export/test_dbt_joins.py`: the types, names and notes on edited copies of the two examples; the file of each new form goes through `dbt parse`.
