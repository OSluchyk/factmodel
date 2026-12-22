# Core changes

The ledger of every change to the core contract, with the record that covers it, ordered by schema version.

**Rule (D-018).** A decision record is required when a contract change removes or renames a key, changes the meaning of an existing key or value, or changes an algorithm's result. Adding an optional key, a vocabulary value or a probe kind needs a `CHANGELOG.md` entry and a line in this ledger, nothing more. A fix that makes code obey the existing schema is a defect fix, not a core change; it needs a `CHANGELOG.md` entry only.

## What counts as core

The contract a model and an adapter rely on, and the code that applies it:

- the schemas (`schemas/`, rendered from `src/factmodel/schemas/templates/`) and the typed models;
- the vocabulary (`spec/VOCABULARY.md`) and the algorithms (`spec/ALGORITHMS.md`);
- the loader, scope closure, projection, derived values, the gate, probes, sync, intake, `fact init` and the CLI commands.

Not core: adapters (plugins behind the snapshot contract, D-011), profiles, examples, hard cases, agent skills and templates, documentation, tests and CI.

Kinds: **contract** changes a schema key, a vocabulary block, a gate rule or a file a command writes; **algorithm** changes what an algorithm computes or what a status means; **additive** adds an optional key, a vocabulary value or a probe kind and breaks no model; **implementation** implements what the contract already said, listed so nothing is left out. Record: a decision id, or **ledger** when D-018 asks for this line only.

Schema version 0.1.0 covers the specification as first written and every change before the freeze; the specification itself is not listed.

## Ledger

