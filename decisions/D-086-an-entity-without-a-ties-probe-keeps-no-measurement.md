# D-086 An entity that gets no `current_row_ties` probe keeps no measurement of the rule it had

Date: 2026-12-31 · Status: accepted
Platform that forced it: PostgreSQL (`tests/fixtures/hard-cases/probe-changed-current-row-rule`)

## Context

`fact probe generate` writes a `current_row_ties` probe only for an entity with a current-row rule that it can read and apply, and with fields to group by. When the rule `deleted_at IS NULL` was taken off, or changed to one without a probe such as `orders.id IS NOT NULL`, the entity kept the record of the rule as it was, and the gate passed: with the old probe file on disk the record agreed with it, and after `fact probe generate` the file was gone and nothing was compared (D-033). D-076 and D-084 ended this for a join and for a list of values, with the code `probe_gone`, and left `current_row_ties` as it was.

One thing differs here. Releases up to 0.9.0 wrote a probe for some rules that the command refuses now, such as one that names another entity. A model with such a rule can hold a true measurement of it, and an upgrade alone must not fail that model.

## Decision

This adds one case to the code `probe_gone` of D-076. D-076 and D-084 stay as they are.

1. The stage `evidence` fails a citation with `probe_gone` when all of this holds:
   1. It stands in the top-level `evidence` list of an entity.
   2. The record is not `retracted`, and its `probe` is the ID `fact probe generate` gives the `current_row_ties` probe of that entity.
   3. The model holds no probe file of that ID, in any folder it is read from, that does not begin with the generated header. Such a probe is written by hand and D-033 holds for it.
   4. The source of the entity has a SQL dialect that sqlglot knows, and `fact probe generate`, with no option, writes no `current_row_ties` probe for the entity:
      - a. it states no `current_row_rule`, or `null`;
      - b. it has no fields to group by: no `version_of`, no `unique` and an empty `primary`;
      - c. the rule does not parse: `cannot parse current-row rule: ...`;
      - d. a field to group by is nested on a dialect without nested paths. This counts before e, whenever the rule can be read (item 7), also where the command prints the reason of e: no release wrote a probe there;
      - e. the rule is refused: `the current-row rule has no probe: ...`;
      - f. `the current-row rule holds several statements; write it as one condition`.
   5. For reason e only: the record names a `probe_fingerprint`, that fingerprint is not one of the older ones of item 2, and the same list cites no record, not `retracted`, of the same probe that names one of those.
2. **The older fingerprints.** They are the fingerprints (D-033, item 1) of the queries that releases wrote for the rule as the entity states it now. Both read the table as `t`, whatever name the rule gives it, and have the bound `tied_keys: {max: 0}`:
   - 0.1.0 to 0.8.0, for an entity without `version_of`, a key they did not have: `SELECT COUNT(*) AS tied_keys FROM (SELECT t.<keys> FROM <table> AS t WHERE <rule> GROUP BY t.<keys> HAVING COUNT(*) > 1) AS d`, grouped by the first `unique`, else by `primary`;
   - 0.9.0: the same with the second column `(SELECT COUNT(*) FROM <table> AS t WHERE <rule>) AS rows_read`, grouped by `version_of`, else as above.

   A rule can be refused and have no such fingerprint, because sqlglot reads it and cannot write its query (`orders.id LIKE ANY ()` on DuckDB) or read the query again (`orders.id = YEAR()` on MySQL), or because the query nests too deep. No release could give one either, so the rule stays refused and every record that names a fingerprint fails.

   The gate holds them because nothing else keeps both sides: passing every citation under reason e would leave the defect, and failing every one would turn a model red that did not change.
3. **A record without a fingerprint** under reason e is not failed, on any data: nothing says which query made it, and releases before 0.9.0 wrote none. That is the limit of D-033, item 6. For the reasons a to d and f this record narrows that item: no release wrote a query there that an engine is known to run, so a record without a fingerprint has no probe to stand for, and fails.
4. **Only a cited record counts.** A record that the list does not cite, or a `retracted` one, changes no verdict.
5. Nothing else decides it: not whether a generated file is there or what it holds, not the data or the environment of a record. A cited record of the ID that reason e does not fail gets no `probe_changed` either: the file it would be compared with is one the command removes.
6. A citation that fails with `probe_gone` is not named with `probe_changed` too. A citation is judged by the entity it is written on, also where two entities have one probe ID.
7. While a file of the model does not load, or repeats an ID as D-073 means it, the rule is not applied. A source of another entity with a dialect nobody knows ends the command and does not stop this rule, which asks for the source of the entity alone. A rule that the gate cannot read for another reason than its text gets no `probe_gone`: one nested too deep, or one on which sqlglot ends with an error of its own, where the command ends too.
8. **Origin.** As in D-076, a record whose `probe` is the generated ID counts as made by the generated probe, unless item 1.3 says otherwise.
9. Every other citation is judged as before: a rule that gets a probe, an entity without a known SQL dialect, records of other kinds, and the same record cited anywhere but in the `evidence` of its own entity.

## Consequences

- This changes what the stage accepts. A model in which an entity cites the measurement of a rule it lost, or changed to one without a probe, turns red at its next check. The fix is to take the citation off, or to state the rule so that it gets a probe, run the probe and take the result in. The record stays. An entity has to cite something, so one that cited this record alone needs other evidence.
- Taking the rule off does not remove the old probe file. While it is there, `fact probe intake` of an in-range result can put a citation back on the entity. The gate names it where item 1 holds for it, so not under reason e when it names no fingerprint. Generate the probes after the rule is taken off or changed.
- Under reason e no model that passed and did not change turns red for the upgrade alone, when its record names no fingerprint or one of item 2.
- **Reason f is the exception.** 0.8.0 and 0.9.0 wrote a file for a rule of several statements, with the `;` inside the brackets of a subquery, which SQLite, DuckDB and PostgreSQL refuse. A model whose rule held several statements from the start can cite a record without a fingerprint, or one that `fact migrate --stamp-probe-fingerprints` gave the fingerprint of that file. It passed, and turns red without a change of its own. The generated query never ran, so the record measured another rule or a query a person changed. The fix is above, with the rule written as one condition.
- **A later release that refuses more rules** has to add the query of this version to item 2, or a model with such a rule fails for the upgrade.
- The older fingerprints are made with the sqlglot that is installed. A version that words a query in another way than 30.24.0, which those releases were locked to, can give another one.

## Evidence

- `tests/probes/test_current_row_rule_without_a_probe.py`: the rule and what it leaves alone, mostly with no generation, `--set volatile` and a full one.
- 550 combinations of rules, keys, table names and dialects given to 0.8.0, 0.9.0 and this version. For each of the 364 that this version refuses with reason e, nested keys apart, the older fingerprints are those of the files the two releases wrote. For the nine with a nested key, which 0.8.0 does not load, the one of 0.9.0 is among them. The releases before 0.8.0 were read, not run: their function that builds the query has the text of 0.8.0.
