# Changelog

Newest first. Every entry says why, not only what.

## 2026-12-22 - A measure says where it has no value and what it is not summed over

**Why.** A 0 in the quarterly file means three things, and the code of the row says which: a published 0, a value BLS withheld (`N`), or no record for the quarter (`-`). The layer said it once for the whole entity, with a required filter, and the consumer kept one rule the layer could not hold (F-0013). The count of establishments is published on a withheld row, so the filter was wrong for it, and on a `-` row the consumer returned 0 establishments as a value. FactModel's layer contract now puts the rule on the measure (D-038).

- `semantic/employment-wages/layer.yaml`: a concept `no_record` (`disclosure_code = '-'`) and its counter `no_record_cells`. Employment, wages and the weekly wage have no value on an `N` row and on a `-` row; `establishments` has none on a `-` row only; `oty_employment_change` also has none where its own flag is `N`; `annual_employment` has none on a withheld annual row. Each rule names the measure that counts its rows. `employment_month3`, `employment_avg`, `establishments` and `oty_employment_change` are not summed over `year` and `qtr`; `total_wages` adds up over quarters, and `avg_weekly_wage` is its formula over the summed parts.
- `disclosed` and `disclosed_annual` are no longer required and no longer default filters: the rules of a measure decide. `suppressed_oty` now names the rows where only the change is withheld, so that no row matches two rules. The keys `suppressed` and `companion` stay as they were.
- `consumers/measure-sql/compile.py`: reads the rules from the layer and holds none of its own (`EXTRA_PREDICATE` is gone). The answer is the value and one counter per rule, with no status column. No row at all gives NULL in every column; a `-` row gives no value and 1 in `no_record_cells`. A request may name several quarters of one year (`qtrs`): wages are summed, the weekly wage is the formula over the sums, and a level is refused with the rule and a pointer to `annual_employment`.
- `semantic/employment-wages/corpus/`: 57 items, 43 before. The references of 40 items carry the new counters. New: a `-` cell and an `N` cell for employment and for establishments, a published 0, a cell with no row at all, four quarters of wages and of the weekly wage, a year of one cell with all three codes, a group of counties with mixed codes, the refused sum of a level, and one of the 30 rows of F-0014.
- `equivalence/`: the accepted run on the seeded rows, 53 pass and 4 refused of 57, and the run on the published rows of the same day, `qcew-duckdb-real@2026-12-22.md`, with the same result. The run of 2026-11-28 is kept as it was.
- `scripts/check_corpus.py`: expects the value and the counters from the code of each raw row, by rules written from the BLS documentation and not read from the layer: 57 items, 53 equal, 0 different, 4 refused. `scripts/ask.py` prints the columns of the answer. `scripts/part4.sh` holds the requests of the Part 4 support page and changes no file; `scripts/ask_before.py` asks the consumer of an earlier tag one request, with the tag extracted by `git archive` and nothing checked out. Their kept output is `measurements/run-part4.log` and `run-part4-before.log`.
- `measurements/`: 7 queries with their output: zeros by code (`zero-by-code`, `zero-blank-without-establishments`), `-` rows by cause (`dash-by-cause`), a year of Delaware employment and wages (`year-sum-de-private`), aggregates of one quarter with and without the withheld rows (`aggregates-one-quarter`), the plain average of county weekly wages against the formula (`weekly-wage-average-vs-formula`), and three rows of one cell that hold 0 (`three-zero-rows`). `evidence/measurements.yaml` holds them as 5 records.
- `registers/findings/`: F-0013 is resolved, its rule is in the layer. F-0014 is new: 30 rows hold the zeros of a `-` row under a blank code, and the model reads them as a published 0.
- `factmodel.yaml`: `schema_version` 2.6.0.

## 2026-12-22 - The records keep no fingerprint until the probes run again

**Why.** FactModel ties a probe result to the probe that made it (D-033). The records of this example were made before, and its data is not at hand to run the probes again; a stamp would name a query that did not make them.

- `evidence/probes/`: not changed. `fact status` counts 74 probe records without a probe fingerprint; they keep their standing until the probes are run again.
- `factmodel.yaml`: `schema_version` 2.5.0.

## 2026-12-22 - The probes count the rows they read

