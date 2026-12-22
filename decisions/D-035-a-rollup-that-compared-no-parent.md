# D-035 A rollup that compared no parent confirms nothing

Date: 2026-12-22 · Status: accepted
Platform that forced it: none (review of the core)

## Context

D-032 says a probe that read no row confirms nothing, and names for each kind the measurement key that holds the rows its check could have failed on. Its item 2 left `rollup` out: "whether `parents_compared: 0` confirms a rollup is left open".

A `rollup` probe is expected to return `beyond` at most 0 (D-020), and `beyond` is counted only among `parents_compared`: the parents where neither the parent nor any child is suppressed. With no such parent `beyond` is 0 whatever the data holds. `fact probe intake` wrote that result as `confirmed` on representative data and cited it on the hierarchy relationship, and `fact status` counted the rollup as `measured`. On a copy of the QCEW example a result line with every count 0 did so, and so did a line with `parents_compared: 0` and `parents_with_suppressed_child: 40`.

Two counts could say that the check could have failed: the parents compared, or every parent row the probe read with its children. The second is above 0 on a table where every parent has a suppressed child, and there the check still cannot fail.

## Decision

1. This record adds to D-032 and takes its item 2 over for `rollup`. The rest of D-032 stands, and `row_count` still has no such key.
2. The count of a `rollup` is `parents_compared`. The key is the one the probe returned before (D-020); the SQL of a probe does not change.
3. When `parents_compared` is 0, items 3 and 4 of D-032 hold as for any other kind: the record is `inferred` on any data, with the note of D-032, no fact cites it, no finding is opened, `fact probe intake` names the probe on its `read no row` line, and `fact status` puts the rollup in `read no row`, also for a record written by hand as `confirmed`.
4. A table where every parent has a suppressed child is such a case. Rows were read, and the note still says "read no row": for a `rollup` it means that no parent was compared. The other counts of the record say which of the two it was: `parents_with_suppressed_child` is above 0 when rows were read.
5. A `rollup` record held `parents_compared` before this decision, so an older record with a count of 0 is `read no row` from now on; its file is not changed (as item 5 of D-032 says of `null_rate` and `join_match`). A `rollup` record without the key, from a probe written by hand, keeps its status and is counted in `confirmed probe records without a row count`.

## Consequences

- A `rollup` result with `parents_compared: 0` that was `confirmed` before is `inferred` now, and its element moves from `measured` to `read no row`. A result with parents compared is taken in as before.
- The next action for such a rollup is the one of `read no row`: run the probe on an environment that holds rows. Where every parent has a suppressed child, no environment with the same suppression will compare a parent; the hierarchy then stays unconfirmed for aggregation, which is what was measured.
- No schema changes, no probe file changes and no probe fingerprint changes. The schema version stays 2.5.0.
- The six committed `rollup` records of the QCEW example hold 74 to 116,277 parents compared and keep their status. Chinook and TPC-H have no `rollup` probe.
- A minimum number of parents under which a rollup does not confirm is not decided; the floor is one parent.

## Evidence

- `tests/probes/test_read_no_row.py`: the rollup query on an empty table and on a table where every parent has a suppressed child returns `parents_compared: 0` on SQLite; intake writes both results as `inferred` with the note, cites neither and opens no finding; `fact status` puts the rollup in `read no row`, also for a record written by hand as `confirmed`; a result with parents compared confirms as before; the committed QCEW rollup records keep their status.
- Maintainer decision, 2026-12-22.
