# D-052 An inclusion to a target that repeats is measured in two bounded cases and listed apart

Date: 2026-12-24 · Status: accepted
Platform that forced it: a generated health care warehouse (Synthea rows, 22 tables, DuckDB, no declared key)

## Context

`fact propose joins` measures inclusion only towards a unique target (`spec/ALGORITHMS.md`, section 4): a foreign key references a key, and without that rule a constant column is included in every column that holds its value.

D-024 added the names of the targets the command could not use, with two limits: no query is added, and a table that a pair of columns can reference is left alone.

On the warehouse above both limits hid the joins a model needs most:

- A table maps a source identifier of a person to the canonical one. Its identifier column repeats on 15 of 3,543 rows, a rejected match beside the kept one. Fifteen columns of other tables hold only values of that column. None was proposed, and the column was not named, because the table has a unique pair of columns.
- Two tables hold a row per version of a person and of an enrollment. Their identifier repeats 2.2 and 41.7 times a value. Sixteen columns of other tables hold only values of each. None was proposed, and neither column was named: one table has a unique surrogate column, and both are far from "at most two rows a value".

Dropping the uniqueness rule is no answer. Measured on that warehouse, inclusion towards every target that repeats needs 17,472 more queries and returns 702 inclusions at 0.999 or above, most of them a load batch name of three values that every table holds.

## Decision

1. `fact propose joins` measures inclusion towards a target column that is not unique in two cases:
   - **nearly unique**: the rows beyond the first of each value are at most a share of its non-null rows. The share is `--duplicate-share`, default 0.01; 0 turns the case off.
   - **row per version shape**: the column is of type class `integer` or `text`, is never null and repeats; together with one `date` or `timestamp` column that is never null it is unique; and the table holds a second `date` or `timestamp` column.
2. An inclusion at or above the threshold to such a target is not a candidate. It is written under `targets_that_repeat` in `joins.yaml` with its `reason` (`nearly_unique` or `row_per_version`; the shape wins when both hold), the inclusion, the duplicate rows of the target and a measurement record of status `inferred`. It carries no `cardinality`: the counts do not say how many target rows a source row finds. The same pruning applies as towards a unique target.
3. `candidates` are unchanged: a join candidate stays a foreign-key candidate.
4. A table with a column of the second shape is written under `rows_per_version`, and named on the terminal, when at least one included column of another table reaches half of the distinct values of that column. The line says what the counts cannot: whether the table holds versions or events with a start and an end.
5. The pair of the shape is read from the two-column keys already known (declared, or found by `fact propose keys`). A date column that is a key on its own makes the pair unique without a query. Where the key search did not look (the table declares a primary key, or `drafts/<source>/keys.yaml` is absent or was written with `--max-columns 1`), `fact propose joins` measures the pair, one query each.
6. This supersedes two sentences of D-024 for these two cases: "No query is added", and "A table that a pair of columns can reference is left alone". `targets_not_unique` and its rule are unchanged.
7. Column pairs towards a pair that repeats are not measured.

## Consequences

- `joins.yaml` may hold `targets_that_repeat` and `rows_per_version`; each is absent when empty, so a proposal file without such a target is unchanged apart from its query count. No schema changes: the gate never reads `drafts/`.
- More queries. On the warehouse above: 6,719 where the unchanged search runs 6,325 (the same inclusion is asked once).
- The two bounds (0.01, one half) are fitted to one warehouse. The share is a flag; the half is not.
- A table that is not named under `rows_per_version` may still hold a row per version. The absence of a line is no measurement.
- Not found: a history whose identifier and start date repeat together, or whose start date holds a null; a target that repeats more than the share and has no date pair.
- A column can stand under `targets_not_unique` and be a target under `targets_that_repeat` at once; both are true, no join to it is proposed.
- `keys.yaml` is taken as the result of the pair search as it stands; when it was written before a table existed, the pair of that table is not measured.
- A table of events with a start and an end has the same shape as a table of versions. The condition of item 4 removed both such tables of the warehouse above; it will not remove every one.
- Known wrong lines of item 4. On the Chinook example `Employee` is named by `Country` (4 values in 6 rows, unique together with `HireDate`, beside `BirthDate`), because `Customer.Country` holds the same four countries: the rule takes any `integer` or `text` column that repeats for an identifier. On tables of events a flag of two values, a kind of four and a load batch of three are named the same way, one line for each column.
- Known misses of item 4. The half is a hard edge: a history of 1,000 identifiers is named when the one table that refers to it holds 500 of them, and not when it holds 499. In a star schema the facts refer to the surrogate key of a dimension, never to the identifier that repeats, so no column of another table reaches that identifier for a real reason. On TPC-DS (scale factor 1, 24 tables) two of the five dimensions with a row per version are named, both through identifier strings that the generator repeats across dimensions; the largest, `item`, is not seen because 46 of its start dates are null; and all 42 entries of `targets_that_repeat` are coincidences (27 date keys inside two columns of `date_dim`, 9 small numbers inside attribute columns of a table of 6 rows, 6 identifier strings).
- On MusicBrainz (53 tables, 238.8 million rows) the change lists nothing and names no table, and the candidates are those of the unchanged search. No table of it holds two date columns, so this says that the share of 0.01 gave no wrong entry there, and nothing about item 4.
- With the tables and columns of the health care warehouse and of TPC-DS renamed to neutral names, both lists are the same: the rule reads no name.
- Item 4 is a hint and stays as it is here. A condition that holds on a star schema and leaves out attribute columns is a change of its own, with a record of its own.

## Evidence

- The warehouse above, `fact propose joins` before and after: 76 candidates both times, the same records. After: 15 inclusions to the identifier map (the 5 references of the data set's own list of 27 that were missed are among them), 16 to each of the two tables with a row per version, 3 to the reverse side of a real reference, 10 coincidences that the coverage shows (counts of a few values inside a dense number). `rows_per_version` names the two tables with a row per version and no other of the 22.
- TPC-H: the same 30 candidates at scale factor 0.1 and 31 at scale factor 1, 469 queries for 436 and 412 for 385, nothing in either list.
- `tests/propose/test_targets_that_repeat.py`.
