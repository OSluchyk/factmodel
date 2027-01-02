- **PostgreSQL join probes keep a Boolean XOR together.** A filter such as
  `XOR(item.flag, item.off) = FALSE` beside a key equality could count unequal keys as a match
  or count the wrong target rows. A bare XOR could leave invalid SQL in an existence check.

  Regenerate affected `join_match` and `fan_out` probes and rerun them before relying on the
  counts. If the query fingerprint changes, results with the previous fingerprint no longer
  confirm the probe.
