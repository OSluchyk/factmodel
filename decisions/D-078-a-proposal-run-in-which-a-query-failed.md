# D-078 A proposal run in which a query failed is not a success

Date: 2026-12-28 · Status: accepted
Platform that forced it: none (a copy of the Chinook example on SQLite with one table dropped between two runs)

## Context

`fact propose keys` and `fact propose joins` write one draft per source, `drafts/<source>/keys.yaml` and `joins.yaml`. A second run replaces it.

A run in which every query failed writes no file and returns 1. `spec/SPEC.md` stated the rest in words: "a run in which some queries failed writes the file, names each failed query under `skipped`, says how many failed, and exits 0". D-044 closed the same gap for `fact probe run` and named this one without covering it.

On a copy of the Chinook example with the snapshot kept and the table `PlaylistTrack` dropped, `joins` ran 342 queries, 1 failed, and `keys` with two `--key` ran 4, 2 failed. Both returned 0. A script saw a success, and the drafts lacked what the failed queries would have measured.

## Decision

1. A run of `fact propose keys` or `joins` in which a query failed and another one answered returns 1 and names each failed query on standard error, by the ID that `skipped` uses.
2. Such a run writes its draft as before, and the line on standard error says so. When the draft already holds the same text, the line says that it is unchanged and that an earlier run wrote the same results.
3. An earlier draft that is not UTF-8 text is replaced, with a failed query and without, as one that does not read as YAML already was. This holds for the draft that the run writes. Any other file that a command reads is treated as before.
4. When the file system refuses to read or to write the draft, the command says so in one line, names the failed queries and returns 1, with a failed query and without.
5. A run in which every query failed is as before: no file, exit 1, and one message that names no query.

## Consequences

- A script that went on after `fact propose` with some failed queries now stops there.
- The draft of a run with a failed query replaces the earlier one, as before, also when that one held results on the tables of the failed queries. Run again when the cause is gone. When a table is really gone, take a new snapshot: the command then asks nothing of it and no query fails.
- A failed range query (D-055) still leaves the inclusion under `candidates`, and a failed query for rows that follow (D-059) still leaves the table to be judged by the others. Both now give exit 1.
- One exit code, 1, for every run that is not a success; the text says what became of the draft.
- No schema change, no key and no value. What a draft holds is not changed, and `fact probe run` is not changed.

## Evidence

- `tests/propose/test_run_where_some_queries_fail.py`: each command with a failed query, without an earlier draft, over one, and over the same one; a connection lost in the middle; drafts that do not read; a draft that cannot be read or written.
- On the copy of the Chinook example above: exit 1 for both commands, with `stats-playlist_track`, and with `rows-playlist_track` and `named-playlist_track-track_id`, on standard error. After a new snapshot, 341 queries and exit 0.
