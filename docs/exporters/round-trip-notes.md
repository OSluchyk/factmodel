# Exporters: round-trip notes

`fact export --target <ossie|dbt> --layer <id> --out <dir>` writes a layer for another tool and `EXPORT_NOTES.md`, the list of what the target cannot hold. Nothing is dropped silently. This page lists those limits for each target, and what each export was checked against.

## dbt (MetricFlow semantic models and metrics)

Pinned to dbt-core 1.12.6 with dbt-duckdb 1.11.1 (dev dependencies). The tests run `dbt parse` on a throwaway project holding the export, stub models and a time spine. Tracking and the version check are off.

| Layer part | In dbt | Notes |
| --- | --- | --- |
| Entity | A semantic model on `ref('<entity id>')` with a primary entity on the key (fields joined with `||` for a composite key) | The project must provide the models and a MetricFlow time spine. A key the model says repeats (`keys.expected.duplicate_keys`) is a foreign entity, and the semantic model then names a `primary_entity`. |
| `current_row_rule` of an entity | A dbt model `<entity>_current.sql` with the rows the rule keeps, which the semantic model reads, and the rule in `config.meta` (D-061). No such model where the layer applies no rule: a join picks the rows (`rows: picked_by_join`), or every version is read (`rows: all_versions`, D-063) | Note: add the file to the project. A rule with no sure form in dbt (it does not read as a condition, needs several rows, reads a table that is no entity) leaves the entity out with its joins and measures. The note says why and what to do, and `fact export` prints it on the error output. |
| An entity in a role (`role`, D-063) | A semantic model with the name of the role, over a dbt model `<role>.sql` that the export writes: the rows of the current-row rule, or every row where the role applies none. `config.meta` holds `factmodel_role_of` | Note: add the file to the project. Each role has a file of its own, because dbt allows one semantic model for a dbt model. |
| An entity whose rows a join picks (`rows: picked_by_join`, D-053), with a role or without | A semantic model over every row, when the join compares one field with one field, such as the key of the version stored in the other table. For any other join, such as one by a range of dates, a dbt model that makes the join (D-069): `<role>.sql`, or `<entity>_at_<other entity>.sql`, with a row for each row of the other entity that finds one, and the key of that row in `key_of_<other entity>`. The two semantic models join by that key | Note: add the file to the project. The key is primary only where the `fan_out` probe of the join has a result in range, and foreign until then, so MetricFlow refuses a query that reads the entity through the join; the note names the probe. The entity is left out with its joins, measures and concepts when no join of the layer picks its rows or several do, and when the join does not promise one row, or comes from an entity that is not exported, has no key that names a row or stands in another source; `fact export` prints that on the error output. The dbt model reads the other entity once more: make it a table where that costs too much. A period of validity in MetricFlow is no substitute: it finds the version by the time of the metric, which is another day than that of the join when the metric is of another table or has another time field. A measure whose grain is such an entity is not exported: a metric reads every row of its table, not each version once. |
| Join (relationship key) | Two entities of one name: foreign on the many side; on the other side the primary entity of the key, or a unique entity `<entity>_<field>` on another field that `keys.unique` declares | Single-field equality joins only, but for the one that picks the rows of an entity (above). In a layer with roles a join may also repeat conditions of the current-row rule of an end, which the dbt model of that end holds already. A note for each join left out: an expression join, a self-join, a join to an entity outside the layer, a second join to the same key by another field. |
| Join to a column the model knows to repeat: `many_to_many` (QCEW `area_titles.area_fips`), `expected.repeated_rows`, a `fan_out` or `current_row_ties` result out of range, or the key of a thing in a table with several rows for one (`keys.versions`, or a `current_row_rule` with no `versions`) | A foreign entity on both sides, with the reason in its `description` (D-058) | Note: MetricFlow groups by the column itself and refuses a query that reads another field of that table; for that, model a table with one row per value. The key of a thing is unique where the layer reads the table by its rule and `fact status` calls the rule `measured` (D-061). Another key of `keys.unique` in such a table is unique there too, or where the `fan_out` probe of a join to it is measured. With several keys in `keys.unique`, state `keys.version_of`. |
| Join to a field that no key of the entity declares | A foreign entity `<entity>_<field>` on both sides | Note: MetricFlow groups by the field itself and refuses a query that reads another field of that table; for that, add the field to `keys.unique` once a measurement shows that it holds no value twice. |
| Join of `unknown` cardinality | A foreign entity `<entity>_<field>_unknown` on both sides | Note: the model does not say that the column holds a value once. |
| Concept with a predicate | A categorical dimension per field it reads, and a metric `filter` (`{{ Dimension('<entity>__<field>') }}`) when the concept is a default filter of the entity | Applied to every metric whose measure does not include suppressed cells. Several default filters are joined with `AND`, each in parentheses. |
| Required concept with no fixed value (QCEW `level`) | Nothing | Note: the query must set it. |
| Name of a field that is also an entity, a measure or another dimension of the file, or that dbt does not allow (`day`, `year`, one letter) | The dimension `<entity>_<field>` | Note: which name was changed, and why. A measure that has the name of an entity becomes `measure_<id>`; its metric keeps the name. An entity or a metric with a name dbt does not allow becomes `entity_<id>` or `metric_<id>`. |
| Distinct rule (QCEW `distinct_areas`) | Nothing | Note: no MetricFlow form. |
| Value vocabulary | Nothing | Note: kept only in the meaning. |
| Measure (`sum`, `count`, `count_distinct`, `avg`, `min`, `max`) | A measure and a simple metric | `config.meta` carries `factmodel_suppressed` and the measure's hazards. |
| Formula: aggregation `none` over aggregates (QCEW `avg_weekly_wage`) | A derived metric over the metrics of the measures that give those aggregates | Each aggregate must be a measure of the entity of the formula's grain, with the same `suppressed` where a default filter applies. A formula that reads another entity is not exported: it is computed over the joined rows, and a metric of the other entity reads that table alone, also the rows that meet no row of the grain or several. Bring the field into the table of the grain and write the formula over it. A formula with an aggregate that no measure gives, a `FILTER`, a window or a column outside the aggregates is not exported either. The note says which it is and what to write instead: `COUNT(*)` names no field, so count a field of the key; write the condition of a `FILTER` inside the aggregate; leave a window to the query that reads the metric. |
| Value read at its grain: aggregation `none` and no aggregate (QCEW `annual_employment`) | Nothing | Note: no MetricFlow measure. |
| Time field that is not a date (QCEW `qtr`, `year`) | A time dimension on the field | Note: MetricFlow needs an expression that yields a date. |
| Evidence status, layer status, physical name | `config.meta` of the semantic model | |

