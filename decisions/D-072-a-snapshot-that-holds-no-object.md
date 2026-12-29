# D-072 A read that holds no object is no snapshot

Date: 2026-12-28 · Status: accepted
Platform that forced it: none (the Chinook example on a local SQLite file with a mistyped name)

## Context

`fact snapshot` wrote what its adapter read, moved `current_pin` to it and returned 0, also when the read held no object. SQLite makes an empty file when it connects to a path with no file. So a mistyped name gave `wrote ... (0 objects)`, exit 0, and a source that points at a snapshot of nothing. `fact check` passed. Only the next `fact sync` showed it, as `lost_fact` for all 11 tables of the example.

The cause is not one engine's. An empty DuckDB file, a PostgreSQL schema with no table, an export whose views are empty and a `git` source whose files create nothing gave the same result.

D-032 and D-044 settled the like for probes: a run that read nothing is not a success. They do not cover snapshots, and no rule stated a minimum for one.

Three ways were open: write nothing and exit 1; write the file but leave `current_pin`; refuse only a SQLite file that does not exist. The second leaves the empty file as the latest snapshot, which is the one `fact sync` reads, so every table still counts as lost. The third leaves the other engines and the exports as they were.

## Decision

1. When a read holds no object, neither a table nor a view, `fact snapshot` writes no file, leaves `current_pin` and exits 1. It does not take up an empty snapshot of the same day that a version before this decision wrote.
2. The rule holds for every adapter, one of another package too, and for `--from-export`.
3. The message goes to standard error. It names the source by its ID and the usual causes: a wrong address or schema, or a user without rights. It holds no part of the connection string.
4. The rule guards against an empty read only. It does not say that a read with objects is of the right database.

## Consequences

- A database that is empty on purpose, and a source that lost its last object, cannot be recorded. There is no option for it until someone needs one.
- A script that takes a snapshot before the first load stops with exit 1.
- A wrong database that holds one table or view is still written, and its pin is set.
- An empty snapshot file that a model already holds is not removed, and `fact sync` and `fact draft` read it as before. The schema of a snapshot still allows an empty list of objects.
- The empty file that SQLite makes on connecting stays where it was made.
- The places of statements a `git` source could not read are printed with the refusal, at most ten, because no snapshot is left that lists them. A place with a character that is not printable is quoted and escaped. Of the response of an adapter with a class of its own nothing is printed, also when it takes the name `git`: the schema leaves the values of `extensions` open, so a text there can hold a line of its own.

## Evidence

- `tests/adapters/test_snapshot_with_no_object.py`: SQLite, DuckDB, PostgreSQL, an export and a `git` source with no object each exit 1 with the files of the model unchanged; an empty snapshot of the day is not taken up; a password in the connection string is not printed; one view is enough to be written; an adapter of another package that gives no `source`, or any value where the `git` adapter lists statements, is refused with the same text and nothing more.
- On a copy of the Chinook example with `sqlite:///chinok.db`: exit 1, no file, `current_pin` stays `sqlite:chinook@2026-10-23`. Before: `wrote ... (0 objects)`, exit 0, the pin moved.
- Maintainer decision, 2026-12-28: the first of the three ways.
