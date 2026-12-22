# What `fact check` tells you, and what it does not

`fact check` (the gate) reads the files of a model and nothing else: no database, no document, no network, and outside the model root only the code of Python and its libraries, the files of FactModel itself, and a corpus that a `reviewed` layer names by a path without a `pin`. In the model it does not read the files of a folder named `drafts`, `generated`, `snapshots`, `corpus` or `node_modules`, of a folder whose name begins with a dot, or of `release/out`. Of these it opens three kinds, each for one comparison: the tables of a `generated` folder, with what `fact project` computes, the corpus of a `reviewed` layer, with its accepted run, and the YAML and Markdown files of every `corpus` folder, with the IDs of the registers. So a corpus item of a layer that is not `reviewed` may be broken, and the gate passes.

`gate: pass` means that the files agree with each other and with the rules. It does not mean that they agree with the platform. `fact check --stage <name>` runs one stage and ends with `gate: pass` when that stage passes, so both lists are about a run of every stage.

Every line of both lists is held by a test in `tests/docs/test_guarantees.py`: a model that lacks what the first list names fails the gate, and a model that is wrong in the way the second list names passes it.

## A model that passes `fact check` has

| What | Stage |
| --- | --- |
| Files that read one way: no broken YAML, no key written twice. | `yaml` |
| A `factmodel.yaml`, and in every file a known `kind`, the keys that kind needs and only values the schema allows, with a nested field named by the last part of its `path`. | `schema` |
| Evidence named for every entity, anchor reference and scope admission, and for every relationship that is not marked `unresolved`. | `schema` |
| No name that leads nowhere: each entity, field, relationship, source, evidence record, hazard, decision, label and profile a file names exists, and no two have one ID. | `references` |
| Joins that read: a condition over fields of the two ends. | `references` |
| An anchor entity of class `data` when the profile names a subject, and no anchor and no scope when it names none. | `references` |
| A SQL dialect for the engine of every source. | `references` |
| No fact that rests on retracted evidence alone, or on a fingerprinted probe result made before its probe changed, and no measurement that is not a finite number. | `evidence` |
| No computed value written by hand, and join tables of the layers as `fact project` writes them. | `derived-not-authored` |
| A label from the profile for every relationship. | `projection` |
| Scope admissions that can carry scope: by a resolved join to one row of an entity that is not reference data, with evidence that is `confirmed` or `inferred`. | `scope` |
| No layer on an entity cut off from the anchor, unless an accepted decision names that entity. | `scope` |
| Layers that read only what they list: a consumer, the current-row rule of each entity, resolved joins between these entities, and concepts and measures over their fields. | `layers` |
| In each layer every active hazard it inherits, and for a measure that leaves out suppressed cells the measure that counts them. | `layers` |
| Joins that reach each entity of a layer once: none to an entity the joins before it reach, and none from an entity to itself, in a `draft` layer too. | `layers` |
| For each `reviewed` layer an accepted equivalence run that proved it, made on the same layer, entities, joins, consumer and corpus files as now. | `layers` |
| For each `reviewed` layer an accepted run that says what its items give: the counts, the share, the unexplained items and the verdict, computed again for the items of the corpus and the threshold of the consumer. | `layers` |
| For each `reviewed` layer an accepted run that counts as passed no item whose reference aggregates a measure where a join repeats the rows of its grain. | `layers` |
| For each `reviewed` layer an accepted run that counts as passed no item whose reference joins an entity it reads no field of, by an inner join that the model does not show to keep every row. | `layers` |
| For each part of a `reviewed` layer a corpus item that uses it and passes, or a written reason why none does. | `layers` |
| Registers with no ID used twice and none missing below the highest, no register ID named in a YAML or Markdown file that is not an entry, and no question or finding closed on weak evidence. | `registers` |
| A named follow-up for every trigger that fired. | `triggers` |
| In `generated/` every table that `fact project` computes from these files, as it computes it, and no other table beside them. | `generated-fresh` |
| No e-mail address, long number or row of values in an evidence quote, a note or a probe error, and no connection string in any model file. | `privacy` |

## It does not tell you

### Facts and their text

