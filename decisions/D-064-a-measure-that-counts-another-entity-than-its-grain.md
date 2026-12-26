# D-064 A reviewed layer says that it is meant when a measure reads another entity and no field of its grain

Date: 2026-12-24 · Status: accepted
Platform that forced it: SQLite (`examples/chinook`)

## Context

D-029 and D-060 ask which joins of a layer repeat the rows of a measure's grain. Both take the grain as the author wrote it. When the author writes the grain of the fact table for a measure that adds up a joined table, no join repeats that grain, and neither rule asks.

Anna has ten visits and Ben has one, and each visit is joined to the version of the person of that day (`many_to_one`). `COUNT(person.person_id)` over the join gives 11 for 2 persons. With the grain `person`, the gate asks for an answer (D-060). With the grain `visit`, the consumer and the reference make the same mistake, every corpus item passes, and the gate is green.

The same on a Chinook copy: `invoice_total` is `SUM(invoice.Total)`. With the grain `invoice`, the reference that adds it up over the invoice lines is an error (D-029). With the grain written as `invoice_line`, that reference passes, all 33 items pass, the layer is proven, and the invoices of 2024 total 7952.21 where 2156.07 were billed.

A condition does the same. On that copy, `SUM(CASE WHEN invoice.BillingCountry = 'Country A' THEN 5 ELSE 10 END)` with the grain `invoice_line` gives 16405, where the 630 invoices give 5465. With `THEN 1 ELSE 0` it gives 505 for the 167 invoices of that country, and the text does not say whether lines or invoices are meant. Neither does `COUNT(*) * 1.0 / COUNT(DISTINCT invoice.CustomerId)`: 7.51 lines for each customer in 2024, or 2.5 invoices.

The form is not always wrong. The average age of a patient over visits reads only the patient, at the grain of a visit, and a patient with many visits is meant to count many times. Files can show the form and not the intent.

The ways were: name such a measure in `fact status` and the report only; fail the gate until the layer says that the measure is meant. For a measure that reads the other entity only in a condition: ask always; ask only when the condition picks between numbers other than 1 and 0; ask never.

## Decision

1. **The gate asks.** A `reviewed` layer that holds a measure of the form of item 2 fails the gate until the measure names a hazard that says it is meant: stage `layers`, code `unanswered_grain`, at the measure. The rule asks for a stated intent. It does not say that the measure is wrong.
2. **The form.** All of these hold:
   - a repeated row changes the measure (D-060, item 10): `sum`, `count`, `avg`, or a formula (`none`) that holds such an aggregate;
   - its expression reads no field of the entity of its grain;
   - it reads a field of another entity of the layer (item 3);
   - the joins of the layer between that entity and the grain repeat the rows of that entity (D-029, item 1, seen from that entity).

   There is one finding for each measure and each such entity. `sum`, `count` and `avg` are treated alike.
3. **A field counts as read wherever it stands**: as the value that is added up; in a condition only (the test of a `CASE` or an `IF`, a comparison, `COUNT_IF`, a `FILTER`); in a formula, also in an aggregate no repeated row changes, beside one that is changed. `SUM(CASE WHEN person.state = 'A' THEN 1 ELSE 0 END)` and `COUNT(*) / COUNT(DISTINCT person.person_id)` at the grain of a visit are of the form. A measure that reads no column, such as `COUNT(*)`, names no other entity and is not.
4. **Joins that repeat nothing.** Where each row of the entity meets at most one row of the grain, it counts once, and nothing is asked: a `one_to_one` join, or a grain on the "one" side, such as `SUM(visit.amount)` at the grain `person`. The second repeats the grain instead, and D-060 asks there. An `unknown` cardinality counts as repeating. A set of targets is read by its declared cardinality, one join for each target. Where no join of the layer leads from one entity to the other, nothing says that a row counts once, and the gate asks.
5. **The answer** is a hazard with status `active` that the measure names and that applies to the other entity or to a join of item 2 that repeats its rows: either, as in D-060, item 3. A hazard on the entity of the grain is none, and neither is a hazard on another join. A required `distinct` concept is none: it says which rows to keep, not that a row is meant to count many times. No key is added. A measure that counts rows of its grain needs no hazard when it counts a key field of the grain, because it is not of the form then: `COUNT(CASE WHEN person.state = 'A' THEN visit.visit_id END)` and `COUNT(visit.visit_id) / COUNT(DISTINCT person.person_id)` say by themselves that visits are counted.
6. **What is read.** The model files alone, so the rule holds with no corpus item over the join and for a corpus named by a pin. `fact status` lists the same measures with their answers, computed by the same function, for a `draft` layer too, and `fact lookup --layer` says it under the measure. A model without such a measure has no new line in either.
7. **A `draft` layer is not stopped**, as in D-060, item 5.
8. **The gate checks that an answer is stated, and no more**, as in D-060, item 6.
9. `fact migrate` names the layers the code stops.

