# D-066 A reference that keeps rows the picking join leaves out is named

Date: 2026-12-24 · Status: accepted
Platform that forced it: SQLite, 2,000 made-up persons with 4,348 versions and 6,000 visits

## Context

With `rows: picked_by_join` a layer reads a table of versions through one join, and the join by the date of a fact picks the version (D-053). D-062 holds the references of a corpus to that. It asks whether the join stands in the query as the layer declares it. It names what that leaves out: a query can hold the join and keep the versions that no fact meets.

| Question | The reference, each with the declared join | Gives | Right |
| --- | --- | --- | --- |
| persons with no visit | `COUNT(*)` over `person` with `NOT EXISTS` | 4,015 | 1,736 |
| the same | `person LEFT JOIN visit`, `WHERE visit.id IS NULL`, `COUNT(DISTINCT person_id)` | 1,877 | 1,736 |
| visits per person | an average over `person LEFT JOIN visit`, grouped by the version | 1.38 | 3.0 |
| visits by state | `COUNT(*)` over the same join | TX 1,621 | TX 583 |

Each run was `proven`, the gate passed, and `fact status` counted no unverified reference. The question is a usual one: 2 of the 22 queries of TPC-H ask for customers without orders. The form with `NOT IN` on the identifier was already named, and the advice beside it was to write the join as the layer declares it. A `NOT EXISTS` with that join took the line away and kept the wrong number.

The side a join keeps does not tell the cases apart. `person LEFT JOIN visit` with `WHERE visit.amount > 10` keeps no version that a visit does not meet. A sum of `visit.amount` by state over the same join is right in its totals, and can add a state that no visit meets.

The ways were: name such a reference and stop nothing; stop it as D-062 stops a missing join; leave the limit as it is written.

## Decision

A reference that holds the join that picks the rows of an entity, and keeps rows of the entity that the join leaves out, is **unverified**. It is a warning. The item keeps the outcome its comparison gives, and no run and no gate fails on it.

1. **What is judged.** Each place of the query where the entity stands in the whole declared condition with the entity the join comes from. A row of the entity that meets no row of the other side is followed from there through the query, on the text alone; nothing is run. What it can change in the answer decides, not the kind of the join:

   | The query | Result |
   | --- | --- |
   | an inner join, a `LEFT JOIN` from the other side, `EXISTS` | the row is gone: nothing is said |
   | an outer join that keeps the entity, `NOT EXISTS`, an `ANTI JOIN`, `NOT IN` over the join, a count per row of the entity in a subquery | the row stays: unverified |
   | an outer join that keeps the entity, and a later condition that cannot be true for the row (`visit.id IS NOT NULL`, `visit.amount > 10`, `COUNT(visit.id) > 0`), in `WHERE`, `HAVING` or an outer query | the row is gone: nothing is said |
   | a form the walk does not read | unverified, with a reason of its own |

2. **What is known of such a row.** A table that an outer join leaves empty beside it holds NULL in every column. A subquery that would need the other row returns none. A `COUNT` over nothing is 0, and any other aggregate is NULL. A value the text does not give may be anything, and a condition on it may hold. So the walk can say that a row stays where the data would take it out, and is built not to say the reverse.
3. **The reason.** `<join>: <entity> is read, and the query keeps the rows of <entity> that no row of <entity> meets`, or, for a form the walk does not read, `..., and the trace cannot tell whether the query keeps the rows ...`. It stands where D-062 names an unverified item: a line of `fact equivalence run`, the section of the report, `fact status`, and the `not checked` line of the gate for the passing items of a `reviewed` layer. No code and no outcome is new.
4. **A question about things that no fact meets.** "Persons with no visit" asks about persons, not about the version of the day of a visit. It belongs in a layer that reads the entity by its current-row rule, or in one that says `rows: all_versions` and counts the thing once (D-063). In the layer where a join picks the rows the reference stays on the list, or comes out of the corpus.
5. **What this replaces.** In the consequences of D-062, the paragraph "The side a join keeps is not judged". The rest of D-062 stands: what is an error, what is unverified, and the order of the checks.

## Consequences

- **Some right references are named.** A sum of `visit.amount` by state over `person LEFT JOIN visit` is one: the totals are right, and a state that no visit meets is a row of its answer. So is a grand total written with `CASE ... ELSE 0`, and a reference that means to show the empty groups. Nothing fails on them, and a person reads them once. With the join written from the fact (`visit LEFT JOIN person`) the line goes away.
- **A second read of the entity alone is not judged.** A reference that holds the join in one place and reads the entity in another, by a second alias, in a branch of a `UNION`, or as the list that `EXCEPT` or `NOT IN` takes from, passes this check as it passes D-062. It needs a trace of each occurrence of the entity.
- A condition beside the declared one is still not judged.
- The walk follows one entity and one row. It does not count: a query that keeps no such row can still count a person ten times (D-029, D-060).
- It reads the reference. The consumer's own SQL is only compared with it.
- A layer without `rows: picked_by_join`, and a reference that does not read such an entity, are asked nothing, as before. A layer that says `rows: current` or `rows: all_versions` is not judged.
- No schema key and no vocabulary value changes; schemas stay 2.6.0. No released version reads `rows`, so no model on a release gets a new line.

## Evidence

- The four references of the table, through the command line, 2026-12-24: before, no line; after, each is `unverified`, the run is `proven` and the gate passes with a `not checked` line.
- 4,000 random queries over the declared join, each run in DuckDB with and without the versions that no visit meets, 2026-12-24. In 594 the answer changed, and each was named. In 3,406 it did not change, and 110 of them were named (3.2%).
- `tests/equivalence/test_reference_that_keeps_unmet_rows.py`: the forms of item 1 with the rows they give, those that stay silent among them; the run, the report, `fact status` and the gate; and layers with the other values of `rows`.
- The hard case `layer-picked-rows-kept`.
- Maintainer decision, 2026-12-24: a warning only, the gate stays green; that some right references are named was known and accepted.
