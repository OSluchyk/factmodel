# D-071 A measure names the predicate it applies

Date: 2026-12-28 · Status: accepted
Platform that forced it: BLS QCEW (`examples/qcew`, finding F-0013)

## Context

`suppressed: exclude` on a measure says that a concept leaves the withheld cells out, and `companion` names the measure that counts them (D-019). No key said which concept. A consumer took the predicate concepts among the default filters of the measure's entity, and that is enough while every measure of the entity leaves out the same rows.

In QCEW it is not. A quarterly row has a flag for its levels, `disclosure_code`, and another for its changes over the year, `oty_disclosure_code`. On 18,149 of the 486,100 published quarterly rows the first is blank and the second is `N`: the level is disclosed, the change is withheld, and the file holds 0 for it. The layer had the concept `disclosed_oty` for this, and nothing tied it to the measure `oty_employment_change`:

- The reference consumer kept a table of its own, from the companion to the predicate. The gate reads no consumer, so it could not see the pair.
- The dbt export did not know of it. Its metric filtered on `disclosure_code` alone, with no note, so a withheld change came back as a measured 0.

Three ways were open: a key that names one more predicate; a key that lists, for each concept, the rows that give a measure no value and the measure that counts them, in place of the default filter; or the pairing stays in the consumer. The second also covers rows that are no record, and changes what the QCEW measures return. The first closes the gap and changes no answer.

## Decision

1. **A measure may name a predicate concept under `applies`.** The key is optional and holds the id of one concept of the layer.
2. **It adds to the default filters.** A consumer reads a measure with `suppressed: exclude` over the rows that satisfy every default filter of the entity of its grain and the predicate of the concept under `applies`. The key replaces no filter and removes none. The companion is read without that predicate, as it is read without the predicates that leave withheld cells out: it counts the rows they take away. Each predicate is one condition: a consumer puts one with an `OR` in parentheses, or the `OR` frees a row from the default filters and from the request, and it keeps the words of the condition, for the engine that knows its functions; only semicolons at the end, and a comment after them, go.
3. **A measure without the key behaves as before**: the default filters of its entity, and no more.
4. **The gate checks the name** (stage `layers`, code `bad_applies`), in a `draft` layer too. The concept is in the layer, it has a `predicate`, and the predicate reads fields of the entity of the measure's grain only; in a layer with roles, of that role. The measure has `suppressed: exclude`. Its companion is a measure at the same entity.
5. **The companion need not count exactly the rows the predicate leaves out**, and the gate does not compare the two. In QCEW `disclosed_oty` also leaves out the rows with `-`, which are no record (F-0002), and `suppressed_oty_cells` does not count them, on purpose: nothing was withheld there.
6. **An export applies the predicate or says that it does not** (principle 10 of `spec/SPEC.md`). The dbt export joins it to the filter of the metric, and reads a formula over the metrics that have the same filter. It names a dimension for each column of the parsed predicate and leaves the rest of the condition as written; semicolons at its end, and a comment after them, are dropped. Where it cannot, or where it does not export the metric at all, the note names the metric and says that the predicate is not applied; the filter of that metric then leaves it out also where it is a default filter. An Ossie metric has no filter, so the export writes the key in `custom_extensions` and the predicate in `ai_context`, and a note says that it is not applied.
7. **Coverage does not change (D-023).** An item that tests the measure does not make the named concept tested. The trace finds a predicate concept only as written in a reference, and its match of a measure is weak: it sees the fields and the aggregate, not the filter. To count the concept by way of the measure would call it tested where the reference leaves the predicate out. A predicate concept needs no `untested` entry, so nothing is asked of the author. Where the report lists a concept that no item uses, it names the measures that apply it.
8. **A later key goes first.** If a key is added that states per measure which rows give it no value, such as `no_value_when`, the rules of that key win where a measure has both.

## Consequences

- No model changes its answers: the key is optional, and a layer without it validates, passes the gate and exports as before.
- Schemas 2.7.0. A layer that gains the key changes its file, so a reviewed one is run and accepted again (D-027).
- QCEW: `oty_employment_change` names `disclosed_oty`, and the consumer holds no id of a measure or a concept of that pair. The other five measures that exclude withheld cells name nothing; their default filters are enough. Every outcome of the corpus is equal.
- The exported metric `oty_employment_change` changes: it no longer counts a withheld change as 0. This is the defect the key removes.
- A measure names one concept. One that needs two writes a concept whose predicate holds both conditions.
- **Not seen.** The gate runs no consumer. One that ignores the key is found by a corpus item over a row where the two flags differ, as QCEW has for Delaware's unclassified sector.
- **Not in the key.** A row that is no record gets no value from a measure with `suppressed: include` only where its expression says so, as `establishments` of QCEW does.

## Evidence

- Maintainer decision, 2026-12-28, for the first of the three ways, with items 2, 3, 5, 6 and 8 as requirements.
- `examples/qcew/measurements/oty-flags.txt`: the counts of the two flags on the published rows.
- The QCEW corpus on the seeded rows, before and after: 43 items, 40 pass, 3 error (the known gaps), the same items in each group. The corpus was not run again on the published rows.
- `tests/gate/test_applies.py` and the hard cases `layer-applies-predicate`, `layer-applies-unknown`, `layer-applies-no-predicate` and `layer-applies-another-entity`: each rule of item 4 and the case of item 5.
- `tests/export/test_applies.py`: the filter of the metric, judged on rows in DuckDB; the notes; both versions of the Ossie document.
