# D-060 A reviewed layer answers every join that repeats one of its measures

Date: 2026-12-24 · Status: accepted
Platform that forced it: QCEW (`examples/qcew`) and a generated warehouse of 22 tables (DuckDB)

## Context

D-029 says which joins of a layer repeat the rows of a measure's grain, and stops one kind of wrong proof: a reference that sums the measure over such a join. D-056 adds the join that states source rows known to meet more than one target row. Neither asks the layer to say anything. 0.9.0 reports each pair of a measure and a join that repeats it, with the answer the layer states or `no answer`, and nothing fails on it.

So a layer can offer a measure and a join that multiplies it, say nothing, and pass the gate. When no corpus item sums over the join, no reference is wrong and the accepted run is right. A consumer that reads the layer can still write the doubled sum. On a Chinook copy the layer holds `invoice_total` at the grain of invoice and the join from `invoice_line`: the invoices of 2024 total 2156.07, and 7952.21 over the join.

`spec/ROADMAP.md` kept the question open, and D-056 item 7 left it there for both kinds of join. The ways were: report only; ask for an answer in every layer; ask for it in a `reviewed` layer.

## Decision

1. **The rule.** A `reviewed` layer states an answer for each pair of a measure a repeated row changes (item 10) and a join of the layer that repeats the rows of its grain. A pair with no answer fails the gate: stage `layers`, code `unanswered_repeat`, one finding for each pair, at the measure.
2. **One rule for every join that repeats.** It does not matter why the join repeats: a `many_to_many` or an `unknown`, the one side of a `many_to_one` or a `one_to_many` (D-029, item 1), a `many_to_one` or `one_to_one` with `expected.repeated_rows` (D-056, item 3), or a join reached through other joins. The number of `repeated_rows` plays no part.
3. **An answer** is what the reports call one: a concept of the layer with `distinct`, whose every field belongs to the entity whose rows multiply, marked `required: true`; or an active hazard that the measure names and that applies to the join or to that entity. The entity whose rows multiply is the far end of the join, seen from the measure's grain. No key is added.
4. **What is read.** The model files alone: the layer, its relationships and the hazards. The pairs are those `fact status` lists, computed by one function, so the two do not differ. The rule therefore holds for a layer whose corpus has no item over the join, for a corpus named by a pin, and beside any other finding on the accepted run.
5. **A `draft` layer is not stopped.** Its pairs stay in `fact status`. A draft is where the author writes the answers, and no accepted run vouches for it. This is the line of D-029 item 4. `second_path` stops a draft too because there a field name has two meanings.
6. **The gate checks that an answer is stated, and no more.** It does not check that the concept removes the repetition, that the hazard is about it, or that a consumer applies either.
7. **A join that is not evaluated** (a set of targets, or an entity joined to itself; D-029, item 1) gives no pair, and neither does a join that is reached only through it: when `visit` has one join to `person` or `clinic`, a sum over visits gets no pair for the join from `phone` to `person`. In a `reviewed` layer with a measure a repeated row changes, the stage prints a `not checked` line that names the join that is not evaluated and says that the joins reached only through it are not checked either.
8. **What this replaces.** Item 7 of D-056, "A pair with no answer does not fail the gate", and the sentence of D-029 "No rule asks a layer to answer a join that repeats a measure". Item 10 widens item 2 of D-029. The rest of both records stands. The open question in `spec/ROADMAP.md` is closed.
9. `fact migrate` names the layers the code stops.
10. **Which measures a repeated row changes.** Item 2 of D-029 names `sum`, `count`, `avg` and a formula (`none`) that holds an aggregate other than `MIN`, `MAX` or a distinct count. A formula with `APPROX_COUNT_DISTINCT` counted as changed, which it is not. The list is now by what a repeated row does. It does not change `MIN`, `MAX`, `MIN_BY`, `MAX_BY`, `ANY_VALUE`, a logical `AND` or `OR` (`BOOL_AND`, `LOGICAL_OR`), an approximate distinct count, or an aggregate over `DISTINCT` values, with an `ORDER BY` in it or not. It changes every other aggregate, a `MAX_BY` that lists several rows and SQLite's `TOTAL` among them. The trace of a reference (D-029, item 3) reads the same list for each aggregate of a formula, so an item is no longer an `error` for the `COUNT(DISTINCT ...)` or the `MAX` that stands in a formula beside a `SUM`.
    Note of 2026-12-29: D-079 narrows the last sentence for a reference. There a `SUM`, `AVG` or `TOTAL` over `DISTINCT` values in a statement of plain form is held against a measure like the plain one. The list stands for the measure and for `unanswered_repeat`.

## Consequences

- A model that passes the gate with 0.9.0 fails it when a `reviewed` layer has a pair with no answer. `fact status` of 0.9.0 lists the pairs already. The owner gives an answer or takes the join out of the layer, and then runs and accepts the layer again, because the layer file changed (D-027).
- A layer with two fact tables that share a dimension has such a pair for every `sum`, `count` and `avg` of each table, over the join of the other. One hazard on the joins can answer them all; each measure names it. The other way is a layer for each table.
- An `unknown` cardinality counts as repeating. Where the join finds at most one row, state the cardinality.
- **The rules of the layer are not read.** A fact joined to a table of versions by the identifier alone is `many_to_many`. When the layer lists the current-row rule of that table, or a required predicate that leaves one row, no sum doubles for a consumer that applies it, and the pair has no answer all the same: the gate reads the cardinality, and the owner named two answers. A model that joins facts to histories will meet this stop first. The way out is to write the rule into the join text and state `many_to_one`, which the `fan_out` probe then measures, or to name a hazard on the measure. In a layer that reads the versions of the day, the join by dates of D-053 is `many_to_one` already.
- A formula whose only aggregate is a function the SQL reader does not know as one, such as `QUANTILE_CONT`, `PRODUCT` or a function of your own, gives no pair.
- Files that pass and answer nothing in truth: a required `distinct` concept over the whole key of a fact table, which removes no row; one that leaves out the column the join is held on; a hazard about something else that applies to the entity whose rows multiply. `docs/guarantees.md` says so. A check of the answer on rows would need a probe and a record of its own.
- Schemas stay 2.6.0. No fingerprint of a layer that is not edited changes. An outcome of an equivalence run changes only by item 10.
- Of the examples only QCEW is stopped: 9 of its 18 pairs had no answer, all on the path from one fact table to the other through the area list. The hazard H-0003 answers them. Chinook has no pair and TPC-H has no layer.

## Evidence

- Owner decisions: 2026-12-22, a layer answers each such join, by a required `distinct` concept or else a hazard, reported for one release and then a rule for `reviewed` layers; 2026-12-24, one shared rule for `many_to_many` and `expected.repeated_rows`. 0.9.0 is the release that carried the report.
- QCEW on the seeded rows: `SUM(qtrly_estabs)` is 19,925,097 on `qtrly` and with distinct area codes, and 152,013,006 when `annual` is joined through those codes.
- `tests/gate/test_unanswered_repeat.py`: each form of join that repeats, each form of answer, a draft, a corpus named by a pin, and a layer with no corpus item over the join. The Chinook copy fails with this code alone and passes with a required `distinct` concept or with a hazard.
- `tests/core/test_aggregates_a_repeat_changes.py`: DuckDB runs 29 aggregates on five rows and on the same rows repeated, and the value differs for exactly those item 10 calls changed.
- The hard cases `layer-repeat-unanswered` and `layer-repeat-answered`.
