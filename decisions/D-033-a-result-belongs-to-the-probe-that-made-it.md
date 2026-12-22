# D-033 A result belongs to the probe that made it

Date: 2026-12-22 · Status: accepted
Platform that forced it: none (review of the core)

## Context

An evidence record of a probe named the probe by its ID only. When a join, a current-row rule, a `values` list or a bound is edited, `fact probe generate` writes the probe again under the same ID with another query, and the record made by the query before still stood for it: `fact status` counted the element as `measured`, the `evidence` stage passed, and the fact cited a count of something the model no longer says. D-032 left this open by name. D-027 ties an accepted equivalence run to the files it was made on; nothing tied a probe result to its probe.

On a copy of the Chinook example, with the join of `invoice_line.to-track` changed to a wrong one and the probe written again, `fact status` said `measured 18, not run 0`.

## Decision

1. A probe has a **fingerprint** of what it tests: `sha256:` and the SHA-256 of its query and its `expected` bounds. The query is read from the probe's SQL in the probe's dialect and written back with no dialect, so the layout of the text changes nothing and the probe has one fingerprint in every dialect it is rendered for. SQL that does not parse is taken as its text with white space collapsed. The ID, the kind, the fact and the note are not part of it. The fingerprint is computed from the probe file each time; it is not a key of the probe. A probe written by hand is fingerprinted the same way.
2. A result line names it under `probe_fingerprint`: the scripts `fact probe render` writes and `fact probe run` both print it. `fact probe intake` writes it into the evidence record under the same key.
3. Intake rejects a result line whose fingerprint is not the one of the model's probe now, with the probe and the reason, and writes no file for it: the result was made by another query. A line without a fingerprint (an older script, a runner written by hand) is taken in as before; its record holds no fingerprint, and intake counts such results on a line of its own. Intake never gives a result the fingerprint of the probe as it is now by itself.
4. A record that names a fingerprint other than its probe's is not a record of that probe. For `fact status` the newest record of a probe is the newest that is not `retracted` and names the probe's fingerprint or none. An element whose probe has records and none of them made by the probe as it is now is `not run`, with the reason `the probe changed since its last result`. The join table of a layer reads its counts by the same rule.
5. Gate, `evidence` stage, code `probe_changed`: a fact fails when it cites a record, not `retracted`, that names a fingerprint other than its probe's, unless it also cites a record of that probe that names the probe's fingerprint. The fix is to run the probe again and take in the result, or to remove the citation. The record is kept as it is, and the citation beside a newer one may stay: it is the history of the fact.
6. A record without a fingerprint keeps its standing: a change to its probe is not seen. `fact status` counts such records, the newest of each probe, in the line `probe records without a probe fingerprint` and names the action. `fact migrate` reports the same count.
7. `fact migrate --stamp-probe-fingerprints` writes into each of those records the fingerprint of its probe as the probe file is that day. It is a statement of the person who runs it, that each record was made by its probe as it is; the framework cannot check it, since an older record does not say what its query was. Only the newest record of each probe is stamped. From then on a change to the probe is seen.

## Consequences

- Schemas 2.5.0: the optional key `probe_fingerprint` on an evidence record and on a probe result, of the form `sha256:<64 hex digits>`; on an evidence record it needs `probe`. A 2.4.0 model validates.
- What the gate accepts changes: a model whose records name fingerprints fails in `evidence` after a probe changes, until the probe is run again or the citation is removed. A model whose records name none passes as before, and `fact status` and `fact migrate` say how many there are.
- The fingerprint covers the whole query. A release that changes the SQL `fact probe generate` writes for a kind, as D-032 did, makes every record of that kind a result of another query once the probes are generated again: the elements are `not run` until the probes are run again. That is what happened, and the changelog of such a release must say so.
- The neutral text of a query is written by sqlglot. A sqlglot release that writes the same query in other words would change every fingerprint; the gates of the three examples fail in `evidence` then, before a release.
- A changed primary key was not affected before (the element becomes `no probe applies`) and is not affected now.
- The Chinook example: its probes are generated again with the SQL of D-032 and run again on its seeded SQLite file under the date of its pin, as its README describes; its records hold the row counts and the fingerprints. The TPC-H probes are generated again; its records, and those of QCEW, are stamped, because their data is not at hand here (TPC-H needs the DuckDB extension, QCEW the published BLS files). Their probes' SQL gained a count since those records were made (D-032), so the stamp states more than is known for them; the line `confirmed probe records without a row count` still names them, and a run on their data replaces them.
- A second run on the same day replaces the record of the first under the same ID. Whether a fact may go on citing a record that no longer confirms is not decided here.
- `rollup` with `parents_compared: 0` is as D-032 left it.

## Evidence

- `tests/probes/test_probe_fingerprint.py`: a result line and its record name the fingerprint; a probe generated again keeps it and its evidence; the probes of one model generated for SQLite, PostgreSQL and DuckDB, and every probe of the three examples rendered in the three dialects, have one fingerprint each; a probe written by hand has the fingerprint of the same query however it is laid out; a changed join, current-row rule, `values` list and bound each leave the old record behind, fail `evidence` with `probe_changed`, and pass again after a new result or without the citation; the reproduction on Chinook ends with the join `not run` and the gate failing in `evidence`; intake rejects a result of another version and counts one without a fingerprint; the scripts run through the SQLite shell and `psql` 16 print the fingerprints; `fact migrate` counts and stamps.
- `tests/fixtures/hard-cases/probe-changed-join`, `probe-changed-current-row-rule`, `probe-changed-values`: three models that fail `evidence` with `probe_changed`.
- Maintainer decision, 2026-12-22: records without a fingerprint are stamped by an explicit command of `fact migrate`.
