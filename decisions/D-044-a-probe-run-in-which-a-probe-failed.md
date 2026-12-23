# D-044 A probe run in which a probe failed is not a success and keeps the counts of the day

Date: 2026-12-23 · Status: accepted
Platform that forced it: none (the Chinook example on a local PostgreSQL whose connection was cut during a run)

## Context

`fact probe run` writes `probes/results/<source>@<day>.jsonl`, one file per source and day. A second run of the day replaces the file.

A run with no probe to run, and a run in which every probe failed, write no file and return 1. `spec/SPEC.md` stated the rest in words: "a run in which some probes failed writes the file, with an `error` line for each, and exits 0".

That rule lost counts. On a copy of the Chinook example whose results file of the day held 57 counts, the connection was cut after the second probe of a second run. The file then held 2 counts and 55 `error` lines, and the command returned 0. One probe that answers before the connection is lost was enough. The same with one table dropped: 4 counts of 57 replaced, exit 0, and `fact probe intake` of that file returned 0 too.

A count is lost when it was run, not yet taken in by `fact probe intake` and not committed. The exit code 0 is the more frequent harm: a script goes on to the intake after a run that lost its connection.

Four ways were open: a non-zero exit code and a file that is kept when a count would be lost; the exit code alone; keeping the earlier line of a failed probe in the new file; no change. The third puts lines of two runs under one header, and `pin`, `environment` and `data_quality` are stated once per file.

## Decision

1. A run of `fact probe run` in which any probe failed returns 1.
2. Such a run does not replace the results file of its source and day when that file holds a result line (a line with `measurement`) for a probe that failed now. It writes no file, says so on standard error, and names each failed probe, with the ones whose count is kept.
3. A run for a day without a file, and a run that would turn no result line of the file into an `error` line, writes its file as before, names each failed probe on standard error, and returns 1 when a probe failed.
4. A line of the file that does not read as JSON, or that holds an `error`, is no count.
5. A run with no probe to run, and a run in which every probe failed, are as before: no file, exit 1.

## Consequences

- A script that went on after `fact probe run` with some failed probes now stops there. To take in the counts that were read, run `fact probe intake` on the file by hand: the file of a run that lost no count is written.
- After a run that wrote no file, the counts of the run are not kept. Run again when the cause is gone, or with `--date` of a day without a file.
- One exit code, 1, for every run that is not a success; the text says whether a file was written.
- The check reads the probe ID only. A count that an older version of the probe made (another `probe_fingerprint`) is kept too.
- A probe that the file holds and the run no longer has (the probe was deleted, or is not written for the dialect) is not a failed probe: the file is replaced without its line, as before.
- No schema change, no key and no value. The results file and `fact probe intake` are not changed. The scripts of `fact probe render` are not changed: they print to standard output and the owner chooses the file.
- `fact propose keys` and `joins` have the same gap (a run in which some queries failed replaces the draft and returns 0). This record does not cover them.

## Evidence

- `tests/probes/test_run_where_some_probes_fail.py`: a day without a file, a file whose count would be lost, a file that holds no count of the failed probes, another day, a file that does not read.
- On a copy of the Chinook example with the table `PlaylistTrack` dropped: `57 probes run, 4 failed`, exit 1, the file of the day kept byte for byte, four `failed <probe>: its count is kept` lines; for a day without a file the file is written with 53 counts and 4 `error` lines, exit 1.
- Maintainer decision, 2026-12-23: the first of the four ways.
