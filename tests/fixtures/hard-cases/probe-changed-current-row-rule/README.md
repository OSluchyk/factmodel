# probe-changed-current-row-rule

`soft-delete` with one probe and its result. The record names the fingerprint of the probe that made it: the current-row rule of `order_items` was `deleted_at IS NULL` when the probe ran and is `deleted_at IS NULL AND orders_id IS NOT NULL` now. `fact probe generate` wrote the probe again under the same ID, so the record is the result of another query. The fact still cites it and no record of the probe as it is now, so the gate fails (`probe_changed`, D-033).

Plan case: -. Gate: evidence.
