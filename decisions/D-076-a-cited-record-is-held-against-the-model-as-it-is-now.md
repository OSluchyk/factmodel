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

1. The `evidence` stage makes the probes of the model in memory, as `fact probe generate` writes them now, and holds each cited record of a generated probe that is not `retracted` against them. It writes no file, and the result does not depend on which command wrote the files last, except where items 5 and 7 read a generated file.
2. **Origin.** A record is one of a generated probe when its `probe` is the ID the command gives the probe of some kind and fact of the model, and the model holds no file of that ID without the generated header. For a rollup that is the ID of a measure of a layer over a hierarchy, also when the measure no longer declares it. A rollup of a measure that is not in the model has no such ID. An ID does not tell every fact from every other: `to-genre` and `to_genre` give one, and so do two layers that name a measure alike. A citation is then about the fact it is written on, or the one its finding or hazard names in `about` or `applies_to`, and is judged by the probe of that fact. Where the place names none of them, it fails when it holds for none of the facts with the ID; when it holds for some, item 7 applies.
3. **The fact changed.** The record does not stand as a result of the probe the model gets now, by items 3 and 4 of D-033 and by D-041, and the fact cites no record of it that does: `probe_changed`, for every generated kind, `key_duplicates` too.
4. **The fact gets no such probe any more.** A citation of a `join_match`, `fan_out`, `value_set`, `current_row_ties` or `rollup` record fails with the new code `probe_gone`, whether or not the record names a fingerprint. The message has the reason for which the command skips the probe, or says that nothing in the fact asks for it. A relationship can lack its join probes for one reason and the rollup of each measure for another. The message keeps one reason for a measure with two rollups over one hierarchy, and where several facts have the probe ID and the place names none of them, it has the reason of each that asks for the probe. These kinds measure the text of the fact. A `null_rate` or `row_count` record is about a field or a table: it stays valid while the field or the table is the same, also when no layer reads the field any more.
5. **The generator changed.** A new release may write the query of the same fact in other words. While the probe file still holds the query the record names, the two queries are compared. When one returns every count of the other, each made by the same SQL from the same rows, and the bounds of the old one still hold, the generator only added or left out a count, and the citation stands. `fact status` lists it. Releases up to 0.9.0 also gave the table of a current-row rule another alias, which is no change of the fact either, and wrote a probe for some rules that the command refuses now. When the file holds the query of such a rule as it is written, or a record names it, the citations are held against that query by item 3 and not by item 4, and `fact status` lists those that do not fail. The SQL is compared and not read for its meaning: a reader of conditions would have to know every form that changes nothing, and a form it missed, such as `AND 0`, would keep an old measurement.
6. **By hand.** A file without the generated header is compared with its records as D-033 says. It speaks for its own kind: a `join_match` written by hand does not keep the `fan_out` record of the same join.
7. **What the model cannot tell** stops nothing, and `fact status` lists it with the reason: a record whose ID no fact of the model has and that has no file, an entity without a SQL dialect, a key that gets no probe, an ID of several facts of which the record holds for some (item 2), and a record that holds for the relationship, field or table it measured and is cited on another one, as after a copy or a new key. A citation that is no result of the probe, beside one that is listed for such a reason, is listed too. Where the ID or the dialect is missing and there is a generated file, the record is compared with it, as before, and fails when it is no result of it and no other citation is. One that agrees with the file is still listed: the file says what the fact was, and not what it is. While a file of the model does not load or repeats an ID, the gate compares every record with the files, and fails for that file in an earlier stage; `fact status` stops there (D-073). A record without a fingerprint is counted as before while its probe has a file (D-033, item 6), and listed when it has none or when the file holds the query of another fact than the model has now.

This replaces item 5 of D-033 for generated probes, where it said that the record is compared with the file. Its rule on the newer citation beside an old one, and its other items, stay.

## Consequences

- What the gate accepts changes. A model whose join, list of values, current-row rule or rollup changed to a form with no probe turns red at its next check, and so does one that changed a fact and did not generate its probes again. Take the citation off, or run the probe again and take the result in. The record stays.
- **Limit.** Item 5 needs the old words. Once `fact probe generate` writes the files again after such an upgrade, the record names the fingerprint of a query that nothing holds. That looks like a changed fact, and it fails with `probe_changed` until the probe is run again, as D-033 says in its consequences. For a rule that the command refuses, a record that names no fingerprint, or that of a query with fewer counts, fails with `probe_gone` then, because the file is removed. A Chinook of release 0.8.0 with stamped records passes before that command and has 33 such citations after it.
- Every query of the three examples that a release from 0.4.0 to 0.9.0 wrote is, by item 5, the query of today or one with fewer counts. A later release that writes the same counts in other SQL would read as a changed fact, so it has to extend item 5 for the form it leaves; the gates of the examples fail until it does.
- The same limit holds for a model that keeps no probe files at all: nothing holds the old query there, so a record of an older release fails after the upgrade.
- A finding, a hazard or a layer that cites such a record fails too, as D-033 has it for `probe_changed`: also a finding that was the reason to change the fact. It can cite the record of what was read instead.
- A record that names the fingerprint of the fact as it is now stands also beside a file that is older or newer than the fact.
- `fact status` still reads the files for what a layer rests on: an element is `measured` until the probes are generated again, though the gate fails.
- No key and no schema change. No record and no citation of the three examples changes, and their gates pass.

## Evidence

- `tests/probes/test_citation_of_a_fact_as_it_was.py`: the three changes above with each command and with none, the same issues and no file written; the five kinds, with and without a new generation and a fingerprint; a field no layer reads and a table with no probe; probes written by hand; probes and records as release 0.8.0 wrote them; pairs of facts that differ in a join, a key, a list, a rule, a table, a bound or a rollup, none of which reads as one fact; a rollup with a long name, whose ID is cut; a probe written by hand under the name of a rollup; two relationships, fields, tables and rollups with one probe ID, of which one changed.
- `tests/probes/test_old_generated_probes.py`: the join whose files the command removes fails in `evidence`.
- Maintainer decision, 2026-12-28.
