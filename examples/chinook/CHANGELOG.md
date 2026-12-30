# Changelog

Newest first. Every entry says why, not only what.

## 2026-12-28 - Schemas 2.7.0

**Why.** FactModel lets a measure name the predicate it applies on top of the default filters (`applies`), so its schemas are at 2.7.0. This example does not use the key, because no measure of this example leaves out suppressed cells.

- `factmodel.yaml`: `schema_version` 2.7.0.
- `.claude/skills/layer-build` and `model-lookup`: copied from the framework, which describes the key.

## 2026-12-24 - Schemas 2.6.0

**Why.** FactModel lets a relationship state how many source rows meet more than one target row (`expected.repeated_rows`), so its schemas are at 2.6.0. This example states no such bound, and no other file changes.

- `factmodel.yaml`: `schema_version` 2.6.0.

## 2026-12-22 - The probes run again: row counts and the fingerprint of each probe

**Why.** FactModel ties a probe result to the probe that made it (D-033), and its probes return how many rows they read (D-032). The records of this example were older than both, so `fact probe generate` on a copy left 33 probes with results of other SQL.

- `probes/`: 33 generated probes written again by `fact probe generate`.
- `probes/results/chinook-sqlite@2026-10-23.jsonl`, `evidence/probes/`: the probes run again on the seeded SQLite file under the date of the pin, as the README describes, and taken in again. Every count is as before; each result also holds the rows read and the fingerprint of its probe. `fact status` counts no record without a row count and none without a fingerprint.
- `factmodel.yaml`: `schema_version` 2.5.0.

## 2026-12-20 - The join table counts the rows with no partner

**Why.** FactModel's `fact project` now writes, for each join of a layer, the rows of each side that find no row on the other side (#18). `track.to-genre` shows the 4 tracks with no genre, which `orphans_left` (0) does not count because their key is null.

- `semantic/customer-purchases/generated/joins.tsv`: written again by `fact project`; no authored file changes.

## 2026-12-20 - Every line is kept unless the request asks for a genre

**Why.** FactModel 0.8.0 holds that a query keeps every row of the grain of its measure (D-031). The consumer and 8 references dropped the 26 lines of 2024 of tracks with no genre from answers that named no genre.

- `consumers/filter-sql/compile.py`: joins `track` and `genre` only when the request names a genre or asks by genre.
- `semantic/customer-purchases/corpus/`: the 11 references whose request names no genre no longer join `track` and `genre`.
- `equivalence/`, `generated/`: the layer run and accepted again, 31 of 31.

## 2026-12-19 - Results for the null rates of the layer's fields

**Why.** The 12 `null_rate` probes of 0.6.0 had no result, so `fact status` listed the fields as `not run`. Each now rests on a measurement.

- `probes/results/`, `evidence/probes/`: the 12 probes run on the seeded SQLite file, taken in as `confirmed` (the model treats synthetic rows as representative), and the results taken in. They were run on 2026-12-19 and carry the date of the source's pin (2026-10-23): the rows are the same version, and the records name it. The other results of the files are unchanged.
- `physical/entities/`: intake cites the new records on the fields they measure.

## 2026-12-19 - A null rate for every field the layer reads

**Why.** FactModel 0.6.0 writes a `null_rate` probe for every field a layer reads, and `fact status` names what of a layer rests on no measurement.

- `probes/`: 12 new `null_rate` probes from `fact probe generate`, none run yet: no result and no evidence is added.

## 2026-10-23 - Model created

**Why.** Start a FactModel model of this platform with the `retail` profile.

- Created with `fact init` (FactModel 0.0.1).
