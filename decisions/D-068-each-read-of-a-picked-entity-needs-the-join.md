# D-068 Each read of a picked entity needs the join for itself

Date: 2026-12-25 · Status: accepted
Platform that forced it: SQLite, 2,000 made-up persons with 4,348 versions and 6,000 visits

## Context

With `rows: picked_by_join` a layer reads a table of versions through one join, by the date of a fact (D-053). By D-062 a reference that breaks this is an error. The record says of two forms that they are errors by the rule, and that its first implementation does not find them:

| The reference | Gives | Right | What a run said |
| --- | --- | --- | --- |
| `visit JOIN person ON visit.person_id = person.person_id`, no dates: the amount of all visits | 2,763,725 | 1,536,601 | unverified, the gate passes |
| the declared join, and `(SELECT COUNT(*) FROM person)` as the divisor: visits per person | 1.38 | 3.0 | nothing |

The first got the same line as a right join written in another way, such as `COALESCE` for the open end. A person who knows the right forms on that list stops reading it. The second got no line, because the query was read as a whole: one table of `person` with the join vouched for the other.

Two things were missing: to judge each table of the entity on its own, and to prove that a condition is absent. The second does not need to compare conditions. Something must tie a version to the day of the visit. It is a condition on `valid_from`, on `valid_to` or on a key of a version, or it is a condition that compares another field of the version with a field of another table, such as a number that both tables hold. A query with neither reads each version for each visit.

The ways were: leave the limits as they are written; name the second form as unverified and stop nothing; stop each table that is proven to read every version.

## Decision

Each table of an entity with `rows: picked_by_join` in a reference is judged on its own. One with no condition on a field by which the join picks its rows is an **error**, whatever stands beside it.

1. **The cases.** For one table of the entity, where the reference reads the entity the join comes from too:

   | The table | Result |
   | --- | --- |
   | stands in the whole declared condition with a table of the other entity | passes (then D-066) |
   | no condition of the query is on a field by which the join picks, and no other field of the table but the identifier meets a field of another table in a condition | error |
   | anything else | unverified |

   The item takes the worst of its tables: one error makes it an error, and it is silent only when each table passes. A reference that does not read the other entity stays an error by D-062, and so does its message.
2. **The fields by which a join picks.** Those of the entity in the declared condition, without the ones it only compares with a field of the other side: `valid_from` and `valid_to`, not `person_id`. Another form may pick by a key, so the fields of each key in `keys.primary` and `keys.unique` count too, without the identifier. That is the fields that name the thing: those of `keys.version_of`, and those the declared condition only compares. `visit.person_sk = person.sk` reads no date and is right. A key that the entity says repeats (`keys.expected`) is not one of these. A column the entity does not declare may be a key or a flag of the current version, so a condition on one counts.
3. **Another field picks only together with another table.** `person.is_current = 1` and `person.state <> 'CA'` take the same versions for each visit, so the table with nothing more is an error. `visit.version_number = person.number` may take the version of the day, and so may `visit.day >= person.start_day`, a second pair of dates: unverified. The two fields may meet in one comparison, in a list or a row of values, under `OR`, in a subquery whose value is compared, or through a column of a derived table. Conditions joined by `AND` do not meet. A table that meets only another table of the entity counts too: `person.start_day = (SELECT MAX(p.start_day) FROM person AS p WHERE ... AND p.start_day <= visit.day)` is right.
4. **A choice by arithmetic.** `SUM(visit.amount * GREATEST(0, SIGN(visit.day - person.start_day)))` holds no condition and may be right. A field that meets one of another table in a function or an operator that can choose is unverified. The four operations, `COALESCE`, `ROUND`, `CAST`, a difference of dates, joined text, a value under `CASE` or `FILTER` and an aggregate are read as a value worked out, not as a choice: `SUM(visit.amount * person.weight)` over a join by the identifier alone is an error. For a field by which the join picks, any value worked out with a field of another table is unverified.
5. **A join of equalities alone**, such as the stored key, has no field that stands out. There every field may pick, but those of `keys.version_of`, which name the thing. Without `keys.version_of` a join by the identifier is unverified.
6. **A condition** is a comparison, `ON`, `WHERE`, `HAVING`, `QUALIFY`, `CASE`, `FILTER`, a window, the order by which `LIMIT`, `OFFSET` or `DISTINCT ON` takes the first rows, `ARG_MAX`, `INTERSECT` and `EXCEPT`. It counts at any place, also outside the derived table or the CTE that reads the entity. A field that is only given out, grouped by or put into the order of the whole answer picks nothing.
7. **What is not known is not an error.** A table that may not be the entity (`raw.person` where the physical name of the entity is `person`, or a name that may be the table of another entity too), `NATURAL JOIN`, a column whose table cannot be told, a part of the query the trace does not follow: unverified, as before.
8. **The message.** `the reference misses the join that picks its rows: <join>: <entity> is read, and no condition there is on a field by which the join picks its rows (<fields>)`. With another table of the entity that has a condition it says `is read a second time`. The outcome, the order of the checks, the answer by a finding, `fact bench` and the gate code `missing_picking_join` are those of D-062, items 3 and 4.
9. **A role** is an entity of its own here (D-063): each table read in a role with `rows: picked_by_join` is judged, and a table in another role of the entity beside it is asked for the rows of that role.
10. **A current-row rule that reads the entity.** The rule of another entity may hold a subquery over the picked one, as in `name IN (SELECT person.state FROM person)`. Where the reference writes that rule, the table in the subquery is part of the rule and is asked for no join, in a layer with roles and in one without. The same subquery beside another field, or as a value, is judged.
11. **What this replaces.** In the consequences of D-062, the paragraph "The query is read as a whole", and in the paragraph "The trace does not compare conditions" the sentences on the join by the identifier alone. In the consequences of D-066, the paragraph "A second read of the entity alone is not judged". The rest of both records stands.

