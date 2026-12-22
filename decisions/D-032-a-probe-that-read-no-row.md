# D-032 A probe that read no row confirms nothing

Date: 2026-12-22 · Status: accepted
Platform that forced it: none (review of the core)

## Context

A probe that tests a fact returns a count of violations: keys with more than one row, source rows with no target row, values outside a domain. On an empty table every such count is 0, and 0 is in range. `fact probe intake` wrote the record as `confirmed` on representative data and cited it on the fact, and `fact status` counted the element as `measured`, though the check could not have failed. No probe but `null_rate`, `row_count` and `join_match` returned the number of rows it read, and intake did not read that number for its verdict.

An empty table is common: a tenant or an environment that never loaded it (`presence`, section 5a of the vocabulary). A check that measured nothing must not read as a check that passed.

## Decision

1. A probe that tests a fact returns the rows its check could have failed on, under one measurement key per kind:

   | Kind | Key | The rows it counts |
   | --- | --- | --- |
   | `key_duplicates` | `rows_read` | Rows with a key: every key field is not null. |
   | `fan_out` | `rows_read` | Target rows with a join key, where the target filters of the join hold. |
   | `current_row_ties` | `rows_read` | Rows the current-row rule keeps. |
   | `value_set` | `rows_read` | Rows with a value: a null is never outside the domain. |
   | `null_rate` | `row_count` | Every row. The key is the one the probe returned before. |
   | `join_match` | `source_rows` | Source rows with a key, where the source filters hold. The key is the one the probe returned before. The probe also returns `target_rows`, the target rows where the target filters hold, to read beside `orphans_right`. |

   The count is of the rows after the probe's own filters, not of the table: a table whose rows all hold a null key gives a key check nothing to fail on.
2. `row_count` and `rollup` have no such key. `row_count` is itself the count and carries its own bound of one row. `rollup` compares parent rows; whether `parents_compared: 0` confirms a rollup is left open.
3. Intake: when the count is 0, the record is `inferred`, on any data and with `treat_synthetic_as_representative` too. It carries the note `The probe read no row, so the result confirms nothing (D-032).` No fact cites it and no finding is opened for it: an empty table is not a violation. `fact probe intake` counts such results on a line of their own and names each probe; its first line is as before.
4. `fact status` gains the class `read no row`, between `not run` and `inferred only` in the order of the rules: the newest record of one of the element's probes holds a count of 0. The class reads the count, not the status, so a record written by hand as `confirmed` with a count of 0 is in it too. Its next action is its own: run the probes on an environment that holds rows. A run on the same data changes nothing.
5. A record that does not hold the key of its kind keeps its status: a record written before this decision, or by a probe whose SQL does not return the key (written by hand, or generated before). `fact status` counts such `confirmed` records in the line `confirmed probe records without a row count` and names the action: run the probes again with the SQL `fact probe generate` writes now. A record of `null_rate` or `join_match` held its key before, so an older record of these two kinds with a count of 0 is `read no row` from now on; its file is not changed.
6. Probes still return counts only.

## Consequences

- The SQL of every generated `key_duplicates`, `fan_out`, `current_row_ties`, `value_set` and `join_match` probe changes: one more scalar count. `fact probe generate` writes the new SQL over a generated probe file; a probe written by hand is kept and returns what its SQL returns.
- A result with a count of 0 that was `confirmed` before is `inferred` now, and its element moves from `measured` to `read no row`. A result on rows is taken in as before.
- No schema changes: a measurement is a map of numbers under free keys, and `note` was a key of an evidence record before. The schema version stays 2.4.0.
- The QCEW example's probe files are generated again. Its committed results and evidence, and those of Chinook and TPC-H, are older than the count: they keep their status, and `fact status` counts them until their probes are run again.
- An entity cannot yet state a minimum number of rows under which a result does not confirm; the floor is one row.
- Whether a record still belongs to the probe that produced it, when the probe's SQL changes later, is not decided here.

## Evidence

- `tests/probes/test_read_no_row.py`: the six kinds on empty tables on SQLite, DuckDB and PostgreSQL return a count of 0; intake writes each record as `inferred` with the note, cites none and opens a finding only for the `row_count` probes; the same probes on rows confirm as before; `fact status` puts the element in `read no row`, and counts a `confirmed` record without a count.
- SQLite 3, DuckDB 2.0 and PostgreSQL 16 accept an uncorrelated scalar subquery beside an aggregate in one select list. The rendered scripts print the key through the DuckDB shell 1.5 and `psql` 16, on tables with rows and on empty tables.
- Maintainer decision, 2026-12-22.
