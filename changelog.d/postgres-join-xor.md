- **PostgreSQL join probes and dbt models that pick rows keep a Boolean XOR together.**
  In a join of column equalities with one filter on one end, a comparison such as
  `XOR(item.flag, item.off) = FALSE` could match unequal keys or count the wrong target
  rows. A bare XOR could leave invalid SQL in an existence check or in the dbt join.

  Regenerate affected `join_match` and `fan_out` probes and rerun them before relying on the
  counts. If the query fingerprint changes, results with the previous fingerprint no longer
  confirm the probe. For affected joins that pick rows, take in fresh results and export the
  dbt model again.
