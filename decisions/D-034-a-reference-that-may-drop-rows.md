# D-034 A reference that may drop rows is no answer of the platform

Date: 2026-12-22 · Status: accepted
Platform that forced it: the Chinook example (SQLite, seeded rows)

## Context

D-031 says a query keeps every row of the grain of its measure, for the consumer and for the references of a corpus alike. Its item 4 says "The gate does not check it", and its Consequences say "no gate code". So the rule was held by the suite of this repository for the examples only. A model outside it had no check: when a consumer and its references join one entity more than the request needs, both drop the same rows, every item passes, and the layer is proven. The Chinook layer was proven so, 31 of 31, with 11 such references.

D-029 reads the references for rows a join repeats. This record reads them for rows a join drops. It amends item 4 of D-031; items 1 to 3 of D-031 stand as they are.

## Decision

1. **What is read.** The reference of a corpus item, SELECT by SELECT. A join written as the layer declares it reaches an entity of which the query reads no field but in the conditions of such joins, and no entity behind it is read either. Such a join gives the answer nothing; it can only remove rows.
2. **When it is flagged.** The join is an inner join (`JOIN ... ON`, or its condition in `WHERE`), or a `LEFT JOIN` written from the entity that is not read, and the model does not show that it keeps every row of the side it is joined from. The model shows it by the newest `join_match` result of the relationship: the count a layer's `generated/joins.tsv` holds as `source_rows_without_target` or `target_rows_without_source` is 0. A count above 0 is flagged, and so is a join with no count: what is not measured is not shown to be safe. A result that read no row of the side the join is read from is no count (D-032): a count of 0 over no rows shows nothing. So is the target side of a record made before the probe returned `target_rows`.
3. **What is not flagged.** A `LEFT JOIN` to the entity that is not read keeps the rows. An inner join behind such a `LEFT JOIN` is flagged when the `LEFT JOIN` left rows without a partner, or has no count: it drops those rows again.
4. **The request is not read.** A request is the consumer's input, a map whose keys the framework does not know. Under D-031 item 3 a request that names a value of a concept, or asks rows by it, makes the reference read the field of that concept. So an entity that is joined and never read was not asked for.
5. **The harness.** The item is an `error`, detail `the reference may drop rows: <join>: <why>`, in every mode, on `fact equivalence run` and on `--results`, whatever the consumer gives.
6. **The gate, code `dropped_reference`** (stage `layers`): the accepted run of a `reviewed` layer counts as passed an item whose reference is flagged. Files only: it runs when the fingerprint holds and the run says what its items give, reads the corpus, the outcomes of the accepted run and the evidence, and does not open a corpus named by a pin.
7. `fact migrate` names the layers the code stops, in a list of its own.

## Consequences

- An accepted run made before this record on such a reference fails the gate after it, with `dropped_reference`. The model takes the join out of the reference and of the consumer, makes it a `LEFT JOIN`, or runs the `join_match` probe of the relationship where every row finds a partner; or it records a finding on the item. Then it runs and accepts again.
- The outcomes of the three examples and their accepted runs are the same, and no model file of an example changes; their copies of the `layer-build` skill gain a line. Five Chinook references join `invoice_line` and read no field of it; the join is measured, and no invoice is without a line.
- The verdict follows the evidence: a new `join_match` result that counts a row without a partner makes an accepted run fail, though no file the fingerprint covers changed. The count is that of the newest result of the relationship on any source and pin; the check does not know which source a run was made on.
- The check reads text and the counts of whole tables. It does not see a reference that reads a field of the joined entity in a filter or a grouping the request did not ask for (a field read in `ORDER BY` alone does not count as read), nor the consumer's own SQL: when both drop the same rows so, the item still passes. It does not evaluate a `RIGHT` or `FULL` join, a join in parentheses, a join through a derived table or CTE that does more than read one table row for row, a join not written as the layer declares it, a SELECT where the entity is named twice, a SELECT that reads `*` over the join, or one that holds an aggregate over no column, such as `COUNT(*)`. `docs/guarantees.md` names these forms.
- It flags references that are right: a join that leaves out rows of which none is in the answer (a track no one bought is left out, and the genres read lose nothing), and a join written to say "only rows that have a partner". Such an item is an `error`; a finding on the item answers it, or the reference says it with `EXISTS`.
- A layer's `generated/joins.tsv` is as before: it still shows 0 for a join whose probe read no row, where this check reads no count.
- No schema change and no key. The schema version stays 2.5.0.

## Evidence

- A Chinook copy as 0.7.4 had it (the consumer and 11 references join `track` and `genre` unasked) on the seeded SQLite rows. Before: 31 of 31 pass, proven, gate pass. Now: 20 pass, 11 are `error` with `track.to-genre: 4 rows of track have no row of genre`, not proven; a run accepted before fails the gate with `dropped_reference` alone, 11 times. The 11 are the 8 references that gave other rows in D-031 and 3 that join the same way in a period where no line of a track without a genre falls.
- The example as it is: no reference is flagged in Chinook (31 items) or QCEW (43 items).
- A grid judged by SQLite on the seeded Chinook rows: 2,052 built texts over the chain invoice, invoice_line, track, genre, each join written with `ON`, in `WHERE` or as a `LEFT JOIN`, reading the keys of every subset of the entities. Of 1,494 with a join to an entity they do not read, 820 that drop rows are flagged and none is missed, 123 are flagged though their own rows lose nothing, and 551 are not flagged; of 558 without such a join none drops rows and none is flagged. 17 forms written by hand, each of which the engine says drops rows: 9 are flagged and 8 are missed, the forms named above.
- Maintainer decision, 2026-12-22: check it in the harness and in the gate, and flag a join that is not measured too.
