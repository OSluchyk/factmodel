# D-064 A reviewed layer says that it is meant when a measure counts another entity than the one of its grain

Date: 2026-12-24 · Status: accepted
Platform that forced it: SQLite (`examples/chinook`)

## Context

D-029 and D-060 ask which joins of a layer repeat the rows of a measure's grain. Both take the grain as the author wrote it. When the author writes the grain of the fact table for a measure that adds up a joined table, no join repeats that grain, and neither rule asks.

Anna has ten visits and Ben has one, and each visit is joined to the version of the person of that day (`many_to_one`). `COUNT(person.person_id)` over the join gives 11 for 2 persons. With the grain `person`, the gate asks for an answer (D-060). With the grain `visit`, the consumer and the reference make the same mistake, every corpus item passes, and the gate is green.

The same on a Chinook copy: `invoice_total` is `SUM(invoice.Total)`. With the grain `invoice`, the reference that adds it up over the invoice lines is an error (D-029). With the grain written as `invoice_line`, that reference passes, all 33 items pass, the layer is proven, and the invoices of 2024 total 7952.21 where 2156.07 were billed.

The form is not always wrong. The average age of a patient over visits reads only the patient, at the grain of a visit, and a patient with many visits is meant to count many times. Files can show the form and not the intent.

The ways were: name such a measure in `fact status` and the report only; fail the gate until the layer says that the measure is meant.

## Decision

1. **The gate asks.** A `reviewed` layer that holds a measure of the form of item 2 fails the gate until the measure names a hazard that says it is meant: stage `layers`, code `unanswered_grain`, at the measure. The rule asks for a stated intent. It does not say that the measure is wrong.
2. **The form.** All of these hold:
   - a repeated row changes the measure (D-060, item 10): `sum`, `count`, `avg`, or a formula (`none`) that holds such an aggregate;
   - its expression reads no field of the entity of its grain;
   - it aggregates values of another entity of the layer;
   - the joins of the layer between that entity and the grain repeat the rows of that entity (D-029, item 1, seen from that entity).

   There is one finding for each measure and each such entity. `sum`, `count` and `avg` are treated alike.
3. **Values, not conditions.** A column that is only tested gives no value: the test of a `CASE` or an `IF`, a side of a comparison, the argument of `COUNT_IF`, a `FILTER`. `SUM(CASE WHEN person.state = 'A' THEN 1 ELSE 0 END)` at the grain of a visit counts visits, and the person only says which. A measure that reads no column, such as `COUNT(*)`, counts rows of its grain too. Neither is of the form.
4. **Joins that repeat nothing.** Where each row of the entity meets at most one row of the grain, it counts once, and nothing is asked: a `one_to_one` join, or a grain on the "one" side, such as `SUM(visit.amount)` at the grain `person`. The second repeats the grain instead, and D-060 asks there. An `unknown` cardinality counts as repeating. A set of targets is read by its declared cardinality, one join for each target. Where no join of the layer leads from one entity to the other, nothing says that a row counts once, and the gate asks.
5. **The answer** is a hazard with status `active` that the measure names and that applies to the entity whose values it aggregates or to a join of item 2 that repeats its rows: either, as in D-060, item 3. A hazard on the entity of the grain is none, and neither is a hazard on another join. A required `distinct` concept is none: it says which rows to keep, not that a row is meant to count many times. No key is added.
6. **What is read.** The model files alone, so the rule holds with no corpus item over the join and for a corpus named by a pin. `fact status` lists the same measures with their answers, computed by the same function, for a `draft` layer too, and `fact lookup --layer` says it under the measure. A model without such a measure has no new line in either.
7. **A `draft` layer is not stopped**, as in D-060, item 5.
8. **The gate checks that an answer is stated, and no more**, as in D-060, item 6.
9. `fact migrate` names the layers the code stops.

Nothing of D-029 or D-060 is replaced. The outcome of a corpus item does not change.

## Consequences

- A model that passes the gate with 0.9.0 fails it when a `reviewed` layer holds such a measure with no hazard. The owner corrects the measure or names a hazard, and then runs and accepts the layer again, because the layer file changed (D-027).
- Right measures of the form are stopped too, until their author writes one hazard: an average, a sum or a count of a coarser entity that is weighted by the rows of the grain on purpose.
- **The grain is no way around D-029 and D-060 for this form.** A count of things is right with `count_distinct` over their key, at either grain. A sum of a thing's value gets the thing as its grain; D-060 then asks how the layer keeps one row for each. `SUM(DISTINCT ...)` is no way: it adds up the distinct values, so two persons with the same points count once. No rule stops it.
- A hazard that applies to the join is seen by the layers that list the join. One that applies to the entity is inherited by every layer that reads the entity, and each of them must list it (`missing_hazard`).
- **Not seen.** A measure that reads any field of its grain passes, although one of its aggregates counts another entity many times: `SUM(person.points) / COUNT(DISTINCT visit.id)`, or `SUM(CASE WHEN visit.amount > 0 THEN person.points END)`. So does a count of rows that is meant as a count of persons: `SUM(CASE WHEN person.state = 'A' THEN 1 ELSE 0 END)`. The first would need the rule to judge each aggregate of a formula by itself; the second is the same text whether visits or persons are meant.
- A formula whose only aggregate is a function the SQL reader does not know as one gives no entry, as in D-060.
- Schemas stay 2.6.0. No fingerprint and no outcome of an equivalence run changes.
- No measure of the examples has the form: 0 of 13 in Chinook and QCEW, and TPC-H has no layer. A generated warehouse of 22 tables with four reviewed layers has 0 of 16.

## Evidence

- Maintainer decision, 2026-12-24: the gate asks; the answer is a hazard the measure names; a count and a sum alike; right measures of the form name one too. Items 3 and 4 and the two ends of item 5 are the reading of that decision in this record.
- `tests/gate/test_unanswered_grain.py`: two persons and eleven visits with each grain, judged by SQLite; 30 expressions; every pair of four cardinalities over a chain of three entities, where the rule asks exactly when SQLite finds a row more than once; each form of answer; a draft; the forms the rule does not see, with the numbers they give; the Chinook copy, which fails with this code alone and passes with a hazard.
- The hard cases `layer-other-grain-unanswered` and `layer-other-grain-answered`.
