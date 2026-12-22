# D-038 A measure says where it has no value and what it is not summed over

Date: 2026-12-22 · Status: accepted
Platform that forced it: the QCEW example (BLS files of 2024 and 2025, DuckDB and seeded SQLite)

## Context

A QCEW row carries a code that says what its numbers are. A blank `disclosure_code` is a published record. `N` is a record BLS withheld: employment and wages hold 0, and the count of establishments is published. `-` is no record for the quarter: every number holds 0, the count of establishments too. So one code means different things for two measures of the same row, and a 0 in the file means three things.

The layer could not say this. A measure had one switch, `suppressed` (`exclude`, `include`, `not_applicable`), and one `companion`; the layer had a concept `disclosed` marked `required: true`. Three gaps followed.

1. No key named the concept a measure applies. The over-the-year change needs another predicate than the levels, so the reference consumer kept the pairing of companion and predicate in its code (finding F-0013 of QCEW, and an open row of `spec/ROADMAP.md` section 6).
2. `disclosed` was required, and `establishments` did not apply it: `suppressed: include` reads every row as stored. For an `N` row that is right. For a `-` row the consumer returned 0 establishments for a cell with no record, and no counter beside it.
3. No key said that a level is not summed over time. Employment of the third month, summed over the four quarters of a year, counts the same jobs four times. The consumer took one quarter per request, so the rule was in the shape of the request and nowhere in the layer.

Two ways were open for the second gap: a second switch value on `suppressed`, or a list of rules per measure. A switch cannot hold two codes with two counters, and it cannot name the predicate, which is the first gap.

## Decision

Two optional keys on a measure. Schemas 2.6.0. No key is removed or renamed, and no existing key changes its meaning.

```yaml
- id: employment_month3
  expression: qtrly.month3_emplvl
  aggregation: sum
  grain: {entity: qtrly, fields: [area_fips, own_code, industry_code, size_code, year, qtr]}
  non_additive_over: [year, qtr]
  no_value_when:
  - {concept: suppressed, companion: suppressed_cells}
  - {concept: no_record, companion: no_record_cells}
```

1. **`non_additive_over`** is a list of fields of the measure's grain. The measure is not aggregated over rows that differ in a listed field. A query holds each listed field to one value, or groups by it. It is a ban: a request that would aggregate over the field is refused with the rule named. It is never answered with the first, the last or an average value; which of these is right is another measure, with its own meaning.
2. `non_additive_over` is about the result of the measure, not about the columns in its expression. `aggregation: none` has two shapes. A formula of aggregates is computed again from its components over the rows selected, and carries the key only where the formula itself is wrong over the field: the QCEW `avg_weekly_wage` holds over several quarters, because wages and average employment are both summed before the division, so it does not carry the key although `employment_avg` does. A value read at its grain (QCEW `annual_employment`) is aggregated over nothing, and needs no key.
3. **`no_value_when`** is a list of rules, each `{concept, companion}`. A row of the selection that matches the predicate of the concept gives the measure no value: it stays out of the aggregate, and it is never read as 0. The consumer counts it in a column named by the companion, beside the value. A value beside a counter above 0 is the aggregate of the rows that have a value, not of the selection.
4. The rules are read in order, and a row that matches several is counted by the first only. So one row is never counted by two companions of one measure, and the counters of a measure add up to its rows without a value. Predicates that cannot overlap are better: then a companion asked on its own gives the same count as its column. The gate cannot see whether two predicates overlap; it reads no rows.
5. **The rule of the measure wins over a filter by code.** What a code means differs by measure, so a concept that removes rows by code for every query cannot be right for all of them, and a filter removes the row together with its count. `required: true` stays what D-019 says, a concept every query applies; a concept that one measure of the layer does not apply was never required. A consumer applies the `no_value_when` rules of a measure to that measure, and applies to it no predicate concept among the default filters of its grain entity. A concept that is `required: true` is still applied to every query, and the rows it removes are counted by no companion; a layer does not mark required a predicate over a code that its measures have rules for.
6. **D-031.** A rule of no value removes no row. The row stays in the selection, gives no value and is counted, so "a query keeps every row of the grain of its measure" holds without an exception for codes. Item 1 of D-031 named `disclosed` of QCEW as a required concept that removes rows; it is no longer one, and the item keeps its other example.
7. **The old keys.** `suppressed` and `companion` stay valid, and a layer without the new keys means what it meant. Where a measure has `no_value_when`, the rules are what a consumer applies. `suppressed` stays as a summary for a reader: `exclude` where a rule leaves the withheld rows out, `include` where no rule names them and they count as stored. A `companion` beside the rules names the companion of one of them, or the gate fails.
8. The gate checks, in stage `layers`: each field of `non_additive_over` is a field of the measure's grain (`bad_non_additive`); the concept of each rule is a predicate concept of the layer whose predicate reads the measure's grain entity only; the companion is another measure of the layer at that entity; no concept and no companion is named by two rules of one measure; a `companion` key beside the rules names the companion of one of them (`bad_no_value_rule`).
9. The gate does not check that a consumer refuses a sum, that it counts a row once, or that the expression of a companion counts the rows of its concept. It runs no consumer and reads no rows. The corpus of a layer tests these.

