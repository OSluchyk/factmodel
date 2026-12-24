# D-053 A role in a layer, and an entity whose rows the join picks

Date: 2026-12-24 · Status: accepted
Platform that forced it: a generated health care warehouse (22 tables, DuckDB) and Chinook

## Context

Two rules of a layer keep a right layer from being written.

**The rule is copied and always applied.** An item of a layer's `entities` copies the entity's `current_row_rule`, the gate checks that it is equal (D-019), and a consumer applies it. `spec/VOCABULARY.md` says the rule "cannot pick the version as of a date". On the warehouse, a table of patient versions has the rule `valid_to IS NULL`, and a visit joins to it by its date. The layer that answers "billed amount by the state the patient lived in on the date of the visit" must list `valid_to IS NULL`; applied, the rule removes the version of 2019 that a visit of 2019 needs. The consumer of that layer left the rule out for such a join, so the layer file said one thing and the right query did another, and the gate passed. The same holds for a table of facts that stores the surrogate key of a version: the join picks the row, and the rule would drop every fact that points at an older version.

**An entity is reached once.** D-029 item 5 fails a layer in which a join reaches an entity the joins before it reach (`second_path`), because a field is named `<entity>.<field>` and cannot say which of two roles it means. On the warehouse a visit has three relationships to the table of providers (ordering, performing, billing); the layer could join one, and "the specialty of the billing provider" could not be stated. "The version on the date" and "the open version" of one patient table needed two layers, and a question that compares them could be asked of neither. On Chinook the representative of a customer and the manager the representative reports to are both `employee`.

The two rules are separate, and both act on one unit: an item of the layer's `entities`.

Other ways were open: only the first change; no change, with one layer per reading; a second entity file over the same table. The last keeps fields, evidence and probes twice, and D-002 already gives two relationships to one target their own keys in the physical model.

## Decision

1. **Rows the join picks.** An item of a layer's `entities` may say `rows`, vocabulary block `layer_rows`: `current_row_rule` (the default, as before) or `picked_by_join`. With `picked_by_join` the item's `current_row_rule` is `null`, and a consumer applies no current-row rule to it: the join that reaches it picks its rows, and a consumer reads the entity through that join only.
2. The gate allows `picked_by_join` only when the entity has a current-row rule and the item is the target of exactly one join of the layer, from another entity, whose cardinality is `many_to_one` or `one_to_one` (code `rows_not_picked`). A join with a set of targets is refused: no probe counts the rows it finds. So is an entity the layer lists twice, until a role tells the two items apart. The item's `current_row_rule` must be `null` (code `current_row_rule`). An item without `rows`, or with `rows: current_row_rule`, copies the entity's rule as before. A join that states source rows known to meet more than one target row (D-056) may pick the rows; it still repeats those source rows, so a measure at that grain needs an answer of the layer, as D-056 item 3 says.
3. `fact status` judges such an item by the `fan_out` and `join_match` of that join. The element `current row rule of <entity>` is not counted for it.
4. **A role.** An item of a layer's `entities` may carry `role`, a name the layer reads the entity by. Without it the role is the entity id. Two items may name one entity when their roles differ.
5. A join of a layer is a relationship key, as before, or `{join: <key>, from: <role>, to: <role>}`. `from` and `to` default to the ids of the source and the target entity.
6. A field of a concept, a measure, a grain, a predicate or an expression of a layer is named `<role>.<field>`. For an item without a role this is `<entity>.<field>`, as before.
7. `second_path` fails a layer when a join reaches a role the joins before it reach, or a role reaches itself. Two joins to one entity with no role fail as before. This narrows D-029 item 5.
8. The gate fails a role named twice in a layer, a role equal to the id of another entity of the model, a join that names a role no item has, and an item with a role that no join of the layer reaches.
9. Each role is an entity element and each join with a role a join element of the layer (D-023): each needs a passing corpus item or a reason. In the SQL of a corpus item a role is the alias of its table.
10. The fingerprint scheme stays 1 (D-027). A layer without a role has the same join table as before; a join with a role names the role in its source and target cells.
11. Hazards stay bound to entities and relationships, so every role of an entity inherits them. Probes stay per entity and per relationship: a role adds no probe.

Items 1 to 3 and items 4 to 11 are built apart, items 1 to 3 first. Until items 4 to 11 are built the schema refuses `role` and the object form of a join, `second_path` reads entities as D-029 says, and the version of a date and the current version of one entity stand in two layers.

## Consequences

- Items 1 to 3, schemas 2.6.0: the optional key `rows` of a layer entity and the vocabulary block `layer_rows`. Items 4 to 11: the optional key `role` and the object form of a layer join, in the schema version that builds them. Every 2.5.0 model file validates.
- No model file changes, and `fact migrate` has nothing to do. A layer that uses none of the new keys reads, checks and exports as before, and its accepted run stands.
- The sentence of D-019 "each with `current_row_rule` copied by reference (the gate checks it equals the entity's)" holds for an item whose rows the rule picks. `spec/SPEC.md` says a consumer applies the rule of every such item, not of every entity.
- A consumer that does not know `rows` and takes the rule from the layer finds `null` and applies none, which is what the layer states. One that takes the rule from the entity loses the past versions; the equivalence run of the layer shows it when a corpus item asks about one. A consumer that does not read `role` gives wrong SQL for a layer that has roles; the equivalence run of that layer shows it.
- An earlier version of the framework refuses a layer that uses a new key.
- A join by a range of dates is measured as giving at most one row only by its `fan_out` probe (D-051, D-054). A layer whose rows such a join picks rests on that probe. The gate reads the declared cardinality alone.
- The rule is left out whole. A part of it that leaves out deleted rows is left out too; a join that must not find them says so in its condition.
- Not checked: a query that reads the entity without the join, and a measure whose grain is that entity, read every version of it.
- The Ossie export writes `rows` and a null rule for such an entity, `fact lookup --layer` names the join that picks, and the list of changes between two releases puts a change of `rows` under `same ID, other meaning`.
- Open: what the dbt export writes for two roles of one entity; a role, or picked rows, reached through a target set.

## Evidence

- The warehouse model: a layer of visits by the patient version of the visit date listed `valid_to IS NULL` for the versions table, and its consumer left the rule out for the join by date. Setting the item's rule to `null` failed the gate with `current_row_rule`; adding the join to the open version beside the join by date, or the billing provider beside the performing one, failed with `second_path`. Run with 0.9.0 on 2026-12-24.
- Chinook: the joins `invoice.to-customer`, `customer.to-employee` and `employee.to-employee` with a title for the representative and one for the manager, both on `employee.Title`.
- `tests/gate/test_rows_picked_by_a_join.py`: visits read with the version of their person that held on the day, on SQLite. The consumer that reads the layer gives the reference's numbers; applied, the rule loses the visits of closed versions. Each way a join picks no row fails the gate.
- The hard cases `layer-rows-picked-by-join` and `layer-rows-not-picked`.
- Maintainer decision, 2026-12-24: one record for both changes, rows the join picks first.
