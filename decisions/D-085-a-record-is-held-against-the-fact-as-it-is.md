# D-085 A record is held against the probe of the fact as it is now

Date: 2026-12-31 · Status: accepted
Platform that forced it: SQLite (`examples/chinook`)

## Context

The stage `evidence` compared a cited record with the probe file its `probe` names (D-033, item 5). A generated file is as old as the last `fact probe generate`, so the verdict on a changed fact depended on which command ran last. With the join of `track.to-genre` changed to `track.MediaTypeId = genre.GenreId`, or with `AND 0` added to it, the gate passed after no generation and after `fact probe generate --set volatile`, and failed after `fact probe generate`. With a model text put back after a generation it failed, though the record was made by the query of the fact as it is.

The gate can make the probes in memory. A difference from the file then has two causes that look the same: the fact changed, or a release of FactModel or of sqlglot words the query in another way. Between 0.8.0 and 0.9.0 the generator gave 33 of the 57 Chinook probes another fingerprint with no change in the model. A gate that always judged by the probe in memory would fail such a model at the first check after an upgrade.

## Decision

This changes what the record of D-033, item 5, is compared with. Which records stand for a probe (D-033, item 4; D-041), the code `probe_changed`, its message and its fix stay as they are, and so does D-033.

1. **The mark.** `fact probe generate` writes the optional key `generator` into each file it writes: `revision`, a whole number that a release raises when it changes a generated query, and `sqlglot`, the version of sqlglot. The key is no part of the fingerprint. The command writes a file whose mark is not its own again, also when nothing else in it differs. A file has the **running mark** when both values are those of the installed FactModel and sqlglot.
2. **The probes in memory** are the ones `fact probe generate` with no option would write for the model as it is now. Two facts can give two probes under one ID; both count. There is none for an ID that the command keeps for a probe written by hand, for an entity it skips, or for a fact that a probe of the model tests under another ID.
3. **The rule.** For a cited record, not `retracted`, whose `probe` is the ID of a generated file of the model (one whose whole first line is the generated header; any other probe file is written by hand, whatever keys it holds), with at least one probe in memory under that ID:
   1. The file has the running mark: the record is judged against the probes in memory, and not against the file. It has to stand for each of them, or the same list cites a record of that probe that does.
   2. The file has another mark or none: nothing says whether the fact or the generator changed. The record is judged against the file, as before.
   3. In both cases a file whose fingerprint is not that of each probe in memory under its ID is named in one `not checked` line, which says what the records were judged against. It changes no verdict.
   4. When the probes cannot be made of the files of the model, such as with a dialect that sqlglot does not know, where the command ends with an error, there is none in memory. Every citation is judged against the files, and one `not checked` line gives the reason. While a file of the model does not load or repeats an ID (D-073), the files are used too, and the gate fails for that file.
4. Every other citation is judged as before. That is a record whose probe has no file in the model, a record of a probe written by hand, and a record of a fact that gets no probe now, such as a primary key that was taken off. D-076 and D-084 hold for the last kind where they name it.
5. The gate writes, changes and removes no file. It reads the files of the model alone: where `probes/` is a link into a folder such as `drafts/`, a file there is not read, and decides nothing, though the command sees it. Nor does the gate look at what is in `probes/` and is no file of the model, such as a folder `x.yaml` or a broken link, on which the command ends.

## Consequences

- This changes what the stage accepts. A model whose fact changed after this release generated its probes turns red at the next check, and no longer only after the next generation. A model whose text was put back turns green.
- **Files of an older release have no mark.** Until `fact probe generate` runs once, their records are judged as before: a changed fact passes until then. `--set volatile` gives the mark to the files it writes and to no other.
- **After an upgrade that raises the revision** the files have another mark, and nothing fails for the upgrade. After the first `fact probe generate` of that release a citation that names the fingerprint of the older query fails with `probe_changed`, as before.
- **A new version of sqlglot alone changes the mark**, also when it changes no query. sqlglot is not pinned for a user, so two people with two versions write each other's files again, and the one whose version is not in a file has its records judged against the file.
- A generated file that a person edited under its header and mark is read as the probe of the fact as it was. A record of the edited query fails before the next generation too.
- `fact probe generate` no longer writes over, or removes, a file with more on its first line than the header, such as `- edited locally`. It took such a file for its own, and now keeps it as written by hand. The gate reads the header the same way, also in D-076, item 1.3, and D-084, item 1.3: a record of such a file is held against the file and gets no `probe_gone`, so a model with one can turn green at once.
- **The revision is raised by hand.** A release that changed a query and kept the number would fail models that did not change. A test holds the fingerprints of a fixed model beside the revision.
- **Two facts whose probes differ and get one ID**: in a file with the running mark, each citation of a record that names a fingerprint fails, before and after a generation, because the record stands for one of the two at most. Before, the facts passed or failed by the order in which the command wrote them. The fix is another key for the fact that the record does not belong to, or the citation taken off.
- `fact migrate --stamp-probe-fingerprints` writes the fingerprint of the probe file. The file can hold another query than the one of the fact as it is, and then the stamp says so of the record too. A stamp after a generation gives an older record the fingerprint of the new query, and the gate cannot see that. The command stamps every such record of the model at once, so before it run `fact probe generate`, and for each fact that changed after its measurement run the probe again and take its result in.
- `fact status`, the join table of a layer and `fact probe intake` read the probe files, as before.
- A release before this one refuses a probe file with the key `generator`, as it refuses any key it does not know.

## Evidence

- `tests/probes/test_generator_mark.py`: ten changes of the Chinook example and none with the running mark, four of the changes with another mark and without one, each after no generation, `--set volatile` and a full one; the edges of the rule; the fingerprints of the fixed model.
- The Chinook example of 0.8.0 and of 0.9.0, as released and after `fact migrate --stamp-probe-fingerprints`: this change alters no verdict of the stage, before and after each generation.
- sqlglot 30.24.0 and 30.41.0 give the 161 probes of the three examples the same fingerprints.
