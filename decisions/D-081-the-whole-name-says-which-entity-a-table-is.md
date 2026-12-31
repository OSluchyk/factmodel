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

1. **How a reference names a table.** By the entity id with no schema, or by the physical name. Where the physical name may also be that of another entity (`person` is `dwh.clinic` and `clinic` is `clinic`), only the entity id is sure.
2. **Which entity a table is.** The first line that fits decides. A name *fits* a physical name when the parts both have are equal, read from the end, whatever the case and the quotes. A part is one identifier, in the query and in `physical_name`: a dot inside double quotes separates nothing, so `"db.dwh".person` has two parts, `db.dwh.person` three and `"dwh.person"` one. In `physical_name` backticks and brackets are quotes too. They are quotes only around a whole part: in `dwh.people [2024]` the brackets belong to the name.

   | The reference names | It is |
   | --- | --- |
   | an entity id, with no schema | that entity |
   | the whole physical name of one entity, and it fits that of no other | that entity, as if the query had its id |
   | a name that fits the physical name of one entity alone, such as `main.person` for `db.main.person` | that entity; whether a check takes it for surely that table is as in D-068, item 7 |
   | a name that fits the physical name of two entities or more | as before: the entity whose id is its last part, or whose physical name alone ends in it as the model writes that name, else none |
   | a name with a schema that fits no physical name, such as `stage.person` for `dwh.person` | no entity: an unknown table |
   | any other name with no schema | an unknown table |

   This holds wherever the trace asks for the entity of a table: the coverage, the joins, the checks of D-062, D-063, D-066 and D-068, a table inside a current-row rule and a part of the query the trace does not follow. The alias of a table still says its role (D-063), and is the last part of its name where the query writes none.
3. **A table of no entity counts for nothing**: no entity, field, concept, join or measure, and no error of a check. The check of D-075 has its own reading (below).
4. **It is named where it looks like an entity.** When the last part of such a name is an entity id, or the last part of the physical name of one entity alone, with or without its quotes:
   - the item is counted among those whose reference the trace cannot fully attribute (`unresolved_items`), also when each column resolves;
   - where a join picks the rows of that entity, the join is unverified: `the reference names a table the trace cannot attribute: only its last part is that of <entity>`;
   - where a role with `rows: current` reads that entity, the role is unverified with the same words.
5. **A field may name its table in full.** `main.person.valid_to IS NULL` is the rule `valid_to IS NULL` of `main.person` for a role too. Two tables with one last part are told apart by it, beside each other or one around the other; a field that names only that last part, where both stand in one `FROM`, is of neither. So it is where one of the two is read otherwise than by its last part alone; two others are read as before. A field of a table that may be that of two entities is read as before, and so is one that names a table by four parts.
6. **The gate.** The coverage of an accepted run is computed again from the references (D-023). Where a reference names a table whose reading changes and the coverage changes with it, the gate says `inconsistent_accepted` until the layer is run and accepted again. Every key of the coverage is compared, `unresolved_items` too: that another item uses the same elements does not save the run when item 4 adds to that count. The accepted run stands only where every key stays the same. A role that such a reference reads without its rule stops the gate with `missing_current_rule`, and an entity it reads without the join that picks its rows with `missing_picking_join`. Any other check of a reference can now see the entity too, with its own code: `unknown_role`, `dropped_reference`, `repeated_reference`. A corpus named by a pin and a run without coverage are not compared.

**What this replaces.**

- D-068, item 7: which table "may not be the entity" is told by the whole name, and a name that fits no entity is none. `raw.person` where the physical name is `person` stays unverified for an entity whose rows a join picks. A name that may be the table of another entity too is judged as before.
- D-062, item 2: "the last part of that name can be the id of a third entity". The physical name of one entity alone is that entity. The sentence stands for a name that fits two.
- D-075, item 5: "and so is, for a role, each field with a schema, as before". Item 7: "The coverage of a layer (D-023) and the other checks of a reference read the query as before" speaks of the reading this record changes. The check of D-075 itself stays as it is: it compares whole names, and `raw.person` is unverified there. Where a part of `physical_name` or of the name in the query stands in quotes or is empty, its warnings can differ from those before. It does not tell a dot in quotes from one between two parts, and it takes the quotes of `physical_name` for characters, so for such a name it can say something else than for the entity id.

The rest of these records stands.

## Consequences

- **This breaks a model on a release** whose references name a table by a physical name that ends in the id or the last part of another entity, or by a name with a schema that can be the table of no entity, or by a name of which a part stands in quotes in `physical_name`, or that name a table in full at a nested field beside a star. No file of the model changes, and `fact check` can fail for a `reviewed` layer with the codes of item 6. The way out: name the table by the entity id, or by its physical name where that is of one entity alone, write the rule or the join the reference misses, then run and accept again. `fact migrate` does not name these layers. How many real models have such references was not measured. No reference of the three examples names a table with a schema.
- A reference that reads a table of no entity on purpose, such as a staging table with the name of the entity, tests no part of the layer. Its item is counted as not fully attributed.
- A `physical_name` in one pair of backticks around the whole path, as BigQuery allows, is one part here, so the path without them does not fit it. Write the path without quotes.
- Quotes in `physical_name` are understood by the trace, but not by the check of D-075 and not where a name fits two entities: there it is compared with the text the model holds, as before. What puts the physical name in the place of an entity id before a query runs still splits at each dot and keeps the quotes as characters, as before.
- The empty part of `db..person` is a part too: that name is neither `db.person` nor `db.dbo.person`, though an engine with a default schema may read it so. Write the name as `physical_name` has it.
- A name that fits two entities is read as before, also where it is an `error` of a role. Only where a part of `physical_name` stands in quotes can its fields change: they are now those of the entity it is read as. No line says that it is in doubt but those D-068 and D-075 give. A name of no entity whose last part two entities share, with quotes in both or in neither, and neither has as its id, is counted among the unknown tables and in no report, as before.
- A role whose current-row rule itself reads a table of no entity with the last part of one, such as `stage.person`, is unverified in each reference that writes the rule. So is one whose rule names its own field by a table of no entity, as in `stage.person.valid_to IS NULL`. Rename the table or read it under the name of an entity of its own.
- Two tables with one last part in one `FROM`, where the last part does not say which entity each is, can now be read (item 5).
- The consumer's SQL is read by the same function, so the line `the consumer names N table(s) not in the model` counts such a table too.
- No schema key and no vocabulary value changes.

## Evidence

- SQLite with attached databases, 2026-12-29: with `person` as `dwh.person`, a count by state over `stage.person` gave 9 rows of TX and over `person` 3, and both traces counted the entity `person` and its concept `state`.
- `tests/equivalence/test_a_table_by_its_whole_name.py`: each line of the table, in a layer with no role, with one role, with three and with rows a join picks; the unverified lines; the coverage of an older run and the gate.
- Maintainer decision, 2026-12-29: a name with a schema that cannot be the table of an entity gives no coverage and no error, and stays visible; the break for models on a release.
