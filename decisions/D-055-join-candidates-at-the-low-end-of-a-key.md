# D-055 A join candidate at the low end of its target key is listed apart

Date: 2026-12-24 · Status: accepted
Platform that forced it: MusicBrainz (53 tables, 238.8 million rows) and TPC-DS (scale factor 1, 24 tables), DuckDB, no declared key

## Context

`fact propose joins` proposes every inclusion at or above the threshold towards a unique column (`spec/ALGORITHMS.md`, section 4). A surrogate key is a dense run of integers from 1, so every column of small integers is included in it: a month, a position, a type code, a count.

On MusicBrainz 1,177 of 1,244 single-column candidates are no reference, on TPC-DS 1,145 of 1,248. `artist.begin_date_month` alone has 15 candidates, among them the 59.7 million values of `track.id`. The references are found, but a reader has to pick them out of a file of about 1 MB in table order.

The counts the command already takes do not separate the two. The lowest coverage of a real reference is 0.002 on MusicBrainz and 0.00004 on TPC-DS (a few dates in a calendar of 200 years). Keeping the best target of each source column by coverage loses 41 of 339 real references over the eight databases below, 21 of them on AdventureWorks.

What does separate them is where the source values lie in the target. A coincidence uses the first values of the key and stops. A reference uses the key up to its end.

## Decision

1. A single-column candidate is **low in its target** when both hold:
   - at most 1% of the target's values lie below the smallest source value;
   - at least 50% of the target's values lie above the largest source value.
2. Such a candidate is not written under `candidates`. It is written under `low_in_target` in `joins.yaml`, in the same file, one entry each: the join, the distinct source values, how many of them are included, the target's distinct values, and how many target values lie below and above (`target_below`, `target_above`). Nothing is dropped. The list is absent when empty, and in the order of item 4. The command prints how many there are.
3. An entry of `low_in_target` has no measurement record, as an entry of `targets_not_unique` has none (D-024). A person who accepts one measures the join with a probe, as for any relationship.
4. `candidates` holds the rest, ordered by source table and column, then by coverage, highest first; on a tie the target with fewer values comes first, then the name. Each candidate shows its `coverage` beside its `inclusion`; until now only its record held it.
5. The two counts come from one query for each candidate. The database compares; no minimum or maximum is returned, so the command still returns counts only. No query is sent when the coverage is over 0.5: the source then lies over more than half of the target, and item 1 cannot hold.
6. The rule is applied to the type classes `integer`, `decimal`, `date`, `time` and `timestamp`. Text is left out: its order depends on the collation of the engine. The list names what is judged, not what is left out: a type class added to `vocabulary:key_type_class` later is not judged, and costs no query here, until a record adds it to this list.
7. A candidate whose query fails stays under `candidates`, and the failed query is named under `skipped`.
8. Candidates of two columns are not judged and stay under `candidates`. So do the entries of `targets_that_repeat` (D-052), which are no candidates.
9. The two bounds are fixed. The rule reads no column name.

This changes what `candidates` holds: until now, every inclusion at or above the threshold towards a unique column or pair.

## Consequences

- A reader of `candidates` sees fewer entries: 222 for 1,249 on MusicBrainz, 425 for 1,345 on TPC-DS. A program that counts all inclusions has to read both lists.
- A real reference can stand under `low_in_target`: one that uses only the first rows of its target. Measured: 6 of 339. Three of them have one or two distinct values; the others are subsets that were loaded first, such as `country_area.area` in `area.id`.
- Coincidences stay under `candidates`, mostly codes in a lookup table of about the same size (`artist.gender` in `gender.child_order`), and keys of two tables that grew alike. On AdventureWorks 664 of 2,513 stay, 85 of them real.
- One value far above the others, such as 999999 for "unknown", keeps a coincidence under `candidates` when that value is in the target too.
- More queries: 1,044 on TPC-DS (7% on top of the search), 34 on Synthea (0.5%), at most 1,120 on MusicBrainz (12%, computed). On a database of small tables the share is larger: 19% on AdventureWorks, 31% on Sakila.

## Evidence

Single-column candidates. The bounds were chosen on the first three databases and used unchanged on the other five.

| Database | Coincidences | Set apart | Real references | Set apart |
| --- | --- | --- | --- | --- |
| MusicBrainz | 1,177 | 1,026 | 67 | 1 |
| TPC-DS | 1,145 | 920 | 103 | 0 |
| Synthea, a generated health care warehouse | 35 | 32 | 33 | 0 |
| TPC-H, scale factor 0.1 | 20 | 16 | 9 | 0 |
| Chinook | 102 | 87 | 10 | 0 |
| Northwind | 33 | 26 | 10 | 0 |
| Sakila | 296 | 237 | 20 | 3 |
| AdventureWorks | 2,426 | 1,847 | 87 | 2 |

- A real reference is a declared single-column foreign key, or for Synthea a line of the data set's own list, that is among the candidates.
- Among the real references that start at the low end and are not set apart, the largest share above is 0.20. The bound is 0.50.
- With the order of item 4 the real target is first for its source column for 298 of the 339.
- `fact propose joins` as changed here wrote these lists for seven of the eight databases on DuckDB. On Chinook, Northwind, Sakila and TPC-H it wrote the same two lists, with the same counts in the same order, on PostgreSQL 16 and on SQLite.
- MusicBrainz was not run again with the changed command. Its row applies the rule to the 1,244 candidates of an earlier run: the values below and above were counted for 762 of them, and taken from the smallest and the largest value for the 482 whose target is a large dense key. None of those 482 has a share above between 0.3 and 0.7.
- `tests/propose/test_low_in_target.py`: the same tables on the three engines, both bounds inside and outside, the type classes, a query that fails, the order, and the absent list. `tests/examples/test_tpch.py` holds the 21 coincidences of TPC-H, each with its reason, against both lists.
