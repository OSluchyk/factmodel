# D-041 A record without a fingerprint stands beside a fingerprinted one on other data

Date: 2026-12-23 · Status: accepted
Platform that forced it: the QCEW example (records of the published rows without a fingerprint, results of the seeded rows with one)

## Context

D-033 item 4 says which records stand as results of a probe: a record that names the probe's fingerprint, and a record that names none only while no record of that probe names one. D-039 lets a record on data the model counts speak before a newer one on other data, and ranks only the records that stand.

The two met in the usual path. The records of a model made before the fingerprint name none. `fact probe run` and the rendered scripts name one on every line. So the next run on a test fixture set every record of the real rows aside, and the result of the fixture spoke. D-039 names this as an open limit. On a copy of the QCEW example, one such result for `join-match-qtrly-to-industry`, a probe whose record nothing cites: `fact status` went from `measured 34` to `measured 33, inferred only 1`, the join table showed 2658 target rows without a source under the pin of the fixture where the published rows hold 519, and the gate passed.

Three ways were open: let the record of the real rows stand, refuse such a result at intake, or keep the rule and the line of intake that names the probes.

## Decision

1. This record replaces the last sentence of the first paragraph of D-033 item 4 for one case, and the open limit of the Consequences of D-039. The rest of both stands.
2. A record that names no fingerprint, on data the model counts (D-039 item 1), stands as a result of its probe while every record of that probe, not `retracted`, that names a fingerprint is on other data and names the fingerprint of the probe as it is now.
3. So a result on a test fixture says nothing against a record of the real rows: both stand, and by D-039 the record on data the model counts speaks.
4. Once a record of the probe names another fingerprint than the probe has now, the probe is seen to have changed: the record without a fingerprint stands no longer, as D-033 item 4 has it, and a later result on other data does not bring it back. Once a record on data the model counts names a fingerprint, the records without one stand no longer either: the probe then has a result on such data that says which query made it.
5. A record without a fingerprint on other data is as D-033 left it: it does not stand beside a record that names one.
6. A model that sets `treat_synthetic_as_representative` has no record on other data, so nothing changes for it.
7. `fact status`, the join table of a layer, `fact lookup --layer`, the `evidence` stage (`probe_changed`) and `fact probe intake` read the records that stand by this rule. The line of intake that named results which set records on counted data aside is removed: no result does so now.

## Consequences

- A model whose records on representative data name no fingerprint keeps them through a run on other data that names one: its elements stay `measured`, its join table keeps the counts of the real rows, and a fact that cites such a record does not fail with `probe_changed`.
- A limit that stays: a record without a fingerprint does not say which query made it. When its probe changed before any record named a fingerprint, the record still stands, and neither the record nor a later result on other data can show it. The SQL of the QCEW probes gained a row count (D-032) after the runs on the published rows, so those records are in this state. D-033 item 6 says the same of a probe with no fingerprinted result; this record widens that state to a probe whose only fingerprinted results are on other data. `fact status` still counts such records in `probe records without a probe fingerprint`. Only a run on the representative data ends it; `fact migrate --stamp-probe-fingerprints` is the statement of a person that the probe as it is made the record.
- A change of the probe after a fingerprinted result exists is seen as before: the element is `not run` with the reason `the probe changed since its last result`, until the probe is run on the representative data.
- `fact migrate --stamp-probe-fingerprints` now stamps the record on representative data after such an intake too, since that record speaks.
- A fact, a finding or a layer that cites only a record without a fingerprint on other data still fails with `probe_changed` once a result names a fingerprint.
- No schema change and no key. The schema version stays 2.5.0. Section 10 of `spec/VOCABULARY.md` holds the rule.

## Evidence

- `tests/probes/test_record_that_speaks.py`: on a copy of the QCEW example, 74 results of the seeded rows that name fingerprints leave `measured 34` and the join table as they were, and no record of the published rows fails the gate; one such result for a probe nothing cites changes nothing and the gate passes; after a change of the probe neither record stands, the element is `not run`, and a new result of the fixture does not bring the real record back; `fact migrate` stamps the real records after the intake; the rule on records built by hand: a record on counted data that names a fingerprint, a record that names another fingerprint, and a model that counts every record each leave D-033 as it was.
- `tests/probes/test_probe_fingerprint.py` passes unchanged: the cases of D-033 are on models whose records are on one kind of data.
- Maintainer decision, 2026-12-23: the real record stays.
