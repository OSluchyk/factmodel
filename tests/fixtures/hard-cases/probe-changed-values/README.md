# probe-changed-values

`soft-delete` with one probe and its result. The record names the fingerprint of the probe that made it: the `values` list of `order_items.state` was `open`, `shipped` when the probe ran and holds `returned` too now. `fact probe generate` wrote the probe again under the same ID, so the record is the result of another query. The fact still cites it and no record of the probe as it is now, so the gate fails (`probe_changed`, D-033).

Plan case: -. Gate: evidence.
