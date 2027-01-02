# D-088 A plain list in an EXISTS is no condition

Date: 2027-01-01 · Status: accepted
Platform that forced it: SQLite, DuckDB and PostgreSQL, three versions of two made-up persons and their visits

## Context

A layer reads `person` by the rule `valid_to IS NULL`. This reference never tests the rule, and counts 4 visits where the rule gives 1:

```sql
SELECT COUNT(*) FROM visit WHERE EXISTS (
  SELECT person.valid_to FROM person
  WHERE person.person_id = visit.person_id AND person.state IN ('MA', 'CA'))
```

An `EXISTS` only asks whether its query has a row, so the list decides nothing. With `SELECT 1` the reference is an `error` (D-063, D-075). With the field, or `*`, the trace took the list for a condition on the rule: the item was unverified, and a wrong number could still prove the layer. The same held for an entity whose rows a join picks (D-068). D-075 names this as a known limit.

Two ways were looked at:

- Follow each item of the list to its uses, and call it given out when there is none. SQL can name an item by its place (`ORDER BY 1`, `(1)`, `-(-1)`), by an alias, and by an alias that the parser reads as a function (`localtime`). That set is open, and a use that is not found turns a right reference into an error.
- Take a closed set of shapes in which nothing can name an item. What is not in the set stays as it was. This is the decision.

## Decision

1. **Plain.** The query that stands directly under an `EXISTS` or `NOT EXISTS`, with no brackets of its own, is plain when all of this holds, as the parser reads it:
   1. It is one `SELECT`: no `UNION`, `INTERSECT` or `EXCEPT`, and no `VALUES`.
   2. Each item of its list is `*`, `<name>.*` or a column with nothing but names before it, and none has an alias. The list holds at least one item. A star has no `EXCLUDE`, `EXCEPT`, `REPLACE` or `RENAME`, not even an empty one such as `* EXCLUDE ()`.
   3. Beside the list it has only a `FROM`, joins, a `WHERE`, and a `LIMIT` or an `OFFSET` that is a whole number written in digits, with no `BY`, not even an unfinished one that the parser keeps. Any other part makes it not plain: `DISTINCT`, `GROUP BY`, `HAVING`, `ORDER BY`, `WINDOW`, `QUALIFY`, a `WITH` of its own, `FETCH`, a hint, and every part that is not named here.

   What stands inside its `FROM` or its `WHERE` does not matter.
2. **Judged as with 1.** What the trace says of a current-row rule, of a role or of an entity with no role, and of a join that picks rows is what it says of the same reference with `1` as the list of each plain query, at any depth. So a reference that with `1` is an `error` for a rule or a picking join it misses is one with the list too. One with the rule beside the list passes as before. For an entity with no role, a table that may be another one stays unverified (D-075, item 5).
3. **Nothing else changes.** The list still uses its fields: the coverage of a layer, its concepts and measures, and the check of a join that may drop rows read the reference as written.
4. **A layer one of whose current-row rules holds a `SELECT`, or cannot be read, is judged as before.** The trace compares the query of such a rule with those of the reference, their lists included. With `1` the text would be another one.

**What this replaces.** In D-075: the known limit "a field that an `EXISTS` only gives out" holds now only for the forms under Consequences. The rest of the record stands. D-068, item 6, by which a field that is only given out picks nothing, now holds for a plain list too.

## Consequences

- **This can stop a model that passes today.** A `reviewed` layer whose accepted run counts such a reference as passed fails `fact check` after the upgrade with `missing_current_rule` or `missing_picking_join`, though no file changed. That holds for a right number too, as in D-075: a question whether a person is known in any version needs the rule, or a layer that says `rows: all_versions`. The way out is to write the rule, or the join that picks the rows, in the reference, or to answer the item with a finding, and then to run and accept again. With a finding that is done twice, as in D-075, item 6. How many references of real models have this form is not known.
- **Known limit: what an `EXISTS` gives out in another form.** A field of the rule given out there still counts as a condition. So a reference that does not have the rule as the layer writes it is unverified and not an error, also when it never tests the rule: a list with an alias, an expression, an aggregate or `DISTINCT`; a query with a `GROUP BY`, a `HAVING`, an `ORDER BY` or a set operation; a query in brackets of its own; any other form that item 1 does not name and in which the trace finds the field; and any list in a layer of item 4. One that applies the rule in another way, such as by the alias of an item, and is right stays unverified too.
- **Known limit: the other checks.** Whether a join may drop rows (D-034), and which measures a reference seems to use, can still differ between a plain list and `1`, since they read the list as written.
- The query of an `IN`, of an `ANY`, or one read as a value is no case of this: its value is read.
- No schema key, no vocabulary value and no text of a message changes.

## Evidence

- SQLite 3.55.0, DuckDB 2.0.0 and PostgreSQL 16.16: 45 references with a plain list give the same rows as with `1`, and none is refused.
- `tests/equivalence/test_reference_that_reads_a_role.py`, `tests/equivalence/test_reference_without_the_rule_of_its_entity.py` and `tests/equivalence/test_each_read_of_a_picked_entity.py`: each plain form beside the same text with `1`, and each form that stays unverified.
- `tests/gate/test_roles_of_an_entity.py` and `tests/gate/test_rule_of_an_entity_without_a_role.py`: the run, the gate, `fact status` and `fact migrate`.
- Maintainer decision, 2026-12-28: a run accepted with such an error fails the gate after the upgrade. Maintainer decision, 2026-12-29: the known limit of D-075 is corrected by a change of its own, for a role and for an entity with no role.