**Why.** FactModel's probes return how many rows their check could have failed on, so that a result on an empty table confirms nothing (D-032).

- `probes/`: 37 generated probes written again by `fact probe generate`: `key_duplicates`, `fan_out` and `value_set` return `rows_read`, and `join_match` returns `target_rows`. The probes written by hand are kept.
- `probes/results/`, `evidence/probes/`: not changed. The runs of 2026-10-27 and 2026-11-28 are older than the count, so their records keep their status and `fact status` counts 22 `confirmed` records without a row count until the probes are run again on the published rows.

## 2026-12-20 - The join table counts the rows with no partner

**Why.** FactModel's `fact project` now writes, for each join of a layer, the rows of each side that find no row on the other side (#18), read on the published BLS rows (`duckdb:qcew@2026-11-28`). No row of `qtrly` or `annual` lacks an area or an industry.

- `semantic/employment-wages/generated/joins.tsv`: written again by `fact project`; no authored file changes.

## 2026-12-19 - Results for the null rates of the layer's fields

**Why.** The 25 `null_rate` probes of 0.6.0 had no result, so `fact status` listed the fields as `not run`. Each now rests on a measurement.

- `probes/results/`, `evidence/probes/`: the 25 probes run on the published rows (`confirmed`) and on the seeded SQLite file (`inferred`), and the results taken in. They were run on 2026-12-19 and carry the date of the source's pin (2026-11-28 and 2026-10-27): the rows are the same version, and the records name it. The other results of the files are unchanged.
- `physical/entities/`: intake cites the new records on the fields they measure.

## 2026-12-19 - A null rate for every field the layer reads

**Why.** FactModel 0.6.0 writes a `null_rate` probe for every field a layer reads, and `fact status` names what of a layer rests on no measurement.

- `probes/`: 25 new `null_rate` probes from `fact probe generate`, none run yet: no result and no evidence is added. The two `null_rate` probes written by hand are kept.

## 2026-11-28 - The consumer answers or refuses

**Why.** Two reviews of the Part 3 draft found requests the reference consumer answered with no value or with 0, and nothing in the answer said that the level was wrong or the change withheld. A silent empty answer reads as a fact.

- `consumers/measure-sql/compile.py`: the kind of a C area and the levels of the two overlapping totals come from the layer; a breakdown reads a `suppressed: include` measure as stored; an over-the-year measure applies its own predicate and reports its own companion; a request with no published cell raises `Refusal` with the reason, among them a quarter after `records_through`.
- `semantic/employment-wages/layer.yaml`: concepts `disclosed_oty`, `suppressed_oty` and `cbsa_kind`; measure `suppressed_oty_cells`; `level_matrix` rows for the levels 94, 95 and 96; `ownership` names the codes 8 and 9.
- Corpus: 43 items. New: `micro-total-covered-2025q1`, `de-total-government-2025q1`, `de-counties-health-care-establishments-2025q1`, `de-private-unclassified-oty-2025q1`, `us-total-covered-2025q1`. `msa-private-2025q3` is a refusal and a known gap now. The accepted run was accepted again for that reason.
- `scripts/check_corpus.py` and `measurements/corpus-published.txt`: every item against the cell in the raw slice, read with the csv module.
- F-0002 resolved (`-` is documented on the BLS Questions and Answers page, question 13, and is in the value domain; 48 of 49 probes in range). F-0008 gives 11,352 and 11,344 and says which is which. F-0013 is new: a disclosed cell can carry a withheld over-the-year change. F-0001, F-0006, F-0007, F-0009 and F-0012 say what was measured or changed here.
- The grain line of `qtrly` and `annual`: one published cell at one aggregation level. `area_titles.in-msa` and `in-csa`: the crosswalk is a code list in the example, not an entity.
- `measurements/` holds 55 queries; eleven are new.

## 2026-11-28 - Records, and 2025 for the article

**Why.** Two reports gave different counts for the same rollups, because the rollup probes count padding rows and the measurements do not; and the article uses 2025 only.

