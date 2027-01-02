# D-090 Rollups that differ share no probe

Date: 2027-01-01 · Status: accepted
Platform that forced it: SQLite (`tests/fixtures/hard-cases/layer-minimal`)

## Context

D-020 gives each declaration of a rollup one probe. The ID of the probe is made from the measure, the entity and the key of the hierarchy, and each underscore becomes a hyphen. So two declarations can get one ID: the measures `jobs_total` and `jobs-total` over `areas.in-state`, or a measure `jobs` of two layers over one hierarchy. `fact probe generate` wrote one file for both, with the query of the declaration it came to last, and `fact status` read its result for each of them. With `employment.employment + 3` in one and `employment.employment` in the other, one result called both measured or both out of range, and the order of the measures decided which.

Most declarations with one ID are harmless: two layers that write one measure alike mostly ask for the same query, and then one result is right for both. The command has to tell these from the others.

## Decision

This adds an exception to "one probe per declaration" of D-020. D-033 and D-087 stay as they are, and so does the way an ID is made.

1. **The comparison.** All declarations of the model with one ID are compared, whatever `--source` or `--set` says. They are the same rollup in two cases only:
   1. `fact probe generate` builds a probe document for each, and the documents are equal in every key, the SQL as its text. A file written by hand under the ID does not change what is built.
   2. It builds a document for none of them, and `hierarchy`, `field` and `suppressed` of the item and `expression` and `grain` of the measure are equal as declared.
2. Where all are the same rollup, the ID is no reason against a probe: they share the one that they get, or the file written by hand, as before.
3. Otherwise the ID is **shared by different rollups**, and it tests none of them, also not two among them that are the same. `fact probe generate` writes no probe under it, names its rollups as skipped, each with the others (with `--source` those of the layers it selects), and removes a file it wrote under it before, within the limits of `--source`, `--set` and the dialect of its entity. `fact status` counts each of them as `no probe applies`, before and after that command, whatever file and records have the ID. A file written by hand is kept and tests none of them.
4. **No equivalence is inferred.** Two spellings with the same answer are refused like any two that differ when the generated documents differ: `employment.employment` and `(employment.employment)`, or the grain fields `[area_code, industry_code, year]` and `[year, industry_code, area_code]`. A difference that generation drops, such as the spaces around an operator or the place of the rollup's own `field` in the grain, leaves one document and one probe. Where no probe is built the declared texts are compared, so there such a difference counts too.

## Consequences

- This is an incompatible change of what the two commands answer. A model with such an ID can lose a measurement that was right: two layers that write one measure in two spellings shared a correct result, and both are `no probe applies` as soon as the model is opened with this version. So are two whose right result came from a file written by hand, where no probe is built and one of the compared texts differs in anything. The evidence record and its citation stay.
- Three ways give the measurement of such a pair back, where nothing else stands against its probe (example in `spec/VOCABULARY.md`, "Rollups that share an ID"). Write both declarations as the measured one was written, with the same predicate behind `suppressed`, and generate: the same probe returns, and its result counts again. Write both alike in a way that gives the probe another fingerprint: an old result that names its fingerprint does not stand (D-033), and the probe has to be run again. One that names none can still stand by D-033, so run the probe again all the same. Give the measure that was not measured another ID: only its new probe has to be run. Where no probe is built and the file is one written by hand, equal texts take the refusal away with no new file. Settling the ID takes away only this reason against a probe. The other rules for what a probe can test stay: a rollup over a hierarchy whose join is `areas.area_code <> '10'`, for example, which compares no row with another, is `no probe applies` with or without it.
- To recognise equivalent spellings would keep those measurements. It needs a list of the differences that are safe, and a rule for which of two queries and fingerprints stays. A wrong entry in that list would bring back a result that stands for another rollup, so it was not chosen.
- A second ID for one of the declarations was not chosen either: it changes the rule for IDs, and records and files written by hand lose their probe.
- Two measures of one layer with one ID still pass the gate. Only their common probe ends.

## Evidence

- Maintainer decision, 2027-01-01.
- `tests/probes/test_shared_rollup_id.py`: the refusal, the controls that keep their probe, the loss on upgrade for both spellings, and the three ways back.
