# D-059 A table with a row per version is named by dates that follow each other

Date: 2026-12-24 · Status: accepted
Platform that forced it: TPC-DS (scale factor 1, 24 tables) and the Chinook example

## Context

`fact propose joins` names, under `rows_per_version`, the tables that may hold a row per version of a thing. D-052 looks for a column that is unique together with a date and stands beside a second date, and asks that a column of another table reaches half of its values. It says itself where that goes wrong:

- Chinook's `Employee` is named by `Country`: four countries in six rows, unique together with the hire date, beside a birth date, and the same countries in `Customer`.
- In a star schema the facts hold the surrogate key of a dimension, so nothing refers to the identifier that repeats. On TPC-DS two of the five dimensions with versions are named, both by a coincidence of texts. `item`, the largest, is not seen because 46 of its 18,000 start dates are null.
- The half is an edge: a history of 1,000 things is named when a table refers to 500 of them, and not at 499.

A better sign has to come from the table alone. Signs were compared on ten databases with 17 such tables:

| Sign | Named rightly | Missed | Named wrongly |
| --- | --- | --- | --- |
| D-052 | 12 | 5 | 3 |
| A surrogate key, an identifier that repeats, a pair of dates | 10 | 7 | 9 |
| The ranges of one identifier do not overlap | 15 | 2 | 2 |
| The next range starts where the one before it ends | 15 | 2 | 0 |

A surrogate key stands in tables of events too, and a history whose key is the identifier and the start has none. Ranges that do not overlap are what every rental of one disc and every stay of one patient have. Ranges that leave no gap are what versions have.

## Decision

1. For an identifier and a pair of dates, start and end, the rows of one identifier are read in the order of their start. Each row that has a next row is a **transition**. It is **adjacent** when the end of the row lies after its start and the next row starts in one of these ways (`next_start`):
   - `at_end`: on the end itself, so the end is the first moment the row does not hold;
   - `day_after_end`: exactly one day after the end, so the end is the last day the row holds;
   - `second_after_end`: later than the end by at most one second; for timestamps only.
2. The ways are counted apart, not added up: a table that keeps versions keeps one of them, and three ways together leave more room for chance.
3. The table is written under `rows_per_version` when one way makes at least 90% of its transitions adjacent, and the start is null on at most 1% of its rows. The rows without a start are left out, and their number is shown. An identifier with one row is no transition, so it speaks neither for the table nor against it. There is no least number of rows.
4. An identifier is a column of type class `integer` or `text` that is never null and repeats. A pair is two `date` columns or two `timestamp` columns, tried both ways round. The end may be null.
5. A table is named once. Of several findings the one with the most adjacent transitions speaks, then the one with the fewest others. Pairs of dates with equal counts go by name, so the order of the columns plays no part. Identifiers with equal counts are named together.
6. An entry holds `object`, `fields`, `start`, `end`, `next_start`, `transitions`, `adjacent`, `row_count`, `distinct`, `null_starts` and `key_columns`: the `integer` and `text` columns that are a key on their own. A surrogate key is one more sign for the reader. It is not asked for.
7. No column of another table is asked for, no column name is read, and `keys.yaml` is not read for this.
8. An inclusion to `fields` of such a table is what `targets_that_repeat` lists with the reason `row_per_version`. The case `nearly_unique`, `candidates` and `low_in_target` stay as they are.
9. This replaces the second case of item 1 of D-052 and its items 4 and 5. The rest of that record stands.

The line on the terminal stays a hint. It says what was counted, and that other periods give the same counts.

## Consequences

- The keys of `rows_per_version` change: `field`, `unique_with`, `other_dates` and `included_columns` are gone. No release holds them, and no schema does: the gate never reads `drafts/`.
- `next_start` tells the reader how to write the join: `<` against the end for `at_end`, `<=` for `second_after_end`, and `<=` between days for `day_after_end`.
- An end that is the start of its row is not counted, even where the end is the last valid day. A daily table with two equal dates, such as a day and the day it was loaded, would pass otherwise. A history in which more than 10% of the versions last one day and end on it is not named.
- Known misses. A history that keeps only a start: AdventureWorks has two, which D-052 named by an unrelated date of change. A table that mixes two ways: AdventureWorks `DimEmployee` has six transitions, four by a day and two on the day. It is the price of item 2: added up, the ways would name this table too, and no wrong one on these databases. A table whose ends lie before their starts: AdventureWorks `DimProduct`, on 200 of 606 rows. An identifier of two columns, a start and an end of different type classes, dates kept as numbers or text, rows loaded twice.
- One identifier speaks for a table, or several with equal counts. An identifier that passes the bound with a few adjacent transitions less is not shown, and the inclusions to it are not listed: a code that changed once loses to a name that did not.
- A small table has no room for a break: with fewer than 10 transitions one that is not adjacent is enough to leave the table out.
- Known wrong names: periods of another kind that leave no gap, such as the months of a calendar, the terms of an office, or the bookings of a room that is never empty. A bound of 90% names more of them than 95% would: the terms of the presidents of the United States pass with 47 of 51 transitions.
- The first query of a table has a result column for each pair of dates, both ways round. PostgreSQL refuses it for a table with 42 date columns, SQLite with 46. Such a table is not named, and the query is listed under `skipped`.
- A date is compared by the engine. On SQLite, which keeps a date as text, the text is read by `STRFTIME`, so a date and the same date with a time of midnight are equal.
- An open end, null or a date such as 9999-12-31, does no harm on the last row, which has no next row. In the middle of a history it makes the transition not adjacent. The day is taken from the next start and not added to the end, because 9999-12-31 has no day after it on some engines.
- Queries: one for each table with a pair of dates and an identifier, and one with a window for each identifier and start that the counts already read leave open. The pairs of columns D-052 measured are no longer measured.

