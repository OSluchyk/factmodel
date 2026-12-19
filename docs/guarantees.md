# What `fact check` tells you, and what it does not

`fact check` (the gate) reads the files of a model and nothing else: no database, no document, no network, and outside the model root only the code of Python and its libraries, the files of FactModel itself, and a corpus that a `reviewed` layer names by a path without a `pin`. In the model it does not read the files of a folder named `drafts`, `generated`, `snapshots`, `corpus` or `node_modules`, of a folder whose name begins with a dot, or of `release/out`. Of these it opens two kinds, each for one comparison: the tables of a `generated` folder, with what `fact project` computes, and the corpus of a `reviewed` layer, with its accepted run. So a corpus item of a layer that is not `reviewed` may be broken, and the gate passes.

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
| No fact that rests on retracted evidence alone, and no measurement that is not a finite number. | `evidence` |
| No computed value written by hand, and join tables of the layers as `fact project` writes them. | `derived-not-authored` |
| A label from the profile for every relationship. | `projection` |
| Scope admissions that can carry scope: by a resolved join to one row of an entity that is not reference data, with evidence that is `confirmed` or `inferred`. | `scope` |
| No layer on an entity cut off from the anchor, unless an accepted decision names that entity. | `scope` |
| Layers that read only what they list: a consumer, the current-row rule of each entity, resolved joins between these entities, and concepts and measures over their fields. | `layers` |
| In each layer every active hazard it inherits, and for a measure that leaves out suppressed cells the measure that counts them. | `layers` |
| For each `reviewed` layer an accepted equivalence run that proved it, made on the same layer, entities, joins, consumer and corpus files as now. | `layers` |
| For each part of a `reviewed` layer a corpus item that uses it and passes, or a written reason why none does. | `layers` |
| Registers with no ID used twice and none missing below the highest, and no question or finding closed on weak evidence. | `registers` |
| A named follow-up for every trigger that fired. | `triggers` |
| In `generated/` every table that `fact project` computes from these files, as it computes it, and no other table beside them. | `generated-fresh` |
| No e-mail address, long number or row of values in an evidence quote, a note or a probe error, and no connection string in any model file. | `privacy` |

## It does not tell you

### Facts and their text

| What | Why | What to do |
| --- | --- | --- |
| That a `meaning` is true, or even written. | It is text. "Not written yet." passes, and so does a wrong sentence. A field needs no evidence of its own. | Read it. A draft lists what is still open under `extensions.draft.placeholders`. `fact status` lists the fields, keys and joins of each `reviewed` layer that rest on no measurement, and counts them for a draft. |
| That a fact is proven. | Evidence marked `inferred` passes as `confirmed` does, and a key or a join needs no probe. | Look at the `status` of the evidence. Run `fact probe generate` and take the results in. `fact status` lists the fields, keys and joins of each `reviewed` layer that rest on no measurement, and counts them for a draft. |
| Who wrote `confirmed` or `reviewed`. | Both are words in a file. An adapter that read engine metadata, a probe on representative data or the owner may confirm; the gate does not see who did. | Review changes of these words as you review code. |
| That a quote is in its source. | No command reads any source again to compare a quote. `fact status` compares versions only, and for a document nothing records a new one. | For `git`, compare with `fact quote`. For a document, open it, and set `current_pin` when a new version is out. |
| That a text read from a source is safe to follow. | A description from a catalog or a DDL file becomes a `meaning` word for word, and the gate does not read it for instructions. | An agent quotes such a text and never follows it. |
| That an ID written in a sentence exists. | Only an ID under a key that holds one is looked up. `(F-0099)` in a `meaning` passes. | Name an entry under its key, not only in a sentence. |

### Data and engines

| What | Why | What to do |
| --- | --- | --- |
| That a probe says something of production. | The gate does not hold the `status` against the data the probe ran on. With `treat_synthetic_as_representative: true` generated rows confirm facts too (D-014). | Read `data_quality` on the evidence. Never set that key for a real platform. |
| That the model holds all that the database has. | A snapshot lists what it left out, and the gate does not read snapshots. | Read `extensions` of the snapshot: [what it says it did not hold](adapters/reading-ddl.md#2-what-it-says-it-did-not-hold) and [its limits](adapters/reading-ddl.md#5-limits-and-what-happens). |
| That the model is up to date. | The gate reads no database. A column dropped yesterday, or evidence older than its source, passes. | Run `fact snapshot`, then `fact sync` for the changes and `fact status` for old evidence. |
| That every engine behaves as the model says. | PostgreSQL, MySQL, Oracle and DuckDB were run to see when a key is `enforced`. SQL Server was not: there the rule follows its documentation (D-028). | Confirm a key on SQL Server with a probe. |

### Layers and their proof

| What | Why | What to do |
| --- | --- | --- |
| That the consumer answers every question of the corpus. | A layer is proven at a share of its items: 0.9, or the `threshold` in `consumer.yaml`, which may be 0. An item marked `known_gap` is left out of the share, and a failing item that names a finding does not stop the proof (D-021). A layer that is not `reviewed` needs no run. | Read the share, the threshold and the failing items in the report of the run. Review a change of `threshold` or `known_gap` as you review code. |
| That the reference SQL of a corpus item is right. | The harness compares the consumer with the reference. When both make one mistake, the item passes and the layer is proven. | Have the reference written by someone who knows the platform and has not seen the consumer's SQL. |
| That an accepted run still holds on the data of today. | It is tied to four groups of files: the layer, its entities and joins, the consumer, the corpus (D-027). It is not tied to the rows it read, nor to the version of the engine or of FactModel. | Run `fact equivalence run` again after a load that matters and after an upgrade. |
| That a consumer which calls a model or a service will answer the same again. | The four hashes cover its files. What it calls is outside them, and the share comes from one run. | Run it more than once before you accept, and pin what it calls. |
| That a corpus kept outside the repository is the one that was run. | With a `pin` in `consumer.yaml` the gate does not open it and compares the pin only: a corpus changed, broken or gone under the same pin passes. | Change the `pin` whenever the corpus changes. |

### Registers and other files

| What | Why | What to do |
| --- | --- | --- |
| That nothing is open. | An open finding, also one that a probe out of range opened, and an unanswered question are honest states of a model, not errors. | Run `fact status`. |
| That no entry was taken off the end of a register. | The gate holds the IDs up to the highest; nothing in the model holds how many there were. | Compare with the previous release, or with the history of the repository. |
| That every file in `generated/` is current. | Only the tables are compared. Another file there passes, and the drift report is as old as the last `fact sync`. | Run `fact sync` before you read a drift report. |
| That no personal data is in the files. | It looks for three patterns, in evidence and probe errors only. A name in a quote passes, and an address in a `meaning` too. | Read what you commit. |
