# D-061 The dbt export applies the current-row rule of a layer, or leaves the entity out

Date: 2026-12-24 · Status: accepted
Platform that forced it: a table with soft-deleted rows and one with a row per version (DuckDB, small tables)

## Context

A layer lists the current-row rule of each entity it reads, and a consumer must apply it (`spec/SPEC.md`, D-019). The dbt export wrote neither the rule nor a note (#208). MetricFlow then counted what the rule leaves out:

- On a table of order lines with the rule `deleted_at IS NULL`, a metric gave 110 units where 10 were sold.
- On a table with a row per version, a metric read by the name of the thing gave 15 for 10. D-058 writes the key of the thing as `foreign`, and without `keys.version_of` it takes the first key of `keys.unique` for that key. With a surrogate key listed first, the business key was `unique`. The same two keys in the other order gave no such number.

A semantic model of MetricFlow has no place for a condition on its rows. Three ways were open:

- **A dbt model beside the YAML** that holds the rows of the rule, and the semantic model reads it.
- **A filter on each metric.** It is right for the entity of the measure. For a joined entity it filters after the join, so it also drops the rows that meet no row of the entity: a genre that has only an ended version took 7 of 17 units with it, from the total too.
- **A note only.** The number stays wrong until someone reads the note.

## Decision

1. **An export keeps the meaning the layer declares, or says that it does not translate it.** Discovery may be probabilistic; validation enforces the declared contract. This becomes principle 10 of `spec/SPEC.md`.
2. **The rule is applied to the table, before any join and any aggregation.** For each entity that the layer reads by a current-row rule the export writes `<entity>_current.sql`: `select *` from the dbt model of the entity, `where` the rule. The semantic model reads this new model. The model of the entity itself is not touched, and when the FactModel model has an entity `<entity>_current` the name goes on (`<entity>_current_rows`). An entity with no rule is read as before, and so is one whose rows a join picks (`rows: picked_by_join`, D-053).
3. **The rule is copied as it is written**, in the SQL of the source. When it writes a column with the entity (`order_items.deleted_at`), the entity is the alias of the table. A table that a subquery of the rule reads, as in `load_date = (SELECT MAX(load_date) FROM ...)`, becomes the dbt model of its entity.
4. **A rule with no sure form in dbt leaves its entity out**, with its joins and measures, and `EXPORT_NOTES.md` says so and why. The rest of the layer is exported, since no number in it reads that entity. This holds for a rule that does not read as a condition, names no column, needs several rows (a window function or an aggregate outside a subquery), has a parameter, reads a column of another entity or a table that is no entity of the same source, or holds braces that dbt reads as Jinja.
5. **A filter does not prove that a key holds a value once:** two versions of one thing may both be open. In a table that holds several rows for one thing (D-058, item 2), the key of the thing is `unique` only when `fact status` calls the rule `measured`: the `current_row_ties` probe has a confirmed result in range, on rows it read and on data the model counts. The result counts only when the model holds the probe as `fact probe generate` writes it now, and only for the rule the layer states: an older probe may have read another key, and a layer may state another rule than its entity. This measurement speaks of the rows the export reads, so it also outweighs what is known about the whole table: `many_to_many`, `expected.repeated_rows`, a `fan_out` result out of range. Otherwise the key is `foreign`, and the note names the probe. It is `foreign` too wherever that probe is out of range, whatever `keys.versions` says. With several keys in `keys.unique` and no `version_of` this holds for each of them, since the result does not say which one it read.
6. **The order of `keys.unique` says nothing.** The key of the thing is `keys.version_of`, or the only key of `keys.unique`. Where `keys.unique` has several keys and `version_of` is absent, none of them but the primary key is `unique`, measured or not, because the probe reads the first of them. The note asks for `version_of`.
7. **The export says what it did.** `EXPORT_NOTES.md` names each new model to add to the project, and the semantic model carries the rule in `config.meta` (`factmodel_current_row_rule`).

Items 5 and 6 replace, in item 2 of D-058, the last way in which a field repeats (the key of the thing). The rest of D-058 stands.

## Consequences

- A metric over an entity with a rule changes its value: it no longer counts the rows the rule leaves out.
- A grouping by a field of a table with versions works once the rule is measured; MetricFlow refused it. A row that meets no current version stays in the total, with no name.
- A table with versions and several unique keys needs `keys.version_of` for such a grouping. A join to its surrogate key is `foreign` until then too.
- The dbt project gets one more model for each entity with a rule. It is a view unless the project says otherwise.
- A layer without a rule exports the same file as before, unless it reads a table with versions and several unique keys. The three examples do not change.
- `fact export` ends with success when an entity is left out, as for any other part the target does not hold. The notes name it.

## Evidence

- Owner decision, 2026-12-24, for the first of the three ways, with items 1, 2, 4 and 6 and the first sentence of item 5 as requirements.
- MetricFlow 0.214.0 in DuckDB, on the files the export writes for copies of the Chinook layer over small tables, by time, by the code and by the name of the genre:
  - a genre with two versions and 10 units, `unique` listing the surrogate key first: 15 by the name before; with `version_of` and the rule measured 10 in every grouping, in both orders of `unique`; without `version_of` 10 by time and by the code and the name refused, in both orders;
  - a deleted line of 100 units beside lines of 10, with one row per genre: 110 before, 10 in every grouping now;
  - a genre that has an ended version only: its 7 units stay, 17 of 17, with the rule written bare and with the entity, also for a `many_to_many` join once the rule is measured;
  - a rule that leaves two open versions, with its probe out of range or not run: 10 of 10 and 17 of 17 by the code, the name refused.
- MetricFlow is no dependency of the project, so the tests do not run it.
- `tests/export/test_dbt_rules.py`: the files, types and notes for each item; the exports go through `dbt parse`.
