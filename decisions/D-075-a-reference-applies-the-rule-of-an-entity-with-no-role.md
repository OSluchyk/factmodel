# D-075 A reference applies the current-row rule of an entity with no role too

Date: 2026-12-28 · Status: accepted
Platform that forced it: SQLite, two made-up persons with three versions and four visits

## Context

A layer copies the current-row rule of an entity, such as `valid_to IS NULL`, and so says that a query reads the current rows. When a reference leaves the rule out and the consumer does too, both read every version, they agree, and the layer is proven:

| Question | Reference and consumer, with no rule | Right | Run and gate |
| --- | --- | --- | --- |
| How many persons are there now | 3 | 2 | pass, with no line about it |
| Billed amount by the state of the person now, joined by the identifier alone | MA 1,110, TX 1,110, CA 1 | TX 1,110, CA 1 | pass, with no line about it |

The same reference to an entity in a role is an `error` (D-063, item 10). So one mistake had two outcomes, by how the layer is written. D-063 left the entity with no role open.

The ways were: the answer a role gets; name such a reference and stop nothing; leave the limit as it is written in `docs/guarantees.md`. With the last two a wrong number still proves a layer.

## Decision

1. **Which entity.** One the layer lists once, with no role, with `rows: current` or no `rows`, and with a `current_row_rule` that is not `null`. A rule that leaves out deleted rows (D-042) counts, whatever `keys.versions` says. An entity with `rows: all_versions` or `rows: picked_by_join` keeps the rules it has.
2. **Three answers**, those of a role:

   | The reference | Result |
   | --- | --- |
   | applies the rule as the layer writes it, and a row the rule leaves out cannot change the answer | passes |
   | has no condition on a field of the rule | error |
   | anything else | unverified: it is reported and stops nothing |

3. **Each read is judged on its own**, as in D-068. A read with the rule vouches for no other, and the item takes the worst.
4. **A condition that cancels or reverses the rule** (`valid_to IS NULL OR 1 = 1`, `valid_to IS NOT NULL`) is unverified, for an entity as for a role.
5. **What is not known is not an error.** An alias that names a role says which table is meant; here only the name of the table does. A table that may be another one, such as `raw.person` where the physical name is `dwh.person`, is unverified when it has no condition on a field of the rule. So is a table that another entity describes too, unless the query names it by the id of an entity of the layer. The whole name is compared, not its last part: where `person` is `dwh.dim_person` and `clinic` is `raw.dim_person`, or where they are `dwh.clinic` and `raw.clinic`, each name is that of one entity. A field may name its table in full too: `main.person.valid_to IS NULL` is the rule `valid_to IS NULL` of `main.person`. A field that two tables of the query may own is unverified, and so is, for a role, each field with a schema, as before.
6. **The gate.** The accepted run of a `reviewed` layer that counts such an `error` as passed fails with `missing_current_rule`, the code a role has. The way out is to write the rule in the reference, to ask about every version in a layer or a role that says `rows: all_versions`, or to answer the item with a finding, and then to run and accept again. With a finding that is done twice: the first run names a regression, because the item passed in the accepted run. A corpus named by a pin is not opened, and a `not checked` line says so.
7. **The coverage** of a layer (D-023) and the other checks of a reference read the query as before.

**What this replaces.** In D-063: the last sentence of item 10, "What a reference owes to the rule of an item with no role is not decided here". Its consequence "No check sees a consumer that applies the current-row rule to such an entity, or a reference that does" speaks of `rows: all_versions` and stands there; for an entity with `rows: current` a check now reads what each reference does with the rule. The rest of the record stands.

## Consequences

- **This breaks a model on a release.** A `reviewed` layer whose accepted run counts such a reference as passed fails `fact check` after the upgrade, though no file changed. `fact migrate` names each such layer. How many references of real models are stopped was not measured. No layer of the three examples lists a rule.
- A right number does not clear the reference: `COUNT(DISTINCT person.person_id)` with no rule is an error, as for a role.
- A reference that finds the current row by a field the rule does not name, such as the newest `valid_from`, is an error though its rows may be right. Write the rule, or answer the item with a finding.
- A `LEFT JOIN` with the rule in `WHERE` is unverified: write the rule in `ON`.
- A condition that reverses the rule can still prove a wrong number. It is named in the report, in `fact status` and by the gate.
- **Known limit: a field that an `EXISTS` only gives out.** Where the `SELECT` of an `EXISTS` gives out a field of the rule, as `*` or by its name, the check takes that for a condition on it: `EXISTS (SELECT * FROM person WHERE person.person_id = visit.person_id)`. So a reference that never tests the rule there is unverified, not an error, and it can still prove a layer with a wrong number. The report, `fact status` and a `not checked` line name it. It is so for a role and for an entity with no role, and it goes before items 2 and 3. This falls short of D-068, item 6, by which a field that is only given out picks nothing. With `SELECT 1` the same reference is an error.
- Two rare forms pass with no line, for a role too: a `LEFT JOIN` with the rule in `WHERE` beside an `EXISTS` that holds another one, which reads a field of the outer query; and a rule with a subquery over a table that no entity describes, where a CTE of the reference has the name of that table.
- It reads the reference. The consumer's own SQL is only compared with it.
- No schema key and no vocabulary value changes; schemas stay 2.7.0.

## Evidence

- The two references of the context, 2026-12-28, on SQLite: with no rule both items and the gate passed; now each is an error, and the gate stops a run that was accepted without the check. With the rule as written, and with `COALESCE(valid_to, 99999) = 99999`, both give the right rows and pass; the second is named.
- `tests/equivalence/test_reference_without_the_rule_of_its_entity.py`: every form that D-063 classes for a role, with the entity in place of the role, under an alias, its id and its physical name. Two forms that also read a second role are errors here: that second table is a read of the same entity without the rule.
- `tests/gate/test_rule_of_an_entity_without_a_role.py`: the run, the report, the gate, `fact status` and `fact migrate`, for a table of versions and for one with deleted rows.
- Maintainer decision, 2026-12-28: the answer of a role, for each read, deleted rows included, and the break for models on a release. Maintainer decision, 2026-12-29: a field that an `EXISTS` only gives out is a known limit.
