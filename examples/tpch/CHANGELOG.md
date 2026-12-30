# Changelog

Newest first. Every entry says why, not only what.

## 2026-12-28 - Schemas 2.7.0

**Why.** FactModel lets a measure name the predicate it applies on top of the default filters (`applies`), so its schemas are at 2.7.0. This example does not use the key, because it has no semantic layer.

- `factmodel.yaml`: `schema_version` 2.7.0.
- `.claude/skills/layer-build` and `model-lookup`: copied from the framework, which describes the key.

## 2026-12-24 - Schemas 2.6.0

**Why.** FactModel lets a relationship state how many source rows meet more than one target row (`expected.repeated_rows`), so its schemas are at 2.6.0. This example states no such bound, and no other file changes.

- `factmodel.yaml`: `schema_version` 2.6.0.

## 2026-12-22 - The records keep no fingerprint until the probes run again

**Why.** FactModel ties a probe result to the probe that made it (D-033). The records of this example were made before, and its data is not at hand to run the probes again; a stamp would name a query that did not make them.

- `evidence/probes/`: not changed. `fact status` counts 32 probe records without a probe fingerprint; they keep their standing until the probes are run again.
- `factmodel.yaml`: `schema_version` 2.5.0.

## 2026-12-17 - A rebuild keeps the two meanings

**Why.** `scripts/reproduce.sh` copied the drafts over the entities, so each run put the two placeholders back and the files had to be restored by hand.

- `scripts/accept.py` (new): accepts the drafts and keeps the text written by hand, with the evidence it cites.
- `scripts/reproduce.sh`: uses it, and puts the entities back when a run fails.

## 2026-12-16 - Two meanings written

**Why.** The anti-patterns article quotes both lines, and both were placeholders.

- `orders.o_totalprice`: the order total after discount and tax, from clause 4.2.3 of the specification (new source `tpch-spec`; `confirmed`, read by the owner).
- `lineitem.to-orders`: the order this line item belongs to.

## 2026-11-02 - Model created

**Why.** The example of Part 2 of the article: a catalog without keys, keys proposed from the rows, then the reference kit's constraints applied and confirmed.

- Created with `fact init` (FactModel 0.1.0), profile `statistics`.
- Source `tpch-duckdb`; `scripts/` to build the database, apply the kit's constraints and reproduce every artifact.
