- **DuckDB equivalence checks now read all paths in a multi-path `JSON_EXTRACT`.** The
  comparison could pass on the first value alone or report an empty reference despite a later
  value. DuckDB now receives one ordered list. A path that cannot be rendered in full no longer
  yields a partial result.

  Rerun affected comparisons before relying on earlier results. Generate fresh scripts for
  owner-run checks. The fingerprint covers the inputs and does not detect a renderer upgrade.