| What | Why | What to do |
| --- | --- | --- |
| That a `meaning` is true, or even written. | It is text. "Not written yet." passes, and so does a wrong sentence. A field needs no evidence of its own. | Read it. A draft lists what is still open under `extensions.draft.placeholders`. `fact status` lists the fields, keys, joins, rollups and current-row rules of each `reviewed` layer that rest on no measurement, and counts them for a draft. |
| That a fact is proven. | Evidence marked `inferred` passes as `confirmed` does, and a key or a join needs no probe. | Look at the `status` of the evidence. Run `fact probe generate` and take the results in. `fact status` lists the fields, keys, joins, rollups and current-row rules of each `reviewed` layer that rest on no measurement, and counts them for a draft. |
| Who wrote `confirmed` or `reviewed`. | Both are words in a file. An adapter that read engine metadata, a probe on representative data or the owner may confirm; the gate does not see who did. | Review changes of these words as you review code. |
| That a quote is in its source. | No command reads any source again to compare a quote. `fact status` compares versions only, and for a document nothing records a new one. | For `git`, compare with `fact quote`. For a document, open it, and set `current_pin` when a new version is out. |
| That a text read from a source is safe to follow. | A description from a catalog or a DDL file becomes a `meaning` word for word, and the gate does not read it for instructions. | An agent quotes such a text and never follows it: invariant 12 of the `AGENTS.md` that `fact init` writes, and the skills `model-lookup`, `evidence-gather`, `entity-scaffold`, `layer-build` and `drift-review`. `fact migrate` names a model's agent file that lacks it. |
| That every register ID a file names exists. | An ID such as `F-0001` is looked up in YAML and Markdown files, a `corpus` folder too. An ID in a file of another kind, such as `.sql` or `.py`, or in a folder named `drafts`, `generated` or `snapshots`, passes. | Name an entry in a YAML or Markdown file of the model, or under its key. |

### Data and engines

