# D-042 An entity with one row per thing may have a current-row rule

Date: 2026-12-22 · Status: accepted
Platform that forced it: none (the hard case `soft-delete`)

## Context

`keys.versions` states whether a table holds more than one row per thing (`none`, `per_change`, `per_snapshot`). `fact status` listed two cases as a statement and a rule that do not fit: an entity with `per_change` or `per_snapshot` and no current-row rule, and an entity with `none` and a rule.

A table with soft-deleted rows is the second case and is right on both counts. It holds one row per thing, and its rule (`deleted_at IS NULL`) leaves the deleted rows out. Neither next action applied: the rule exists and `none` is true. The line cleared only when a true statement was deleted.

`spec/VOCABULARY.md` said both things. The current-row rule is for an entity that "keeps history, versions or soft-deleted rows", and yet "When the key does not repeat, the rule is `null`", and a reader of a `none` entity must do "nothing". The hard case `soft-delete` (entity `order_items`: primary key `id`, rule `deleted_at IS NULL`) already went against the last two.

Three ways were open: allow the pair, tell such an entity to leave `versions` out, or add a fourth value.

## Decision

1. An entity that states `versions: none` may have a current-row rule. The rule then leaves rows out; it does not pick a version.
2. A reader of an entity with `none` applies the entity's current-row rule when it has one. This replaces "nothing" in the table of `entity_versions`.
3. The sentence "When the key does not repeat, the rule is `null`" is replaced: an entity that holds one row per thing and leaves no row out has the rule `null`.
4. `fact status` lists, under `layer entities whose versions and current-row rule do not fit`, only the entities that state `per_change` or `per_snapshot` and have no rule.
5. The vocabulary block `entity_versions` keeps its three values.

## Consequences

- An entity with `none` and a rule is no longer listed by `fact status`, and the next action no longer counts it.
- An entity with `per_change` or `per_snapshot` and no rule is listed as before.
- No schema change, no key and no value. The schema version stays 2.5.0. No gate verdict changes: the line is a report.
- No file of the three examples changes: none of their entities has both `versions: none` and a rule.
- Nothing checks that a table whose entity states `none` holds one row per thing after its rule; the `current_row_ties` probe counts it when it is run.

## Evidence

- `tests/test_entity_versions.py`: an entity with `none` and a rule is not listed and the gate passes; an entity with `per_change` or `per_snapshot` and no rule is listed; the hard case `versions-without-rule` lists `employment` and not `areas`.
- `tests/fixtures/hard-cases/soft-delete/physical/entities/order_items.yaml`.
- Maintainer decision, 2026-12-22: allow the pair, keep the three values.