- A record is a row that is not padding; every rollup number for a reader counts records only (README, `measurements/rollup-records.txt`). F-0007 is rewritten on that rule and names the probe counts as probe counts (`measurements/rollup-padding-parents.txt`).
- `measurements/county-state-2025.txt`: county to state in 2025 alone. `measurements/codes-without-parent.txt`: 53 codes of the list have no parent, 44 of them occur in the rows. `measurements/` holds 44 queries.

## 2026-11-28 - The MSA levels after 2025 Q2

**Why.** BLS publishes an MSA for its total only from third quarter 2025 data on, and the model listed the eight levels below the total as if they held records in every quarter.

- New finding F-0012: the MSA levels 41 to 48 hold no record after 2025 Q2 (`measurements/msa-levels-by-quarter.txt`; BLS notice and overview page in `evidence/documents.yaml`). `level_matrix` gains the column `records_through`. The notes of `msa-private-2025q3` and `msa-detail-from-counties-2025q3` name the cause. F-0002, F-0003, F-0006 and F-0007 say how much of their counts are these rows; F-0007 records that the rollup probes count padding rows as parents (`measurements/rollup-padding-parents.txt`).
- `measurements/` holds 41 queries; `suppression-by-geography.txt` and `padding-by-quarter.txt` gain a column each for the rows that are not padding.

## 2026-11-28 - Built on the published BLS rows

**Why.** Synthetic rows never confirm a fact (D-014), and the article needs real keys and real dates.

- New source `qcew-duckdb-real`: 440 BLS open data area slices read on 2026-11-28 (`sources/SOURCES.md`), loaded unfiltered by `scripts/load.sh`. The seven entities are bound to it; their field types are the DuckDB ones.
- `treat_synthetic_as_representative` is now false. Probe results on the published rows are `confirmed` evidence (`@2026-11-28`); the seeded results (`@2026-10-27`) were taken in again and are `inferred`.
- Findings F-0001 to F-0009 and both hazards re-measured; all hold, with new numbers. New: F-0010 and F-0011, the prior-year joins on rows whose prior year is not loaded.
- `measurements/`: the queries behind every number, with their outputs. `evidence/measurements.yaml` holds the same numbers as records; `evidence/documents.yaml` gains two rows of the BLS County-MSA-CSA crosswalk, `confirmed` from the spreadsheet the owner saved under `sources/codelists/`, and two quotes from BLS notice and method pages, `inferred` (read by the agent, source `bls-notices`).
- Corpus: every item names its published row; the references of the two known gaps are corrected for real rows. The accepted run is unchanged.
- `annual.prior-year` and `qtrly.prior-year` compare rows with a blank `oty_disclosure_code` and name `first_period: year`, so their probes leave out the first year in the source, read from the data (D-026). F-0010 and F-0011, which the earlier NULL test had opened on the published rows, are resolved. The documented six-field key of both data tables is measured unique with `fact propose keys --key` (`drafts/qcew-duckdb-real/keys.yaml`).
- The `level` concept says that levels 94 to 96 are special totals. F-0009 states the double count of a cross-state MSA correctly.
- `industry_titles.parent` states its bound: 53 codes have no parent by construction, with the reason (D-025). Its probe is in range; F-0008 stays open for the level of a code, not for the probe. 47 of the 49 probes are in range; the other two are F-0001 and F-0002.
- Suppression by year: `measurements/withheld-by-quarter.txt`, `withheld-by-ownership-year.txt`, `parent-child-gaps-by-year.txt` and `load-check.txt`. The withheld share rises in the first quarter of 2025. The load is not the cause, and the cause is not known (F-0003, F-0007). F-0006 cites the BLS notice on MSA totals.

## 2026-10-27 - Model created

**Why.** Start a FactModel model of this platform with the `statistics` profile.

- Created with `fact init` (FactModel 0.0.1).

## 2026-10-27 - QCEW modelled on three engines

**Why.** QCEW is the second example domain: no row is about an individual, its hierarchies are code prefixes, and its code lists carry real defects. The model has to show all three with evidence.

- Seven entities (two data tables, five BLS code lists) from the SQLite catalog, reviewed with document evidence from the BLS layouts and the QCEW profiling notes.
- 46 probes run on SQLite; PostgreSQL and DuckDB give the same counts.
- Findings F-0001 to F-0009 and hazards H-0001, H-0002.
