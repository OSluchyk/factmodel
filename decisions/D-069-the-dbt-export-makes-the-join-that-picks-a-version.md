# D-069 The dbt export makes the join that picks a version in a dbt model

Date: 2026-12-26 · Status: accepted
Platform that forced it: MetricFlow 0.214.0 on DuckDB, persons with a row per version, visits and invoice lines

## Context

A layer may read the version of a person that held on the day of a visit: `rows: picked_by_join`, and a join by the person and a range of dates (D-053). D-063, item 12, says how such a role goes to dbt: "by equality or by an identifier and a period". The first is built: a visit that stores the key of the version joins by it. The second was meant for `validity_params`, the form MetricFlow has for a table with a period of validity.

That form gives wrong numbers. MetricFlow looks the version up by the time of the metric, cut to the day. The layer says to look it up by the day of the visit. The units of the invoice lines, by the state the person lived in on the day of the visit, where a line has a date of its own:

| | MA | TX |
| --- | --- | --- |
| Right | 5 | 7 |
| With `validity_params` | 7 | 5 |

Nothing warns. The form is right only for a metric of the visits whose time is the day the join names, and it cannot say another condition: a number of the version, a bound that is part of the period, a filter.

The ways were: make the join in a dbt model; use `validity_params` where it is right and refuse the rest; leave such a role out for good.

## Decision

1. **The export writes a dbt model that makes the join.** It reads the entity the join comes from and the table of versions, joins them by the condition of the layer, and gives each row that the join finds with the key of the row that found it:

   ```sql
   select "visit"."id" as key_of_visit, "person_at_visit".*
   from {{ ref('visit') }} "visit"
   join {{ ref('person') }} "person_at_visit"
     on "visit"."person_id" = "person_at_visit"."person_id" AND ...
   ```

   The semantic model of the role reads it, and `key_of_visit` is its key. The visits join to it by their own key, one field with one field. The version is the same for each metric that reaches it, whatever the time of the metric.
2. **It holds for any condition** the join of a layer can have (D-017): a range, a number of the version, a comparison of several fields, a filter. A join of one field with one field goes on as it was, with no dbt model of its own but that of a role. An entity that says `rows: picked_by_join` and has no role is written the same way, and its dbt model is `<entity>_at_<other entity>`.
3. **The condition is written as the `fan_out` probe writes it**, in the dialect of the source and with each name quoted. The probe then speaks of the text that runs.
4. **The key counts as one only when it is measured.** `many_to_one` is a statement (D-058). Where two versions hold on one day, the join gives two rows for a visit, and a sum counts the visit twice. Where the key of the visits is not a key, two visits of one id each find the version of both, and a sum counts both twice. The `fan_out` probe does not see that: it counts the versions for one set of values of the visits. So the key is `primary` when `fact status` calls both `measured`, the `fan_out` of the join and the `key_duplicates` of the entity it comes from, by the probes as `fact probe generate` writes them now. Otherwise it is `foreign`, and the note names the probe that is missing. It is `foreign` too where the result of `fan_out` is out of range, or where the join states source rows known to meet several (`expected.repeated_rows`). MetricFlow then refuses the query. A result of the `current_row_ties` probe has no say here, because the layer does not apply the rule.
5. **A row that finds no version** has no row in the dbt model. It stays in the total and in the group with no name, as with a `LEFT JOIN`.
6. **A join from an entity that a join picks too** reads the rows picked for that one: the revision of a visit that a line finds, and the version of the person on the day of that revision. The key of the line is carried through both, so the `key_duplicates` of the lines and the `fan_out` of both joins are needed.
7. **What stays out**, with its joins, measures and concepts, and the reason in `EXPORT_NOTES.md` and on the error output: an entity that no join of the layer picks, or several do; a join whose cardinality does not promise one row; a join from an entity that is not exported, has no key or one that is stated or measured to repeat, or stands in another source; two entities that pick each other; a condition with braces that dbt reads as Jinja. A layer with a join to a set of targets is not exported at all, as before.
8. **What this replaces.** In item 12 of D-063, the words "when the join is one MetricFlow can make, by equality or by an identifier and a period, and refused otherwise". The rest of the record stands.

## Consequences

- A question about the version of the day has an answer in the dbt project, beside the current version and every version, from one layer.
- **It needs two measurements.** Until the `fan_out` of the join and the `key_duplicates` of the visits are taken in, the role is in the file and MetricFlow refuses a query that reads a field of it through the visits.
- A key of several fields is one text in the dbt model and in the join: each value cast to a text, a bar in it doubled, and `|,` between two values. So `a`, `b|c` and `a|b`, `c` stay two keys. The text of the primary entity of the visits, which has no such care, is as it was.
- **Limit: a row with no value in a field of its key.** It is no row by its key, and `key_duplicates` does not count it. The layer finds its version by the condition, and in dbt it goes to the group with no name.
- The warehouse reads the visits twice for such a question. The dbt model is a view unless the project says otherwise; a project with many visits can make it a table.
- The dbt model holds a row per visit, so a measure at the grain of the person would count a version once for each visit. Such a measure is not exported, as before.
- A change of the visits or of the versions after the measurement is not seen by the export. The probe is run again as any other.
- MetricFlow refuses a path of three joins, such as from a line over the visit and the person to the office of the person. That is a limit of its own, with an error.
- The Ossie export is as before: a dataset over the whole table, and the join as text.
- No key, no value and no schema version changes.

## Evidence

- Maintainer decision, 2026-12-26: the first of the three ways.
- The table under Context: MetricFlow 0.214.0 on DuckDB, files written by hand, 2026-12-25.
- 84 random layers in MetricFlow 0.214.0 on DuckDB against the SQL of the layer: nine forms of the condition, a key of several fields with bars in the values, a key that repeats, a path over two picked entities, versions that overlap, with a role and without. 1,084 answers, 0 wrong. No query was answered where a row would count twice, and none was refused for want of a path where both probes are measured. 25 queries were refused, each a path of three joins from a line to the office of a person.
- 9 more layers in which the key of the visits repeats and only `fan_out` is measured. With `fan_out` as the one condition MetricFlow answered 65 queries over the doubled rows. With both it refuses each.
- `tests/export/test_joined_versions.py` runs the exported text in SQLite against the SQL of the layer. MetricFlow is no dependency of the project, so the tests do not run it.
