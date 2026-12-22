# D-039 A record on data the model counts speaks before a newer one on other data

Date: 2026-12-22 · Status: accepted
Platform that forced it: the QCEW example (seeded SQLite rows beside the published rows)

## Context

D-014 says only a result on representative data confirms a fact; a result on synthetic or unknown data is taken in as `inferred` and cited beside it. Section 10 of the vocabulary says which record speaks for a probe that has several: the newest by `read_on`, then ID. It did not read the data.

So a results file of a test fixture, taken in after the run on the platform's rows, spoke for every probe. On a copy of the QCEW example, after `fact probe intake` of 74 counts on the seeded rows dated after the real run, `fact status` moved the reviewed layer from `measured 34` to `measured 0, inferred only 34`, the layer's join table showed the counts of the fixture under the pin of the fixture (2658 target rows without a source where the published rows hold 519), and the gate passed. A release carries that table.

Three ways were open: rank the records by their data, refuse such a result at intake, or keep the rule and report it.

## Decision

1. A record is **on data the model counts** when its `data_quality` is `representative`, or when the model sets `treat_synthetic_as_representative`.
2. For each probe the record that speaks is: of the records that stand as its results (D-033), the newest on data the model counts; when there is none, the newest of the others. Newest is as before: the latest `read_on`, then the greatest ID.
3. `fact status` reads its classes from that record. The join table of a layer, `fact lookup --layer` and the check of D-034 read their counts from it: the `join_match` record by this rule, and the `row_count` record of the same source and pin by this rule too.
4. Only the data ranks, not the status. A newer record on data the model counts that read no row still speaks before an older one that read rows (D-032, D-037 item 3).
5. Intake is as D-014 left it: a result on other data is taken in as `inferred`, cited, and opens a finding when it is out of range. `fact probe intake` says on a line of its own how many of the results it took in stand beside a record on data the model counts and do not speak for their probe. It counts a result so only when such a record still stands after the intake.
6. `fact status` counts under `probe records without a probe fingerprint` and `confirmed probe records without a row count` the record that speaks, and `fact migrate --stamp-probe-fingerprints` stamps that record.

## Consequences

- A model that holds a record on synthetic or unknown data newer than one on representative data reads the older one again: its elements go back from `inferred only` to the class of the real record, and its join table shows the counts of the real rows after `fact project`. Until then the `derived-not-authored` stage fails with `derived_file` for that layer.
- A model that sets `treat_synthetic_as_representative` is not changed: every record counts. A model whose records are all on one kind of data is not changed. No committed file of the three examples changes.
- A newer result on other data that is out of range no longer puts its element in `out of range`. Its finding is open and `fact status` lists it.
- A probe with records on other data only is `inferred only` as before, and a later result on representative data speaks for it at once. So does an older one: a record on representative data speaks whatever its date.
- No schema change and no key. The schema version stays 2.5.0. Section 10 of `spec/VOCABULARY.md` holds the rule.
- Not decided here: records of two environments that are both representative are still ranked by date alone.
- An open limit, not decided here: this rule ranks only the records that stand, and D-033 item 4 is as it was. When a newer result on other data names a probe fingerprint and the records on data the model counts name none, those records no longer stand and the newer result speaks: the element is not `measured`, and the join table shows its counts. `fact probe run` and the rendered scripts name a fingerprint on every line, so a model whose records on representative data were made before the fingerprint meets this with its next run on other data. The gate fails in `evidence` with `probe_changed` only where a fact, a finding or a layer cites one of the records that stand no longer; for a probe whose record nothing cites it passes. `fact probe intake` names each such probe on a line of its own with two actions: run the probes on the representative data again, or run `fact migrate --stamp-probe-fingerprints` before such a file is taken in, after which the records on representative data stand.

## Evidence

- `tests/probes/test_record_that_speaks.py`: a model with a record on representative data and a newer one on synthetic data keeps `measured` and the counts of the first in the join table and in `fact lookup`; the same model with `treat_synthetic_as_representative` reads the newer one; a probe with synthetic records only is `inferred only`; a newer empty read on representative data is `read no row`; a newer synthetic result out of range leaves the class and opens its finding; intake prints the line of item 5; `fact migrate` stamps the record that speaks; the reproduction on a copy of the QCEW example ends with `measured 34` and an unchanged join table. The open limit: with fingerprints on the 74 synthetic results no element is `measured`, intake names the 74 probes as speaking now and none as standing beside, and the gate fails with `probe_changed`; with one such result, for a probe whose record nothing cites, the element leaves `measured`, intake names the probe, the join table takes its counts and the gate passes.
- The committed join tables and `fact status` texts of the examples are as before (`tests/core/test_join_unmatched.py`, `tests/examples/`).
- Maintainer decision, 2026-12-22: records on real data speak first.
