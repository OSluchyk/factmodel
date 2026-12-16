# Changelog

Newest first. Every entry says why, not only what.

## 2026-12-16 - Two meanings written

**Why.** The anti-patterns article quotes both lines, and both were placeholders.

- `orders.o_totalprice`: the order total after discount and tax, from clause 4.2.3 of the specification (new source `tpch-spec`; `confirmed`, read by the owner).
- `lineitem.to-orders`: the order this line item belongs to.

## 2026-11-02 - Model created

**Why.** The example of Part 2 of the article: a catalog without keys, keys proposed from the rows, then the reference kit's constraints applied and confirmed.

- Created with `fact init` (FactModel 0.1.0), profile `statistics`.
- Source `tpch-duckdb`; `scripts/` to build the database, apply the kit's constraints and reproduce every artifact.
