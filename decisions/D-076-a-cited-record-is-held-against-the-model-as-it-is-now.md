# D-076 A cited record is held against the model as it is now

Date: 2026-12-28 · Status: accepted
Platform that forced it: none (review of the core, on copies of the Chinook example)

## Context

D-033 fails a fact that cites a record made by an earlier form of its probe. The gate found that out by comparing the record with the probe file of the model. A probe file is as old as the last `fact probe generate`, so the verdict was about the file and not about the fact. On a copy of Chinook, with the join `track.GenreId = genre.GenreId` measured and cited:

| Change of the model | No generation | `--set volatile` | Full generation |
| --- | --- | --- | --- |
| The join gets `AND track.GenreId = track.MediaTypeId`, a form with no probe | pass | pass | pass, the files are removed |
| The join reads `track.MediaTypeId` | pass | pass | `probe_changed` |
| The primary key of `track` becomes `GenreId` | pass | `probe_changed` | `probe_changed` |

In the first line 34 tracks find a genre where 296 did, and the join still cites the old count as `confirmed`.

Three ways were open: judge the citation by the model; list it in `fact status` only; or state the limit in the documentation.

## Decision

1. The `evidence` stage makes the probes of the model in memory, as `fact probe generate` writes them now, and holds each cited record of a generated probe that is not `retracted` against them. It writes no file, and the result does not depend on which command wrote the files last.
2. **Origin.** A record is one of a generated probe when its `probe` is the ID the command gives the probe of some kind and fact of the model, and the model holds no file of that ID without the generated header. For a rollup that no measure declares any more, the ID ends in the hierarchy.
3. **The fact changed.** The record does not stand as a result of the probe the model gets now, by items 3 and 4 of D-033 and by D-041, and the fact cites no record of it that does: `probe_changed`, for every generated kind, `key_duplicates` too.
4. **The fact gets no such probe any more.** A citation of a `join_match`, `fan_out`, `value_set`, `current_row_ties` or `rollup` record fails with the new code `probe_gone`, with the reason the command gives, whether or not the record names a fingerprint. These kinds measure the text of the fact. A `null_rate` or `row_count` record is about a field or a table: it stays valid while the field or the table is the same, also when no layer reads the field any more.
5. **The generator changed.** A new release may write the query of the same fact in other words. While the probe file still holds the query the record names, the two queries are compared by what they read: the tables, the conditions, the keys, the values and sums, each in their order, and the bounds of the old one. When these agree, only the words changed, and the citation stands. `fact status` lists it.
6. **By hand.** A file without the generated header is compared with its records as D-033 says. It speaks for its own kind: a `join_match` written by hand does not keep the `fan_out` record of the same join.
7. **What the model cannot tell** stops nothing, and `fact status` lists it with the reason: a record whose ID no fact of the model has and that has no file, an entity without a SQL dialect, a key that gets no probe. Where there is a file, the record is compared with the file, as before. So it is for every record while a file of the model does not load or repeats an ID. A record without a fingerprint that has a probe to be compared with is counted as before (D-033, item 6).

This replaces item 5 of D-033 for generated probes, where it said that the record is compared with the file. Its rule on the newer citation beside an old one, and its other items, stay.

## Consequences

- What the gate accepts changes. A model whose join, list of values, current-row rule or rollup changed to a form with no probe turns red at its next check, and so does one that changed a fact and did not generate its probes again. Take the citation off, or run the probe again and take the result in. The record stays.
- **Limit.** Item 5 needs the old words. Once `fact probe generate` writes the files again after such an upgrade, the record names the fingerprint of a query that nothing holds. That looks like a changed fact, and it fails with `probe_changed` until the probe is run again, as D-033 says in its consequences. A Chinook of release 0.8.0 with stamped records passes before that command and has 33 such citations after it.
- A generator that measures a fact by other conditions, and not only in other words or with one more count, makes item 5 read a changed fact. Such a release must say so, as D-033 asks.
- A record that names the fingerprint of the fact as it is now stands also beside a file that is older or newer than the fact.
- `fact status` still reads the files for what a layer rests on: an element is `measured` until the probes are generated again, though the gate fails.
- No key and no schema change. No record and no citation of the three examples changes, and their gates pass.

## Evidence

- `tests/probes/test_citation_of_a_fact_as_it_was.py`: the three changes above with each command and with none, the same issues and no file written; the five kinds, with and without a new generation and a fingerprint; a field no layer reads and a table with no probe; probes written by hand; probes and records as release 0.8.0 wrote them; pairs of facts that differ in a join, a key, a list, a rule, a table, a bound or a rollup, none of which reads as one fact in other words.
- `tests/probes/test_old_generated_probes.py`: the join whose files the command removes fails in `evidence`.
- Maintainer decision, 2026-12-28.
