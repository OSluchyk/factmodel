# D-081 The whole name of a table says which entity a reference reads

Date: 2026-12-31 · Status: accepted
Platform that forced it: SQLite, made-up persons and clinics in two schemas

## Context

A reference names a table by an entity id, which the harness replaces by the physical name, or by a name with a schema, which runs as written. The trace looked at the last part of the name alone. So it read one table as another entity, or a table of no entity as one:

| `person` is | `clinic` is | The reference reads | The trace read | Right |
| --- | --- | --- | --- | --- |
| `dwh.clinic` | `raw.clinic` | `dwh.clinic` | `clinic` | `person` |
| `dwh.dim_person` | `raw.dim_person` | `dwh.dim_person` | no entity | `person` |
| `dwh.person` | `raw.clinic` | `stage.person` | `person` | no entity |

The coverage of the layer then counted an entity and a concept no item reads, and missed one that is read. A role read without its current-row rule passed in the first two rows, and in the third the reference was stopped for a rule that is not about its table.

The ways were: the whole name decides, and `stage.person` is still read as `person`; the whole name decides, and `stage.person` is no entity; nothing changes and the limit is written down. With the first, rows of another table still count as a test of `person`.

## Decision

1. **How a reference names a table.** By the entity id with no schema, or by the physical name.
2. **Which entity a table is.** The first line that fits decides. A name *fits* a physical name when the parts both have are equal, read from the end, whatever the case and the quotes.

   | The reference names | It is |
   | --- | --- |
   | an entity id, with no schema | that entity |
   | the whole physical name of one entity, and it fits that of no other | that entity, as if the query had its id |
   | a name that fits the physical name of one entity alone, such as `main.person` for `db.main.person` | that entity; whether a check takes it for surely that table is as in D-068, item 7 |
   | a name that fits the physical name of two entities or more | as before: by its last part, an entity id first |
   | a name with a schema that fits no physical name, such as `stage.person` for `dwh.person` | no entity: an unknown table |
   | any other name with no schema | an unknown table |

   This holds wherever the trace asks for the entity of a table: the coverage, the joins, the checks of D-062, D-063, D-066 and D-068, a table inside a current-row rule and a part of the query the trace does not follow. A dot inside quotes separates nothing.
3. **A table of no entity counts for nothing**: no entity, field, concept, join or measure, and no error of a check.
4. **It is named where it looks like an entity.** When the last part of such a name is an entity id, or the last part of the physical name of one entity alone:
   - the item is counted among those whose reference the trace cannot fully attribute (`unresolved_items`), also when each column resolves;
   - where a join picks the rows of that entity, the join is unverified: `the reference names a table the trace cannot attribute: only its last part is that of <entity>`;
   - where a role with `rows: current` reads that entity, the role is unverified with the same words.
5. **A field may name its table in full.** `main.person.valid_to IS NULL` is the rule `valid_to IS NULL` of `main.person` for a role too. Two tables with one last part are told apart by it, beside each other or one around the other.
6. **The gate.** The coverage of an accepted run is computed again from the references (D-023). Where a reference names a table whose reading changes, the recorded coverage is not the computed one, and the gate says `inconsistent_accepted` until the layer is run and accepted again. A corpus named by a pin and a run without coverage are not compared.

**What this replaces.**

- D-068, item 7: which table "may not be the entity" is told by the whole name, and a name that fits no entity is none. `raw.person` where the physical name is `person` stays unverified, and so does a name that may be the table of another entity too.
- D-062, item 2: "the last part of that name can be the id of a third entity". The physical name of one entity alone is that entity. The sentence stands for a name that fits two.
- D-075, item 5: "and so is, for a role, each field with a schema, as before". Item 7: "The coverage of a layer (D-023) and the other checks of a reference read the query as before" speaks of the reading this record changes. The check of D-075 itself stays as it is: it compares whole names, and `raw.person` is unverified there.

The rest of these records stands.

## Consequences

- **This breaks a model on a release** whose references name a table by a physical name that ends in the id or the last part of another entity, or by an entity id in another schema. No file of the model changes, and `fact check` fails for a `reviewed` layer with `inconsistent_accepted`. A role read there without its rule is now an `error`. The way out: name the table by the entity id, or by its physical name, then run and accept again. `fact migrate` does not name these layers. How many real models have such references was not measured. No reference of the three examples names a table with a schema.
- A reference that reads a table of no entity on purpose, such as a staging table with the name of the entity, tests no part of the layer. Its item is counted as not fully attributed.
- A name that fits two entities stays in doubt, and outside the checks nothing says so.
- Two tables with one last part in one `FROM`, where the last part does not say which entity each is, made a reference the trace could not read. It reads them now.
- The consumer's SQL is read by the same function, so the line `the consumer names N table(s) not in the model` counts such a table too.
- No schema key and no vocabulary value changes.

## Evidence

- SQLite with attached databases, 2026-12-29: with `person` as `dwh.person`, a count by state over `stage.person` gave 9 rows of TX and over `person` 3, and both traces counted the entity `person` and its concept `state`.
- `tests/equivalence/test_a_table_by_its_whole_name.py`: each line of the table, in a layer with no role, with one role, with three and with rows a join picks; the unverified lines; the coverage of an older run and the gate.
- Maintainer decision, 2026-12-29: a name with a schema that cannot be the table of an entity gives no coverage and no error, and stays visible; the break for models on a release.
