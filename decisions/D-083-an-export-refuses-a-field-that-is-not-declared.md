# D-083 An export refuses a layer that names a field its entity does not declare

Date: 2026-12-31 · Status: accepted
Platform that forced it: none (copies of the Chinook example with one part of the layer changed)

## Context

A part of a layer can name a field that its entity does not declare: a misspelled name, or a predicate such as `invoice_line.Quantity/2 = invoice_line.UnitPrice`, which reads as an equality of two fields, one of them named `Quantity/2`. `fact check` fails such a layer. `fact export` returned 0, and in many cases wrote the name into the files with no note. In dbt `expr: Nope` fails, because the table has no such column. `expr: Quantity/2` runs, and divides.

D-073, decision 3, says that a finding of the gate which leaves out no file stops nothing. Its reason is that the model is whole then. It was written for the load of the model, and it reads as a promise for every command.

`fact export` already refused a layer that lists an entity the model does not hold, and one with a text that does not read.

Three other ways were open. To leave out the part with a note needs a rule for each part and each target, and gives an export that looks whole for a fault of the model. To refuse a layer for any finding of the gate stops exports that are right. To say in the documentation alone that an export is meant for a layer that passes `fact check` leaves the files wrong.

## Decision

1. `fact export` refuses the layer it is asked for when a part of it names a field that an entity which the layer lists, by its id or by a role of it, does not declare. It prints one line on standard error with the layer, the part and the field, returns 1 and writes nothing. This holds for every target.
2. The parts are the field, the distinct rule, the predicate and the values table of a concept, whether something uses the concept or not; the expression, the grain, the rollups and the time field of a measure; and the condition of a join of the layer. A field is declared when its path, or its name when it has no path, is the same letter for letter.
3. This is an exception to D-073, decision 3, for the export of one layer. That decision stays for the model as a whole.
4. A finding of the gate outside the requested layer stops no export. A file that does not load, or repeats an ID or a relationship key, stops it as it stops every command that uses the model (D-073, decision 1). The export does not run the gate.
5. Not refused for this: a field in a current-row rule, which the export carries as text and the gate does not read; `<entity>.*`, which names no field; and a field of an entity that the layer lists neither by its id nor by a role of it. The names are those that the gate reads: in `-e.a = e.b` it takes `-e` for the entity, so the layer fails the gate and is exported as before.

## Consequences

- The exit status changes also for a layer whose files were the right ones, such as a rollup, a grain in dbt, a distinct rule or a values table whose field the export did not write. A script that exported such a layer now stops. Run `fact check` and mend the field that the line names.
- What the export refused before keeps its line and comes first, such as an entity that is not in the model, a text that does not read or a dialect that is not known.
- A name is held as the text gives it. The one line end that a YAML block (`predicate: |`) leaves after an equality is no part of the last name. When this was decided it was read as one, so the gate failed `e.a = e.b` in a block for a field `b\n`, and the export refused it, also where `b` is declared. Now a block is refused as the text on one line is: `invoice_line.Quantity = invoice_line.Nope` for `Nope`.
- With several such fields the line names one of them, and `fact check` may name another first.
- A declared field whose name reads as an expression, such as `Quantity/2`, is exported as before.
- No schema change, no key and no value.

## Evidence

- `tests/export/test_undeclared_fields.py`: each part of a layer with such a field, on both targets; a folder that exists; the refusals that come first; what is not refused.
- Maintainer decision: 2026-12-30.
