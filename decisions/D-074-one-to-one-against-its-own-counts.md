# D-074 A one_to_one relationship is held against its own counts

Date: 2026-12-28 · Status: accepted
Platform that forced it: SQLite (`examples/chinook`)

## Context

A relationship declared `one_to_one` repeats the rows of neither end, so the checks of repeated rows (D-029, D-060, D-064) ask nothing about it. The promise about the source side, at most one source row for a target row, was written nowhere and measured by no probe: `fan_out` has the same bound for `many_to_one` and `one_to_one`, at most one target row for a source row.

On a Chinook copy, 1893 invoice lines belong to 630 invoices. A corpus item adds the invoice totals of 2024 up over the lines:

| `invoice_line.to-invoice` | Total of 2024 | Corpus | Gate |
| --- | --- | --- | --- |
| `many_to_one` (right) | 7952.21 | 31 of 32, not proven | fail, `unanswered_repeat` |
| `one_to_one` (wrong) | 7952.21, where 2156.07 were billed | 32 of 32, proven | pass |

The model already held the numbers that disprove the second line: the `join_match` record counts 1893 source rows, 630 target rows and no row without a partner.

Three ways were open: compare the declaration with these counts; add a probe that counts the source rows of a target row; or write the limit down and check nothing.

## Decision

1. **The promise.** `one_to_one` promises at most one source row for a target row, beside at most one target row for a source row. `spec/VOCABULARY.md` says so.
2. **The contradiction.** Matched source rows are `source_rows - orphans_left`, and matched target rows are `target_rows - orphans_right`. More matched source rows than matched target rows contradicts `one_to_one`: each matched source row meets a matched target row, so one of these meets two source rows. No `fan_out` result is needed for that.
3. **The record.** The four counts come from one record, the one that speaks for the `join_match` probe of the relationship (D-033, D-039, D-041), as in the join table of a layer. It is not simply the newest by date, and counts of two records are never put together.
4. **The gate** fails a `reviewed` layer whose `joins` hold a contradicted relationship: stage `layers`, code `contradicted_one_to_one`, one finding for each layer and relationship, with both numbers. For any other layer, and for a relationship no layer reads, `fact status` names it with both numbers and nothing fails.
5. **Unknown stops nothing.** No record that speaks, a record without one of the four counts, counts that contradict each other (D-049) and a target of which no row was read (D-037) cannot be compared. For a relationship a layer reads, `fact status` says that the source side is not compared and why, and the gate prints a `not checked` line for a `reviewed` layer.
6. `expected.repeated_rows` (D-056) is no exception. It is about a source row that meets several target rows, the other direction.
7. Equal counts, and fewer matched source rows than matched target rows, are no contradiction. No other cardinality is judged.
8. `fact migrate` names the layers the code stops.

Nothing of D-029, D-060 or D-064 is replaced: they read a cardinality as it is declared.

## Consequences

- A model that passed the gate fails it when a `reviewed` layer reads a `one_to_one` relationship whose counts contradict it. The author states the cardinality the rows have, or runs the probe again and takes the result in. With `many_to_one`, D-029 and D-060 then ask about the measures the join repeats.
- **Not seen: a relationship without usable counts.** A new relationship is not checked until its `join_match` result is taken in.
- **Not seen: equal counts where both ends repeat.** When source row A meets target rows X and Y, and source row B meets X, two source rows and two target rows are matched, and A and X each meet two. Equal counts prove the promise only when a `fan_out` result on the same data shows at most one target row for each source row, `max_fan_out <= 1` or `repeated_rows = 0`: then each matched source row meets one target row, so as many target rows as source rows leaves one source row for each matched target row. A target row without a partner meets none, which the promise allows. A `fan_out` result that meets its bound only by a positive `expected.repeated_rows` (D-056) proves nothing here: two source rows and two target rows of one key, with two such rows stated, meet both bounds, and each row meets two.
- A new `join_match` result can fail a layer though no file of the layer changed.
- A record on synthetic data is read when it is the one that speaks, as everywhere else (D-039).
- No probe, no schema key and no fingerprint changes. No outcome of an equivalence run changes.
- No accepted entity file of the three examples declares `one_to_one`, and their output is unchanged.

## Evidence

- Maintainer decision, 2026-12-28: the comparison with the counts, by the record that speaks, with unknown counts reported and stopping nothing. A probe of the source side, and a rule that asks evidence for every `one_to_one`, were left out. A second decision, 2026-12-29: equal counts prove the promise only with at most one target row measured for each source row; meeting a stated allowance is not enough.
- `tests/gate/test_contradicted_one_to_one.py`: the Chinook copy, proven and stopped by this code alone; two records of which the newer does not speak, with the contradiction in either; each kind of unknown count; a draft; a relationship no layer reads; the other cardinalities; and the comparison against SQLite over every pair of small tables, where a contradiction always has a target row with two source rows, and none is missed when no source row meets two target rows.
