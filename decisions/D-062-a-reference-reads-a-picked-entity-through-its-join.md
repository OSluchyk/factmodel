# D-062 A reference reads an entity through the join that picks its rows

Date: 2026-12-24 · Status: accepted
Platform that forced it: a generated health care warehouse (22 tables, DuckDB)

## Context

D-053 lets a layer say `rows: picked_by_join` on an entity: a table of versions has no current-row rule in that layer, and the join by the date of a fact picks the version. A consumer reads the entity through that join only. The record names what no check saw: "a query that reads the entity without the join, and a measure whose grain is that entity, read every version of it."

So a corpus could hold a reference that breaks the contract of its own layer. With three versions of two persons, `SELECT COUNT(person_id) FROM person` gives 3. When the consumer writes the same query, the item passes, the run is proven and the gate passes, and the reference that should catch the wrong number vouches for it.

The number is not always wrong: a `COUNT(DISTINCT person_id)` or a `MAX` over all versions can give the right answer. That depends on the data and on the aggregate, and the layer says neither. A semantic layer must enforce the assumptions on which its correctness depends.

The ways were: name such a reference in the reports only; stop only a query whose number the versions change; stop every reference known to break the contract.

## Decision

Enforce the row-selection contract of `picked_by_join` in reference queries.

A reference that reads an entity declared with `rows: picked_by_join` must read it through its designated picking relationship.

A confirmed violation is a reference error, regardless of the consumer's result or the aggregation used.

When the trace cannot establish whether an alternative join condition is equivalent to the declared relationship, the harness reports the reference as unverified and surfaces it in `fact status` and the equivalence report.

The initial implementation detects missing picking joins using the existing trace. Validation of individual entity occurrences across aliases and query scopes remains a documented limitation.

Intentional access to all historical versions requires an explicitly modeled semantic role or a separate layer with the appropriate row-selection semantics.

The rules that follow from it:

1. **The cases.** The picking relationship is the one join of the layer that reaches the entity (D-053, item 2).

   | The reference | Result |
   | --- | --- |
   | reads no entity with `rows: picked_by_join` | nothing changes |
   | reads the entity, and holds the join as the layer declares it | passes this check |
   | reads the entity, and does not read the entity the join comes from | error |
   | reads both, and the join is not in it as the layer declares it | unverified |
   | does not parse, or the trace cannot tell which entity it reads or cannot read the condition of the join | unverified |

2. **A confirmed read.** The error needs a query the trace read whole: the entity is among the tables it reads, the entity the join comes from is not, and every table it names is the table of an entity of the model. Then the join cannot be there in any form. With a table that is no entity in the query, the other end may be behind it, and the reference is unverified. So it is when a table of the query may be the table of the other end, read as another entity: a reference may name a table by its physical name, and the last part of that name can be the id of a third entity. The same holds for the entity itself: a table that may be its own, read as an entity the layer does not list or named with a schema, makes the reference unverified and not silent. A CTE that no query reads is not read.
3. **The error.** The item is an `error` with the detail `the reference misses the join that picks its rows: <join>: <entity> is read, and <entity> is not`, in every mode, on `fact equivalence run` and on `--results`. It comes before the checks of D-029 and D-034. Where the reference is right all the same, a `finding` on the item answers it, as in those two records. `fact bench` does not score such an item.
4. **The gate, code `missing_picking_join`** (stage `layers`): the accepted run of a `reviewed` layer counts as passed an item whose reference is such an error. It reads the files, when the fingerprint holds and the run says what its items give. A corpus named by a pin is not opened, and a `not checked` line says so.
5. **Unverified is no outcome.** The item keeps the outcome its comparison gives, and neither the run nor the gate fails on it. The line `unverified (D-062)` of `fact equivalence run`, a section of the equivalence report and `fact status` name each such item with the reason, for a `draft` layer too, and the gate prints a `not checked` line for the passing ones of a `reviewed` layer. It is computed from the files each time; no run records it.
6. **A question about every version.** An entity that has a current-row rule is not read whole in any layer: an item of it copies the rule or lets a join pick. The separate layer the decision names stands on an entity of its own over the same table: its id says that a thing of it is a version (`person_version`), its `physical_name` is the table, its grain is one row per version, and it has no current-row rule. The gate accepts that today beside the first layer. Its fields, evidence and probes are kept twice until a layer can name roles (D-053, items 4 to 11); a role that reads every version needs its own value of `rows` and its own record.
7. **What this replaces.** In the consequences of D-053, the words "a query that reads the entity without the join" of the sentence that begins "Not checked". They hold no more for the reference of a corpus item. They hold for the consumer's own SQL, and the measure whose grain is that entity stays unchecked. The rest of D-053 stands.
8. **The principle.** `spec/SPEC.md` gets a tenth principle: "Discovery may be probabilistic. Validation must enforce declared contracts. Export must preserve their semantics or explicitly refuse to translate them." This record is the case of validation.

## Consequences

- A `reviewed` layer that uses `rows: picked_by_join` and has a reference without the join fails the gate until the reference is corrected, or answered by a finding, and the run is made and accepted again. No released version reads `rows`, so no model on a release is stopped, and `fact migrate` has nothing to name.
- A layer with no such entity reads, runs and reports as before.
- **The trace does not compare conditions.** `person.valid_from <= visit.day` for `visit.day >= person.valid_from`, a cast, `COALESCE(valid_to, ...)` for the open end, and a CTE around the entity the join comes from pick the right rows and are unverified. So is a join on the identifier alone, which reads every version. That one breaks the contract: a condition by dates that is proven absent is an error by the rule. The first implementation does not prove it, so it is reported and does not stop the gate. Write the join as the layer declares it, and the line goes away.
- **The query is read as a whole.** A reference that holds the join in one place and reads the entity alone in another, by a second alias, in a subquery or in a branch of a `UNION`, passes. One alias right and another that breaks the contract is an error by the rule; it needs a trace of each occurrence of an entity.
- **The side a join keeps is not judged.** `person LEFT JOIN visit` with the declared condition holds the join, and keeps the versions that no visit meets; so do a `RIGHT` or a `FULL JOIN` that keeps `person`, and `NOT EXISTS` returns only those. Each passes this check. A filter on `visit` later in the query can remove those rows again, so the side alone does not make an error.
- A condition beside the declared one is not judged: `AND person.valid_to IS NULL` next to the join by dates loses the visits of closed versions, and only the comparison with the consumer can show it.
- The right version does not make the right count. Ten visits of one person joined to the version of the day of each are ten rows, and a count of persons over them needs an answer of its own (D-029, D-060). Which version and which grain are two questions, and this record is about the first.
- That the join finds one row is still the promise of its cardinality, and its `fan_out` probe measures it (D-053).
- No schema key and no vocabulary value changes; schemas stay 2.6.0.

## Evidence

- Three versions of two persons, SQLite: `COUNT(person_id)` over the table gives 3, and before this record the item, the run and the gate passed. Run with the change of D-053, 2026-12-24.
- `tests/equivalence/test_reference_without_its_picking_join.py`: each case of item 1, with twelve forms of a reference without the join and seven with the join in another form, four of them right and three wrong by the rows they give; a table that two entities describe; the forms the check does not see, with the rows they give; the run in each mode; the report, `fact status` and the gate; and a layer on `person_version` over the table of `person`, reviewed beside the first one with the gate passing.
- The hard cases `layer-picked-rows-without-the-join` and `layer-picked-rows-unverified`.
- Maintainer decision, 2026-12-24: enforce the contract; the cases, the order of the checks, the code of its own and the text of the decision are the maintainer's.
