# Changelog

Newest first. Every entry says why, not only what.

## 2026-12-22 - The probes count the rows they read, and each record names its probe

**Why.** FactModel's probes return how many rows they read (D-032), and a probe result is tied to the probe that made it (D-033). `fact probe generate` on a copy of this example wrote 24 probes with other SQL than their results were made by.

- `probes/`: 24 generated probes written again by `fact probe generate`.
- `evidence/probes/`: `fact migrate --stamp-probe-fingerprints` wrote `probe_fingerprint` into the 32 records; nothing else of a file changed. The stamp states that the probe as it is now made the record; for the 24 probes written again it states more than is known, since their SQL gained a count after the run of 2026-11-02. `fact status` counts 16 `confirmed` records without a row count; `scripts/reproduce.sh` on the TPC-H tables replaces them.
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