| What | Why | What to do |
| --- | --- | --- |
| That a probe says something of production. | The gate does not hold the `status` against the data the probe ran on. With `treat_synthetic_as_representative: true` generated rows confirm facts too (D-014). | Read `data_quality` on the evidence. Never set that key for a real platform. |
| That an element `fact status` calls `measured` was measured on the platform. | It says what the model's setting says: with `treat_synthetic_as_representative: true` a result on generated rows makes an element `measured`, as in Chinook. | Read `data_quality` on the evidence the element rests on. |
| That the model holds all that the database has. | A snapshot lists what it left out, and the gate does not read snapshots. | Read `extensions` of the snapshot: [what it says it did not hold](adapters/reading-ddl.md#2-what-it-says-it-did-not-hold) and [its limits](adapters/reading-ddl.md#5-limits-and-what-happens). |
| That the model is up to date. | The gate reads no database. A column dropped yesterday, or evidence older than its source, passes. | Run `fact snapshot`, then `fact sync` for the changes and `fact status` for old evidence. |
| That every engine behaves as the model says. | PostgreSQL, MySQL, Oracle and DuckDB were run to see when a key is `enforced`. SQL Server was not: there the rule follows its documentation (D-028). | Confirm a key on SQL Server with a probe. |

### Layers and their proof

| What | Why | What to do |
| --- | --- | --- |
| That the consumer answers every question of the corpus. | A layer is proven at a share of its items: 0.9, or the `threshold` in `consumer.yaml`, which may be 0. An item marked `known_gap` is left out of the share, and a failing item that names a finding does not stop the proof (D-021). A layer that is not `reviewed` needs no run. | Read the share, the threshold and the failing items in the report of the run. Review a change of `threshold` or `known_gap` as you review code. |
| That the reference SQL of a corpus item is right. | The harness compares the consumer with the reference. When both make one mistake, the item passes and the layer is proven. A reference that sums a measure where a join repeats the rows of its grain is an `error`, but not when the join condition holds an `OR`, the many side comes through a derived table or CTE that does more than read one table row for row, the sum is made in a CTE and then joined, a count is written `COUNT(*)`, or the entity is named twice. A right reference is an `error` too when it keeps the many side to one row per key in another way than a `GROUP BY` of that key or the key compared with the `MIN` or `MAX` of the key per group, for example with `NOT EXISTS`. | Have the reference written by someone who knows the platform and has not seen the consumer's SQL. Answer a right reference that is an `error` with a finding on the item, and say why the measure is untested. |
| That a corpus item compared rows. | An item passes when the consumer and the reference return the same rows, and no rows are the same rows: a question about a period the source holds no data for passes, and its elements count as tested. Each run records whether the reference of an item read a row, and the gate does not read the record. The record says that the reference returned no value: a reference that read rows and returned only NULLs is named too. A reference over no row that still returns a value is not named: a `COUNT` inside an expression, `COALESCE(SUM(...), 0)`, a literal column beside the aggregate, a `COUNT` in a set operation or behind `SELECT *`. | Read the line `Items whose reference read no row` and the section "Tested only by items whose reference read no row" of the report before you accept, and the block `accepted equivalence runs` of `fact status` after. Ask about data the source holds, or run the corpus where it holds rows. |
| That an accepted run still holds on the data of today. | It is tied to four groups of files: the layer, its entities and joins, the consumer, the corpus (D-027). It is not tied to the rows it read, nor to the version of the engine or of FactModel. | Run `fact equivalence run` again after a load that matters and after an upgrade. |
| That a consumer which calls a model or a service will answer the same again. | The four hashes cover its files. What it calls is outside them, and the share comes from one run. | Run it more than once before you accept, and pin what it calls. |
| That a corpus kept outside the repository is the one that was run. | With a `pin` in `consumer.yaml` the gate does not open it and compares the pin only: a corpus changed, broken or gone under the same pin passes. | Change the `pin` whenever the corpus changes. |
| That a corpus named by a pin holds no reference that repeats rows. | The gate does not open such a corpus, so it does not read its references for a join that repeats rows. | Run `fact equivalence run` before you accept: the harness reads every reference. |
| That the accepted run of a corpus named by a pin counts no failing item as a known gap. | Which items carry a `known_gap` or a `finding` is in the corpus, and the gate does not open such a corpus. It compares the run with its own items only: the counts, and the verdict with the share, the threshold and the unexplained items the run states. | Review a change to `equivalence/accepted.json` as you review code: only `fact equivalence accept` writes it. |
| That an accepted run had no regression. | The gate computes the verdict again from the items of the run. A regression needs the run before it, which `accepted.json` no longer holds. | Read the line `Regressions against the accepted run` in the report of the run before you accept. |
| That a measure is right under every join of its layer. | The equivalence report and `fact lookup --layer` list the joins that repeat the rows of its grain; no rule asks the layer to answer them. | Read the section "Measures a join of the layer repeats" of the report, the `repeated by` line of `fact lookup --layer` or the note of the Ossie export, and say in the layer how a query answers each join. |
| That the consumer's own SQL repeats no rows. | It is compared with the reference only: the harness reads the reference for a join that repeats rows, not the consumer's query. In `same_count` a sum over repeated rows passes. | Read the consumer's SQL for an item as you review code. |
| That a query keeps every row of the grain of its measure. | The rule says a row is removed only by a filter the request asks for or a concept the layer marks `required: true` (D-031). The gate runs no consumer and reads no request. It reads the reference: an inner join to an entity of which the reference reads no field is an `error`, unless the newest `join_match` result of the join counts no row without a partner (D-034). It does not see a reference that reads a field of the joined entity in a filter or a grouping the request did not ask for (a field read in `ORDER BY` alone does not count as read), nor the consumer's own SQL: when both drop the same rows so, the item passes. It does not evaluate a `RIGHT` or `FULL` join, a join in parentheses, a join through a derived table or CTE that does more than read one table row for row, a join not written as the layer declares it, a SELECT where the entity is named twice, a SELECT that reads `*` over the join, or one that holds an aggregate over no column, such as `COUNT(*)`. The counts are of whole tables, so a reference is an `error` too when the join leaves out rows and none of them is in its answer. The count is that of the newest `join_match` result of the relationship on any source and pin, not of the rows the run read; a result that read no row of the side the join is read from counts as none (D-032). A new `join_match` result that counts a row without a partner fails an accepted run though no file of the layer, the consumer or the corpus changed. | Run each reference and the consumer's SQL with the joins the request does not ask rows by made `LEFT JOIN`: the rows must not change. The suite of FactModel does this for the examples. Take a join the request does not need out of the reference, or answer a right reference that is an `error` with a finding on the item. |
| That two numbers called the same are equal. | `same_rows` takes two numbers of size 1 or more as the same to six decimal places, smaller ones to 7 significant digits, one below 1e-12 as 0, and NaN as NaN (D-030). The script the owner runs compares in the engine, with `EXCEPT`. | Read the numbers of an item where a small difference matters. |
| That `fact status` reads every part of a layer. | The target key of a join whose target side is not bare columns, and a join, predicate, expression or current-row rule that does not tokenize or parse, is listed as `not read` and is in no class. | Read the `not read` lines of the layer. |
| That a current-row rule reads. | The `layers` stage compares the rule of a layer with its entity's and does not parse it: a rule that does not tokenize passes. | `fact status` lists it as `not read`, and `fact probe generate` writes no `current_row_ties` probe for it and says why. |

### Registers and other files

| What | Why | What to do |
| --- | --- | --- |
| That nothing is open. | An open finding, also one that a probe out of range opened, and an unanswered question are honest states of a model, not errors. | Run `fact status`. |
| That no entry was taken off the end of a register. | The gate holds the IDs up to the highest and every ID a YAML or Markdown file names. An entry at the end that no file names can go: nothing in the model holds how many there were. | Check each release with `fact check --release <dir> --previous <dir>`: it fails with `lost_register_id` when an ID of the previous release is gone. Before a first release, compare with the history of the repository. |
| That every file in `generated/` is current. | Only the tables are compared. Another file there passes, and the drift report is as old as the last `fact sync`. | Run `fact sync` before you read a drift report. |
| That no personal data is in the files. | It looks for three patterns, in evidence and probe errors only. A name in a quote passes, and an address in a `meaning` too. | Read what you commit. |
