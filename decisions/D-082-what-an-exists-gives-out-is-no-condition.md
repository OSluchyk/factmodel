# D-082 What the query of an EXISTS gives out is no condition

Date: 2026-12-31 · Status: accepted
Platform that forced it: SQLite, three versions of two made-up persons and their four visits

## Context

A reference that reads an entity by its current-row rule and has no condition on a field of the rule is an `error` (D-063, item 10; D-075). So is a read of a picked entity with no condition on a field by which the join picks (D-068). These three references read the same rows, and only the first was an error:

| `SELECT COUNT(*) FROM visit WHERE EXISTS (SELECT <x> FROM person WHERE person.person_id = visit.person_id AND person.state IN ('MA', 'CA'))` | Gives | Right | What a run said |
| --- | --- | --- | --- |
| `<x>` is `1` | 4 | 1 | error |
| `<x>` is `*` | 4 | 1 | unverified, the gate passes |
| `<x>` is `person.valid_to` | 4 | 1 | unverified, the gate passes |

`EXISTS` asks whether its query has a row. It takes no value from it. The check took a field in the list of that query for a condition, because `EXISTS` is itself one. So a wrong number could prove a layer. D-075 names this as a known limit.

The ways were: leave the limit; name no query of an `EXISTS` as a condition at all, which would call a rule written there in another form an error; read its list and its `GROUP BY` as those of the whole answer are read.

## Decision

1. **A field in the `SELECT` list or the `GROUP BY` of the query of an `EXISTS` or a `NOT EXISTS` is no condition.** This is D-068, item 6, for a query whose values nobody reads. It holds for each way to write the field: by its name, by `*`, under another name, with `DISTINCT`, worked out, in an aggregate, out of a derived table or a CTE, and in each side of a `UNION`. It holds at any depth and at any place of the reference: `WHERE`, `ON`, `HAVING`, `CASE` and the list of the answer. The value of the `EXISTS` is no value of the field either: where a CTE or a derived table gives that value out and the query outside compares it, that is no condition on the field (but see the consequences for a query inside the `EXISTS`).
2. **It holds for each entity that is asked**: a role with a current-row rule (D-063), an entity with no role and such a rule (D-075), and an entity whose rows a join picks, in a role or not (D-068).
3. **What still counts in that query.** What is a condition in the list of the whole answer is one here: a comparison, `CASE`, `NULLIF`, `FILTER`, a window, a condition inside a subquery, and for a picked entity a field by which the join picks worked out with a field of another table. So is each other part as before: `WHERE`, `ON`, `HAVING`, `QUALIFY`, `DISTINCT ON`, `INTERSECT`, `EXCEPT` and `ORDER BY`, with or without `LIMIT`. An order may name the field, another name of it or its place in the list; a place in a list with `*` may be that of any field behind the `*`. Where the `EXISTS` gives such a field out of a derived table or a CTE, an order there by such a field counts too; else an order there is read as before. A reference with one of these on such a field is unverified.
4. **A query whose value is read is not meant**: `IN`, `= ANY` and a subquery that is compared read what the query gives out, so a field there still counts.
5. **What is not known stays unverified**, where it is so with `SELECT 1` in the `EXISTS`: `NATURAL JOIN`, `USING` on a field of the rule, a part the trace does not follow.

**What this replaces.** In the consequences of D-075, the paragraph "Known limit: a field that an `EXISTS` only gives out". The rest of that record, and D-063 and D-068, stand.

## Consequences

- A `reviewed` layer whose accepted run counts such a reference as passed fails `fact check`, with `missing_current_rule` or `missing_picking_join`, though no file changed. The way out is that of D-075 and D-068: write the rule or the join in the reference, or answer the item with a finding; then make the run and accept it again. No released version reads `role` or `rows` or asks an entity with no role, so the break reaches a model on a release together with D-075, and `fact migrate` names such a layer as it does there.
- A right number does not clear the reference: with `MAX(person.valid_to)` in the list, `EXISTS` is true for each visit, with the rule and without it.
- A comparison in the list of an `EXISTS` tests no row either, and is unverified, as in the list of the whole answer.
- An `ORDER BY` in the query of an `EXISTS` cannot change whether it has a row. It is still read as one that may take the first rows, so the reference is unverified.
- The `EXISTS` may stand in the list of a CTE or a derived table whose value is read outside, and may itself read the entity out of a derived table or a CTE inside it that gives the field out. That is unverified, as with `SELECT 1`: the trace takes each field below such a value for a part of it. For a picked entity it is enough that the query outside gives the value out.
- A value that the `EXISTS` gives out of a derived table or a CTE stays unverified where rows there are ordered and the trace cannot tell from which fields both the value and the order come, as through a `UNION`. So may a column that the entity does not declare and that comes out of a derived table.
- **A right reference may be an error where the values given out say how many rows there are**: `SELECT DISTINCT person.valid_to ... OFFSET 1`, or a function such as `UNNEST` in the list. The same list in the whole answer is an error too. Answer the item with a finding. A field written in `VALUES`, as in `EXISTS (VALUES (person.valid_to))`, is still unverified.
- No schema key, vocabulary value, message or code changes.

## Evidence

- The three references of the context, 2026-12-31, on SQLite: each counts 4 visits, and 1 with `valid_to IS NULL` beside the other conditions. Before, the last two passed the run and the gate with a `not checked` line; now each is an error, and the gate stops a run that was accepted without the check.
- `tests/equivalence/test_reference_that_reads_a_role.py`: the forms that give the field out, those that still count and those with the rule. `tests/equivalence/test_reference_without_the_rule_of_its_entity.py` asks the same of an entity with no role, and `tests/equivalence/test_each_read_of_a_picked_entity.py` has the forms of a picked entity.
- `tests/gate/test_roles_of_an_entity.py` and `tests/gate/test_rule_of_an_entity_without_a_role.py`: the accepted run, the correction and `fact migrate`.
- Maintainer decision, 2026-12-29: the form is a known limit of D-075 and gets a correction of its own, for roles and for entities with no role.