| Schema | Change | Kind | Record | Platform |
| --- | --- | --- | --- | --- |
| 0.1.0 | Adapter protocol and registry, entry-point group `factmodel.adapters`; `fact adapters` | contract | D-011 | none |
| 0.1.0 | The snapshot is the only adapter-core contract; drafts from one core function (`to_facts`); `fact snapshot`, `fact draft`, `fact export-sql` | contract | D-011 | none |
| 0.1.0 | Source keys `adapter`, `dialect`, `dsn_env`, `revision`, `include`; blocks `engine_dialect`, `engine_enforces_foreign_keys`; loader check `missing_dialect` | contract | D-011 | none |
| 0.1.0 | `privacy` stage fails on a literal connection string | contract | D-011 | none |
| 0.1.0 | `type_class` on snapshot fields, its vocabulary block | contract | D-013 | none |
| 0.1.0 | `anchor_entity` in `factmodel.yaml`, `subject` on a profile; loader anchor checks; scope reads the model's anchor | contract | D-012 | none |
| 0.1.0 | Snapshot `pin`, and `pin` per snapshot object | additive | D-018 (retroactive) | none |
| 0.1.0 | `fact quote` (quotable text through the git adapter); git pins by blob hash for working-tree reads | contract | D-011 | none |
| 0.1.0 | `fact sync`, the drift report, block `drift_kind`; the `triggers` stage enabled | implementation (sync, drift classes and triggers as specified) | D-013 for the type-class rule of drift | none |
| 0.1.0 | `fact probe generate`, `render`, `run`, `intake`; probes as neutral ASTs rendered per dialect; probe key `unsupported_on_dialect` | contract | D-011 | none |
| 0.1.0 | Probe key `expected` becomes optional; new keys `entity` and `note` | additive | D-018 (retroactive) | none |
| 0.1.0 | In-place YAML edits that keep the author's line breaks (sync, intake) | implementation | - | none |
| 0.1.0 | `fact source add` options for the source keys; `fact init` copies the skills | implementation | D-011 | none |
| 0.1.0 | Map blocks (`vocabulary-map:`) with text or boolean values; `dialect_nested_paths`, `dialect_json_wrap`, `dialect_runner` | contract | D-011 | none |
| 0.1.0 | Intake confirms only on representative data; `treat_synthetic_as_representative` | algorithm | D-014 | none |
| 0.1.0 | Drafts keep constraint names in `extensions.draft` and turn comments into meanings with `inferred` evidence | implementation of `to_facts` (`extensions` is a free map) | D-011 | none |
| 0.1.0 | Field key `values` (a declared value domain); `value_set` generated for it | additive | D-018 (retroactive) | none |
| 0.1.0 | `fact init` copies the brief and report templates | implementation | - | none |
| 0.1.0 | `value_set` also returns `outside_rows` | implementation (the count the specification names) | - | none |
| 0.1.0 | `fact init` writes `treat_synthetic_as_representative: false` | implementation | D-014 | none |
| 0.1.0 | `duckdb` in `engine_enforces_foreign_keys`, measured by a test | additive | D-011 | DuckDB |
| 0.1.0 | `subject` optional; no anchor without a subject; `anchor_reference`, `scope_admission` and subject facets are errors without one; scope `none` and `reachable` `-`; `fact init` writes no anchor | contract | D-015 | QCEW |
| 0.1.0 | Public-domain code lists as committed fixtures (roadmap ground rule 3) | rule | D-016 | QCEW |
| 0.1.0 | Join expressions: parsing and reference checks, per-dialect `join_match` and `fan_out`, one-end filters, the `unique_target` rule | contract | D-017 | QCEW |
| 0.1.0 | A self-reference conjunct may be a negated comparison | contract | D-017 | QCEW |
| 0.1.0 | `fact migrate` reports the model's framework version, the schema version and compatibility; it writes nothing | implementation | - | none |
| 1.0.0 | D-018: what a contract change needs; the three additive changes above recorded retroactively | rule | D-018 | none |
| 1.0.0 | Schemas frozen: `SCHEMA_VERSION` 1.0.0, `$id` URNs at 1.0.0 | version | D-018 | none |
| 1.0.0 | Optional `schema_version` in `factmodel.yaml`, written by `fact init`; `fact migrate` reads it and names the difference to the installed schemas | additive | ledger | none |
| 1.0.0 | A single-target relationship may carry a `discriminator` (a source field the target's meaning depends on); the loader checks the field exists | additive (a rule relaxed) | ledger | QCEW |
| 1.0.0 | An `unresolved` relationship may omit `join`; `to` is still checked | additive (a required key relaxed) | ledger | QCEW |
| 1.0.0 | `duckdb` in `dialect_json_wrap` (`json_object_pairs`) and `dialect_runner` | additive | ledger | DuckDB |
| 2.0.0 | Layer contract v1: `entities` (current-row rule, default filters), concepts in three forms (`field`/`values`, `predicate`, `distinct`) with `required`, measures with `expression`, `grain`, `time`, `formula_source`, `hazards`, `suppressed`, `companion`; `filters`, measure `field` and `time_field` removed; consumer `interface` | contract, breaking | D-019 | QCEW, Chinook |
| 2.0.0 | Schemas 2.0.0 | version | D-019 | QCEW, Chinook |
| 2.0.0 | Vocabulary blocks `measure_aggregation`, `time_granularity`, `suppressed_handling` | contract | D-019 | QCEW, Chinook |
| 2.0.0 | Gate stage `layers` | contract | D-019 | QCEW, Chinook |
| 2.0.0 | `fact check` warns (never fails) on a `schema_version` difference when every file validates | implementation | - | none |
| 2.0.0 | Framework version 0.1.0 | version | - | none |
| 2.0.0 | Equivalence corpus item format (`id`, `request`, `reference`, `mode`, `note`, `tags`) and vocabulary block `equivalence_mode` | additive | ledger | none |
| 2.0.0 | `fact equivalence run`, `accept`, `script`; `equivalence/last-run.json`, `equivalence/accepted.json`, `generated/equivalence-<layer>.md` | implementation | - | none |
| 2.1.0 | Probe kind `rollup` (counts per parent against the sum of its children); a hierarchy is confirmed for aggregation only by a rollup in range; intake cites it on the hierarchy relationship | algorithm (meaning of confirmed) | D-020 | QCEW |
| 2.1.0 | Optional layer measure key `rollups` (hierarchy, field, suppressed concept); the `layers` stage checks it; `fact probe generate` reads layers | additive | D-020 | QCEW |
| 2.1.0 | Schemas 2.1.0 | version | D-018 (additive) | QCEW |
| 2.1.0 | Equivalence threshold: share in `same_rows`/`same_predicate` over non-gap items, no regression, every failure explained; corpus keys `known_gap`, `finding`; run summary `threshold`, `share`, `proven`, `unexplained`; `reviewed` needs a proven accepted run | algorithm (meaning of reviewed) | D-021 | none |
| 2.1.0 | Release folder format: `VERSION` keys, append-only `RELEASE_NOTES.md`, internal-note markers `internal:begin` / `internal:end` | additive | ledger | none |
| 2.1.0 | `fact release`, `fact check --release` (reduced gate plus a `release` stage), `fact lookup`; the loader skips `release/out/` | implementation | - | none |
| 2.1.0 | Vocabulary value `ossie` in `export_target` (`osi` kept) | additive | ledger | none |
| 2.1.0 | Vocabulary block `volatile_probe_kind`; generated probes of those kinds carry `volatile: true`; `fact probe generate --set volatile` | additive | ledger | none |
| 2.1.0 | `fact export --target ossie|dbt`, `EXPORT_NOTES.md` | implementation | - | none |
| 2.2.0 | Derived file `semantic/<layer>/generated/joins.tsv`, written by `fact project`, checked by `derived-not-authored` | additive | ledger | QCEW, Chinook |
| 2.2.0 | Concept form `values_table` (`columns`, `rows` or `entity`); the `layers` stage checks it | additive | ledger | QCEW |
| 2.2.0 | Schemas 2.2.0 | version | D-018 (additive) | QCEW |
| 2.2.0 | dbt export: derived metrics for formula measures over exported metrics | implementation | - | QCEW |
| 2.2.0 | `RELEASE_NOTES.md` kept in the model repository (`release/RELEASE_NOTES.md`); `fact release` appends and copies | additive | ledger | none |
| 2.2.0 | `fact migrate` registry with one documented slot (1.0.0 to 2.0.0, no automatic step) | implementation | - | none |
| 2.2.0 | `fact --version` prints the schema version | implementation | - | none |
| 2.2.0 | Ossie export: the released core specification 0.1.1 by default, 0.2.0.dev0 with `fact export --spec-version`; only keys each document names | implementation (the target's format, no framework key) | - | QCEW, Chinook |
| 2.2.0 | `fact propose keys`, `fact propose joins`: key and join candidates measured on a live source (counts only) into `drafts/<source>/keys.yaml` and `joins.yaml`, never `physical/`; `spec/ALGORITHMS.md` section 4 | additive (a file a command writes under `drafts/`, which the gate never reads) | ledger | TPC-H |
| 2.2.0 | Vocabulary block `key_type_class` | additive | ledger | TPC-H |
| 2.2.0 | More than one snapshot per source and day: the second different read of a day is `<source>@<date>_2.yaml` with `_2` on its warehouse pin (then `_3`, ...); `fact draft` and `fact sync` order snapshots by date, then sequence | additive (a file name and a pin suffix; the first read of a day keeps its name and pin) | ledger | TPC-H |
| 2.3.0 | Optional layer key `untested` (`kind`, `id`, `reason`) and vocabulary block `layer_element_kind` | additive | ledger | Chinook, QCEW |
| 2.3.0 | Schemas 2.3.0 | version | D-018 (additive) | Chinook, QCEW |
| 2.3.0 | Equivalence coverage: `fact equivalence run` traces every reference (only what the query reads) and writes to `generated/equivalence-<layer>.md` a coverage table with joins as declared and otherwise (weak) apart, the lists not exercised, no passing item, not found as written (predicate concepts) and not evaluated, and a difference line per non-passing item; a `coverage` key per layer to `equivalence/last-run.json`, copied into `accepted.json` by `fact equivalence accept`, where the gate reads it | algorithm (what coverage reports, and the gate reads it) | D-023 | Chinook, QCEW |
| 2.3.0 | Gate stage `layers`: `unknown_untested` for every layer; for a reviewed layer `no_coverage`, `missing_reason` and `stale_untested` (D-021 rule 3 extended) | contract (a gate rule; what `status: reviewed` requires) | D-023 | Chinook, QCEW |
| 2.3.0 | `fact migrate` names reviewed layers whose accepted run holds no coverage | implementation | D-023 | none |
| 2.3.0 | Framework version 0.2.0 | version | - | none |
| 2.3.0 | `fact propose keys --key <table>:<column>,...`: a named column list measured for uniqueness (row count, duplicate rows) into `named` in `drafts/<source>/keys.yaml`; `fact propose joins` names targets that are not unique (`skipped target`, `targets_not_unique` in `joins.yaml`); `spec/ALGORITHMS.md` section 4 | additive (an optional flag; optional keys in files under `drafts/`, which the gate never reads) | D-024 | QCEW |
| 2.4.0 | Schemas 2.4.0 | version | D-018 (additive) | QCEW |
| 2.4.0 | `expected` on a relationship (`orphans_left`, `reason`) and on `keys` (`duplicate_keys`, `reason`); `fact probe generate` writes the number as the probe's `max` instead of 0 | additive (optional keys; without them every probe is as before) | D-025 | QCEW |
| 2.4.0 | `first_period` on a relationship: for a self-reference, the probe generator leaves out the source rows of the first period, read from the data | additive (an optional key; the join grammar of D-017 is unchanged) | D-026 | QCEW |
| 2.4.0 | Framework version 0.3.0 | version | - | none |
| 2.4.0 | Framework version 0.3.1: the QCEW example, its documentation and its tests only | version | - | QCEW |
| 2.4.0 | Framework version 0.3.2: the QCEW example, its reference consumer, its documentation and its tests only | version | - | QCEW |
| 2.4.0 | An equivalence run records the `fingerprint` of the files it read, with a scheme number, and the consumer's files with their hashes (`last-run.json`, `accepted.json`); the gate's `layers` stage fails a reviewed layer whose accepted run holds none of the installed scheme (`no_fingerprint`) or another one (`stale_accepted`); a corpus kept outside the repository is named by its pin and its hash is not compared; `fact equivalence accept` and `fact equivalence run --results` refuse a run or results made on other files; `fact migrate` names reviewed layers without a fingerprint of the installed scheme | contract (a gate rule and a file a command writes) | D-027 | Chinook |
| 2.4.0 | Framework version 0.4.0 | version | - | none |
| 2.4.0 | Framework version 0.4.1 | version | - | none |
| 2.4.0 | Framework version 0.4.2 | version | - | none |
| 2.4.0 | Framework version 0.4.3 | version | - | none |
| 2.4.0 | Framework version 0.4.4 | version | - | none |
| 2.4.0 | Framework version 0.4.5 | version | - | none |
| 2.4.0 | In a snapshot of a `git` source `enforced` on a key follows the file: `false` when the file says a row may have escaped the check | meaning of `enforced` (no schema change) | D-028 | PostgreSQL, SQL Server, Oracle |
| 2.4.0 | Framework version 0.5.0 | version | - | none |
| 2.4.0 | Framework version 0.5.1 | version | - | none |
| 2.4.0 | Framework version 0.5.2 | version | - | none |
| 2.4.0 | Framework version 0.5.3 | version | - | none |
| 2.4.0 | `fact probe generate` writes a `null_rate` for every field a layer reads, once per field, as well as for an anchor field; a probe file written by hand with the same ID is kept | contract (a file a command writes: new probe files; no key, value or probe kind changes, and no probe that exists changes) | ledger | Chinook, QCEW |
| 2.4.0 | Framework version 0.6.0 | version | - | none |
| 2.4.0 | `fact probe generate` writes over no probe file without the generated header, of any kind, and says which it kept; it writes no probe of a kind and fact that a probe of the model already tests under another ID. `fact status` counts every probe of the model by its kind and fact, whatever its ID, and rollups and current-row rules are elements of a layer | contract (a file a command writes: fewer probe files; no key, value or probe kind changes) | ledger | Chinook, QCEW |
| 2.4.0 | An equivalence item whose reference aggregates a measure where a join of the layer repeats the rows of its grain is an `error` in every mode; gate codes `repeated_reference` (a reviewed layer's accepted run counts such an item as passed) and `second_path` (a join reaches an entity the joins before it reach, every layer) in stage `layers`; a report section, a `fact lookup --layer` line and an Ossie note name the measures the joins of a layer repeat; `fact migrate` names the layers the two codes stop | algorithm (the outcome of an item) and contract (two gate rules) | D-029 | Chinook |
| 2.4.0 | `same_rows` compares a number below 1 to 7 significant digits, counts one below 1e-12 as 0, compares a whole number exactly, and takes NaN as the same as NaN; a number of size 1 or more keeps its six decimal places | algorithm (when two rows are the same) | D-030 | none |
| 2.4.0 | Framework version 0.7.0 | version | - | none |
| 2.4.0 | A query keeps every row of the grain of its measure: a row is removed only by a filter the request asks for or a concept marked `required: true`, for the consumer and the references alike; the gate does not check it. The Chinook consumer joins `track` and `genre` only when the request needs them, and 11 references no longer join them | meaning (which answer is right for a corpus item) | D-031 | Chinook |
| 2.4.0 | Framework version 0.8.0 | version | - | none |
| 2.4.0 | A layer's `generated/joins.tsv` gains three columns after `status`: `source_rows_without_target`, `target_rows_without_source` and `measured_on`, from the newest `join_match` and `row_count` evidence, `not measured` where it holds none; `fact lookup --layer` prints them under each join. The fingerprint of an equivalence run covers the first six columns only, as before | additive (columns appended to a derived file; no key, no schema) | ledger | Chinook, QCEW |
| 2.4.0 | A probe that read no row confirms nothing: `key_duplicates`, `fan_out`, `current_row_ties` and `value_set` return `rows_read`, and `join_match` returns `target_rows` beside `source_rows`; when the rows a probe read are 0, intake writes the record as `inferred` with a note, cites it on no fact and opens no finding; `fact status` gains the class `read no row` and counts the `confirmed` records that hold no row count. A record without the count keeps its status | algorithm (what intake confirms, and the class of an element) | D-032 | none |
| 2.5.0 | A result belongs to the probe that made it: a probe has a fingerprint of its query and its `expected` bounds; a result line and an evidence record name it under the optional key `probe_fingerprint`; intake rejects a result that names another fingerprint than the probe has now; and one without a fingerprint once the probe has a record that names one; a record stands as a result of its probe when it names the probe's fingerprint, or none while no record of the probe names one; a record that does not stand is not the newest record of its probe for `fact status` and the join table of a layer, and a fact that cites it and no record that stands fails the `evidence` stage (`probe_changed`). A record without the key of a probe with no fingerprinted result keeps its standing; `fact migrate --stamp-probe-fingerprints` writes it | additive key, and algorithm (which record is the newest of a probe, and what the `evidence` stage accepts) | D-033 | none |
| 2.5.0 | An equivalence item whose reference joins an entity it reads no field of, by an inner join that the newest `join_match` result does not show to keep every row (a count above 0, or no count), is an `error` in every mode; gate code `dropped_reference` for an accepted run that counts such an item as passed; `fact migrate` names the layers. Amends item 4 of D-031: the gate now reads the references for it | algorithm (the outcome of a corpus item, and what the `layers` stage accepts) | D-034 | Chinook |
| 2.5.0 | A `rollup` that compared no parent confirms nothing: `parents_compared` is the count of the rows a `rollup` read, so a result with `parents_compared: 0` is taken in as `inferred` with the note of D-032, is cited on no fact and opens no finding, and its element is `read no row`; also when every parent has a suppressed child, and for a record written before | algorithm (what intake confirms, and the class of an element) | D-035 | none |
| 2.5.0 | An equivalence run records, per item, whether its reference read a row: the optional key `reference_read` in `last-run.json` and `accepted.json`, and under `coverage` the list `tested_by_no_row_only` (the elements whose every passing item read no row). The report names the items and the elements; `fact equivalence run` prints the count; `fact status` gains the block `accepted equivalence runs`; the script of `fact equivalence script` asks one more count per reference (`run_reference`, measurement key `reference_values`), and on a local run the reference of a `same_predicate` item runs once for the record. No outcome, share, verdict or gate code changes | additive (optional keys in files a command writes, and one more output line per item of the owner-run script; a run without them is read as before) | ledger | Chinook, QCEW |
| 2.5.0 | A `rollup` parent without a value was not compared: the parents a `rollup` compared are those that are `exact`, `within_rounding` or `beyond`, never more than `parents_compared`; a result where that sum is 0 is taken in as `inferred` with the note of D-032, is cited on no fact and opens no finding, and its element is `read no row`, also for a record written before; a result where the sum is below `parents_compared` carries a note with the two numbers. Amends item 2 of D-035. No SQL of a probe changes | algorithm (what intake confirms, and the class of an element) | D-036 | none |
| 2.5.0 | A join side of which the newest `join_match` record read no row is `not measured` in a layer's `generated/joins.tsv` and in `fact lookup --layer`, where it was `0`: the source side when the `row_count` of the source is 0, the target side when `target_rows` is 0, or when the record holds no `target_rows` and counts no target row without a source. The check of D-034 reads the count of the table. Replaces one line of the Consequences of D-034. No committed join table of an example changes | algorithm (the counts of a derived file) | D-037 | Chinook |
| 2.5.0 | `fact sync --source <a> --against <b>` compares the latest snapshots of two sources that describe the same objects and writes `generated/alignment/<a>--<b>.md` and a `.tsv`; `--fail-on none\|used\|any` sets the exit of the command (1 a failed comparison, 2 one that could not run); a difference on a field a `reviewed` layer reads opens a finding with `extensions.alignment_key`, and one whose key a `wont_fix` finding holds is recorded as meant; `fact status` gains a line per compared pair; optional key `unmodelled_objects` of `factmodel.yaml` (a name pattern and the group of the objects no entity models that it matches); vocabulary block `alignment_kind` | additive (two flags, files a command writes, an optional key, a vocabulary block; no gate rule) | ledger | none |
| 2.5.0 | An entity may state whether its table holds more than one row per thing: the optional key `keys.versions` with the new vocabulary block `entity_versions` (`none`, `per_change`, `per_snapshot`), and the optional key `keys.version_of`, the fields of one thing, allowed only with `per_change` or `per_snapshot`. `fact probe generate` groups the `current_row_ties` probe of an entity with `version_of` by these fields. `fact status` gains the line `layer entities whose versions and current-row rule do not fit`, and `fact lookup --entity` the line `versions`. No verdict and no gate code changes; an entity without the keys is read as before | additive (two optional keys and a vocabulary block) | ledger | Chinook, QCEW |
| 2.5.0 | The newest record of a probe is the newest on data the model counts (`representative`, or any data with `treat_synthetic_as_representative`); a record on other data is the newest only when the probe has none. `fact status`, a layer's `generated/joins.tsv` and `fact lookup --layer` read it; `fact probe intake` counts the results it took in beside such a record. No key. | algorithm (which record is the newest of a probe) | D-039 | QCEW |
| 2.5.0 | An entity that states `versions: none` may have a current-row rule: the rule leaves rows out (a table with soft-deleted rows) and does not pick a version. A reader of such an entity applies the rule when it has one, where the vocabulary said `nothing`; an entity that holds one row per thing and leaves no row out has the rule `null`. `fact status` lists under `layer entities whose versions and current-row rule do not fit` only the entities that state `per_change` or `per_snapshot` and have no rule. The block `entity_versions` keeps its three values. No schema, verdict or gate code changes | meaning of a value (`none` of `entity_versions`) and of `current_row_rule`, and the result of a report | D-042 | none |

## Defect fixes (D-018: CHANGELOG entry only)

- `fact init` copied every file under the shipped `agent/skills/`, and a Finder `.DS_Store` there made it fail with `UnicodeDecodeError`. Walks over shipped templates, skills and profiles now skip dot files and any file that is not UTF-8.
- `fact probe intake` wrote a field reference into a finding's `about` when a probe on a field was out of range; the schema allows an entity or a relationship there. Intake now names the entity and keeps the field in `extensions.fact`.
- `fact equivalence script` wrote `EXCEPT WITH ...` when a reference starts with a CTE; each side of the `EXCEPT` is now a plain `SELECT * FROM (...)`.
- `fact probe intake` took a measurement of NaN, an infinity or a negative number as a result, and NaN passed every bound, so it confirmed the fact. A measurement that holds a number that is not finite, or a negative number, is now rejected with the probe id and the reason, and no file is written.
- `fact probe intake` dropped a row count that was not a number (a null, a string, a boolean), and a record without its row count is not asked whether its probe read a row (D-032), so the result confirmed the fact. A result line that holds the row count key of its kind with a value that is not a number is now rejected with the probe id and the key, and no file is written. A line without the key is taken in as before.
- A committed evidence record whose measurement holds NaN or an infinity passed the gate, though the schema asks for a number and neither is a JSON number. The `evidence` stage now fails it (`non_finite_measurement`).
- `fact equivalence run --results` read a missing row count as -1 on both sides, so an empty measurement passed a `same_count` item. A row count that is missing or not a non-negative integer, and in `same_rows` mode the same for `only_consumer` and `only_reference`, now gives `error` with detail `no result`.
- The gate took `proven: true` in `equivalence/accepted.json` as the verdict of the accepted run, so a run whose items all fail, or one with no items, proved a `reviewed` layer. The `layers` stage now computes the counts, the share, the unexplained items and the verdict again from the items, with the harness's own functions, the items and their `known_gap` and `finding` from the corpus and the threshold from the consumer, and fails when the run says another thing (`inconsistent_accepted`). A corpus named by a pin is not opened: the run is compared with its own items only. Regressions are not computed again.
- The gate read `coverage` of the accepted run in `equivalence/accepted.json` as written, so an element added to `coverage.tested` by hand silenced `missing_reason`, and one taken out hid `stale_untested`. For a `reviewed` layer whose corpus it opens, the `layers` stage now computes the coverage again from the references of the corpus, the outcomes of the items and their `reference_read`, with the harness's own function, and fails when a key of `coverage` differs (`inconsistent_accepted`). A corpus named by a pin is not opened: its `coverage` is taken as written.
- The gate held "register IDs are never deleted" only for an ID below the highest of its register: the last entry could be deleted, and an ID named in a sentence was never looked up. An ID with four digits named in a YAML or Markdown file of the model must now be an entry (`unknown_register_id`, stage `registers`), and `fact check --release --previous` fails when a register ID of the previous release is gone (`lost_register_id`).
