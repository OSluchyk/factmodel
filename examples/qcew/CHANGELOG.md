# Changelog

Newest first. Every entry says why, not only what.

## 2026-12-29 - The over-the-year measure names its predicate

**Why.** The layer could not say which predicate goes with `oty_employment_change`, so the consumer kept the pair in its code and the dbt export did not know of it: its metric counted a withheld change as 0. FactModel now has a key for it (`applies`, D-071, schemas 2.7.0).

- `semantic/employment-wages/layer.yaml`: `oty_employment_change` says `applies: disclosed_oty`. The other measures that leave out withheld cells need no more than the default filters and name nothing.
- `consumers/measure-sql/compile.py`: reads the predicate from the layer, and its own table is gone. It writes the same SQL as before for every request of the corpus. A predicate with an `OR` is put in parentheses, so that it frees no row from the default filters and the request; no predicate of the layer has one today.
- `registers/findings/F-0013.yaml`: resolved. The withheld change on a disclosed cell stays in the data; a layer can now say what to do with it.
- `factmodel.yaml`: `schema_version` 2.7.0.
- `.claude/skills/layer-build` and `model-lookup`: copied from the framework, which describes the key.
- `equivalence/accepted.json`, `equivalence/last-run.json`, `generated/equivalence-employment-wages.md`: the run on the seed made and accepted again, because the layer and the consumer changed (D-027). The outcomes are the same: 40 pass, 3 error (the known gaps). The run on the published rows is not made again and is from before this change.
- `scripts/reproduce.sh`: the seeded run is dated 2026-12-29.

## 2026-12-29 - A cell with no record is no longer 0 establishments

**Why.** A row with `disclosure_code` `-` is no record for its quarter (F-0002), and every measure column on it holds 0, the establishment count too. `establishments` returned that 0 with nothing beside it, so a consumer read it as a published count; 30 disclosed rows do hold a published 0.

- `semantic/employment-wages/layer.yaml`: a concept `no_record`, a measure `no_record_cells` that counts such rows, and `establishments` reads one as no value and names `no_record_cells` as its companion. The answer of `establishments` gains a column; the count of a record, withheld or not, is the same. The companion stands here on a measure with `suppressed: include` and counts rows that are no record, not withheld cells. The measures with `suppressed: exclude` do not change: for such a row they still give no value and 0 withheld cells.
- `semantic/employment-wages/corpus/`: the references of the four items on `establishments` hold the new column. No item asks for the establishments of a row that is no record yet: every item is checked against the cell BLS published, and that check needs the slices. A test of the framework runs the consumer's SQL on such a row of the seed.
- `scripts/check_corpus.py`: expects the count beside the establishments of a published row.
- `equivalence/accepted.json`, `equivalence/last-run.json`, `generated/equivalence-employment-wages.md`: the run on the seed made and accepted again (2026-12-29). The outcomes are the same: 40 pass, 3 error (the known gaps). The run on the published rows and `measurements/corpus-published.txt` need the BLS slices and are not made again, so their four `establishments` rows show the answer before this change.
- `consumers/measure-sql/compile.py`: the docstring says which count stands beside `establishments`. `scripts/reproduce.sh`: the seeded run is dated 2026-12-29.

## 2026-12-24 - The layer answers the path from one fact table to the other

**Why.** FactModel now fails a reviewed layer that says nothing of a join that repeats one of its measures (D-060). Nine pairs of this layer had no answer: the eight measures of `qtrly` over the join from `annual`, and the one of `annual` over the join from `qtrly`, both through the area list. No corpus item and no query of the consumer takes that path, so nothing here returned a wrong number; a consumer that joins the two tables by area would.

- `registers/hazards/H-0003.yaml`: one area holds many rows of the quarterly and of the annual table. On the seed the establishments of `qtrly` sum to 19,925,097, and to 152,013,006 when `annual` is joined through the distinct area codes. A distinct concept is no answer here: the rows that multiply are cells of the other table, not duplicates.
- `semantic/employment-wages/layer.yaml`: the layer lists H-0003 and its nine measures name it. No expression, predicate, join or concept changes.
- `equivalence/accepted.json`, `equivalence/last-run.json`, `generated/equivalence-employment-wages.md`: the run on the seed made and accepted again, because the layer file changed (D-027). The outcomes are the same: 40 pass, 3 error (the known gaps). The run on the published rows is not made again and is from before this change.
- `scripts/reproduce.sh`: the seeded run is dated 2026-12-24.

## 2026-12-24 - Schemas 2.6.0

**Why.** FactModel lets a relationship state how many source rows meet more than one target row (`expected.repeated_rows`), so its schemas are at 2.6.0. This example states no such bound, and no other file changes.

- `factmodel.yaml`: `schema_version` 2.6.0.

## 2026-12-22 - The report says what the layer answers of the joins that repeat a measure

**Why.** The report listed the nine measures the two area joins repeat and did not say whether the layer tells a consumer what to do about each join.

- `generated/equivalence-employment-wages.md`: the part `What the layer says about each join`, written by the framework. 18 pairs of a measure and a join, 9 with no answer. `distinct_areas` answers the join from each table to the area list: on the seeded rows a row then meets one row of the list, where it met two. The other 9 are the path through the list to the other table (`qtrly` to `annual` and back), which holds many rows for an area; no corpus item and no query of the consumer takes it. The run and its outcomes are the same, and no file of the layer changes.

## 2026-12-22 - The seed holds a row for every reference

**Why.** Seven corpus items asked the seed for rows it did not hold, so their references returned no value and each item compared nothing. Four of them pin a defect of the consumer and would have passed with the defect back.

- `seed/seed.py`: the U.S. total (US000, level 10) and the Cambridge micropolitan area (C1570, level 80), a total row each; total government (own_code 8, level 96) on both states, in the quarterly table, the sum of ownerships 1, 2 and 3; the sectors 62 and 99 under the supersectors 1025 and 1029, with health care withheld in Kent County (F-0003) and the over-the-year change of Delaware's unclassified sector withheld on a disclosed cell (F-0013); the seven Maryland counties of Baltimore-Columbia-Towson. 678 annual and 2,736 quarterly rows, from 282 and 1,136. Parents are the sums of their children as before; the U.S. total is forty times the two states, not a sum of rows.
- `equivalence/accepted.json`, `equivalence/last-run.json`, `generated/equivalence-employment-wages.md`: the run on the seed made and accepted again (2026-12-22). 40 pass, 3 error (the known gaps), as before; every reference read a row.
- The probe counts on the seed as it is now, with the row counts of D-032, are a fixture of the suite (`tests/examples/seeded/qcew-sqlite.jsonl` of the framework), which compares every seeded engine with it. They are not in `probes/results/` and are not taken in: they count a test fixture, and the model rests on the published rows (D-014). The records of `@2026-10-27` stay as measured on the seed of that day.
- `scripts/reproduce.sh`: the seeded run is dated 2026-12-22.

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
