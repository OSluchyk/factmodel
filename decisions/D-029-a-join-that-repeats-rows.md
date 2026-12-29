# D-029 A reference that repeats rows is no answer of the platform

Date: 2026-12-19 · Status: accepted
Platform that forced it: Chinook

## Context

The reference SQL of a corpus item stands for the platform's own answer, and the harness compares the consumer with it. When both make one mistake, the item passes. One mistake is common to both sides: a measure at the grain of one entity, summed over a join that gives more than one row for each row of that grain. Add to the Chinook layer `invoice_total`, the sum of `invoice.Total` at the grain of invoice, and two corpus items whose references join `invoice_line` as the other 31 do. On the seeded rows the invoices of 2024 total 2156.07 over 630 invoices; the reference and the consumer both give 7849.17 over 1867 joined rows, 3.64 times as much. 0.5.3 proved the layer at 33 of 33, accepted the run and passed the gate. The export to Ossie wrote the metric beside the relationship from `invoice_line` to `invoice` and said nothing of it.

A layer may also join one entity twice: the representative of a customer and the manager the representative reports to are both `employee`. A layer names a field as `<entity>.<field>`, so it cannot say which of the two roles it means, and the gate passed.

## Decision

1. **Which joins repeat rows.** Read from the files: a join repeats the rows of the entity on its one side, the target of a `many_to_one`, the source of a `one_to_many`, both ends of a `many_to_many` or an `unknown`. An entity is also repeated when an entity reached from it through the joins is repeated further on. A self-reference and a target set are not evaluated, never counted as safe. `factmodel.core.fan_out` holds the rule.
2. **Which measures a repeated row changes:** aggregation `sum`, `count` or `avg`, and a formula (`none`) that holds an aggregate other than `MIN`, `MAX` or a distinct count.
3. **The harness.** When the reference of an item aggregates such a measure in a query whose joins repeat the rows of the measure's grain, the item is an `error`, detail `the reference repeats rows: <measure> over <join>`, in every mode, on `fact equivalence run` and on `--results`, whatever the consumer gives. The trace reads the SQL text: the aggregate of the measure, in the query that reads it, over the joins of that query.
4. **The gate, code `repeated_reference`** (stage `layers`): the accepted run of a `reviewed` layer counts as passed an item whose reference repeats rows. Files only: it runs when the fingerprint holds, reads the corpus and the outcomes of the accepted run, and does not open a corpus named by a pin.
5. **The gate, code `second_path`** (stage `layers`), for every layer, `draft` too: a join reaches an entity the joins before it already reach, or an entity reaches itself. A hierarchy named under `rollups` is not a join of the layer.
6. **Three places say what the joins of a layer repeat:** a section of the equivalence report, "Measures a join of the layer repeats", with the measure, its aggregation, its grain, the joins and the hazards it names; a line `repeated by <joins>` under the measure in `fact lookup --layer`; a note of the Ossie export and a line of its `ai_context`. The dbt export needs none: MetricFlow joins only from a foreign entity to a primary one.
   Corrected on 2026-12-20 (#52): the rule above is narrower than the dbt join-logic page. MetricFlow never joins to a foreign entity: it blocks a primary-, unique- or foreign-to-foreign join as a fan-out, and joins to a primary or unique entity from any of the three. The conclusion holds: it does not take the join that would repeat a measure's rows. The Decision is unchanged.
7. `fact migrate` names the layers each code stops, in a list of its own.

## Consequences

- An accepted run made before this record on a reference that repeats rows fails the gate after it, with `repeated_reference` alone. Such a model corrects the reference (makes the rows of the grain distinct before the aggregate) or records a finding on the item, then runs and accepts again.
- A layer whose joins reach one entity twice fails, `draft` too. The examples have none.
- The check reads text, so it misses five forms, which `docs/guarantees.md` names: an `OR` in the join condition, the many side through a derived table or CTE that does more than read one table row for row, a sum made in a CTE and then joined, `COUNT(*)` for a count measure, and the grain entity named twice. It flags one form that is right: a reference that keeps the many side to one row per key in another way than a `GROUP BY` of that key or the key compared with the `MIN` or `MAX` of the key per group, for example with `NOT EXISTS`. Such an item is an `error`; a finding on the item answers it, and the measure needs a reason why it is untested. A grid of 240 built texts and 3,000 random ones, judged by SQLite on the Chinook rows, holds it in the suite: every miss is one of the five forms, and every flag on a text the engine calls right is the one form named.
  Corrected in 0.7.3 (2026-12-20): this bullet said the check missed "the many side through a derived table not made distinct" and flagged no right text. A review of 0.7.1 found seven forms it missed and two right references it flagged; 0.7.3 catches the seven and reads the two, and the one right form it still flags is named here.
  Corrected in 0.7.4 (2026-12-20): this bullet said a grid of 234 built texts. A review of 0.7.3 found that a `GROUP BY` of the line key no longer counted as repeating when an outer query summed its groups again, a regression of 0.7.3 now flagged again, and two more forms of a derived table or CTE that does more than read one table row for row; the grid holds the three.
  Note of 2026-12-29: D-079 narrows the second form. A derived table or CTE that only passes columns on is read as part of the query that reads it, where nothing in the text could keep one row of the many side.
- No rule asks a layer to answer a join that repeats a measure; the QCEW layer has nine such measures and passes. `spec/ROADMAP.md` keeps the question open.
- The schemas do not change: no key is added. The outcomes of the three examples and their accepted runs are the same.

## Evidence

- Chinook copy with `invoice_total` on the seeded SQLite file: 2156.07 over 630 invoices; the reference and the consumer give 7849.17 over 1867 joined rows. 0.5.3: proven, 33 of 33, gate pass. Now: 31 pass, 2 error, not proven; the run 0.5.3 accepted fails the gate with `repeated_reference` alone.
  Corrected in 0.8.0 (2026-12-20): the 1867 joined rows were the lines of 2024 of tracks with a genre, since the references and the consumer joined `track` and `genre`. Under D-031 they no longer do, and the copy gives 7952.21 over 1893 joined rows, 3.69 times the 2156.07 billed; the outcomes are as before.
- The grid, judged by SQLite: 240 built texts, 103 that repeat are flagged, 14 that repeat are missed (the five forms), 60 right and 62 safe aggregates are not flagged, 1 right text is flagged (`NOT EXISTS`, the form named); 3,000 random FROM clauses (seed 63), 1779 flagged, 797 right and 424 safe not flagged, no miss and no flag on a right text.
  Corrected in 0.7.3 (2026-12-20): this bullet said 215 built texts, 84 flagged, 15 missed, 54 right, no false flag. The grid now also holds 19 forms written as an analyst writes them, from that review, each judged by SQLite.
  Corrected in 0.7.4 (2026-12-20): this bullet said 234 built texts, 100 flagged, 12 missed. The grid now also holds a sum of groups by the line key summed again, directly or through another query (flagged), a sum of another output of those groups (right, not flagged), and two forms of the many side through a derived table or CTE (missed, as named), from a review of 0.7.3.
- dbt: https://docs.getdbt.com/docs/build/join-logic, read 2026-12-19.
- Maintainer decision, 2026-12-19.
