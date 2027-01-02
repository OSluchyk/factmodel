- **Fixed PostgreSQL joins where an expanded XOR could bypass the key.** A filter such as
  `XOR(item.flag, item.off) = FALSE` could match unequal keys or count the wrong target rows.
  A bare XOR could leave invalid SQL in an existence check or in a dbt model that picks rows.

  This affects joins that receive probes and have equalities between plain columns of
  distinct entities, one filter on one end and no `expected.repeated_rows` bound.
  It covers XOR of two Boolean columns by itself or compared with a Boolean column or
  constant on either side. It also keeps the grouping in
  `b = XOR(a, j NOT IN (0, 1) >= a OR j NOT IN (0, 1)) < a`. The dbt fix applies where
  the exporter already writes the model.

  Regenerate affected `join_match` and `fan_out` probes and rerun them before relying on the
  counts. If the query fingerprint changes, results with the previous fingerprint no longer
  confirm the probe. For affected joins that pick rows, take in fresh results and export the
  dbt model again.
