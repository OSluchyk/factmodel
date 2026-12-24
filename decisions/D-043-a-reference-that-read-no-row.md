# D-043 A reference that read no row proves nothing

Date: 2026-12-23 · Status: accepted
Platform that forced it: the Chinook example (a copy with every date of its corpus moved to 1990)

## Context

An item passes when the consumer and the reference return the same rows (D-021), and no rows are the same rows. On a copy of the Chinook example with every date of the corpus moved to a year the data does not hold, each reference read no row, and the run said `31 pass`, `share 1.000`, `proven`, with 13 of 13 elements `tested` (D-023). The gate passed. A consumer that reads the wrong table with the wrong filter passes such an item too.

Each run already records per item whether its reference read a row (`reference_read`), and no verdict read it. D-032 and D-035 say of a probe that a check that could not fail confirms nothing. This record says it of a corpus item.

Some questions have an empty answer by right: a period before the first record, a group the source does not publish. Such an item must be able to say so.

## Decision

1. An item has a fourth outcome, `empty`. In the modes `same_rows` and `same_count`, an item whose comparison holds and whose reference read no row is `empty`, not `pass`. A reference read no row when it returned no row, or no value in any row: NULL in every column, or 0 in a column that is a plain `COUNT`. That is the meaning `reference_read: false` has had since it was recorded; `spec/VOCABULARY.md` holds it.
2. `empty` is not a pass in any rule of D-021, whose text stands. It does not count towards the share and stays among the items the share is taken over, unless it is marked `known_gap`. It needs a `finding` or a `known_gap`, or it is unexplained. An item that passed in the accepted run and is `empty` now is a regression.
3. In these two modes an item passes only when the run knows that its reference read a row. When the run cannot tell, the item is an `error` that says so. A local run always can. From the output of a script the run cannot when the count of values is missing or failed and the reference returned a row; the script is then written and run again.
4. A corpus item gains the optional key `expect`, with values from the new vocabulary block `corpus_expectation`. Its one value is `empty`: the right answer to this request holds no value. Such an item passes when its reference read no row and the comparison of its mode holds. When its reference read a row the item is an `error`, whatever the consumer gives: the mark is wrong. `expect` is refused on a `same_predicate` item, which compares no result. An expected refusal of a consumer, when it is decided, is a value of the same key: an item expects one thing.
5. A pass by `expect: empty` counts towards the share. It tests no element (D-023, item 1): an element is tested when at least one passing item uses it that is not such a pass. Else a corpus whose every item is marked would test a layer without comparing a value.
6. A `same_predicate` item is not changed. It passes when the two queries are the same query, and the same query gives the same answer on any data. Whether its reference read a row is recorded as before, and `tested_by_no_row_only` keeps naming the elements only such items test. No verdict reads either.
7. A run records `expect` beside the outcome of an item that carries it. The gate computes the outcome again from what the accepted run holds: an item in `same_rows` or `same_count` that is `pass` with `reference_read: false` and no `expect: empty`, or `pass` by `expect: empty` without `reference_read: false`, or `empty` and not an unmarked item of these modes with `reference_read: false`, fails with `inconsistent_accepted`. So does a recorded `expect` that the corpus item does not carry, where the gate opens the corpus.
8. A layer may be `status: reviewed` only when every passing item of its accepted run in `same_rows` or `same_count` says whether its reference read a row. An accepted run made before the record says it for no item: the gate fails with the new code `no_reference_read` until the owner runs and accepts again, as with coverage (D-023). `fact migrate` names such layers.
9. The rule is released after one release has carried the report alone.

## Consequences

- A layer that was proven with items whose reference read no row is not proven after the next run, until each such item asks a question the data answers, or is marked `expect: empty`, or carries a `known_gap` or a `finding`.
- A reviewed layer whose run was accepted before runs recorded what a reference read fails the gate until it is run and accepted again. For a layer run by its owner on a platform, the script is written and run again.
- A run accepted between the report and this record that holds a pass on a reference that read no row fails the gate with `inconsistent_accepted`.
- `counts` in a run holds the outcome `empty` when the run has such an item. A run without one is written as before. A version of the tool before this record does not read a run that holds an `empty` item.
- The `corpus` part of the fingerprint (D-027) covers `expect`. An item without the key hashes as before, so the scheme stays 1 and no accepted run turns stale.
- No schema file changes: a corpus item and the run files have no JSON Schema. The schema version stays 2.5.0. The vocabulary gains `corpus_expectation`, with a line in `spec/CORE-CHANGES.md`.
- The verdicts and the accepted runs of the Chinook and QCEW examples do not change: every reference of both reads a row. Their reports are written again for one sentence. TPC-H has no corpus.
- Open limits. A reference over no row that still returns a value is not `empty`: `COALESCE(SUM(...), 0)`, a `COUNT` inside an expression, a literal column beside the aggregate, a `COUNT` in a set operation or behind `SELECT *`. A reference that read rows and returned NULL in every column is `empty`. The floor is one value: an item cannot state a smallest number of rows.
- How an expected refusal counts in the share is not decided here.

## Evidence

- `tests/equivalence/test_reference_read_no_row.py`: the Chinook copy with its corpus moved to 1990 gave 31 pass and proven before; now 29 `empty`, 2 pass in `same_predicate`, a share of 0.065, not proven, and the gate fails when the run is accepted.
- `tests/equivalence/test_empty_reference.py`: each outcome by mode, mark and what the reference read; a marked item on both sides empty, on a reference that reads a row, and against a consumer that returns rows; a corpus of marked items that tests nothing; the path the owner runs; the fingerprint; the two gate codes and the line of `fact migrate`.
- `tests/fixtures/hard-cases/layer-accepted-no-reference-read`: an accepted run made before the record.
- Maintainer decision, 2026-12-23: a reviewed layer is run and accepted again.
