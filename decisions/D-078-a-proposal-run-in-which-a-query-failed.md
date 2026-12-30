# D-078 A proposal run in which a query failed is not a success and keeps a draft it would shorten

Date: 2026-12-28 · Status: accepted
Platform that forced it: none (a copy of the Chinook example on SQLite with one table dropped between two runs)

## Context

`fact propose keys` and `fact propose joins` write one draft per source, `drafts/<source>/keys.yaml` and `joins.yaml`. A second run replaces it.

A run in which every query failed writes no file and returns 1. `spec/SPEC.md` stated the rest in words: "a run in which some queries failed writes the file, names each failed query under `skipped`, says how many failed, and exits 0". D-044 closed the same gap for `fact probe run` and named this one without covering it.

On a copy of the Chinook example with the snapshot kept and the table `PlaylistTrack` dropped:

| Command | Queries | Failed | Lost from the draft | Exit code |
| --- | --- | --- | --- | --- |
| `joins` | 342 | 1 | 4 of 27 `candidates`, 8 of 90 `low_in_target` | 0 |
| `keys` with two `--key` | 4 | 2 | 1 of 2 `named` | 0 |

A draft is a proposal, so nothing a fact cites is lost. The harm is a success that a script reads, and a draft that reads as complete. The `keys` case shows that the candidates alone do not tell: there were none in both runs. The `joins` case shows that the failed query alone does not tell either: the scan of the table failed, and the joins were never tried.

Three ways were open: a non-zero exit code and a draft that is kept when a result would be lost; the exit code alone; no change.

## Decision

1. A run of `fact propose keys` or `joins` in which a query failed and another one answered returns 1 and names each failed query on standard error, by the ID that `skipped` uses.
2. Such a run does not replace the earlier draft when that draft holds a result that names a table a failed query read, and the new run has no such result. It writes no file and says that the draft is kept.
3. The results are the entries of `candidates`, `low_in_target`, `targets_that_repeat`, `targets_not_unique`, `rows_per_version` and `records` in `joins.yaml`, and of `objects` (each of its candidates), `named` and `records` in `keys.yaml`. `skipped` and `skipped_by_type` say what was not measured and are no results.
4. Two entries are the same result when they stand in the same list and are about the same thing, whatever their counts: the same join, the same table and columns, in `rows_per_version` also the same `start` and `end`, and in `records` the same `id`. The columns count in their order, as they do in the ID of the record: a key measured as `(x, y)` is not the entry `(y, x)`. An entry that moved to another list is not the same result.
5. What an entry names:
   - An entry with an `object` names that table of the snapshot, by its physical name. `OrderLine` is not `order_line`, though both give the entity ID `order_line`.
   - An entry of `candidates`, `low_in_target` and `targets_that_repeat` holds entity IDs only. It names every table of the snapshot with that ID, so in doubt the draft is kept. The entries of two tables with one ID can read the same. The draft does not say which table an entry is of, so they are counted: when the new run has fewer of them, a result is lost.
   - A record holds no table. It names the tables of the entry whose `evidence` cites its `id`. A record that no entry cites names no table, and no table is read out of the text of an ID.
6. A run with a failed query that loses no result writes its draft, says so, and returns 1. When the draft already holds the same text, the command says that it is unchanged and that an earlier run wrote the same results.
7. An earlier draft that does not read as YAML, is not UTF-8 text, or is not a mapping, holds no result, and the run replaces it. A value that Python refuses, such as a whole number of more than 4,300 digits, makes the whole file one that does not read, whatever else it holds; the command never writes one. This holds for the draft that the run writes. Any other file that a command reads is treated as before.
   An error of the file system, such as a disk that fails or a right that is missing, says nothing about what the draft holds. When the draft cannot be read, the command writes no file, says that what is there is kept, and returns 1. When the draft cannot be written, such as on a full disk, the command says so and returns 1. Both hold also when no query failed, and a failed query is named in both. A new draft takes the place of the earlier one only when it is written whole, so a write that stops in the middle leaves the earlier draft. Only in a folder that takes no new file, or at a path that is no plain file, is the draft written in place.
8. A shorter list without a failed query is no loss: the draft is replaced and the command returns 0.
9. A run in which every query failed is as before: no file, exit 1, and one message that names no query.

## Consequences

- A script that went on after `fact propose` with some failed queries now stops there.
- The results of a run whose draft was kept are not written. Run again when the cause is gone. When a table is really gone, take a new snapshot: the command then asks nothing of it, no query fails, and the draft is replaced. Removing the draft by hand lets the next run write its own.
- A failed range query (D-055) still leaves the inclusion under `candidates`, and a failed query for rows that follow (D-059) still leaves the table to be judged by the others. When the earlier draft held an entry under `low_in_target` or `rows_per_version` that the new run does not have there, the draft is kept.
- A failed count of a pair of columns in the target leaves the join under `candidates` with a coverage of 0. It is about the same thing as the earlier entry, so it is no loss by itself, whatever its counts (point 4). The failed query is named.
- A result can be missing for another reason than the failed query, such as rows that changed. When it names a table of a failed query, the run cannot tell, and the draft is kept.
- When two tables have one entity ID, an entry of the one that is new can stand in for an equal entry of the other that is lost. The draft is then replaced.
- One exit code, 1, for every run that is not a success; the text says whether the draft was written, was unchanged, was kept or could not be written.
- No schema change, no key and no value. What a draft holds is not changed, and `fact probe run` is not changed.

## Evidence

- `tests/propose/test_run_where_some_queries_fail.py`: a result only in `candidates`, only in `low_in_target` and only in `named`; a connection lost in the middle; no earlier draft; a draft that does not name the failed table; two tables with one entity ID; a record with another ID, and one that no entry cites; drafts that do not read; a draft that cannot be read at that moment; a write that stops in the middle; a shorter list without a failed query; each list by what its entries are about.
- On the copy of the Chinook example above: exit 1 for both commands, both drafts byte for byte as before. With the drafts removed first, both are written, exit 1. After a new snapshot, `341 queries`, exit 0, the draft replaced with 23 candidates.
- Maintainer decision, 2026-12-28: the first of the three ways.
