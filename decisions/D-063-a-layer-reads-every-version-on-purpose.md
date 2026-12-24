# D-063 A layer may read every version of an entity, and what a role adds

Date: 2026-12-24 · Status: accepted
Platform that forced it: a generated health care warehouse (22 tables, DuckDB) and Chinook

## Context

A table of versions is read in three ways. "Persons now" needs the open version of each person. "Billed amount by the state on the day of the visit" needs the version of that day. "Versions kept" and "persons the table has ever held" need every version. D-053 gives a layer the first two, `rows: current_row_rule` and `rows: picked_by_join`. For the third there is no value:

| The layer says of `person` | The gate | The layer |
| --- | --- | --- |
| the entity's rule, copied | passes | untrue: its queries must not apply the rule it lists |
| no rule (`null`) | fails with `current_row_rule` | - |
| `rows: picked_by_join`, with no join | fails with `rows_not_picked` | - |

D-062 makes the gap matter. It stops a reference that reads the entity without the join that picks its rows, and names one way out: a second entity file over the same table, with its fields, evidence and probes kept twice.

D-053 also decided roles (items 4 to 11), which are not built. Its item 8 fails a role that no join of the layer reaches. With a role that reads every version that is wrong: a measure counts the versions of `person_version`, and no join leads to it.

The ways were: the value alone; the value first and roles after it; all of it in one change. The value stands without a role, and it renames a value that no release holds yet.

## Decision

**What picks the rows (built first).**

1. The vocabulary block `layer_rows` holds three values. `rows` on an item of a layer's `entities` says which rows of the entity the layer reads:

   | Value | The layer reads | `current_row_rule` of the item | A consumer |
   | --- | --- | --- | --- |
   | `current`, or no `rows` | the rows the current-row rule leaves | the entity's, copied | applies the rule |
   | `picked_by_join` | the row the one join of the layer finds (D-053) | `null` | reads the entity through that join |
   | `all_versions` | every row of the table | `null` | applies no current-row rule |

2. `current` replaces `current_row_rule` as the name of the first value. The meaning is the same. The old name repeated the key beside it, no released version reads it, and it is not kept as a second name.
3. `all_versions` is for an entity that has a current-row rule or whose `keys.versions` is `per_change` or `per_snapshot`, and that the layer lists once. For any other the gate fails with `rows_not_versions`: every row of such a table is a thing, and the value says nothing. The `current_row_rule` of the item must be `null` (code `current_row_rule`).
4. A measure whose grain is an entity read with `all_versions` names a version in its grain: `grain.fields` holds every field of `keys.primary`, or of one key of `keys.unique`. Otherwise the gate fails with `version_grain`. A grain of `person_id` names a person, and the measure runs over versions. An entity that declares no key cannot be the grain of such a measure. A grain takes the name of a field and no path (D-050), so a key that holds a nested field cannot be written there. Where each declared key does, no grain could pass: the gate does not ask, and a `not checked` line says so.
5. The joins of the layer to such an entity are not limited. A join by the identifier alone finds every version and repeats the fact, and D-060 asks the layer for an answer. A `default_filters` of the item applies as on any other.
6. Items 3 and 4 hold for every layer, `draft` too, as the checks of D-053 do. `fact status` names each entity of which a layer reads every version. The Ossie export writes `rows` and a null rule, and the dbt export reads the table of the entity with no filter: the rule of D-061 is not applied, and the key of the thing is `foreign` there even when the rule is measured, because every version is read.

**Roles (built after it).** Items 4 to 7 and 9 to 11 of D-053 stand. These rules join them:

7. A role that no join of the layer reaches is allowed. This replaces that part of item 8 of D-053; its other parts stand. `picked_by_join` still needs its join, and D-023 still asks a `reviewed` layer for an item that uses the role or a reason.
8. A role is a plain SQL name: a lower-case letter, then lower-case letters, digits and `_`. It is the alias of its table in every query, and an alias with a hyphen needs quotes. Two items may name one entity only when each has a role of its own.
9. When a layer lists an entity more than once, a table of that entity in a reference carries a role as its alias. A reference whose alias names no role does not say which rows it means, and the item is an `error` (code `unknown_role`). When the layer lists the entity once, the alias is free, as before.
10. A reference that reads a role with `rows: current` applies the rule. With no condition on a field of the rule the item is an `error`; with a condition written in another form it is unverified, as in D-062. This holds for an item that has a role. What a reference owes to the rule of an item with no role is not decided here.
11. A relationship may stand in a layer once for each role of its source entity.
12. Until the exports are built, both refuse a layer that has a role, and say so. Built, the Ossie export writes a dataset for each role, and the dbt export a model for each role that holds its rule. A role picked by a join is exported to dbt when the join is one MetricFlow can make, by equality or by an identifier and a period, and refused otherwise.

**What this replaces.** In D-053: the names of the values in item 1, and the part of item 8 named above. In D-062: item 6, by which an entity with a current-row rule is not read whole in any layer. A second entity file over the table is no longer needed for it and stays allowed. The rest of both records stands.

## Consequences

- Schemas stay 2.6.0, which no release holds: `all_versions` and `current` are values of a block that is new in it. Every 2.5.0 model file validates. A layer written against the unreleased `rows: current_row_rule` says `rows: current`, or leaves the key out.
- A layer with no `rows` reads, checks, runs and exports as before, and its accepted run stands.
- The way out of D-062 is one line in a layer of its own: `rows: all_versions`.
- The value can be written only to silence D-062. The files cannot show the intent. `fact status` names each such entity, and the grain of its measures must name a version.
- A declared key is an authored statement, and item 4 takes it as one. A primary key `[person_id]` on a table of versions, with its repeats stated in `keys.expected.duplicate_keys`, passes though it names a person.
- `all_versions` says which rows are read, not that the count is right. The visits of a person joined to every version are repeated, and D-060 speaks of that; one version joined to ten visits is ten rows, and D-064 asks about a measure that counts it at the grain of a visit.
- No check sees a consumer that applies the current-row rule to such an entity, or a reference that does. The comparison shows the first when an item of the corpus needs a closed version.
- An earlier version of the framework refuses a layer that uses `rows`.

## Evidence

- Three versions of two persons, SQLite, with the change of D-062: each row of the table under Context, and a second entity file over the table, which passes. 2026-12-24.
- The hard cases `layer-rows-all-versions`, `layer-rows-not-versions` and `layer-version-grain`.
- A prototype of the roles on the same data, SQLite: one `reviewed` layer with `person_at_visit`, `current_person` and `person_version` over `person`, 6 of 6 corpus items pass and the gate passes. One of them, the amount of visits whose person has moved since, needs two roles in one query. On Chinook, the title of the representative and of the manager, two roles of `employee`: 2 of 2 items pass.
- MetricFlow 0.214.0 on DuckDB, with files written by hand: a model for each role gives the true total in all 8 groupings tried, the state on the day by a period among them.
- Maintainer decision, 2026-12-24: three steps, the values first, then roles, then their exports.