## Consequences

- A model without the new keys validates and passes as before: both keys are optional and the gate checks them only where they are present.
- A consumer written before 2.6.0 reads `suppressed` and `companion` only. For a layer that adds rules it gives other values than the layer says, and the layer's equivalence run shows it. A consumer that reads a layer with `no_value_when` must apply the rules.
- `fact lookup --layer` prints both keys under the measure. The exporters carry them as extensions and warn for each rule the target cannot hold.
- QCEW: the concept `no_record` and its counter `no_record_cells` are new. Employment and wage measures give no value on `N` and on `-`. `establishments` gives no value on `-` only; an `N` row keeps its count. The over-the-year change also gives no value where its own flag is `N` on a disclosed record. `disclosed` and `disclosed_annual` are no longer `required` and no longer default filters. The consumer keeps no pairing of companion and predicate, so finding F-0013 is resolved. The levels (`employment_month3`, `employment_avg`, `establishments`, `oty_employment_change`) carry `non_additive_over: [year, qtr]`; `total_wages` and `avg_weekly_wage` do not.
- A refusal by `non_additive_over` gives no SQL, so its corpus item is an error with `known_gap`, as a refusal by `records_through` is. A mode for an expected refusal is still open in `spec/ROADMAP.md`.
- Removing either key later, or making a filter win over a rule, changes what a layer means and needs a major schema version.

## Evidence

- `examples/qcew/measurements/suppressed-zero.txt`: of the 486,100 quarterly rows 27,924 carry `-` and hold 0 in employment, wages and establishments; 250,155 carry `N`, hold 0 in employment and wages, and all of them hold a count of establishments.
- `examples/qcew/measurements/oty-flags.txt`: every `N` row and every `-` row carries `N` in `oty_disclosure_code`; 18,149 rows with a blank `disclosure_code` carry it too, and their employment change holds 0.
- `examples/qcew/measurements/zero-by-code.txt`, `dash-by-cause.txt`, `year-sum-de-private.txt` and `aggregates-one-quarter.txt` (this round): what a 0 means by code, where the `-` rows are, and what a sum of a level over the four quarters of 2025 gives against the published annual average.
- Before, tag `v0.3.2`: establishments of a `-` cell came back as 0 with no counter, and its employment as no value with 0 withheld cells (`examples/qcew/measurements/run-part4-before.log`, made by `examples/qcew/scripts/part4.sh before`, which runs the consumer of the tag). After: no value and `no_record_cells` 1 for both (`run-part4.log`). A cell with no row at all gives NULL in every column, the counters too.
- `examples/qcew/measurements/zero-blank-without-establishments.txt` and finding F-0014 of QCEW: 30 published rows hold the zeros of a `-` row under a blank code. No rule over a code names them, so the model reads them as a published 0. The cause is not known.
- The hard cases `layer-measure-rules`, `layer-bad-non-additive`, `layer-bad-no-value-rule` and `layer-no-value-other-companion`.
- Formats: `non_additive_dimension` of dbt MetricFlow, `NON ADDITIVE BY` of Snowflake semantic views and `semiadditive` of Databricks metric views document a replacement by the first or last period, read on 2026-12-22. None of the three documents a refusal, so the ban is not mapped to them (`docs/exporters/round-trip-notes.md`).
- Maintainer brief, 2026-12-22: the two keys as optional keys of schemas 2.6.0, a ban and not a switch to the last value, `known_gap` for the refused item.