Nothing of D-029 or D-060 is replaced. The outcome of a corpus item does not change.

## Consequences

- A model that passes the gate with 0.9.0 fails it when a `reviewed` layer holds such a measure with no hazard. The owner corrects the measure or names a hazard, and then runs and accepts the layer again, because the layer file changed (D-027).
- **The price: right measures of the form are stopped too.** An average, a sum or a count of a coarser entity that is weighted by the rows of the grain on purpose stays red until its author writes one hazard. A count of the rows of the grain beside a field of another entity, `COUNT(*) FILTER (WHERE person.state = 'A')`, a sum of 1 and 0, or `COUNT(*) / COUNT(DISTINCT person.person_id)`, stays red until it counts a key field of its grain or names a hazard. A count of the key gives the same number, but over no rows a sum gives NULL and a count 0, and it removes the second reading.
- **The grain is no way around D-029 and D-060 for this form.** A count of things is right with `count_distinct` over their key, at either grain. A sum of a thing's value gets the thing as its grain; D-060 then asks how the layer keeps one row for each. `SUM(DISTINCT ...)` is no way: it adds up the distinct values, so two persons with the same points count once. No rule stops it.
- A hazard that applies to the join is seen by the layers that list the join. One that applies to the entity is inherited by every layer that reads the entity, and each of them must list it (`missing_hazard`).
- **Not seen.** A measure that reads any field of its grain passes, although one of its aggregates counts another entity many times: `SUM(person.points) / COUNT(DISTINCT visit.id)`, or `SUM(CASE WHEN visit.amount > 0 THEN person.points END)`. The rule would have to judge each aggregate of a formula by itself. So does `COUNT(*)` alone that is meant as a count of persons: it names no person.
- A formula whose only aggregate is a function the SQL reader does not know as one gives no entry, as in D-060.
- Schemas stay 2.6.0. No fingerprint and no outcome of an equivalence run changes.
- No measure of the examples has the form: 0 of 13 in Chinook and QCEW, and TPC-H has no layer. A generated warehouse of 22 tables with four reviewed layers has 0 of 16.

## Evidence

- Maintainer decision, 2026-12-24: the gate asks; the answer is a hazard the measure names; a count and a sum alike; right measures of the form name one too. A second decision the same day: the gate asks always, also when the measure reads the other entity only in a condition. The words of the first decision, a measure that "reads fields of other entities and none of its grain entity, and a repeated row changes its aggregate", are the form of item 2. Item 4 and the two ends of item 5 are the reading of those decisions in this record.
- `tests/gate/test_unanswered_grain.py`: two persons and eleven visits with each grain, judged by SQLite; the expressions of item 3, and four texts with two readings each, judged by SQLite; expressions that do not parse, for four commands; every pair of four cardinalities over a chain of three entities, where the rule asks exactly when SQLite finds a row more than once; each form of answer; a draft; the forms the rule does not see, with the numbers they give; the Chinook copy, which fails with this code alone and passes with a hazard.
- The hard cases `layer-other-grain-unanswered` and `layer-other-grain-answered`.
