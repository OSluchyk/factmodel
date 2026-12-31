# D-076 A join skipped as not an equality between its two ends keeps no measurement of its probes

Date: 2026-12-30 · Status: accepted
Platform that forced it: SQLite (`examples/chinook`)

## Context

`fact probe generate` writes no probe for a join such as `track.GenreId = genre.GenreId AND track.GenreId = track.MediaTypeId`: it reads as equalities joined with `AND`, and one of them is not written as a field of one end against a field of the other. The gate compared a cited record with the probe file its `probe` names (D-033), and asked nothing where there was no file. So when the join of a relationship was changed to this form, the relationship kept the `join_match` and `fan_out` records of the join as it was. With the old files on disk the records agreed with them. After `fact probe generate` the files were gone and nothing was compared. Once a join had failed with `probe_changed`, a second change to this form and a full `fact probe generate` ended the failure.

## Decision

1. The stage `evidence` fails a citation with the new code `probe_gone` when all of this holds:
   1. It stands in the `evidence` list of a relationship `<entity>.<key>` itself.
   2. The record is not `retracted`, and its `probe` is the ID `fact probe generate` gives the `join_match` or the `fan_out` probe of that relationship.
   3. The model holds no probe file of that ID, in any folder, that does not begin with the generated header. Such a probe is written by hand and D-033 holds for it. Each ID is judged for itself.
   4. `fact probe generate`, with no option, would print `skipped <entity>.<key>: the join is not an equality between the two ends`. No other reason counts.
2. Nothing else decides it: not whether a generated file is there or what it holds, and not whether the record names a fingerprint. The verdict is the same whichever command wrote the files last, and the gate writes none.
3. A citation that fails with `probe_gone` is not named with `probe_changed` too.
4. While a file of the model does not load or repeats an ID (D-073), and while a source names a dialect that nobody knows, the command does nothing and the rule is not applied. An error on which the command ends for another reason, such as another join it cannot write or a broken link in `probes/`, does not count: item 1.4 asks what it says of this relationship, and the gate knows it from the text of the join.
5. **Origin.** A record whose `probe` is the generated ID counts as made by the generated probe, unless item 1.3 says otherwise. Nothing in a record tells it from one made by a probe written by hand under that ID whose file was deleted since, so that one fails too.
6. Every other citation is judged as before: a join that gets a probe, a changed key, an entity without a SQL dialect, a relationship without a join probe for another reason (`unresolved`, a target set, a text that does not read or compares nothing, a cardinality without a `fan_out` beside a join that gets its `join_match`), records of other kinds, and the same record cited anywhere but in that `evidence` list: by another relationship, a finding, a hazard, a layer or the `scope_admission` of the relationship.

D-033 stays as it is.

## Consequences

- This changes what the stage accepts. A model with such a join that still cites its join records turns red at its next check. The fix is to take the citation off; the record stays.
- The rule reads the model and no older release. A release that no longer writes a probe for a form of a join, with this reason, would fail a model that did not change.
- The rule follows the command and not the meaning of a join. The conditions of the example above written with a lower-case `and` are read as an expression and get a probe, so a citation is judged there by D-033, once the probes are generated again.
- `fact status` still reads the probe files: it calls the join `measured` until the probes are generated again, and `no probe applies` after.

## Evidence

- `tests/probes/test_join_without_an_equality.py`: the rule and what it leaves alone, on copies of Chinook, with no generation, `--set volatile` and a full one.
- 13 forms of one Chinook join given to `fact probe generate` of 0.8.0, of 0.9.0 and of this version: the three skip the same four, so none of these releases measured one of these forms that this version refuses. Releases before 0.8.0 and other forms were not compared.
