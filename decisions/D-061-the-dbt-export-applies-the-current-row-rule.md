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

1. **An export keeps the meaning the layer declares, or says that it does not translate it.** Discovery may be probabilistic; validation enforces the declared contract. This is principle 10 of `spec/SPEC.md`.
2. **The rule is applied to the table, before any join and any aggregation.** For each entity that the layer reads by a current-row rule the export writes `<entity>_current.sql`: `select *` from the dbt model of the entity, `where` the rule. The semantic model reads this new model. The model of the entity itself is not touched, and when the FactModel model has an entity `<entity>_current` the name goes on (`<entity>_current_rows`). An entity with no rule is read as before, and so is one whose rows a join picks (`rows: picked_by_join`, D-053).
3. **The rule is copied as it is written**, in the SQL of the source. When it writes a column with the entity or with its table (`order_items.deleted_at`), that name is the alias of the table. Only the name of a table that a subquery of the rule reads changes, as in `load_date = (SELECT MAX(load_date) FROM ...)`: it becomes the dbt model of its entity, and the name stays as its alias when the rule gives it none. A dbt model goes by the ID of its entity: without the alias, `(SELECT MAX(valid_from) FROM dim_genre WHERE gid = genre.gid)` would compare `gid` with itself, since the model of `dim_genre` is `genre`. What stands beside the name, such as a join in brackets, a sample or a point in time, stays.
4. **A rule with no sure form in dbt leaves its entity out**, with its joins and measures. `EXPORT_NOTES.md` says so, why, and what to do: write the rule as an SQL condition on one row, or model a view that holds the current rows. `fact export` prints the same line on the error output. The rest of the layer is exported, since no number in it reads that entity. This holds for a rule that does not read as a condition, names no column, needs several rows (a window function or an aggregate outside a subquery), has a parameter, reads a column of another entity or a table that is no entity of the same source, gives the name of such a table to a `WITH` of its own, reads a column of a table that stands beside its subquery (engines differ on whether that is seen), reads a table with no alias where the SQL has no sure place for one, or holds braces that dbt reads as Jinja.
5. **A filter does not prove that a key holds a value once:** two versions of one thing may both be open. In a table that holds several rows for one thing (D-058, item 2), the key of the thing is `unique` only when `fact status` calls the rule `measured`: the `current_row_ties` probe has a confirmed result in range, on rows it read and on data the model counts. The result counts only when the model holds the probe as `fact probe generate` writes it now, and only for the rule the layer states: an older probe may have read another key, and a layer may state another rule than its entity. This measurement speaks of the rows the export reads, so it also outweighs what is known about the whole table: `many_to_many`, `expected.repeated_rows`, a `fan_out` result out of range. Otherwise the key is `foreign`, and the note names the probe. It is `foreign` too wherever that probe is out of range, whatever `keys.versions` says.
6. **Another key of `keys.unique` is in the same doubt.** It may be a key of the row, such as a surrogate key, or a second key of the thing, which every version repeats, and the model does not say which. It is `unique` when the rule is measured, or when the `fan_out` probe of a join to it is, which counts its values in the whole table. It stays `foreign` while the `current_row_ties` probe is out of range. This does not hold for the primary key, which `key_duplicates` tests on the whole table, nor for an entity whose rows a join picks, where the layer says that the join finds one row (D-053).
7. **The order of `keys.unique` says nothing.** The key of the thing is `keys.version_of`, or the only key of `keys.unique`. Where `keys.unique` has several keys and `version_of` is absent, none of them but the primary key is `unique`, measured or not, because the probe reads the first of them and the model does not say which one names the thing. The note asks for `version_of`.
8. **The export says what it did.** `EXPORT_NOTES.md` names each new model to add to the project, and the semantic model carries the rule in `config.meta` (`factmodel_current_row_rule`).

Items 5 to 7 replace, in item 2 of D-058, the last way in which a field repeats (the key of the thing). The rest of D-058 stands.

## Consequences

- A metric over an entity with a rule changes its value: it no longer counts the rows the rule leaves out.
- A grouping by a field of a table with versions works once the rule is measured; MetricFlow refused it. A row that meets no current version stays in the total, with no name.
- A table with versions and several unique keys needs `keys.version_of` for such a grouping. A join to its surrogate key is `foreign` until then too, and after it until the rule or the join is measured.
- The dbt project gets one more model for each entity with a rule. It is a view unless the project says otherwise.
- A layer without a rule exports the same file as before, unless it reads a table with versions by a key of `keys.unique` that is not the key of the thing. The three examples do not change.
- `fact export` ends with success when an entity is left out, as for any other part the target does not hold. The notes name it.

## Evidence

- Owner decision, 2026-12-24, for the first of the three ways, with items 1, 2, 4 and 7 and the first sentence of item 5 as requirements.
- MetricFlow 0.214.0 in DuckDB, on the files the export writes for copies of the Chinook layer over small tables, by time, by the code and by the name of the genre:
  - a genre with two versions and 10 units, `unique` listing the surrogate key first: 15 by the name before; with `version_of` and the rule measured 10 in every grouping, in both orders of `unique`; without `version_of` 10 by time and by the code and the name refused, in both orders;
  - a deleted line of 100 units beside lines of 10, with one row per genre: 110 before, 10 in every grouping now;
  - a genre that has an ended version only: its 7 units stay, 17 of 17, with the rule written bare and with the entity, also for a `many_to_many` join once the rule is measured;
  - a rule that leaves two open versions, with its probe out of range or not run: 10 of 10 and 17 of 17 by the code, the name refused;
  - the same two versions met by a second key of the genre, with `version_of` stated: 20 by the name before (a closed version counts too), refused now with the `current_row_ties` probe not run or out of range, and 10 with one open version and the rule measured.
- MetricFlow is no dependency of the project, so the tests do not run it.
- 5,610 rules made at random, with subqueries, joins, `WITH` and tables named by schema, quotes or alias, on DuckDB and PostgreSQL 16: the condition of the export keeps the rows the rule keeps in the source, each time.
- `tests/export/test_dbt_rules.py`: the files, types and notes for each item; the exports go through `dbt parse`, and the rows of rules with subqueries are compared in SQLite.
