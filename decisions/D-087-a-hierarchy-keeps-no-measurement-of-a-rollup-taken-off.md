# D-087 A hierarchy keeps no measurement of a rollup taken off its measure

Date: 2027-01-01 · Status: accepted
Platform that forced it: DuckDB (`examples/qcew`)

## Context

`fact probe generate` writes one `rollup` probe per hierarchy that a measure declares under `rollups`, and its result is cited on the relationship of the hierarchy (D-020). When the rollup was taken off the measure, the relationship kept the records of the rollup as it was, and the stage `evidence` passed: with the old probe file on disk the records agreed with it, and after `fact probe generate` the file was gone and nothing was compared (D-033). D-076 and D-084 ended this for a join and for a list of values, with the code `probe_gone`, and left `rollup` as it was.

One thing differs here. The relationship does not say which rollups it gets: a measure of a layer does, and one relationship can carry the records of several measures. So the gate has to know a record as the one of a rollup from its probe ID, `rollup-<measure>-<entity>-<key>`, and the ID alone does not say where the name of the measure ends.

## Decision

This adds one case to the code `probe_gone` of D-076. D-020, D-033, D-076 and D-084 stay as they are.

1. The stage `evidence` fails a citation with `probe_gone` when all of this holds:
   1. It stands in the `evidence` list of a relationship `<entity>.<key>` itself, not in its `scope_admission`.
   2. The record is not `retracted`, and its `probe` is the ID `fact probe generate` gives the rollup of a measure of the model over that relationship. The measure can stand in any layer. Each measure that gives this ID is a candidate. There can be several: two layers, or one, can hold measures of one ID, and two IDs that differ by `-` and `_` give one probe ID while it is not cut to 64 characters.
   3. The model holds no probe file of that ID, in any folder it is read from, that does not begin with the generated header. Such a probe is written by hand and D-033 holds for it.
   4. No candidate declares a rollup over the relationship: none has an item in `rollups` whose `hierarchy` is the text `<entity>.<key>`. A `hierarchy` that names no relationship of the model declares nothing over another one that looks like it; the stage `layers` names it with `bad_rollup`.
2. **How a rollup record is known.** By a measure that the model still holds, whose ID gives the probe ID together with the relationship of the citation. Not by the form of the ID alone, and not by a probe file. A record whose probe ID no measure of the model gives is of unknown origin and stops nothing.
3. Nothing else decides it: not whether a generated file is there or what it holds, not whether the record names a fingerprint, not the source or the dialect of an entity, not whether `fact probe generate` would write the probe of a declared rollup, and not another relationship whose rollup has the same probe ID (`in-state` and `in_state` of one entity). A citation is judged by the relationship it is written on.
4. A citation that fails with `probe_gone` is not named with `probe_changed` too. The message names the relationship and each candidate.
5. While a file of the model does not load, or repeats an ID or a relationship key as D-073 means it, the rule is not applied: a candidate may be in the part that is missing.
6. **Origin.** As in D-076, a record whose `probe` is the ID of a candidate counts as made by the generated probe, unless item 1.3 says otherwise. One made by a probe written by hand under that ID whose file was deleted since fails too. So does a record made over another relationship with the same probe ID, as measure `a` over `b-c.d` and measure `a-b` over `c.d` have: it is cited at the wrong place.
7. Every other citation is judged as before: the records of a measure that was renamed or taken out of the model, or whose layer was, when no measure of the model gives the probe that ID any more; a declared rollup that changed or that gets no probe; and the same record cited anywhere but in the `evidence` of the relationship that is its hierarchy, such as by a relationship whose rollups have other probe IDs, a hazard, a finding or a layer.

## Consequences

- This changes what the stage accepts. A model in which a relationship cites the measurement of a rollup that its measure does not declare any more turns red at its next check. The fix is to take the citation off, or to put the rollup back if it was taken off by mistake; the record stays. A relationship has to cite something, so one that cited this record alone needs other evidence or `status: unresolved`.
- Taking the rollup off does not remove the old probe file. While it is there, `fact probe intake` of an in-range result can put a citation back on the relationship, and the gate names it. Generate the probes after the rollup is taken off. The command leaves the files of an entity whose source has no dialect; such a file is deleted by hand.
- A measure renamed so that its probe ID changes is not followed: the records of its old ID get no `probe_gone` unless another measure of the model gives that ID, and `fact status` shows the rollup of the new ID as not run. A new name that gives the same probe ID (`annual_employment` to `annual-employment`) changes nothing here.
- `fact probe generate` of 0.8.0 and of 0.9.0 writes a `rollup` probe only for an item of `rollups`, as this version does. So the rule needs nothing for the files of these releases. Releases before 0.8.0 were not compared.

## Evidence

- `tests/probes/test_rollup_a_measure_lost.py`: the rule and what it leaves alone, on copies of QCEW, mostly with no generation, `--set volatile` and a full one.
- The QCEW example of 0.8.0 and of 0.9.0, as released and after `fact migrate --stamp-probe-fingerprints`: no `probe_gone`.