## Evidence

Tables found, missed and named wrongly, and the queries of the command, on DuckDB. The list of tables with versions was written before the rule ran.

| Database | With versions | D-052 | Now | Queries, D-052 | Now |
| --- | --- | --- | --- | --- | --- |
| TPC-DS, scale factor 1 (24 tables) | 5 | 2 / 3 / 0 | 5 / 0 / 0 | 16,435 | 16,487 |
| Synthea, a generated health care warehouse (22) | 2 | 2 / 0 / 0 | 2 / 0 / 0 | 6,753 | 6,793 |
| MusicBrainz (53) | 0 | 0 / 0 / 0 | 0 / 0 / 0 | 11,001 | 11,001 |
| employees (6) | 4 | 4 / 0 / 0 | 4 / 0 / 0 | 97 | 109 |
| AdventureWorks (67) | 4 | 4 / 0 / 1 | 4 / 0 / 0 | 14,278 | 14,150 |
| AdventureWorks, the warehouse (29) | 2 | 0 / 2 / 0 | 0 / 2 / 0 | 9,013 | 8,319 |
| Chinook, the example of this repository | 0 | 0 / 0 / 1 | 0 / 0 / 0 | 409 | 406 |
| Chinook, the published rows (11) | 0 | 0 / 0 / 0 | 0 / 0 / 0 | 593 | 597 |
| Sakila (16) | 0 | 0 / 0 / 1 | 0 / 0 / 0 | 1,054 | 1,060 |
| Northwind (13) | 0 | 0 / 0 / 0 | 0 / 0 / 0 | 768 | 764 |
| TPC-H, scale factor 0.1 (8) | 0 | 0 / 0 / 0 | 0 / 0 / 0 | 487 | 494 |

- `candidates`, `low_in_target` and `skipped` are equal before and after on every one of them.
- The bound of 90% is a maintainer decision of 2026-12-24, made after 95% and 90% were both measured. On the databases above both name the same tables. The lowest share of a table found is 0.959: Synthea's `patient_history`, 4,120 of 4,296 transitions, with 88 overlaps and 88 gaps that the data set puts in. The next is 0.999. At 90% two more columns of `patient_history` pass, `ssn` (4,021 of 4,368) and `street_address` (2,102 of 2,236); `patient_id` has the most adjacent transitions and is the one named. Of the tables without versions the highest is at most 0.676, the steps of a visit in Synthea's `procedures`.
- Thirteen more public databases, with 22 tables with versions, were measured after the rule was written. 95% names 16 of the 22, and 90% names 19. The three more are `City` (72,408 of 78,354 transitions) and `Supplier` (13 of 14) in the warehouse of WideWorldImporters, where versions were loaded twice, and a register of the communes of France (2,604 of 2,859). Both bounds name one table wrongly, the special deals of WideWorldImporters, on one transition. The terms of the presidents are named at 90% only. Bounds from 85% down to 75% name what 90% names.
- MusicBrainz says nothing about the rule: none of its tables holds two date columns.
- `targets_that_repeat`: on TPC-DS 9 entries to numbers of `call_center` go and 4 to `item` come; 10 go on Synthea, 15 on Sakila, 2 on Chinook, 136 on AdventureWorks, 71 of them to a history that keeps only a start.
- The signs of the table under Context other than D-052 and this rule were computed from the same counts and not built. Overlap was allowed for 10% of the transitions, a null start for 1% of the rows.
- PostgreSQL 16, SQLite and DuckDB name the same tables with the same counts on TPC-DS, employees, both AdventureWorks, Sakila and Northwind. On 1,400 small tables of random rows the three give what a count written apart from the code gives. BigQuery, Snowflake and the other engines were not run.
- `tests/propose/test_rows_that_follow.py`: seventeen tables on the three engines, both bounds inside and outside, the choice of the identifier and of the pair, a query that fails, a dimension of a star, a history that 499 of 1,000 or no identifiers refer to, an inclusion in each of two identifiers named together, a table of events, and the Chinook example.
