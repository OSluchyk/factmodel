# Changelog

Newest first. Every entry says why, not only what.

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