## Apache Ossie (formerly Open Semantic Interchange)

Two versions of the core specification are pinned, each read once on 2026-10-27. Neither publishes a JSON Schema, so the tests are structural: every key the export writes is one the document names, every name a key refers to resolves, and every expression parses in its dialect.

| | 0.1.1 (default) | 0.2.0.dev0 (`--spec-version 0.2.0.dev0`) |
| --- | --- | --- |
| Document | https://github.com/apache/ossie/blob/osi-0.1.1-rc1/core-spec/spec.md, the released version (tag `osi-0.1.1-rc1`), read 2026-10-27 | https://github.com/apache/ossie/blob/a498fce5455dcc209605cdbb30b21e47068ff15e/core-spec/spec.md, a draft on `main` at commit `a498fce` (the last change to the file before 2026-10-27), read 2026-10-27 |
| Model | A `semantic_model` list holding one model; no `version` key | One model at the root, with `version: 0.2.0.dev0` |
| Keys and relationship columns | Name source columns | Name dataset fields |
| Field type | No key; not written | `datatype`, when the engine type maps to the document's enumeration |
| Dialects | A closed enumeration: `SNOWFLAKE` and `DATABRICKS` for those engines; every other engine is written once as neutral `ANSI_SQL` | Free-form: sqlglot names, one per source dialect; `OSSIE_SQL_2026`, the only dialect the document defines, is not written |
| `custom_extensions` | Vendor names are a closed enumeration: vendor `COMMON`, the framework's keys under `factmodel` in the JSON | Vendor `factmodel` |

Fields are written as the entity's columns, so a field name equals its column name and both versions resolve. Expressions in `ANSI_SQL` are sqlglot's neutral SQL, which is not checked against any one engine.

| Layer part | In Ossie | Notes |
| --- | --- | --- |
| Entity | A dataset: physical name as `source`, primary key, grain as `description`, every field | |
| An entity in a role (`role`, D-063) | A dataset with the name of the role and the table of the entity as `source`; `role_of` in `custom_extensions`; the rows it stands for in `ai_context.instructions` | Note per role whose rows are not every row: a dataset has no filter, so a tool that does not read the text or the extension reads the whole table. |
| Field | A field: `expression.dialects` with the source column, meaning as `description`; `datatype` in 0.2.0.dev0 only | A nested path becomes one name with `__` in place of the dot. |
| Field a concept reads, or a measure's time field | `dimension.is_time` false or true | |
| Join (relationship key), equality, to a one side, both entities in the layer | A relationship: `from` is the many side, `to` the one side; the meaning is `ai_context` | A `one_to_many` key is written from its target. |
| Join that is an expression, `many_to_many` or `unknown`, one that states source rows known to meet more than one target row (D-056), or to an entity outside the layer (QCEW `qtrly.to-area`, `annual.to-area`) | Text in `ai_context.instructions` | Note per join. Ossie's `to_columns` must be a key of the `to` dataset. |
| Measure | A model-level metric: aggregation and expression with `dataset.field` references; meaning as `description` | |
| Measure with suppressed-cell handling (every QCEW measure) | `custom_extensions` of the metric | Ossie metrics have no filter. |
| Measure with aggregation `none` and no aggregate (QCEW `annual_employment`) | A metric whose expression is the field | Note: read at its grain. |
| Required concepts, hazards, evidence status | Text in `ai_context.instructions`, and JSON in `custom_extensions` on the model, each dataset and each metric | Neither document names a key for them. |
| Concept with no required flag, value vocabulary, values table | Nothing beyond the field's `dimension` | |

The framework's keys in `custom_extensions`: on the model `layer_status`, `consumer`, `required_concepts`, `hazards`; on a dataset `evidence_status`, `current_row_rule`, `default_filters`, and `rows` with a null rule for an entity whose rows a join picks (`picked_by_join`, D-053) or of which every version is read (`all_versions`, D-063), and `role_of` with the entity id for a role; on a metric `aggregation`, `grain`, and `suppressed` and `hazards` when set.

When Ossie releases 0.2.0 or publishes a JSON Schema, a new pin needs one read of that document.
