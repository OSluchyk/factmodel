# D-067 A join compares its two ends

Date: 2026-12-26 · Status: accepted
Platform that forced it: SQLite (`examples/chinook`)

## Context

An expression join names both of its entities (D-017), and the gate asked no more. So `track.GenreId > 0 AND genre.GenreId > 0` passed: it names both tables, and each condition reads one of them. Nothing says which track belongs to which genre, so every track that passes meets every genre that passes. In the seeded Chinook example the sales by genre come out as follows:

| The join | Each genre | Sum of the genres |
| --- | --- | --- |
| `track.GenreId = genre.GenreId` | 224.01 to 309.34 | 2,130.33 |
| `track.GenreId > 0 AND genre.GenreId > 0` | 2,130.33 | 17,042.64 |

All sales are 2,156.07; four tracks have no genre. A new equivalence run on that model passed its 31 items of 31 and, once it was accepted, the gate passed: the consumer and the references hold join texts of their own.

`fact probe generate` writes no `join_match` and no `fan_out` for such a join and names it, and `fact status` shows it as `no probe applies` (#194). Both are lines to read. No command failed on them.

One form of such a join gives right rows: the target is held to one fixed row, as in `track.GenreId > 0 AND genre.GenreId = 1`. The gate cannot tell it from the wrong ones. Whether `genre.GenreId = 1` keeps one row or many is a fact about the data, and no probe counts it, because the join has none.

Three ways were open: stop such a join wherever the model holds one; stop it in a `reviewed` layer only; leave it at the lines of the two commands.

## Decision

1. The `join` of a relationship holds at least one condition that reads a field of both ends. Any form counts, the same as for the probes (D-051, D-054): an equality, a range, an equality inside `OR`, a function of both. For a self-reference the condition holds the source row, on the left, against the target row, on the right (D-017).
2. A join with no such condition is a `nothing_compared` finding of the `references` stage, a new code. The message names the two ends and what to write. This holds for every relationship of the model, whether a layer reads it or not and whatever the `status` of its entity: a join of its own, each join of a target set, and the join of an `unresolved` relationship, which may leave `join` out instead.
3. What to write in its place. Where the join was meant, its conditions stay and one that compares the ends is added:

   | What is meant | Write |
   | --- | --- |
   | Each source row belongs to the target row with the same value. | The equality: `track.GenreId = genre.GenreId`. |
   | One value on both ends: `a.kind = 1 AND b.kind = 1`. | The comparison beside them: `a.kind = 1 AND b.kind = 1 AND a.kind = b.kind`. |
   | Each source row that passes belongs to one fixed row: `track.GenreId > 0 AND genre.GenreId = 1`. | The source names the value beside them: `track.GenreId > 0 AND genre.GenreId = 1 AND CASE WHEN track.GenreId > 0 THEN 1 END = genre.GenreId`. |
   | Every row of one end with every row of the other. | No relationship. It links nothing; the query that needs it writes it. |

4. This narrows D-017: that the text names the source and the target is needed, and no longer enough.

## Consequences

- A model that holds such a join passed the gate and now fails it, and the stages that need `references` are skipped. `fact project`, `fact release` and `fact sync --against` refuse it, as they do for a join that does not read. `fact check --release` fails on a release that holds one, also when an older version wrote it.
- `fact migrate` does not name such a join; `fact check` does. Until the join is changed, `fact migrate` does not name the layers a rule of the `layers` stage stops either, because that stage is skipped.
- The texts of the second and the third row of that table give the same rows as the joins they replace, and get both probes. So the fixed row is no longer taken on trust: `fan_out` counts the target rows that hold the fixed value, and `join_match` the source rows that find none.
- In the text of the fixed row neither filter is needed for the rows once the comparison stands, and in the text of one value on both ends one of them is enough. The probes need both. Without the one of the source, `join_match` counts each source row that fails it as one without a target. Without the one of the target, `fan_out` counts the rows of every value of the field: where one genre is marked `main` and seven `other`, a join to the one `main` genre reads as out of range, with 7.
- The dbt export writes a join of one equality between two fields, so it leaves out both texts with its note, as it left out the joins before.
- The gate asks that the ends are compared, not that the comparison is right. `track.GenreId <> genre.GenreId`, or an equality beside `OR 1 = 1`, passes; its `fan_out` probe counts what it repeats.
- The rule reads the `join` of relationships. The join text of a consumer or of a reference query is not read by it.
- `fact probe generate` and `fact status` name the join as before. The next actions of `fact status` now say to run `fact check`.
- Not one of the 53 joins in the examples and the 175 in the hard cases was such a join. No schema change and no key.

## Evidence

- Owner decision, 2026-12-26: stop such a join wherever it stands in the model, in a layer or not.
- The sales by genre: the queries above on the seeded example (`examples/chinook/seed/seed.py`), 2026-12-26.
- `tests/model/test_a_join_that_compares_nothing.py`: the forms that are refused and those that pass, an entity no layer reads, each join of a target set, a self-reference and an `unresolved` relationship. The two texts give the rows of the joins they replace, and their probes count them, on SQLite: a fixed value that stands on one row, on two, and on one beside another value that stands on two. With a filter dropped the counts change as said above.
- Hard case `join-compares-nothing`.
