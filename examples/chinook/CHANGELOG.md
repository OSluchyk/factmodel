# Changelog

Newest first. Every entry says why, not only what.

## 2026-12-19 - A null rate for every field the layer reads

**Why.** FactModel 0.6.0 writes a `null_rate` probe for every field a layer reads, and `fact status` names what of a layer rests on no measurement.

- `probes/`: 12 new `null_rate` probes from `fact probe generate`, none run yet: no result and no evidence is added.

## 2026-10-23 - Model created

**Why.** Start a FactModel model of this platform with the `retail` profile.

- Created with `fact init` (FactModel 0.0.1).