## Consequences

- A `reviewed` layer that uses `rows: picked_by_join` and has such a reference fails the gate until the reference is corrected, or answered by a finding, and the run is made and accepted again. No released version reads `rows`, so no model on a release is stopped, and `fact migrate` has nothing to name.
- **A reference with the join for one table and another form for a second one is unverified.** It passed in silence before.
- A reference that reads the entity, the other one and a table that is no entity was always unverified. It is an error now where no condition is on a field by which the join picks: whatever that table is, the rows of the entity are not picked.
- **A condition on such a field that picks nothing is unverified, not an error**: `valid_from >= 0`, or the dates of one version compared with those of another. The trace does not weigh a condition.
- **So is another field that meets another table and picks nothing**: `person.state = clinic.state`. The trace does not know which fields tell the versions apart.
- **A choice written as constants, with no field of another table beside it, is an error**: a `UNION ALL` of `visit.day < 100 AND person.number = 1` and `visit.day >= 100 AND person.number = 2` can be right for the rows of one day. Answer the item with a finding.
- **A choice by the division of whole numbers is an error**: `visit.amount * (1 / (1 + (visit.number - person.number) * (visit.number - person.number)))` is 0 for every other version where the engine drops the fraction. A division by a field of the entity is far more often a value, so the check does not read it as a choice. Write it as `visit.number = person.number`, or answer the item with a finding.
- Where a declared key is the identifier alone, the file says two things of the rows, and a condition on any field makes the reference unverified.
- A condition beside the declared one is still not judged, and neither is a CTE that only a `SEMI` or `ANTI JOIN` names (#234).
- A right number does not clear the reference: `COUNT(DISTINCT person.person_id)` over a join with no dates is an error, as in D-062.
- It reads the reference. The consumer's own SQL is only compared with it.
- No schema key and no vocabulary value changes; schemas stay 2.6.0.

## Evidence

- The two references of the context, 2026-12-24, on SQLite: with the consumer writing the same query the item, the run and the gate passed. Now each is an error, and an accepted run that counts it as passed fails the gate.
- 2,700 random references with one to three reads of the entity, 2026-12-25: each read is a join, a cross join, a derived table, a scalar subquery, a CTE, `EXISTS`, a list, a `CASE` or a factor of a sum, with one of eighteen conditions. Seven of them tie no version to the visit. Each reference with a read of those seven was an error (1,659), and no other was. In each of the 1,659 there is a table of the entity whose dates and keys can be changed with no change in the answer, on four sets of rows in SQLite.
- `tests/equivalence/test_each_read_of_a_picked_entity.py`: twelve forms with no condition on a date, seven with a second table beside the right join, twelve right references in another form with the rows they give, fifteen by another field than the join names with the rows they give, twenty-nine where such a field picks nothing, and forms the trace cannot judge; for nine of the first twelve every version is moved to other days and the answer stays the same; a join by a stored key, declared keys, a nested key, roles; the run and the gate for both references of the context.
- The hard cases of D-062 and D-066 give the results they gave.
- Maintainer decision, 2026-12-24: the table of cases in D-062, which names a missing condition by dates and a second alias that breaks the contract as errors.
